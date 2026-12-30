"""A run from start to finish: one matchup at one cutoff, played thousands of times.

The design is in the Simulator tab, under "A run from start to finish". What was chosen here is in
docs/decisions/2026-12-11-the-simulators-shell.md.

``simulate`` is the one function live runs, backtests and what-if runs call, with different inputs.
It goes through the design's steps as far as they are built:

1. **Load.** The game's context, the settings and, for a replay, the league's rates and the real
   game's stints. A run that lacks something it needs is refused.
2. **Prepare.** What the stage reads of its inputs is worked out once, before the first game.
3. **Reconcile.** At stage 2, with the players' own rates and a context with the team anchors, a
   pilot of the run's games says what its scoring and pace are, and each team's makes and chance
   lengths are moved toward a blend of those and the anchors' (``swish.simulator.reconcile``). A
   run can switch it off as the layer ``reconciliation``. A replay isn't reconciled: its rotation
   is a real game's, and what it is for is the error of play on the floor alone.
   Before it, each player's minutes and draws are moved so that what he does a game he enters
   lands on stage 1's line (``swish.simulator.anchor``), from a pilot of their own, and after it
   moved the rest of the way from a third pilot played with the reconciliation in. A fourth then
   moves the reconciliation's levers the rest of the way to its target. A run can switch the anchor
   off as the layer ``anchor``. Every pilot plays random numbers of its own, none of the run's.
4. **Simulate.** The games are played in blocks, each with random numbers of its own, so a short
   run is the first blocks of a long one.
5. **Check.** Every simulated game is held to the rules of ``swish.simulator.checks``.
6. **Hand over.** The arrays, the run's record and what moved each projection
   (``swish.simulator.adjustments``). ``swish.simulator.files`` keeps them on disk.

**What each stage runs on today:**

- Stage 1 draws the baseline's scores and lines from the context (``swish.simulator.stage1``).
- Stage 2 is the loop. With the roster mode ``drawn`` it plays the game from its context: who is in
  uniform, the rotation and every chance are drawn (``swish.simulator.stage2``). With
  ``actual_rotation`` it replays a real game's stints, and only play on the floor is drawn. Either
  way each chance is drawn from the players' own rates, unless the layer ``players`` is switched
  off, which puts every player at the league's. The league's rates are read for what no model of a
  player gives.
- Stage 3 is the same loop with its own layers on, in both roster modes. Those built so far are held
  substitutions (``held_subs``), how a possession began and the shot clock (``flow``), second chances
  (``second_chances``) and the end of a period (``end_of_period``). A replay holds no substitution,
  since a real rotation has each change where it was made. With every layer
  of ``record.STAGE3_LAYERS`` switched off it plays stage 2's games, number for number.
"""

import time
from collections.abc import Sequence
from dataclasses import dataclass, replace

import numpy as np

from swish.common import Clock, SimulatorSettings, SystemClock
from swish.features import Context
from swish.models.laid_out import LaidOut
from swish.simulator import anchor, loop, reconcile, seeds, stage1, stage2
from swish.simulator.adjustments import adjustments_of
from swish.simulator.checks import all_passed, check
from swish.simulator.errors import SimulatorError
from swish.simulator.output import Simulations, join
from swish.simulator.players import ids_of, players_of
from swish.simulator.rates import LeagueRates, at_league_rates
from swish.simulator.record import (
    ACTUAL_ROTATION,
    ANCHOR,
    DRAWN,
    PLAYERS,
    RECONCILIATION,
    STAGE_NAMES,
    RunRecord,
    RunSettings,
    run_id_of,
)
from swish.simulator.rotation import Stint, replayed
from swish.simulator.stage3 import Stage3, stage3_of


@dataclass(frozen=True)
class Actual:
    """What really happened in a game, for a run that replays part of it: its stints."""

    stints: tuple[Stint, ...]


@dataclass(frozen=True)
class Run:
    """What a run hands over: its simulated games, its record and, where it was drawn from a game's
    context, what moved each projection (``swish.simulator.adjustments``)."""

    simulations: Simulations
    record: RunRecord
    adjustments: dict[str, object] | None = None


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
    if league is None or actual is None:
        raise SimulatorError(
            f"A replay of game {game.game_id} needs the league's rates and the game's stints."
        )
    roster, plan = replayed(game.home_team_id, game.away_team_id, actual.stints)
    rates = at_league_rates(league, roster.places)
    players = None if PLAYERS in settings.layers_off else players_of(context, roster, settings.layers_off)
    later = (
        stage3_of(context, roster.team_ids, league, settings.layers_off, ids_of(roster))
        if settings.stage == 3 and players is not None
        else Stage3()
    )
    return [
        loop.play(
            game.game_id,
            rates,
            roster,
            plan,
            games,
            seeds.stream(seed, block, seeds.TIP),
            seeds.stream(seed, block, seeds.FLOOR),
            players=players,
            stage=settings.stage,
            traced=settings.traced if block == 0 else 0,
            fouls_out=False,
            # A real rotation has each change where it was made: there is nothing to hold.
            held_subs=False,
            later=later,
            stage3=seeds.stream(seed, block, seeds.STAGE3) if settings.stage == 3 else None,
        )
        for block, games in enumerate(sizes)
    ]


