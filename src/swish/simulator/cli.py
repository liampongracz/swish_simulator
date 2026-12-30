"""The ``swish simulate`` commands: run one game's stage 1 by hand, check the loop against the league,
and time it.

``game`` builds a game's context at a cutoff and draws stage 1's simulated games from it. ``league``
is step S2's check: it counts the league's rates from a season, replays the season's rotations at
those rates and sets the simulated league against the real one. ``speed`` times 10,000 games of
one matchup on one core.
"""

import time
from datetime import datetime
from typing import Annotated

import numpy as np
import typer

from swish.common import EASTERN, Runtime
from swish.common.seasons import HOLDOUT_SEASON
from swish.db import read_copy, visit
from swish.features import Context, build_context, read_registry
from swish.models import player_minutes
from swish.simulator import files, loop, seeds
from swish.simulator.checks import check
from swish.simulator.errors import SimulatorError
from swish.simulator.league import (
    REGULAR,
    REQUIRED,
    Compared,
    box_scores,
    compare,
    count_rates,
    end_of_season,
    games_of,
    player_seconds,
)
from swish.simulator.output import Simulations, join
from swish.simulator.rates import ZONES, LeagueRates, at_league_rates, length_scale, stand_in
from swish.simulator.record import STAGE_NAMES, RunSettings
from swish.simulator.rotation import made_up, roster_of
from swish.simulator.run import simulate
from swish.simulator.stage3 import of_the_league

app = typer.Typer(
    help="The simulator: a game played thousands of times, and the checks that the loop plays it right.",
    no_args_is_help=True,
)

# The design's target: 10,000 games of one matchup in under a minute on one core of the MacBook.
SPEED_TARGET_SECONDS = 60.0
SPEED_GAMES = 10_000


def _cutoff(text: str) -> datetime:
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise SimulatorError(
            f'"{text}" isn\'t a time swish can read. Write a cutoff like 2026-12-05 17:00, which is taken '
            "as Eastern time."
        ) from None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=EASTERN)


def _season(text: str) -> int:
    """The year a season starts in, from 2024-25 or 2024."""
    start = text.partition("-")[0]
    if not start.isdigit() or len(start) != 4:
        raise SimulatorError(f'"{text}" isn\'t a season. Write one like 2024-25.')
    return int(start)


def _summary(sims: Simulations) -> list[str]:
    home, away = sims.points[:, 0].astype(float), sims.points[:, 1].astype(float)
    lines = [
        f"  Team {sims.roster.team_ids[0]} at home {home.mean():.1f} points, team "
        f"{sims.roster.team_ids[1]} {away.mean():.1f}.",
        f"  Margin {sims.margin.mean():+.1f}, spread {sims.margin.std():.1f}. Total {sims.total.mean():.1f}, "
        f"spread {sims.total.std():.1f}. The home team wins {np.mean(sims.margin > 0):.1%} of them.",
    ]
    if sims.overtimes.any():
        lines.append(f"  {np.mean(sims.overtimes > 0):.1%} go to overtime.")
    return lines


@app.command("game")
def game_command(
    context: typer.Context,
    game_id: Annotated[str, typer.Argument(help="The NBA's ID of the game, such as 0022600315.")],
    at: Annotated[
        str,
        typer.Option(
            "--at", help="The cutoff, such as '2026-12-05 17:00'. Eastern time unless it carries a zone."
        ),
    ],
    sims: Annotated[int | None, typer.Option(help="How many games to simulate.")] = None,
    stage: Annotated[int, typer.Option(help="The stage to simulate at: 1, 2 or 3.")] = 1,
    keep: Annotated[
        bool, typer.Option("--keep", help="Keep the simulated games in the run's folder.")
    ] = False,
) -> None:
    """Simulate one game from what was known at a cutoff, and say what came out.

    The game's features are built as `swish features build` builds them. Stage 1 draws its scores
    and each player's line from them. Stage 2 plays the game chance by chance, with who is in
    uniform, the rotation and every chance drawn, and the league's rates of the season before for
    what no model of a player gives; it shows each player's average minutes beside stage 1's.
    Stage 3 plays it as stage 2 does, with each change of the five held until the ball is dead.
    Nothing is written without --keep.
    """
    runtime: Runtime = context.obj
    if stage not in STAGE_NAMES:
        raise SimulatorError(f"The game command simulates at stage 1, 2 or 3, and {stage} was asked for.")
    registry = read_registry(runtime.settings.features)
    league = None
    with visit(runtime.paths) as db:
        built = build_context(db, runtime.paths, registry, game_id, _cutoff(at), stage=stage)
        if stage > 1:
            league = count_rates(db, built.game.season - 1)
    run = simulate(
        built,
        RunSettings(stage=stage, sims=sims, run_type="what_if"),
        runtime.settings.simulator.at_stage(stage),
        league=league,
        code_commit=runtime.checkout.commit,
    )
    record, simulations = run.record, run.simulations
    typer.echo(
        f"Game {game_id} at stage {stage}: {record.n_sims:,} simulated games in "
        f"{record.runtime_seconds:.1f} seconds, seed {record.seed}."
    )
    for line in _summary(simulations):
        typer.echo(line)
    if stage > 1:
        for line in _minutes_lines(built, simulations):
            typer.echo(line)
    broken = ", ".join(
        f"{name} in {failed:,}"
        for name, failed in record.checks.items()
        if isinstance(failed, int) and failed
    )
    typer.echo("  Every run check passed." if record.checks_passed else f"  Run checks failed: {broken}.")
    if keep:
        typer.echo(f"  Kept at {files.keep(runtime.paths, simulations, record, run.adjustments)}")
    if not record.checks_passed:
        raise typer.Exit(1)


