"""A run from start to finish: one matchup at one cutoff, played thousands of times.

The design is in the Simulator tab, under "A run from start to finish". What was chosen here is in
docs/decisions/2026-12-11-the-simulators-shell.md.

``simulate`` is the one function live runs, backtests and what-if runs call, with different inputs.
It goes through the design's steps as far as they are built:

1. **Load.** The game's context, the settings and, for a replay, the league's rates and the real
   game's stints. A run that lacks something it needs is refused.
2. **Prepare.** What the stage reads of its inputs is worked out once, before the first game.
3. **Reconcile.** Not built: it comes with step S5.
4. **Simulate.** The games are played in blocks, each with random numbers of its own, so a short
   run is the first blocks of a long one.
5. **Check.** Every simulated game is held to the rules of ``swish.simulator.checks``.
6. **Hand over.** The arrays and the run's record. ``swish.simulator.files`` keeps them on disk.

**What each stage runs on today:**

- Stage 1 draws the baseline's scores and lines from the context (``swish.simulator.stage1``).
- Stage 2 is the loop, and so far it replays: the rotation is a real game's and every player is at
  the league's rates. It is asked for with the roster mode ``actual_rotation``. The rotation drawn
  inside the loop comes with step S3 and each player's own rates with step S4.
- Stage 3 isn't built.
"""

import time
from collections.abc import Sequence
from dataclasses import dataclass

from swish.common import Clock, SimulatorSettings, SystemClock
from swish.features import Context
from swish.simulator import loop, seeds, stage1
from swish.simulator.checks import all_passed, check
from swish.simulator.errors import SimulatorError
from swish.simulator.output import Simulations, join
from swish.simulator.rates import LeagueRates, at_league_rates
from swish.simulator.record import ACTUAL_ROTATION, STAGE_NAMES, RunRecord, RunSettings, run_id_of
from swish.simulator.rotation import Stint, replayed


@dataclass(frozen=True)
class Actual:
    """What really happened in a game, for a run that replays part of it: its stints."""

    stints: tuple[Stint, ...]


@dataclass(frozen=True)
class Run:
    """What a run hands over: its simulated games and its record."""

    simulations: Simulations
    record: RunRecord


def _blocks_of_stage_1(
    context: Context, config: SimulatorSettings, sizes: Sequence[int], seed: int
) -> list[Simulations]:
    prepared = stage1.prepare(context, config)
    return [stage1.draw(prepared, games, seed, block) for block, games in enumerate(sizes)]


def _blocks_of_a_replay(
    context: Context,
    settings: RunSettings,
    league: LeagueRates | None,
    actual: Actual | None,
    sizes: Sequence[int],
    seed: int,
) -> list[Simulations]:
    game = context.game
    if settings.roster_mode != ACTUAL_ROTATION:
        raise SimulatorError(
            f"Stage {settings.stage} can so far only replay a real game's rotation: ask for the roster "
            f"mode {ACTUAL_ROTATION}. The rotation drawn inside the loop comes with step S3."
        )
    if league is None or actual is None:
        raise SimulatorError(
            f"A replay of game {game.game_id} needs the league's rates and the game's stints."
        )
    roster, plan = replayed(game.home_team_id, game.away_team_id, actual.stints)
    rates = at_league_rates(league, roster.places)
    return [
        loop.play(
            game.game_id,
            rates,
            roster,
            plan,
            games,
            seeds.stream(seed, block, seeds.TIP),
            seeds.stream(seed, block, seeds.FLOOR),
            stage=settings.stage,
            traced=settings.traced if block == 0 else 0,
            fouls_out=False,
        )
        for block, games in enumerate(sizes)
    ]


def simulate(
    context: Context,
    settings: RunSettings,
    config: SimulatorSettings,
    *,
    league: LeagueRates | None = None,
    actual: Actual | None = None,
    code_commit: str | None = None,
    clock: Clock | None = None,
) -> Run:
    """Play one game's context ``settings.sims`` times and hand over the simulated games with the
    run's record.

    ``config`` is ``config/simulator.toml``. ``league`` and ``actual`` are for a replay: the
    league's rates and what really happened in the game. The same context, settings, rates and
    code give the same simulated games, whatever the moment and the machine's cores.

    Raises SimulatorError for a stage that isn't built, and where the run lacks what its stage needs.
    """
    clock = clock or SystemClock()
    run_at = clock.now()
    began = time.perf_counter()
    game = context.game
    seed = settings.seed if settings.seed is not None else seeds.run_seed(config.base_seed, game.game_id)
    sizes = seeds.block_sizes(settings.sims or config.sims, config.block_size)
    if settings.stage == 1:
        blocks = _blocks_of_stage_1(context, config, sizes, seed)
    elif settings.stage == 2:
        blocks = _blocks_of_a_replay(context, settings, league, actual, sizes, seed)
    else:
        raise SimulatorError(f"Stage {settings.stage} isn't built yet. Stages 1 and 2 are.")
    simulations = join(blocks)
    checks = check(simulations)
    measured: dict[str, object] = {one.name: one.failed for one in checks}
    if league is not None and settings.stage > 1:
        measured["rates"] = league.source
    record = RunRecord(
        run_id=run_id_of(game.game_id, settings.stage, run_at, seed),
        game_id=game.game_id,
        run_type=settings.run_type,
        cutoff_at=context.cutoff,
        run_at=run_at,
        feature_set_id=context.feature_set_id,
        n_sims=simulations.games,
        seed=seed,
        stage=STAGE_NAMES[settings.stage],
        context_hash=context.hash,
        runtime_seconds=round(time.perf_counter() - began, 3),
        checks_passed=all_passed(checks),
        checks=measured,
        backtest_run_id=settings.backtest_run_id,
        base_run_id=settings.base_run_id,
        code_commit=code_commit,
        cutoff_label=settings.cutoff_label,
    )
    return Run(simulations, record)