def _reconciled(
    prepared: stage2.Prepared, config: SimulatorSettings, seed: int
) -> tuple[stage2.Prepared, reconcile.Reconciled | None]:
    """The run's preparation with its makes and chance lengths moved toward the blend target, and
    what the reconciliation worked out. The pilot plays numbers of its own (``seeds.PILOT``), with
    each player's anchor in and nothing else moved. None where there is nothing to reconcile: every
    player at the league's rates, or a context without the team anchors."""
    players = prepared.players
    top = reconcile.top_down(prepared.context)
    if players is None or top is None:
        return prepared, None
    pilot = stage2.draw(prepared, config.reconcile_sims, seed, seeds.PILOT)
    bottom = reconcile.bottom_up(pilot)
    target = reconcile.blend(bottom, top, config.rate_weight, config.pace_weight)
    more_makes, longer = reconcile.levers(
        bottom, target, config.reconcile_points_per_log_odds, config.reconcile_possessions_per_log_odds
    )
    moved = replace(prepared, players=replace(players, more_makes=more_makes, longer=longer))
    return moved, reconcile.Reconciled(
        bottom_up=bottom,
        top_down=top,
        rate_weight=config.rate_weight,
        pace_weight=config.pace_weight,
        target=target,
        more_makes=(float(more_makes[0]), float(more_makes[1])),
        longer=float(longer[0]),
        pilot=pilot.games,
    )


def _anchored(
    prepared: stage2.Prepared, config: SimulatorSettings, seed: int
) -> tuple[stage2.Prepared, anchor.Anchored | None]:
    """The run's preparation with each player's minutes and draws moved toward stage 1's line, and
    what the anchor worked out. The pilot plays numbers of its own (``seeds.PILOT``) with nothing
    moved, before the reconciliation's own, which then plays with the players moved. None where
    there is no player's draw to move."""
    players = prepared.players
    if players is None:
        return prepared, None
    minutes, counts = anchor.lines_of(prepared.context, prepared.roster)
    if np.isnan(minutes).all():
        return prepared, None
    pilot = stage2.draw(prepared, config.reconcile_sims, seed, seeds.PILOT)
    found = anchor.anchors_of(
        anchor.pilot_of(pilot),
        minutes,
        counts,
        minutes_weight=config.anchor_minutes_weight,
        points_weight=config.anchor_points_weight,
        pseudo=config.anchor_pseudo_count,
    )
    moved = replace(
        prepared,
        players=replace(players, laid=anchor.anchored(players.laid, found.anchors)),
        more_minutes=found.more_minutes,
        # The templates are edited again for the minutes moved.
        choices={},
        closings={},
        benches={},
        templates={},
    )
    return moved, found


def _refined(
    prepared: stage2.Prepared,
    unanchored: LaidOut,
    found: anchor.Anchored,
    config: SimulatorSettings,
    seed: int,
) -> tuple[stage2.Prepared, anchor.Anchored, Simulations | None]:
    """The run's preparation with each player's draws moved the rest of the way to stage 1's line,
    from a third pilot played with everything the run does, the reconciliation's moves too, what
    the anchor worked out in all, and the pilot. Each player's numbers are applied to his draws as
    they were before the anchor."""
    players = prepared.players
    if players is None:
        return prepared, found, None
    pilot = stage2.draw(prepared, config.reconcile_sims, seed, seeds.PILOT)
    again = anchor.refined(found, anchor.pilot_of(pilot), pseudo=config.anchor_pseudo_count)
    moved = replace(prepared, players=replace(players, laid=anchor.anchored(unanchored, again.anchors)))
    return moved, again, pilot