def _minutes_lines(built: Context, sims: Simulations) -> list[str]:
    """Each player's average simulated minutes beside stage 1's, most first."""
    expected = {(one.team_id, one.player_id): one.minutes * one.chance for one in player_minutes(built)}
    seconds = sims.stat("seconds").astype(float).mean(axis=0) / 60
    lines = ["  Each player's average minutes, simulated and by stage 1:"]
    for team, team_id in enumerate(sims.roster.team_ids):
        rows = [
            (float(seconds[team, place]), expected.get((team_id, int(player_id)), 0.0), int(player_id))
            for place, player_id in enumerate(sims.roster.player_ids[team])
            if player_id
        ]
        for drawn, by_stage_1, player_id in sorted(rows, reverse=True):
            if drawn >= 0.5 or by_stage_1 >= 0.5:
                lines.append(f"    team {team_id} player {player_id}: {drawn:5.1f} and {by_stage_1:5.1f}")
    return lines


def _rates_lines(league: LeagueRates, scale: float) -> list[str]:
    by_zone = ", ".join(
        f"{zone.replace('_', ' ')} {share:.1%} of shots at {make:.1%}"
        for zone, share, make in zip(ZONES, league.zones, league.make, strict=True)
    )
    return [
        f"The league's rates, {league.source}:",
        f"  A chance takes {league.mean_length:.2f} seconds and a quarter holds "
        f"{league.chances_per_quarter:.2f}. The lengths are scaled by {scale:.4f} to fit them.",
        f"  A player ends {1 - league.team_turnover - league.lost:.2%} of chances, and turns "
        f"{league.turnover:.1%} of his over. {league.trip:.1%} of the rest send him to the line with "
        f"no shot.",
        f"  {by_zone}.",
        f"  Free throws go in {league.free_throw:.1%} of the time. {league.leftover:.1%} of periods end "
        "with a chance unfinished.",
    ]


def _compared_lines(found: Compared) -> list[str]:
    lines = [
        f"Replayed {found.games:,} games {found.simulated // max(found.games, 1):,} times each: "
        f"{found.simulated:,} simulated games in {found.seconds:.0f} seconds.",
        f"  {'':<26}{'real':>10}{'simulated':>11}{'apart':>9}",
    ]
    for gap in found.gaps:
        said = "" if gap.within is None else ("  matched" if gap.matched else f"  NOT within {gap.within:g}")
        asked = "*" if gap.name in REQUIRED else " "
        lines.append(
            f" {asked}{gap.name.replace('_', ' '):<26}{gap.actual:>10.3f}{gap.simulated:>11.3f}"
            f"{gap.apart:>+9.3f}{said}"
        )
    lines.append("  * the four step S2 names: pace, scoring, the free throw rate and the rebound rate.")
    for one in found.checks:
        said = "passed" if one.passed else f"FAILED in {one.failed:,} simulated games"
        lines.append(f"  Run check {one.name}: {said}.")
    if found.seconds_apart is not None:
        lines.append(
            f"  A player's replayed time on the floor is {found.seconds_apart:.1f} seconds from his real "
            "time, on average: substitutions are moved to the half minute."
        )
    for name, (real, simulated) in found.spreads.items():
        lines.append(
            f"  The {name} is spread {simulated:.1f} points in the simulated games and {real:.1f} in the "
            "real ones. Nothing is asked of this at league rates."
        )
    return lines


@app.command("league")
def league_command(
    context: typer.Context,
    season: Annotated[str, typer.Option(help="The season to count and replay, such as 2024-25.")],
    sims: Annotated[int, typer.Option(help="How many times each game is replayed.")] = 100,
    games: Annotated[
        int | None,
        typer.Option(
            help="Replay only this many games, spread evenly over the season. All by default. The real "
            "side is the whole season's either way."
        ),
    ] = None,
    season_type: Annotated[str, typer.Option("--type", help="The season type to read.")] = REGULAR,
    holdout: Annotated[
        bool, typer.Option(help="Allow the season held back, once a stage is finished.")
    ] = False,
    stage: Annotated[int, typer.Option(help="The stage the games are replayed at: 2 or 3.")] = 2,
) -> None:
    """Check the loop against the league: step S2 of the simulator.

    The league's rates are counted from the season's chances. Each game's real rotation is then
    replayed with every player at those rates, and what the simulated teams did is set against
    what the real ones did. The step passes when every run check passes and pace, scoring, the
    free throw rate and the rebound rate match. With --stage 3 the games are played with stage 3's
    layers for two average teams, as the features have the league at the season's end: how a
    possession began and the shot clock, and the end of a period, neither of which may move the
    league's rates. A real rotation holds no substitution. It reads the working copy of the database, so run
    `swish db copy` first. Nothing is written.
    """
    runtime: Runtime = context.obj
    year = _season(season)
    if stage not in (2, 3):
        raise SimulatorError(f"The league command replays at stage 2 or 3, and {stage} was asked for.")
    if year == HOLDOUT_SEASON and not holdout:
        raise SimulatorError(
            f"{season} is the season held back. It is played once, when a stage is finished, and never to "
            "tune or to choose: pass --holdout for that."
        )
    with read_copy(runtime.paths) as db:
        league = count_rates(db, year, season_type)
        played = games_of(db, year, season_type)
        box = box_scores(db, year, season_type)
        seconds = player_seconds(db, year, season_type)
        later = None
        if stage == 3:
            registry = read_registry(runtime.settings.features)
            later = of_the_league(end_of_season(db, registry, year, season_type), league)
            if later.ends is not None:
                # The end of a period throws its own heaves, so the league's shots go without them.
                league = count_rates(db, year, season_type, heaves=False)
    scale = later.scale if later is not None and later.scale is not None else length_scale(league)
    for line in _rates_lines(league, scale):
        typer.echo(line)
    if games is not None and 0 < games < len(played):
        played = [played[round(place)] for place in np.linspace(0, len(played) - 1, games)]

    def progress(done: int) -> None:
        if done % 100 == 0:
            typer.echo(f"  {done:,} of {len(played):,} games replayed.", err=True)

    found = compare(
        league, played, box, sims, runtime.settings.simulator.base_seed,
        seconds_played=seconds, later=later, progress=progress,
    )  # fmt: skip
    for line in _compared_lines(found):
        typer.echo(line)
    typer.echo("Step S2's check passes." if found.passed else "Step S2's check FAILS.")
    if not found.passed:
        raise typer.Exit(1)


@app.command("speed")
def speed_command(
    context: typer.Context,
    sims: Annotated[int, typer.Option(help="How many games to simulate.")] = SPEED_GAMES,
    stage: Annotated[
        int, typer.Option(help="The stage the loop plays at: 2, or 3 with held substitutions.")
    ] = 2,
) -> None:
    """Time the loop: 10,000 games of one matchup on one core.

    The matchup is made up: two teams of ten on a made-up rotation, at made-up rates of about the
    league's size, with players fouling out and being replaced. Every draw of a real run is made.
    The design's target is under a minute on one core of the MacBook. Nothing is read or written.
    """
    runtime: Runtime = context.obj
    if stage not in (2, 3):
        raise SimulatorError(f"The speed command times stage 2 or 3, and {stage} was asked for.")
    config = runtime.settings.simulator
    roster = roster_of(1, 2, list(range(101, 111)), list(range(201, 211)))
    plan = made_up(roster.places)
    began = time.perf_counter()
    rates = at_league_rates(stand_in(), roster.places)
    seed = seeds.run_seed(config.base_seed, "speed")
    blocks = [
        loop.play(
            "speed", rates, roster, plan, size,
            seeds.stream(seed, block, seeds.TIP), seeds.stream(seed, block, seeds.FLOOR),
            stage=stage, held_subs=stage == 3,
            stage3=seeds.stream(seed, block, seeds.STAGE3) if stage == 3 else None,
        )
        for block, size in enumerate(seeds.block_sizes(sims, config.block_size))
    ]  # fmt: skip
    played = time.perf_counter() - began
    simulations = join(blocks)
    began = time.perf_counter()
    checks = check(simulations)
    checked = time.perf_counter() - began
    typer.echo(
        f"{simulations.games:,} games in {played:.1f} seconds on one core, and {checked:.1f} more to check "
        "them."
    )
    measured = simulations.games >= SPEED_GAMES
    met = played * SPEED_GAMES / simulations.games < SPEED_TARGET_SECONDS
    if measured:
        typer.echo(
            f"  The target is {SPEED_GAMES:,} games in under {SPEED_TARGET_SECONDS:.0f} seconds: "
            f"{'met' if met else 'MISSED'}."
        )
    else:
        typer.echo(
            f"  The target is {SPEED_GAMES:,} games in under {SPEED_TARGET_SECONDS:.0f} seconds. A short "
            "run spends most of its time on what a long one does once, so measure it with the full number."
        )
    for line in _summary(simulations):
        typer.echo(line)
    failed = [one.name for one in checks if not one.passed]
    typer.echo("  Every run check passed." if not failed else f"  Run checks failed: {', '.join(failed)}.")
    if failed or (measured and not met):
        raise typer.Exit(1)