def _topped_up(
    prepared: stage2.Prepared,
    reconciled: reconcile.Reconciled,
    before: Simulations,
    config: SimulatorSettings,
    seed: int,
) -> tuple[stage2.Prepared, reconcile.Reconciled]:
    """The run's preparation with the reconciliation's levers moved again, after the anchor's second
    round moved each player's draws, and what the reconciliation worked out in all.

    ``before`` is the third pilot, played before the second round. A fourth, played after it on the
    same random numbers, says how far the second round moved the run's scoring and pace. The run's
    own figures are taken to have moved as far, the target is blended from them again, and the
    levers are moved from where the fourth pilot landed to it. With no weight on the anchors the
    target is the run's own and nothing moves."""
    players = prepared.players
    if players is None:
        return prepared, reconciled
    pilot = stage2.draw(prepared, config.reconcile_sims, seed, seeds.PILOT)
    landed, earlier, own, top = (
        reconcile.bottom_up(pilot),
        reconcile.bottom_up(before),
        reconciled.bottom_up,
        reconciled.top_down,
    )
    moved_own = reconcile.Figures(
        own.home + (landed.home - earlier.home),
        own.away + (landed.away - earlier.away),
        own.pace + (landed.pace - earlier.pace),
    )
    # The target blended from the run's own figures moved, written from where the fourth pilot
    # landed: the levers' own effect undone, then the weights' share of the way to the anchors. As
    # differences, so that with no weight, where the levers moved nothing, nothing moves.
    weights = (config.rate_weight, config.rate_weight, config.pace_weight)
    target = reconcile.Figures(
        *(
            getattr(landed, side)
            + (getattr(own, side) - getattr(earlier, side))
            + weight * (getattr(top, side) - getattr(moved_own, side))
            for side, weight in zip(("home", "away", "pace"), weights, strict=True)
        )
    )
    more_makes, longer = reconcile.levers(
        landed, target, config.reconcile_points_per_log_odds, config.reconcile_possessions_per_log_odds
    )
    makes, lengths = players.more_makes + more_makes, players.longer * longer
    moved = replace(prepared, players=replace(players, more_makes=makes, longer=lengths))
    return moved, replace(
        reconciled,
        bottom_up=moved_own,
        target=target,
        more_makes=(float(makes[0]), float(makes[1])),
        longer=float(lengths[0]),
    )


def _blocks_of_a_drawn_game(
    context: Context,
    settings: RunSettings,
    config: SimulatorSettings,
    league: LeagueRates | None,
    sizes: Sequence[int],
    seed: int,
) -> tuple[list[Simulations], stage2.Prepared, reconcile.Reconciled | None, anchor.Anchored | None]:
    if league is None:
        raise SimulatorError(
            f"Stage {settings.stage} of game {context.game.game_id} needs the league's rates, for "
            "what no model of a player gives: the lengths of a chance and the misses that go dead."
        )
    prepared = stage2.prepare(
        context,
        config,
        league,
        players=PLAYERS not in settings.layers_off,
        off=[layer for layer in settings.layers_off if layer not in (PLAYERS, RECONCILIATION, ANCHOR)],
        stage=settings.stage,
    )
    reconciled, found = None, None
    unanchored = prepared.players.laid if prepared.players is not None else None
    if ANCHOR not in settings.layers_off:
        prepared, found = _anchored(prepared, config, seed)
    if RECONCILIATION not in settings.layers_off:
        prepared, reconciled = _reconciled(prepared, config, seed)
    if found is not None and unanchored is not None:
        prepared, found, before = _refined(prepared, unanchored, found, config, seed)
        if reconciled is not None and before is not None:
            prepared, reconciled = _topped_up(prepared, reconciled, before, config, seed)
    blocks = [
        stage2.draw(prepared, games, seed, block, traced=settings.traced if block == 0 else 0)
        for block, games in enumerate(sizes)
    ]
    return blocks, prepared, reconciled, found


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

    Raises SimulatorError for a roster mode that isn't built, and where the run lacks what its stage
    needs.
    """
    clock = clock or SystemClock()
    run_at = clock.now()
    began = time.perf_counter()
    game = context.game
    seed = settings.seed if settings.seed is not None else seeds.run_seed(config.base_seed, game.game_id)
    sizes = seeds.block_sizes(settings.sims or config.sims, config.block_size)
    prepared, reconciled, anchored = None, None, None
    if settings.stage == 1:
        blocks = _blocks_of_stage_1(context, config, sizes, seed)
    elif settings.roster_mode == ACTUAL_ROTATION:
        blocks = _blocks_of_a_replay(context, settings, league, actual, sizes, seed)
    elif settings.roster_mode == DRAWN:
        blocks, prepared, reconciled, anchored = _blocks_of_a_drawn_game(
            context, settings, config, league, sizes, seed
        )
    else:
        raise SimulatorError(
            f"Stage {settings.stage} plays a game drawn whole ({DRAWN}) or replays its rotation "
            f"({ACTUAL_ROTATION}). The roster mode {settings.roster_mode} isn't built yet."
        )
    simulations = join(blocks)
    checks = check(simulations)
    measured: dict[str, object] = {one.name: one.failed for one in checks}
    if league is not None and settings.stage > 1:
        measured["rates"] = league.source
    if prepared is not None and prepared.stocked:
        # The teams with no rotation of their own, given the stock one.
        measured["stock_rotation"] = sorted(prepared.stocked)
    landed = None if reconciled is None else reconcile.bottom_up(simulations)
    if reconciled is not None:
        measured["reconciliation"] = reconciled.written(landed)
    if anchored is not None:
        measured["anchor"] = anchored.written()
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
    if settings.stage > 1 and settings.roster_mode == ACTUAL_ROTATION:
        return Run(simulations, record)
    moved = adjustments_of(context, simulations, anchored, reconciled, landed, settings.layers_off)
    return Run(simulations, record, moved)
