"""The ``swish backtest`` commands.

``references`` scores the naive references over a stretch of real dates, which gives the numbers each
baseline step has to beat. ``baseline`` scores the baseline over the same kind of stretch and sets it
against them. ``tune`` scores the baseline under each setting of one feature's numbers.
``availability`` scores the chance that each player plays, ``minutes`` the baseline's minutes a step at
a time, ``starters`` the five each team is projected to start, ``entry`` the chance that each
available player enters, and ``stats`` the baseline's box score lines. ``stage-2`` runs every
backtest of stage 2 in turn.
"""

import hashlib
import json
import pickle
import time
import traceback
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

import numpy as np
import typer

from swish.backtest import drift, references
from swish.backtest.audit import FLAG_AT, SHOOTING, STRUCTURAL, audit_days
from swish.backtest.availability import chance_of_playing, league_rate, regulars, steps
from swish.backtest.baseline import (
    LOPSIDED,
    baseline,
    baseline_minutes,
    first_games_back,
    games_with,
    heavy_nights,
    listed_players,
    lopsided_games,
    minutes_steps,
    score_steps,
)
from swish.backtest.benching import left_of, margin_of, walk_benches
from swish.backtest.bets import Around, scores_of
from swish.backtest.bets_report import LIVE_BETS, report_lines
from swish.backtest.closing import FIVES as CLOSING_FIVES
from swish.backtest.closing import HOLDS as CLOSING_HOLDS
from swish.backtest.closing import walk_closings
from swish.backtest.clv import BATCH as CLOSES_AT_A_TIME
from swish.backtest.clv import around_rows, games_through, read_around
from swish.backtest.coaches import STRETCHES, coach_registry, overall, walk_coaches
from swish.backtest.crashing import BANDS as CRASHING_BANDS
from swish.backtest.crashing import CRASHING, Crashed, crashing_registry, walk_crashing, walk_crashing_each
from swish.backtest.crashing import FEATURES as CRASHING_FEATURES
from swish.backtest.creation import WORDS as CREATION_WORDS
from swish.backtest.creation import creation_registry, walk_creation
from swish.backtest.depth import (
    AS_THEY_WERE,
    NOTHING_TO_PLAY_FOR,
    POSTSEASON,
    depth_registry,
    tonight_minutes,
)
from swish.backtest.draws import (
    AGAINST,
    ASSIST,
    BLOCK,
    CREDIT_BANDS,
    DEFENDED,
    DRAWS,
    EVERY,
    FIVE_BANDS,
    FOUL,
    FOUL_AGAINST,
    FOULER,
    FREE_THROW,
    MAKE,
    MAKE_AGAINST,
    PASSER,
    READ_BY,
    REBOUND,
    REBOUNDER,
    REBOUNDS,
    RESTS,
    RIM_AGAINST,
    ROLE_PRIORS,
    STEALER,
    THREES_AGAINST,
    THROUGH,
    TURNOVER,
    TURNOVER_AGAINST,
    WHO,
    WHO_BANDS,
    WITH_A_STEAL,
    WITHOUT_ONE,
    WORTH,
    ZONE,
    ZONE_AGAINST,
    Draw,
    Drawn,
    Expected,
    band_of,
    effect_bands,
    five_band,
    only,
    registry_of,
    walk_draws,
    walk_draws_each,
    with_rest,
    with_role_priors,
)
from swish.backtest.edges import STAGES as REPLAY_STAGES
from swish.backtest.edges import Replayed, check_dates, joined_replays, walk_edges
from swish.backtest.entry import (
    ALWAYS,
    chance_of_entering,
    deep_bench,
    entered_share,
    moved_for_blowouts,
)
from swish.backtest.errors import BacktestError
from swish.backtest.familiarity import SCORED as FAMILIAR_SCORED
from swish.backtest.familiarity import familiar_settings, walk_familiarity
from swish.backtest.flow import PACE as FLOW_PACE
from swish.backtest.flow import PART_OF as FLOW_PART_OF
from swish.backtest.flow import SCORED as FLOW_SCORED
from swish.backtest.flow import Flowed, flow_settings, walk_flow
from swish.backtest.fourth_quarter import CLOSE, CLOSE_AFTER_THREE, EVEN, EVEN_BEFORE, EVERY_GAME
from swish.backtest.game_state import CLOCKS, MARGIN_WORDS, game_state_registry, walk_game_state
from swish.backtest.gate import (
    BEFORE_CLOSE,
    FAILED,
    INCOMPLETE,
    NEW_CLOSE,
    NO_WORSE_MARGIN,
    PASSED,
    Gate,
    gate_of,
)
from swish.backtest.handling import BANDS as HANDLING_BANDS
from swish.backtest.handling import FEATURES as HANDLING_FEATURES
from swish.backtest.handling import HANDLING, Handled, handling_registry, walk_handling, walk_handling_each
from swish.backtest.late_game import COACHED as LATE_COACHED
from swish.backtest.late_game import PACE as LATE_PACE
from swish.backtest.late_game import REST as LATE_REST
from swish.backtest.late_game import SCORED as LATE_SCORED
from swish.backtest.late_game import late_settings, walk_late_game
from swish.backtest.lineup_pace import BANDS as LINEUP_PACE_BANDS
from swish.backtest.lineup_pace import FEATURES as LINEUP_PACE_FEATURES
from swish.backtest.lineup_pace import (
    LINEUP_PACE,
    Paced,
    lineup_pace_registry,
    walk_lineup_pace,
    walk_lineup_pace_each,
)
from swish.backtest.lineups import BOTH as BOTH_PARTS
from swish.backtest.lineups import LOAD as USAGE_LOAD
from swish.backtest.lineups import NEW_TOGETHER, far_bands, lineups_registry, walk_lineups
from swish.backtest.lineups import SPACING as SPACING_AROUND
from swish.backtest.lineups import VERSIONS as LINEUP_VERSIONS
from swish.backtest.lineups import WORDS as LINEUP_WORDS
from swish.backtest.live import HYPOTHESIS as EDGE_HYPOTHESIS
from swish.backtest.live import LiveDay, score_day, score_to_date
from swish.backtest.market import closing_lines, scored_lines
from swish.backtest.market_reference import (
    GAME_LINES,
    PAIRS,
    VARIANTS,
    favorites,
    walk_market_reference,
)
from swish.backtest.matchups import LEANING, matchup_settings, walk_matchups
from swish.backtest.matchups import SCORED as MATCHUP_SCORED
from swish.backtest.matchups import WHO as MATCHUP_WHO
from swish.backtest.matchups import WHO_SHARES as MATCHUP_WHO_SHARES
from swish.backtest.other_fouls import BANDS as OTHER_FOUL_BANDS
from swish.backtest.other_fouls import CHARGED as WHO_IS_CHARGED
from swish.backtest.other_fouls import DRAWER as WHO_DREW_IT
from swish.backtest.other_fouls import FOULS as FOULS_DRAWN
from swish.backtest.other_fouls import other_fouls_registry, walk_other_fouls
from swish.backtest.penalty import FREE_THROWS as PENALTY_SHOTS
from swish.backtest.penalty import OTHERS as PENALTY_BY_CLOCK
from swish.backtest.penalty import SCORED as PENALTY_SCORED
from swish.backtest.penalty import penalty_settings, walk_penalty
from swish.backtest.ranges import (
    coverage,
    end_names,
    ends_and_parts,
    ends_given_minutes,
    minutes_played,
    thirds,
)
from swish.backtest.record import (
    DEVELOPMENT,
    HOLDOUT,
    BacktestRun,
    check_tables,
    record,
    relative,
    write_bets,
)
from swish.backtest.referees import FEATURES as REFEREE_FEATURES
from swish.backtest.referees import OTHER as CREW_OTHER_FOULS
from swish.backtest.referees import SHOOTING as CREW_SHOOTING_FOULS
from swish.backtest.referees import referees_registry, walk_referees, walk_referees_each
from swish.backtest.rotation import (
    AS_PLAYED,
    CHECKS,
    FLAT,
    FLOOR,
    PLAYED,
    STAGE_1,
    rotation_registry,
    walk_rotations,
)
from swish.backtest.scoring import (
    Compared,
    Scored,
    absolute_error,
    calibration,
    calibration_by_group,
    compare_by_date,
    compare_sums,
    counts_missing,
    in_middle,
    log_loss,
    mean,
    signed_error,
    squared_error,
)
from swish.backtest.shot_profile import FEATURES as SHOT_PROFILE_FEATURES
from swish.backtest.shot_profile import RIM_OF_TWOS as TEAM_RIM
from swish.backtest.shot_profile import THREES as TEAM_THREES
from swish.backtest.shot_profile import shot_profile_registry, walk_shot_profile, walk_shot_profile_each
from swish.backtest.simulator import (
    ALL_IN,
    COVERED,
    DECIDED_BY,
    MINUTE_BANDS,
    PIECE_GAMES,
    REAL,
    REALISM,
    Ranged,
    Simulated,
    event_words,
    figures_of,
    joined,
    nights_asked,
    pieces_of,
    portable,
    walk_simulator,
    weights_asked,
    write_team_games,
)
from swish.backtest.sizes import BANDS as SIZE_BANDS
from swish.backtest.sizes import FEATURES as SIZE_FEATURES
from swish.backtest.sizes import SIZES, Rebounded, sizes_registry, walk_sizes, walk_sizes_each
from swish.backtest.stage3_gate import BETTER, Stage3Gate, stage3_gate_of
from swish.backtest.starters import (
    FIVE,
    fives,
    last_games_five,
    misses,
    not_all,
    posted_five,
    projected_five,
)
from swish.backtest.stats import STAT_TARGETS, baseline_lines, line_steps, new_players
from swish.backtest.swings import ACCURACY as SHOTS_MADE
from swish.backtest.swings import COMPARED as SWING_COMPARISONS
from swish.backtest.swings import RANGES as SWING_RANGES
from swish.backtest.swings import USAGE as CHANCES_ENDED
from swish.backtest.swings import swings_registry, walk_swings
from swish.backtest.team_fouls import FEATURES as TEAM_FOUL_FEATURES
from swish.backtest.team_fouls import OTHER as TEAM_OTHER_FOULS
from swish.backtest.team_fouls import SHOOTING as TEAM_SHOOTING_FOULS
from swish.backtest.team_fouls import TeamFouled, team_fouls_registry, walk_team_fouls, walk_team_fouls_each
from swish.backtest.templates import (
    BLOWOUT,
    ENOUGH,
    EXPERIENCE,
    REPLACED,
    RESERVES,
    Covered,
    covered,
    nights_through,
    share_covered,
)
from swish.backtest.tendencies import FEATURES as TENDENCIES
from swish.backtest.tendencies import (
    LENGTH,
    LENGTH_BANDS,
    TRANSITION,
    TRANSITION_BANDS,
    Against,
    Tended,
    tendencies_registry,
    walk_tendencies,
    walk_tendencies_each,
)
from swish.backtest.tendencies import READ_BY as TENDENCY_READ_BY
from swish.backtest.trouble import walk_fouls
from swish.backtest.tune import HALF_LIFE, K, Setting, settings_to_try
from swish.backtest.walk import (
    AFTERNOON,
    AVAILABLE,
    ENTERED,
    GAME_TARGETS,
    MARGIN,
    MINUTES,
    PLAYER_TARGETS,
    PRE_TIP,
    RUNS,
    STARTED,
    TOTAL,
    Walked,
    results,
    walk,
    walk_each,
)
from swish.common import EASTERN, Paths, Runtime, SimulatorSettings, SwishError, report_run
from swish.db import DatabaseError, read_copy, refresh_working_copy, visit
from swish.features import read_registry
from swish.features.box_rates import AT_A_TIME
from swish.features.game_context import EFFECTS
from swish.features.lineups import OUTCOMES as LINEUP_OUTCOMES
from swish.features.minutes import REGULAR_MINUTES
from swish.features.rotations import MARGIN_BANDS, MINUTES_LEFT_BANDS, SIDES
from swish.models import Made
from swish.models.draws import ZONES
from swish.models.rotation import STEPS_A_MINUTE
from swish.models.shares import BLOCK_ZONES
from swish.pricer.store import market_data, pricer_version
from swish.simulator.record import FEATURE_SWITCHES, STAGE2_SWITCHES, STAGE3_LAYERS

app = typer.Typer(
    help="The backtest: past dates projected one at a time, each from what was known then, and scored.",
    no_args_is_help=True,
)


def _day(text: str, option: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise BacktestError(f'"{text}" isn\'t a date. Write {option} like 2026-11-20.') from None


def _scored(name: str, rows: list[Scored], walked: Walked, target: str, who: str) -> str:
    error, bias = mean(rows, absolute_error), mean(rows, signed_error)
    if error is None or bias is None:
        return f"  {name:<16}nothing projected."
    line = f"  {name:<16}{len(rows):>7,} projected. Mean absolute error {error:.3f}, bias {bias:+.3f}."
    if walked.missing[target]:
        line += f" {walked.missing[target]:,} {who} had no projection."
    return line


def _compared(new: str, old: str, compared: Compared | None, places: int = 3) -> str:
    if compared is None:
        return f"  No game was projected by both {new} and {old}."
    return (
        f"  {new.capitalize()} against {old}, on the {compared.rows:,} both projected: "
        f"{compared.difference:+.{places}f} ({compared.low:+.{places}f} to {compared.high:+.{places}f} in "
        f"90% of resamples of the dates). Better in {compared.wins:.1%} of them."
    )


def _closing(market: list[Scored]) -> str:
    error, bias = mean(market, absolute_error), mean(market, signed_error)
    if error is None or bias is None:
        return f"  {'closing line':<16}none in the database for these games."
    return (
        f"  {'closing line':<16}{len(market):>7,} with one. Mean absolute error {error:.3f}, "
        f"bias {bias:+.3f}."
    )


def _run(run: str) -> str:
    if run not in RUNS:
        raise BacktestError(f"There is no {run} run. The runs are {', '.join(RUNS)}.")
    return run


_FROM = typer.Option("--from", help="The first game date, such as 2026-10-20.")
_TO = typer.Option("--to", help="The last game date.")
_RUN = typer.Option(help="The run whose cutoff is used: morning, afternoon or pre_tip.")
_HOLDOUT = typer.Option(
    "--holdout",
    help="Walk the season held back as well. Only for the one run that confirms a finished stage.",
)


@app.command("references")
def references_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = AFTERNOON,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the naive references over a stretch of past dates.

    Each regular season game from --from to --to is projected from what was known at the run's
    cutoff: every rostered player's minutes and box score counts by his season average and by his
    last five games, and the game's margin and total by the league's average. Each is then set
    against what happened. It reads the working copy of the database, so run `swish db copy` first.
    Nothing is written. Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end, run = _day(first, "--from"), _day(last, "--to"), _run(run)
    with read_copy(runtime.paths) as db:
        by_season = walk(db, start, end, run, references.season_average, PLAYER_TARGETS, holdout=holdout)
        by_last_five = walk(db, start, end, run, references.last_five, PLAYER_TARGETS, holdout=holdout)
        by_league = walk(db, start, end, run, references.league_average, GAME_TARGETS, holdout=holdout)
    if not by_season.games:
        raise BacktestError(f"No finished regular season game from {start} to {end} is in the database.")
    typer.echo(
        f"Walked {start} to {end} at the {run.replace('_', '-')} cutoff: {by_season.games:,} games on "
        f"{by_season.dates:,} dates."
    )
    for target in PLAYER_TARGETS:
        typer.echo(f"{target.capitalize()}, for each player who played:")
        season, recent = by_season.of(target), by_last_five.of(target)
        typer.echo(_scored("season average", season, by_season, target, "who played"))
        typer.echo(_scored("last five games", recent, by_last_five, target, "who played"))
        compared = compare_by_date(recent, season, absolute_error)
        if compared is not None:
            typer.echo(_compared("last five", "the season average", compared))
    for target in GAME_TARGETS:
        typer.echo(f"{target.capitalize()}, for each game:")
        typer.echo(_scored("league average", by_league.of(target), by_league, target, "games"))
    not_played = by_season.not_played[PLAYER_TARGETS[0]]
    typer.echo(
        f"{not_played:,} times the season average projected a rostered player who then didn't play. "
        "Those are left out."
    )


@app.command("baseline")
def baseline_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = AFTERNOON,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the baseline over a stretch of past dates, against the naive reference and the market.

    Each regular season game from --from to --to is projected from what was known at the run's
    cutoff. The baseline gives a game's margin and total from the team anchors, which are each
    team's offense, defense and pace, and home court, with each team's rating moved for who is
    expected to play. Each is set against what happened, against the team anchors alone, against
    the league's average on the same games, and against the closing spread and total where the
    database has them. A difference below zero means the baseline's error is the smaller.

    The margin and the total are built up a step at a time, each compared with the one before: the
    team anchors, the roster adjustment, and the effects of rest, of travel and of altitude where
    the registry uses them. The last step is the baseline.

    The same is then shown for the games in which a team was missing a regular, which is where the
    roster adjustment is judged, and for the games in which a team was on the second night of a
    back-to-back, had come 1,000 miles or more, or was 3,000 feet or more above what it is used to,
    which is where those three are.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end, run = _day(first, "--from"), _day(last, "--to"), _run(run)
    registry = read_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        steps = score_steps(runtime.settings.features)
        projectors = [*(projector for _, projector in steps), references.league_average, regulars(registry)]
        marked = [
            games_with(registry, feature_id, state, least) for feature_id, state, least, _ in _CAME_WITH
        ]
        *walked, league, usual, tired, far, high = walk_each(
            db, start, end, run, [*projectors, *marked], [*GAME_TARGETS, AVAILABLE], holdout=holdout
        )
        ours = walked[-1]
        lines = closing_lines(db, sorted({row.game_id for row in ours.rows + league.rows}))
    if not ours.games:
        raise BacktestError(f"No finished regular season game from {start} to {end} is in the database.")
    typer.echo(
        f"Walked {start} to {end} at the {run.replace('_', '-')} cutoff: {ours.games:,} games on "
        f"{ours.dates:,} dates, with feature set {registry.feature_set_id}."
    )
    names = [name for name, _ in steps]
    for target in GAME_TARGETS:
        mine, average = ours.of(target), league.of(target)
        market = scored_lines(lines, target, mine + average)
        typer.echo(f"{target.capitalize()}, for each game:")
        _scores_by_step(names, walked, [one.of(target) for one in walked], target)
        typer.echo(_scored("league average", average, league, target, "games"))
        typer.echo(
            _compared("the baseline", "the league average", compare_by_date(mine, average, absolute_error))
        )
        typer.echo(_closing(market))
        if market:
            compared = compare_by_date(mine, market, absolute_error)
            typer.echo(_compared("the baseline", "the closing line", compared))
    if len(steps) < 2:
        return
    short = {row.game_id for row in usual.of(AVAILABLE) if not row.actual}
    segments = [
        (
            short,
            "a team was missing a regular. A regular had "
            f"averaged {REGULAR_MINUTES:g} minutes or more in the season's games he played",
        )
    ]
    # A condition's games are shown where the registry uses its effect, which is then a step.
    entries = runtime.settings.features.features
    for (feature_id, _, _, words), games in zip(_CAME_WITH, (tired, far, high), strict=True):
        entry = entries.get(feature_id)
        if entry is not None and entry.status != "dropped" and entry.tuned.get(EFFECTS, 0) != 0:
            segments.append(({row.game_id for row in games.of(MARGIN)}, words))
    for chosen, words in segments:
        typer.echo(
            f"The same, for the {len(chosen):,} {'game' if len(chosen) == 1 else 'games'} in which {words}:"
        )
        if not chosen:
            typer.echo("  None in these games.")
            continue
        for target in GAME_TARGETS:
            typer.echo(f"{target.capitalize()}:")
            rows = [[row for row in one.of(target) if row.game_id in chosen] for one in walked]
            _scores_by_step(names, [Walked(one.run) for one in walked], rows, target)


# The games each condition of step 1.6 is also scored on: the feature, the value that says how much
# of it a team has, the least that counts, and the words the games are shown by.
_CAME_WITH = (
    ("G1", "is_back_to_back", 1.0, "a team was on the second night of a back-to-back"),
    ("G2", "thousand_miles", 1.0, "a team had come 1,000 miles or more"),
    ("G3", "thousand_feet_gained", 3.0, "a team was 3,000 feet or more above what it is used to"),
)


def _scores_by_step(
    names: Sequence[str], walked: Sequence[Walked], rows: Sequence[list[Scored]], target: str
) -> None:
    """Print each step's error on a game target, and each step after the first against the one
    before it."""
    for place, (name, one, mine) in enumerate(zip(names, walked, rows, strict=True)):
        typer.echo(_scored(name, mine, one, target, "games"))
        if place:
            compared = compare_by_date(mine, rows[place - 1], absolute_error)
            typer.echo(_compared(f"the {name}", f"the {names[place - 1]}", compared))


@app.command("minutes")
def minutes_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = AFTERNOON,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the baseline's minutes over a stretch of past dates, against the naive references.

    For each regular season game from --from to --to, every player on either team's roster as it
    was known at the run's cutoff is given the minutes he is expected to play if he plays. Each is
    set against the minutes of those who played. The baseline's minutes are scored a step at a
    time: each player's recent minutes as they are, then those scaled to the team's total under each
    player's ceiling, then from his full-strength minutes with the shifts for teammates who may sit,
    then with position in the prior of a shift, then with a team's minutes by position held to their
    usual range, then with the shares of a player's minutes in his first games back, through a
    listing and on a heavy night, one at a time, then with the chance of entering for his rank, then
    with a deep reserve's chance of entering and each player's share of his minutes moved for the
    chance that the game ends far apart. At the pre-tip run the last step, the baseline, adds what
    each team has posted in the NBA's lineups file. Each step is compared with the step before and
    with the player's last five games, on the players both projected. A difference below zero means
    the step's error is the smaller.

    The same is then shown for the teams that were missing a regular, which is where the shifts for
    absent teammates are judged, for the players in their first five games back from an absence,
    where the ramp is, for the players listed as doubtful, questionable or probable outside a ramp,
    where listings are, for the players on the second night of a back-to-back, where workload is,
    and for the players in games the baseline expected to end far apart, where the margin's part is.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end, run = _day(first, "--from"), _day(last, "--to"), _run(run)
    registry = read_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        steps = minutes_steps(runtime.settings.features, posted=run == PRE_TIP)
        projectors = [
            references.season_average,
            references.last_five,
            *(projector for _, projector in steps),
            regulars(registry),
            first_games_back(registry),
            listed_players(registry),
            heavy_nights(registry),
            lopsided_games(registry),
        ]
        *walked, usual, back, listed, second, apart = walk_each(
            db, start, end, run, projectors, [MINUTES, AVAILABLE], holdout=holdout
        )
    ours = walked[-1]
    if not ours.games:
        raise BacktestError(f"No finished regular season game from {start} to {end} is in the database.")
    typer.echo(
        f"Walked {start} to {end} at the {run.replace('_', '-')} cutoff: {ours.games:,} games on "
        f"{ours.dates:,} dates, with feature set {registry.feature_set_id}."
    )
    names = ("season average", "last five games", *(name for name, _ in steps))
    typer.echo("Minutes, for each player who played:")
    _minutes_by_step(names, walked, [one.of(MINUTES) for one in walked], missing=True)
    typer.echo(
        f"  {ours.not_played[MINUTES]:,} times the baseline projected a rostered player who then didn't "
        "play. Those are left out."
    )
    short = {(row.game_id, row.team_id) for row in usual.of(AVAILABLE) if not row.actual}
    typer.echo(
        f"The same, for the {len(short):,} times a team was missing a regular. A regular had averaged "
        f"{REGULAR_MINUTES:g} minutes or more in the season's games he played:"
    )
    rows = [[row for row in one.of(MINUTES) if (row.game_id, row.team_id) in short] for one in walked]
    _minutes_by_step(names, walked, rows, missing=False)
    for marked, words in (
        (back, "players in their first five games back from an absence of three games or more"),
        (listed, "players listed as doubtful, questionable or probable, outside their first games back,"),
        (second, "players on the second night of a back-to-back"),
        (apart, f"players in games the baseline expected to end {LOPSIDED:g} points apart or more"),
    ):
        keys = {(row.game_id, row.player_id) for row in marked.of(MINUTES)}
        typer.echo(f"The same, for the {len(keys):,} times {words} played:")
        if not keys:
            typer.echo("  None in these games.")
            continue
        rows = [[row for row in one.of(MINUTES) if (row.game_id, row.player_id) in keys] for one in walked]
        _minutes_by_step(names, walked, rows, missing=False)


def _minutes_by_step(
    names: Sequence[str], walked: Sequence[Walked], rows: Sequence[list[Scored]], *, missing: bool
) -> None:
    """Print each projection's minutes error. The first two are the naive references. Each one after
    them is compared with the one before it and with the second, the last five games."""
    last_five = rows[1]
    for place, (name, one, mine) in enumerate(zip(names, walked, rows, strict=True)):
        # The players with no projection are counted over every game, and shown once.
        typer.echo(_scored(name, mine, one if missing else Walked(one.run), MINUTES, "who played"))
        if place < 2:
            continue
        before = compare_by_date(mine, rows[place - 1], absolute_error)
        typer.echo("  " + _compared(name, names[place - 1], before))
        if place > 2:
            typer.echo("  " + _compared(name, names[1], compare_by_date(mine, last_five, absolute_error)))


def _chances(name: str, rows: list[Scored], did: str = "were available") -> str:
    loss = mean(rows, log_loss)
    if loss is None:
        return f"  {name:<18}nothing projected."
    given = sum(row.projected for row in rows) / len(rows)
    happened = sum(row.actual for row in rows) / len(rows)
    return (
        f"  {name:<18}{len(rows):>7,} projected. Log loss {loss:.4f}. The mean chance given was "
        f"{given:.1%}, and {happened:.1%} {did}."
    )


@app.command("stats")
def stats_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = AFTERNOON,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the baseline's box score lines over a stretch of past dates, against the naive references.

    For each regular season game from --from to --to, every player on either team's roster as it
    was known at the run's cutoff is given the points, rebounds, assists, threes, steals, blocks and
    turnovers he is expected to have if he plays: his projected minutes times what he does for each
    minute. Each is set against what those who played did, beside his season average and his last
    five games, and the baseline is compared with both on the players all projected. A difference
    below zero means the baseline's error is the smaller.

    Where the registry uses a prior for players with little history, such as the draft slot, the
    lines are built up a prior at a time, each compared with the one before. The first, the league
    prior, pulls every player toward the league's rate. The last is the baseline.

    The same is then shown for the players in their first five games back from an absence, and for
    the players who had played no game of an earlier season, who are mostly rookies and are where
    those priors are judged.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end, run = _day(first, "--from"), _day(last, "--to"), _run(run)
    registry = read_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        steps = line_steps(runtime.settings.features, _OURS)
        projectors = [
            references.season_average,
            references.last_five,
            *(projector for _, projector in steps),
            first_games_back(registry),
            new_players,
        ]
        *walked, back, new = walk_each(db, start, end, run, projectors, PLAYER_TARGETS, holdout=holdout)
    ours = walked[-1]
    names = ("season average", "last five games", *(name for name, _ in steps))
    if not ours.games:
        raise BacktestError(f"No finished regular season game from {start} to {end} is in the database.")
    if not ours.rows:
        raise BacktestError(
            "No box score line was projected. The registry has dropped per-minute box rates (C12), or "
            "the database has no earlier game to count them from."
        )
    typer.echo(
        f"Walked {start} to {end} at the {run.replace('_', '-')} cutoff: {ours.games:,} games on "
        f"{ours.dates:,} dates, with feature set {registry.feature_set_id}."
    )
    for target in STAT_TARGETS:
        typer.echo(f"{target.capitalize()}, for each player who played:")
        _stat_by_reference(names, walked, [one.of(target) for one in walked], target, missing=True)
    for marked, words in (
        (back, "players in their first five games back from an absence of three games or more"),
        (new, "players with no game of an earlier season"),
    ):
        keys = {(row.game_id, row.player_id) for row in marked.of(MINUTES)}
        typer.echo(f"The same, for the {len(keys):,} times {words} played:")
        if not keys:
            typer.echo("  None in these games.")
            continue
        for target in STAT_TARGETS:
            typer.echo(f"{target.capitalize()}:")
            rows = [[row for row in one.of(target) if (row.game_id, row.player_id) in keys] for one in walked]
            _stat_by_reference(names, walked, rows, target, missing=False)


def _stat_by_reference(
    names: Sequence[str],
    walked: Sequence[Walked],
    rows: Sequence[list[Scored]],
    target: str,
    *,
    missing: bool,
) -> None:
    """Print one statistic's error under the season average, the last five games and each step of
    the baseline's lines, each step after the first against the one before it, and the last step,
    the baseline, against each of the two references. A step that projected just what the one
    before it did is said to have, in place of a comparison that would call it no better."""
    for place, (name, one, mine) in enumerate(zip(names, walked, rows, strict=True)):
        typer.echo(_scored(name, mine, one if missing else Walked(one.run), target, "who played"))
        if place > 2 and mine and _same(mine, rows[place - 1]):
            typer.echo(
                f"  {name.capitalize()} projected just what {names[place - 1]} did, for all {len(mine):,}: "
                "what it adds had nothing to go on in these games, or is switched off."
            )
        elif place > 2:
            typer.echo(
                _compared(name, names[place - 1], compare_by_date(mine, rows[place - 1], absolute_error))
            )
    for name, theirs in zip(names[:2], rows[:2], strict=True):
        typer.echo(_compared(names[-1], name, compare_by_date(rows[-1], theirs, absolute_error)))


def _same(mine: Sequence[Scored], theirs: Sequence[Scored]) -> bool:
    """Whether two steps projected the same number for the same players."""
    return {row.subject: row.projected for row in mine} == {row.subject: row.projected for row in theirs}


@app.command("ranges")
def ranges_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = AFTERNOON,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Say how often the baseline's ranges held what happened, over a stretch of past dates.

    For each regular season game from --from to --to, every player on either team's roster as it
    was known at the run's cutoff is given a 50 percent range and an 80 percent range for his minutes
    and for his points, rebounds, assists, threes, steals, blocks and turnovers if he plays. Each is
    set against what those who played did. A 50 percent range should hold half of them, with a
    quarter below it and a quarter above, and an 80 percent range four fifths, with a tenth on
    either side. The baseline passes where each is within 3 percentage points.

    A count is a whole number, so it is taken as spread evenly from half below it to half above, and
    a count on a range's end is partly inside.

    The same is then shown for the players in their first five games back from an absence, and for
    the players who had played no game of an earlier season, who are mostly rookies.

    Two more tables say where a range that is too narrow or too wide goes wrong. The first has
    each count's ranges as they would have been had the minutes each player went on to play been
    known, which leaves the spread of the count alone: if these hold what they should and the
    ranges proper don't, the fault is in how the minutes and the count are put together. The second
    has both kinds of range for the lowest, middle and highest third of the players by how many
    the baseline expected of them, which says whether the spread suits some players and not others,
    and the ranges of the minutes for the thirds by minutes. A last table has what each count's
    chances were made of: the league's spread, growth and lift, and the shares of its points made
    one, two and three at a time.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end, run = _day(first, "--from"), _day(last, "--to"), _run(run)
    registry = read_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        range_ends, parts = ends_and_parts(registry)
        projectors = [*range_ends, *parts, first_games_back(registry), new_players]
        *walked, back, new = walk_each(db, start, end, run, projectors, PLAYER_TARGETS, holdout=holdout)
        played = minutes_played(db, walked)
    ends, (expected, *made) = walked[: len(range_ends)], walked[len(range_ends) :]
    if not ends[0].games:
        raise BacktestError(f"No finished regular season game from {start} to {end} is in the database.")
    if not any(one.rows for one in ends):
        raise BacktestError(
            "No range was projected. The registry gives neither how far minutes fall from what was "
            "expected (B1's miss_scale) nor the spread of each count (C12's spreads), or the database "
            "has no earlier game to fit them on."
        )
    typer.echo(
        f"Walked {start} to {end} at the {run.replace('_', '-')} cutoff: {ends[0].games:,} games on "
        f"{ends[0].dates:,} dates, with feature set {registry.feature_set_id}."
    )
    typer.echo(
        "How often each range held what happened, for each player who played. A 50% range should hold "
        "50%, with 25% below it and 25% above, and an 80% range 80%, with 10% on either side:"
    )
    _coverage_table(ends, None)
    for marked, words in (
        (back, "players in their first five games back from an absence of three games or more"),
        (new, "players with no game of an earlier season"),
    ):
        keys = {(row.game_id, row.player_id) for row in marked.of(MINUTES)}
        typer.echo(f"The same, for the {len(keys):,} times {words} played:")
        if keys:
            _coverage_table(ends, keys)
        else:
            typer.echo("  None in these games.")
    # Each count's ranges had the minutes each player went on to play been known.
    given = {target: ends_given_minutes([one.of(target) for one in made], played) for target in STAT_TARGETS}
    typer.echo(
        "Each count's ranges had the minutes each player went on to play been known, which leaves the "
        "spread of the count alone:"
    )
    _coverage_heading()
    for target in STAT_TARGETS:
        _coverage_line(target, given[target], target, None)
    typer.echo(
        "By how many the baseline expected of a player, for the lowest third of the players, the middle "
        "and the highest. Each has the ranges as they were given, and then given the minutes he played:"
    )
    _coverage_heading(_THIRD_WIDTH)
    # A player's minutes are split by the middle of his 50 percent range, which stands in for the
    # minutes projected.
    high = {row.subject: row.projected for row in ends[1].of(MINUTES)}
    middles = [
        replace(row, projected=(row.projected + high[row.subject]) / 2)
        for row in ends[0].of(MINUTES)
        if row.subject in high
    ]
    for third, keys in zip(_THIRDS, thirds(middles), strict=True):
        _coverage_line(f"{MINUTES}, {third}", [one.of(MINUTES) for one in ends], MINUTES, keys, _THIRD_WIDTH)
    for target in STAT_TARGETS:
        proper = [one.of(target) for one in ends]
        parts_of = thirds(expected.of(target))
        for third, keys in zip(_THIRDS, parts_of, strict=True):
            _coverage_line(f"{target}, {third}", proper, target, keys, _THIRD_WIDTH)
            _coverage_line("  given minutes", given[target], target, keys, _THIRD_WIDTH)
    typer.echo(
        "What each count's chances were made of, as the mean over the players projected: the spread of "
        "a count for each one expected, how that grows with the number expected, and the lift, which "
        "is how much faster than his minutes a player's count grows when he plays more than projected:"
    )
    typer.echo(f"  {'statistic':<12}{'spread':>9}{'growth':>9}{'lift':>9}")
    by_name = dict(zip(Made.NAMES, made, strict=True))
    for target in STAT_TARGETS:
        means = {name: _mean_projected(by_name[name].of(target)) for name in Made.NAMES}
        if means["spread"] is None:
            continue
        line = f"  {target:<12}{means['spread']:>9.3f}{means['growth']:>9.4f}{means['lift']:>+9.3f}"
        shares = [means[size] or 0.0 for size in AT_A_TIME]
        if any(shares[1:]):
            each = ", ".join(f"{share:.1%} in {size}" for size, share in zip(AT_A_TIME, shares, strict=True))
            line += f"   made {each}"
        typer.echo(line)


def _mean_projected(rows: Sequence[Scored]) -> float | None:
    """The mean of what some rows projected, or None of none."""
    return sum(row.projected for row in rows) / len(rows) if rows else None


# The names of the three parts ``thirds`` gives, in its order.
_THIRDS = ("lowest", "middle", "highest")


# The width of the first column of the table of thirds, which names the statistic and the third.
_THIRD_WIDTH = 20


def _coverage_table(ends: Sequence[Walked], keys: set[tuple[str, int | None]] | None) -> None:
    """Print, for each statistic, how often each of the ranges held what happened. ``ends`` are the
    walks of the ranges' ends in the order of ``end_names``, and ``keys`` the games and players to
    keep, or None for all."""
    _coverage_heading()
    for target in PLAYER_TARGETS:
        _coverage_line(target, [one.of(target) for one in ends], target, keys)


def _coverage_heading(width: int = 12) -> None:
    shares = [name.split("_")[1] for name in end_names()[::2]]
    heading = f"  {'statistic':<{width}}{'projected':>10}"
    for share in shares:
        heading += f"{f'in the {share}%':>13}{'below':>8}{'above':>8}"
    typer.echo(heading)


def _coverage_line(
    name: str,
    ends: Sequence[Sequence[Scored]],
    target: str,
    keys: set[tuple[str, int | None]] | None,
    width: int = 12,
) -> None:
    """Print how often each of one statistic's ranges held what happened. ``ends`` are the rows of
    the ranges' ends in the order of ``end_names``, and ``keys`` the games and players to keep, or
    None for all."""
    line, counted = f"  {name:<{width}}", False
    for low, high in zip(ends[::2], ends[1::2], strict=True):
        lows, highs = (
            [row for row in one if keys is None or (row.game_id, row.player_id) in keys]
            for one in (low, high)
        )
        found = coverage(lows, highs, target)
        if found is None:
            line += f"{'none':>13}{'':>8}{'':>8}" if counted else f"{0:>10}{'none':>13}{'':>8}{'':>8}"
        else:
            line += "" if counted else f"{found.rows:>10,}"
            line += f"{found.inside:>13.1%}{found.below:>8.1%}{found.above:>8.1%}"
        counted = True
    typer.echo(line.rstrip())


@app.command("availability")
def availability_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = AFTERNOON,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the chance that each player plays over a stretch of past dates.

    For each regular season game from --from to --to, every player on either team's roster as it
    was known at the run's cutoff is given a chance of being available: of playing, or of sitting by
    the coach's decision. Each is set against what the box score says of him.

    The chance is scored a step at a time: one league rate given to everybody, then the rate for the
    player's injury status, then with each group of the fit the registry has in use added in turn.
    At the pre-tip run the last step adds what each team has posted in the NBA's lineups file: its
    active list and its confirmed five.
    Each step is compared with the one before, and a difference below zero means the step has the
    smaller log loss. Two tables then set the last step's chances against how often those players
    were available, by status and by the size of the chance. A third sets the number of regulars
    each team was missing against the number the chances gave, with each player drawn on his own
    as the simulator draws him.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end, run = _day(first, "--from"), _day(last, "--to"), _run(run)
    registry = read_registry(runtime.settings.features)
    ladder = steps(runtime.settings.features, posted=run == PRE_TIP)
    with read_copy(runtime.paths) as db:
        projectors = [
            league_rate(registry),
            *(chance_of_playing(step.registry) for step in ladder),
            regulars(ladder[-1].registry),
        ]
        league, *walked, usual = walk_each(db, start, end, run, projectors, [AVAILABLE], holdout=holdout)
    if not league.games:
        raise BacktestError(f"No finished regular season game from {start} to {end} is in the database.")
    typer.echo(
        f"Walked {start} to {end} at the {run.replace('_', '-')} cutoff: {league.games:,} games on "
        f"{league.dates:,} dates, with feature set {registry.feature_set_id}."
    )
    typer.echo("Available, for each rostered player on his team's list in the box score:")
    before_name, before = "one league rate", league.of(AVAILABLE)
    typer.echo(_chances(before_name, before))
    for step, one in zip(ladder, walked, strict=True):
        rows = one.of(AVAILABLE)
        typer.echo(_chances(step.name, rows))
        typer.echo("  " + _compared(step.name, before_name, compare_by_date(rows, before, log_loss), 4))
        before_name, before = step.name, rows
    ours = walked[-1]
    typer.echo(
        f"  {ours.missing[AVAILABLE]:,} players on a list were given no chance, as one who joined his "
        f"team after the cutoff is. {ours.not_played[AVAILABLE]:,} on a roster were on neither list, and "
        "are left out."
    )
    if before:
        typer.echo(f"The chance {before_name}, against how often those players were available, by status:")
        typer.echo(f"  {'status':<16}{'players':>9}{'mean chance':>14}{'available':>12}{'log loss':>11}")
        for group in calibration_by_group(before):
            typer.echo(
                f"  {group.group:<16}{group.rows:>9,}{group.given:>14.1%}{group.happened:>12.1%}"
                f"{group.log_loss:>11.4f}"
            )
        typer.echo("And by the size of the chance:")
        typer.echo(f"  {'chance':<16}{'players':>9}{'mean chance':>14}{'available':>12}")
        for band in calibration(before):
            span = f"{band.low:.0%} to {band.high:.0%}"
            typer.echo(f"  {span:<16}{band.rows:>9,}{band.given:>14.1%}{band.happened:>12.1%}")
    out = counts_missing(usual.of(AVAILABLE))
    if out is not None:
        typer.echo(
            f"Regulars out, for each team in each game. A regular had averaged {REGULAR_MINUTES:g} minutes "
            "or more in the season's games he played:"
        )
        typer.echo(f"  {'regulars out':<16}{'teams given':>13}{'teams that had':>17}")
        for count, (given, actual) in enumerate(zip(out.given, out.actual, strict=True)):
            name = "none" if count == 0 else str(count) if count < len(out.given) - 1 else f"{count} or more"
            typer.echo(f"  {name:<16}{given:>13.1%}{actual:>17.1%}")
        typer.echo(
            f"  A team was given {out.expected:.2f} regulars out on average and had {out.happened:.2f}, over "
            f"{out.teams:,} teams in a game."
        )


_LAST_FIVE, _OURS, _POSTED_FIVE = "last game's five", "the baseline", "the posted five"
_BY_RANK = "rank alone"


def _fives(name: str, rows: list[Scored]) -> str:
    right, missed = mean(rows, lambda row: row.projected), mean(rows, not_all)
    if right is None or missed is None:
        return f"  {name:<18}nothing projected."
    return (
        f"  {name:<18}{len(rows):>6,} teams. {right:.3f} of the five started on average, and all five for "
        f"{1 - missed:.1%} of the teams."
    )


def _fives_compared(ours: list[Scored], theirs: list[Scored], name: str = _LAST_FIVE) -> Iterator[str]:
    """The projected five against another, the last game's unless it is named, on the starters each
    got wrong and on the teams whose whole five wasn't right."""
    wrong = compare_by_date(ours, theirs, absolute_error)
    yield _compared(_OURS, name, wrong)
    whole = compare_by_date(ours, theirs, not_all)
    if whole is not None:
        yield (
            f"    In the share of teams without the whole five right: {whole.difference:+.3f} "
            f"({whole.low:+.3f} to {whole.high:+.3f}). Better in {whole.wins:.1%} of them."
        )


@app.command("starters")
def starters_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = AFTERNOON,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the five each team is projected to start over a stretch of past dates.

    For each regular season game from --from to --to, each team's five are projected from what was
    known at the run's cutoff: its usual starters who can play, with the teammate who has started in
    his absence in place of one who can't, or the five the team has confirmed where it has. They
    are set against the five who started, and beside the naive reference, the five who started the
    team's last game.

    Each is scored on how many of its five started, and on the share of teams whose whole five was
    right. The baseline is compared with the reference on the teams both projected: a difference
    below zero means it got fewer starters wrong. Where teams had posted a five in the NBA's lineups
    file by the cutoff, expected or confirmed, that five is scored too, and the baseline is compared
    with it on those teams. Two lines say what became of the players each named who didn't start:
    out, dressed and sat, or off the bench. The same scores are then shown for the teams that were
    missing a regular. A table sets the baseline's chance of starting against how often those players
    started.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end, run = _day(first, "--from"), _day(last, "--to"), _run(run)
    registry = read_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        projectors = [last_games_five, projected_five(registry), regulars(registry), posted_five(registry)]
        reference, ours, usual, file = walk_each(
            db, start, end, run, projectors, [STARTED, AVAILABLE], holdout=holdout
        )
        # Who was available and who entered, for what became of a player named who didn't start.
        # It is read from the box scores themselves, which have players a roster didn't.
        named = sorted({row.game_id for walked in (reference, ours) for row in walked.of(STARTED)})
        happened = results(db, named, [AVAILABLE, ENTERED])
    if not ours.games:
        raise BacktestError(f"No finished regular season game from {start} to {end} is in the database.")
    typer.echo(
        f"Walked {start} to {end} at the {run.replace('_', '-')} cutoff: {ours.games:,} games on "
        f"{ours.dates:,} dates, with feature set {registry.feature_set_id}."
    )
    theirs = fives(reference.of(STARTED), reference.unscored)
    mine = fives(ours.of(STARTED), ours.unscored)
    typer.echo("Starters, for each team in each game:")
    typer.echo(_fives(_LAST_FIVE, theirs))
    typer.echo(_fives(_OURS, mine))
    for line in _fives_compared(mine, theirs):
        typer.echo(line)
    posted = fives(file.of(STARTED), file.unscored)
    if posted:
        typer.echo(_fives(_POSTED_FIVE, posted))
        for line in _fives_compared(mine, posted, _POSTED_FIVE):
            typer.echo(line)
    typer.echo("What became of the players each named who didn't start:")
    for name, walked in ((_LAST_FIVE, reference), (_OURS, ours)):
        missed = misses(walked.of(STARTED), happened, walked.unscored)
        typer.echo(
            f"  {name:<18}{missed.all:>6,} didn't start. {missed.out:,} weren't available, {missed.sat:,} "
            f"dressed and sat, {missed.bench:,} came off the bench and {missed.unlisted:,} were on no list."
        )
    short = {(row.game_id, row.team_id) for row in usual.of(AVAILABLE) if not row.actual}
    typer.echo(
        f"The same, for the {len(short):,} times a team was missing a regular. A regular had averaged "
        f"{REGULAR_MINUTES:g} minutes or more in the season's games he played:"
    )
    theirs_short = [row for row in theirs if (row.game_id, row.team_id) in short]
    mine_short = [row for row in mine if (row.game_id, row.team_id) in short]
    typer.echo(_fives(_LAST_FIVE, theirs_short))
    typer.echo(_fives(_OURS, mine_short))
    for line in _fives_compared(mine_short, theirs_short):
        typer.echo(line)
    chances = ours.of(STARTED)
    if chances:
        typer.echo("The baseline's chance of starting, against how often those players started:")
        typer.echo(f"  {'chance':<16}{'players':>9}{'mean chance':>14}{'started':>12}")
        for band in calibration(chances):
            span = f"{band.low:.0%} to {band.high:.0%}"
            typer.echo(f"  {span:<16}{band.rows:>9,}{band.given:>14.1%}{band.happened:>12.1%}")


_OWN_SHARE = "his own share"


@app.command("entry")
def entry_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = AFTERNOON,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the chance that each available player enters the game over a stretch of past dates.

    For each regular season game from --from to --to, each rostered player is given the chance that
    he enters if he is available: the league's for his rank among the teammates who can play tonight
    and for how often he has been entering. It is set against whether he did, for the players who
    were available, and beside the reference, his own share of the games he was available for that
    he entered.

    Each is scored by log loss, and the baseline is compared with the reference on the players both
    projected: a difference below zero means it was better. The same is then shown for the players
    who don't always enter. Two tables set the baseline's chance against how often those players
    entered, by how often they had been entering and by the size of the chance.

    Where the registry moves a deep reserve's chance for the chance of a blowout, the baseline is
    also compared with the chance by rank alone, on the players who don't always enter and on those
    of them in games the baseline expected to end far apart.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end, run = _day(first, "--from"), _day(last, "--to"), _run(run)
    registry = read_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        blowouts = moved_for_blowouts(runtime.settings.features)
        projectors = [entered_share(registry), chance_of_entering(registry), deep_bench(registry)]
        if blowouts:
            projectors += [chance_of_entering(registry, blowouts=False), lopsided_games(registry, ENTERED)]
        reference, ours, fringe, *more = walk_each(
            db, start, end, run, projectors, [ENTERED], holdout=holdout
        )
    if not ours.games:
        raise BacktestError(f"No finished regular season game from {start} to {end} is in the database.")
    theirs, mine = reference.of(ENTERED), ours.of(ENTERED)
    if not mine:
        raise BacktestError(
            "No chance of entering was projected. The registry has it switched off, with B1's "
            "enter_by_rank at 0, or the database has no earlier game to fit it from."
        )
    typer.echo(
        f"Walked {start} to {end} at the {run.replace('_', '-')} cutoff: {ours.games:,} games on "
        f"{ours.dates:,} dates, with feature set {registry.feature_set_id}."
    )
    typer.echo("Entered, for each rostered player who was available:")
    typer.echo(_chances(_OWN_SHARE, theirs, "entered"))
    typer.echo(_chances(_OURS, mine, "entered"))
    typer.echo(_compared(_OURS, _OWN_SHARE, compare_by_date(mine, theirs, log_loss), 4))
    deep = {(row.game_id, row.player_id) for row in fringe.of(ENTERED)}
    typer.echo(
        f"The same, for the {len(deep):,} who don't always enter. Each had entered under {ALWAYS:.0%} of "
        "the games he was available for:"
    )
    theirs_deep = [row for row in theirs if (row.game_id, row.player_id) in deep]
    mine_deep = [row for row in mine if (row.game_id, row.player_id) in deep]
    typer.echo(_chances(_OWN_SHARE, theirs_deep, "entered"))
    typer.echo(_chances(_OURS, mine_deep, "entered"))
    typer.echo(_compared(_OURS, _OWN_SHARE, compare_by_date(mine_deep, theirs_deep, log_loss), 4))
    typer.echo("The baseline's chance, against how often those players entered, by how often they had:")
    typer.echo(f"  {'games entered':<16}{'players':>9}{'mean chance':>14}{'entered':>12}{'log loss':>11}")
    for group in calibration_by_group(mine):
        typer.echo(
            f"  {group.group:<16}{group.rows:>9,}{group.given:>14.1%}{group.happened:>12.1%}"
            f"{group.log_loss:>11.4f}"
        )
    typer.echo("And by the size of the chance:")
    typer.echo(f"  {'chance':<16}{'players':>9}{'mean chance':>14}{'entered':>12}")
    for band in calibration(mine):
        span = f"{band.low:.0%} to {band.high:.0%}"
        typer.echo(f"  {span:<16}{band.rows:>9,}{band.given:>14.1%}{band.happened:>12.1%}")
    if not more:
        return
    by_rank, apart = more
    rank_deep = [row for row in by_rank.of(ENTERED) if (row.game_id, row.player_id) in deep]
    typer.echo(
        "The baseline moves a deep reserve's chance for the chance of a blowout. Against the chance "
        "by rank alone, for those who don't always enter:"
    )
    typer.echo(_chances(_BY_RANK, rank_deep, "entered"))
    typer.echo(_chances(_OURS, mine_deep, "entered"))
    typer.echo(_compared(_OURS, _BY_RANK, compare_by_date(mine_deep, rank_deep, log_loss), 4))
    lopsided = {(row.game_id, row.player_id) for row in apart.of(ENTERED)} & deep
    typer.echo(
        f"The same, for the {len(lopsided):,} of them in games the baseline expected to end "
        f"{LOPSIDED:g} points apart or more:"
    )
    if not lopsided:
        typer.echo("  None in these games.")
        return
    rank_apart = [row for row in rank_deep if (row.game_id, row.player_id) in lopsided]
    mine_apart = [row for row in mine_deep if (row.game_id, row.player_id) in lopsided]
    typer.echo(_chances(_BY_RANK, rank_apart, "entered"))
    typer.echo(_chances(_OURS, mine_apart, "entered"))
    typer.echo(_compared(_OURS, _BY_RANK, compare_by_date(mine_apart, rank_apart, log_loss), 4))


def _values(text: str, option: str, *, none: bool = False) -> list[float | None]:
    """The numbers of a list such as 10,20,40. With ``none``, the word none is one of them."""
    values: list[float | None] = []
    for word in text.split(","):
        word = word.strip().lower()
        if none and word == "none":
            values.append(None)
            continue
        try:
            values.append(float(word))
        except ValueError:
            raise BacktestError(
                f'"{word}" isn\'t a number. Write {option} as numbers with commas between, like 10,20,40.'
            ) from None
    return values


def _shown(value: float | None) -> str:
    return "none" if value is None else f"{value:g}"


def _named(setting: Setting) -> str:
    return ", ".join(f"{name} {_shown(value)}" for name, value in setting.numbers)


def _share(share: float | None) -> str:
    return f"{'none':>10}" if share is None else f"{share:>10.1%}"


def _coverage(rows: Sequence[Covered]) -> None:
    """Print, for some team-games, the share with enough templates that fit at each number replaced."""
    typer.echo(f"  {'replaced at most':<20}{'every game':>10}{'competitive':>14}")
    for place, most in enumerate(REPLACED):
        words = "any number" if most is None else ("none", "one", "two")[most]
        close = _share(share_covered(rows, place, competitive=True))
        typer.echo(f"  {words:<20}{_share(share_covered(rows, place))}{close:>14}")


@app.command("templates")
def templates_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Count how often a team had enough rotations of its own to build a game's rotation from.

    Stage 2 builds each simulated game's rotation from one the coach has used, a template, and
    falls back on a step-by-step substitution model where fewer than five templates fit. This is
    the design's coverage check, run before either is built: its answer says how much work the
    step-by-step model deserves.

    For each team in each regular season game from --from to --to, the library is the team's
    earlier regular season games of this season and last under the coach in charge that day. A
    template fits when each of its starters who was available for the game started it. Its
    starters and the three reserves who played most are its eight, and one of the eight who wasn't
    available has to be replaced. The report gives the share of team-games with five or more
    templates that fit when none of the eight is replaced, at most one, at most two, and any
    number, over every game in the library and over the games that ended under 20 points apart. It
    then gives the same by how many games the team had played under its coach.

    Who started and who was available are the box score's own, as the pre-tip run knows them from
    the posted lineup. It reads the working copy of the database, so run `swish db copy` first.
    Nothing is written. Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    with read_copy(runtime.paths) as db:
        rows = covered(nights_through(db, start, end, holdout=holdout), start, end)
    games = len({row.game_id for row in rows})
    typer.echo(f"Counted {start} to {end}: {len(rows):,} team-games in {games:,} games.")
    typer.echo(
        f"The share with {ENOUGH} or more templates that fit, by how many of a template's starters and "
        f"top {RESERVES} reserves are replaced. A competitive game ended under {BLOWOUT} points apart:"
    )
    _coverage(rows)
    typer.echo("The same, by the games the team had played under its coach, this season and last:")
    starts = [start_at for start_at, _ in EXPERIENCE]
    for place, (start_at, words) in enumerate(EXPERIENCE):
        below = starts[place + 1] if place + 1 < len(starts) else None
        band = [row for row in rows if row.library >= start_at and (below is None or row.library < below)]
        typer.echo(f" {words} games, {len(band):,} team-games:")
        _coverage(band)
    none_on_file = sum(1 for row in rows if not row.library)
    typer.echo(
        f"{none_on_file:,} team-games had no earlier game under the coach, a team's first game under "
        "a coach among them."
    )


def _expected(name: str, expected: Expected, width: int = 20) -> str:
    """One line of how often a thing was expected under each version and how often it happened."""
    if not expected.rows:
        return f"  {name:<{width}}{0:>10,}"
    return (
        f"  {name:<{width}}{expected.rows:>10,}{expected.league / expected.rows:>10.1%}"
        f"{expected.players / expected.rows:>10.1%}{expected.happened / expected.rows:>10.1%}"
    )


def _defended(drawn: Drawn) -> None:
    """Print the scores of the five on defense: who stole the ball and who was charged, and the
    turnover, the shooting foul, the shot zone and the make at the rim with the five in."""
    typer.echo(
        "The five on defense. Log loss on which of them was credited, with every defender given the "
        "league's rates and with each given his own:"
    )
    for draw in (STEALER, FOULER):
        compared = drawn.draws[draw].compared()
        if compared is None:
            typer.echo(f"  {draw:<16}nothing to score.")
            continue
        typer.echo(
            f"  {draw:<16}{compared.rows:>9,} scored. League {compared.old:.4f}, players "
            f"{compared.new:.4f}: {compared.difference:+.4f} ({compared.low:+.4f} to {compared.high:+.4f} "
            f"in 90% of resamples of the dates). Better in {compared.wins:.1%} of them."
        )
    typer.echo(
        f"Log loss on the {TURNOVER}, the {FOUL}, the {ZONE} and the make at the rim from the player's "
        "own rates alone, and with the five defenders in:"
    )
    for draw in AGAINST:
        compared = drawn.draws[draw].compared()
        if compared is None:
            typer.echo(f"  {draw:<34}nothing to score.")
            continue
        typer.echo(
            f"  {draw:<34}{compared.rows:>9,} scored. Alone {compared.old:.4f}, with the five "
            f"{compared.new:.4f}: {compared.difference:+.5f} ({compared.low:+.5f} to {compared.high:+.5f} "
            f"in 90% of resamples of the dates). Better in {compared.wins:.1%} of them."
        )
    heading = f"{'rows':>10}{'league':>10}{'players':>10}{'happened':>10}"
    for draw, words in ((STEALER, "of having stolen it"), (FOULER, "of being the one")):
        typer.echo(f" {draw}, by the chance a defender on the floor was given {words}:")
        typer.echo(f"  {'':<20}{heading}")
        for low in WHO_BANDS:
            name = band_of(low)
            typer.echo(_expected(name, drawn.by[draw][name]))
    heading = f"{'rows':>10}{'alone':>10}{'with five':>10}{'happened':>10}"
    for draw, words in (
        (TURNOVER_AGAINST, "the share of chances lost to a steal, by how often the five steal"),
        (FOUL_AGAINST, "the share of tries that drew a shooting foul, by how often the five are charged"),
    ):
        typer.echo(f" {draw}, {words} against five average defenders:")
        typer.echo(f"  {'':<20}{heading}")
        for low in FIVE_BANDS:
            name = five_band(low)
            typer.echo(_expected(name, drawn.by[draw][name]))
    for draw, shown, words in (
        (ZONE_AGAINST, THREES_AGAINST, "the share of attempts that were threes"),
        (ZONE_AGAINST, RIM_AGAINST, "the share of twos that were at the rim"),
        (MAKE_AGAINST, MAKE_AGAINST, "the share that went in"),
    ):
        typer.echo(f" {draw}, {words}, by what the five do to its log odds:")
        typer.echo(f"  {'':<24}{heading}")
        for name in effect_bands():
            typer.echo(_expected(name, drawn.by[shown][name], 24))


@app.command("draws")
def draws_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the draws of a chance from the players' own rates, on chances held out.

    This is steps 2.2a to 2.2c and 2.4 of the possession model. For each finished regular season game
    from --from to --to, the players' rates are built from what was known at the run's cutoff:
    usage (C1), shot mix (C2), accuracy by zone (C3), assisted share (C4), shooting fouls drawn
    (C5), free-throw accuracy (C7), turnovers (C8), assist rate (C9), rebounding on offense (C10)
    and on defense (D6), and blocks (D3). Each chance of the game is then scored on ten draws: who
    of the five on offense ended it, whether it was a turnover, which zone the shot came from,
    whether it drew a shooting foul, whether it went in with no foul and through one, whether each
    free throw went in, whether a make was assisted and by whom, whether a miss was blocked and by
    whom, and who got the rebound of a miss. Each draw is scored by log loss, twice: with every
    player given the league's rates, and with each given his own. A step is kept where the
    players' rates are better on its draw in 95 percent of resamples of the game dates.

    The five on defense are scored after them, from each defender's steals (D4) and the shooting
    fouls he commits (D7): which of the five stole the ball on a turnover with a steal and which
    was charged with a shooting foul, each against the five being as likely as one another, and
    then the turnover and the shooting foul again with the five's rates in. The shot zone is
    scored again with the five's three-point deterrence (D5) and rim deterrence (D1) in, and the
    make at the rim with their rim accuracy allowed (D2). Those four are set against the player's
    own rates alone, as that is what the defenders have to add to.

    The fives on the floor are the fives who were, so this scores the rates and not the rotation.
    Heaves and garbage time are left out. A second table sets how often each thing was expected
    against how often it happened: for who ends a chance by the chance a player on the floor was
    given, for the passer and the rebounder the same, and for the other draws by the kind of
    turnover, by the zone, by what the shot was worth and by who the rebound went to.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = registry_of(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        drawn = walk_draws(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored the draws of {drawn.games:,} games on {drawn.dates:,} dates, {start} to {end}, each "
        f"game as known at the {drawn.run} run and with the five on the floor known."
    )
    typer.echo(
        "Log loss on each draw, with every player given the league's rates and with each given his own. "
        "Lower is better:"
    )
    for draw in DRAWS:
        compared = drawn.draws[draw].compared()
        if compared is None:
            typer.echo(f"  {draw:<16}nothing to score.")
            continue
        typer.echo(
            f"  {draw:<16}{compared.rows:>9,} scored. League {compared.old:.4f}, players "
            f"{compared.new:.4f}: {compared.difference:+.4f} ({compared.low:+.4f} to {compared.high:+.4f} "
            f"in 90% of resamples of the dates). Better in {compared.wins:.1%} of them."
        )
    typer.echo("How often each thing was expected under each, and how often it happened:")
    heading = f"{'rows':>10}{'league':>10}{'players':>10}{'happened':>10}"
    typer.echo(f" {WHO}, by the chance a player on the floor was given:")
    typer.echo(f"  {'':<20}{heading}")
    for low in WHO_BANDS:
        name = band_of(low)
        typer.echo(_expected(name, drawn.by[WHO][name]))
    typer.echo(f" {TURNOVER}, by its kind:")
    typer.echo(f"  {'':<20}{heading}")
    for kind in (WITH_A_STEAL, WITHOUT_ONE):
        typer.echo(_expected(kind, drawn.by[TURNOVER][kind]))
    for draw, words in ((ZONE, "the share of attempts from each zone"), (MAKE, "the share made, by zone")):
        typer.echo(f" {draw}, {words}:")
        typer.echo(f"  {'':<20}{heading}")
        for zone in ZONES:
            typer.echo(_expected(zone.replace("_", " "), drawn.by[draw][zone]))
    for draw, words in (
        (FOUL, "the share of tries that drew one, a fouled miss counted as a try"),
        (THROUGH, "the share of fouled tries that went in"),
    ):
        typer.echo(f" {draw}, {words}:")
        typer.echo(f"  {'':<20}{heading}")
        for worth in WORTH.values():
            typer.echo(_expected(worth, drawn.by[draw][worth]))
    typer.echo(f" {FREE_THROW}, the share made on the trips from a shooting foul:")
    typer.echo(f"  {'':<20}{heading}")
    typer.echo(_expected(EVERY, drawn.by[FREE_THROW][EVERY]))
    typer.echo(f" {ASSIST}, the share of makes that were assisted, by zone:")
    typer.echo(f"  {'':<20}{heading}")
    for zone in ZONES:
        typer.echo(_expected(zone.replace("_", " "), drawn.by[ASSIST][zone]))
    typer.echo(f" {ASSIST}, by the chance a teammate of the shooter was given of it:")
    typer.echo(f"  {'':<20}{heading}")
    for low in CREDIT_BANDS:
        name = band_of(low, CREDIT_BANDS)
        typer.echo(_expected(name, drawn.by[PASSER][name]))
    typer.echo(f" {BLOCK}, the share of misses that were blocked, by zone:")
    typer.echo(f"  {'':<20}{heading}")
    for zone in BLOCK_ZONES:
        typer.echo(_expected(zone.replace("_", " "), drawn.by[BLOCK][zone]))
    typer.echo(f" {REBOUND}, the share of rebounded misses that went to each:")
    typer.echo(f"  {'':<24}{heading}")
    for words in REBOUNDS.values():
        typer.echo(_expected(words, drawn.by[REBOUND][words], 24))
    typer.echo(f" {REBOUND}, by the chance a player on the floor was given of it:")
    typer.echo(f"  {'':<20}{heading}")
    for low in CREDIT_BANDS:
        name = band_of(low, CREDIT_BANDS)
        typer.echo(_expected(name, drawn.by[REBOUNDER][name]))
    _defended(drawn)
    typer.echo(
        f"{drawn.without_rates:,} games had no league rate to draw from and {drawn.without_chances:,} "
        f"had no chance loaded. {drawn.unplaced:,} chances were ended by a player who wasn't one of the "
        f"five on the floor and {drawn.short_handed:,} had other than five on it, and are left out of "
        f"{WHO}."
    )
    typer.echo(
        f"{drawn.without_shares:,} games had no league share to draw the {ASSIST}, the {BLOCK} and the "
        f"{REBOUND} from. {drawn.uncredited:,} makes and misses had a shooter or a player credited who "
        "wasn't among the five of his side, and are left out of those three."
    )
    typer.echo(
        f"{drawn.without_defense:,} games had no league rate for a defender. {drawn.undefended:,} chances "
        f"had other than five on defense, and {drawn.uncharged:,} steals and shooting fouls were credited "
        "to a player who wasn't among the five, and are left out of the defenders' scores."
    )


def _apart(bands: Sequence[float], place: int, unit: str, under: str, over: str, scale: float = 1.0) -> str:
    """The band a team was expected to be in against the league's, in words."""

    def shown(edge: float) -> str:
        return f"{abs(edge) * scale:g}"

    if place == 0:
        return f"{shown(bands[0])} {unit} or more {under}"
    if place == len(bands):
        return f"{shown(bands[-1])} {unit} or more {over}"
    low, high = bands[place - 1], bands[place]
    if low < 0 < high:
        return f"within {shown(high)} {unit}"
    near, far = sorted((abs(low), abs(high)))
    return f"{near * scale:g} to {far * scale:g} {unit} {under if high <= 0 else over}"


def _against(name: str, one: Against, shown: str) -> str:
    """One line of what was expected under each version and what happened, as averages."""
    if not one.rows:
        return f"  {name:<26}{0:>10,}"
    league, teams, happened = (
        format(number / one.rows, shown) for number in (one.league, one.teams, one.happened)
    )
    return f"  {name:<26}{one.rows:>10,}{league:>10}{teams:>10}{happened:>10}"


@app.command("tendencies")
def tendencies_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score each team's pace and how often it runs, on games held out.

    This is step 2.3a of the possession model. For each finished regular season game from --from to
    --to, pace (E1) and transition frequency (E2) are built from what was known at the run's
    cutoff. The game's own possessions are then set against them twice: with each team given its
    own numbers, and with every team given the league's. Chance length is the seconds a team's
    possessions took to the end of their first chance, on average over the game, scored by
    absolute error for each team in each game. Transition is whether each possession begun with
    the ball won in play, after a defensive rebound or a steal, ended within 8 seconds, scored by
    log loss. A feature is kept where the teams' numbers are better in 95 percent of resamples of
    the game dates.

    A second table sets what was expected against what happened, by how far from the league's a
    team was expected to be. A chance the horn cut or that ended in a heave is left out.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = tendencies_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        tended = walk_tendencies(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored the tendencies of {tended.games:,} games on {tended.dates:,} dates, {start} to {end}, "
        f"each game as known at the {tended.run} run."
    )
    typer.echo(
        f"{LENGTH} is the seconds a team's possessions took to the end of their first chance, by "
        f"absolute error for each team in each game. {TRANSITION} is whether a possession won in play "
        "ended within 8 seconds, by log loss. With every team given the league's numbers and with each "
        "given its own. Lower is better:"
    )
    for name in (LENGTH, TRANSITION):
        compared = tended.draws[name].compared()
        if compared is None:
            typer.echo(f"  {name:<16}nothing to score.")
            continue
        typer.echo(
            f"  {name:<16}{compared.rows:>9,} scored. League {compared.old:.4f}, teams "
            f"{compared.new:.4f}: {compared.difference:+.4f} ({compared.low:+.4f} to {compared.high:+.4f} "
            f"in 90% of resamples of the dates). Better in {compared.wins:.1%} of them."
        )
    typer.echo(
        "What was expected under each and what happened, by how far from the league's a team was expected:"
    )
    heading = f"{'rows':>10}{'league':>10}{'teams':>10}{'happened':>10}"
    typer.echo(f" {LENGTH}, in seconds, a row a team in a game:")
    typer.echo(f"  {'':<26}{heading}")
    for place in range(len(LENGTH_BANDS) + 1):
        words = _apart(LENGTH_BANDS, place, "seconds", "faster", "slower")
        typer.echo(_against(words, tended.by[LENGTH][place], ".2f"))
    typer.echo(f" {TRANSITION}, the share in transition, a row a possession won in play:")
    typer.echo(f"  {'':<26}{heading}")
    for place in range(len(TRANSITION_BANDS) + 1):
        words = _apart(TRANSITION_BANDS, place, "points", "below", "above", 100.0)
        typer.echo(_against(words, tended.by[TRANSITION][place], ".1%"))
    typer.echo(
        f"{tended.without_numbers:,} games had no league number to start from and "
        f"{tended.without_chances:,} had no chance loaded."
    )


@app.command("crashing")
def crashing_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score crashing the glass: does a team get more rebounds than its players' shares give?

    This is the first part of step 2.3b of the possession model. For each finished regular season
    game from --from to --to, the players' rebounding shares (C10, D6) and crashing the glass (E3)
    are built from what was known at the run's cutoff. The game's own rebounded misses are then
    set against them twice: with the ten players' shares alone, and with what the two teams add to
    them. What is scored is whether each rebounded miss went to the offense, by log loss. The
    feature is kept where the teams' numbers are better in 95 percent of resamples of the game
    dates.

    A second table sets what was expected against what happened, by how far the two teams were
    expected to move the offense's share. A miss with other than five listed on a side is left
    out, with heaves and garbage time.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = crashing_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        crashed = walk_crashing(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored crashing the glass in {crashed.games:,} games on {crashed.dates:,} dates, {start} to "
        f"{end}, each game as known at the {crashed.run} run."
    )
    typer.echo(
        "Whether each rebounded miss went to the offense, by log loss. With the ten players' rebounding "
        "shares alone and with what the two teams add to them. Lower is better:"
    )
    compared = crashed.draw.compared()
    if compared is None:
        typer.echo("  Nothing to score.")
    else:
        typer.echo(
            f"  {compared.rows:,} scored. Players alone {compared.old:.4f}, with the teams "
            f"{compared.new:.4f}: {compared.difference:+.4f} ({compared.low:+.4f} to {compared.high:+.4f} "
            f"in 90% of resamples of the dates). Better in {compared.wins:.1%} of them."
        )
        typer.echo(
            "The offense's share of the rebounds expected under each and what happened, by how far the "
            "two teams were expected to move it:"
        )
        typer.echo(f"  {'':<26}{'rows':>10}{'players':>10}{'teams':>10}{'happened':>10}")
        for place in range(len(CRASHING_BANDS) + 1):
            words = _apart(CRASHING_BANDS, place, "points", "below", "above", 100.0)
            typer.echo(_against(words, crashed.by[place], ".1%"))
    typer.echo(
        f"{crashed.without_numbers:,} games had no league number to start from and "
        f"{crashed.without_rebounds:,} had no rebounded miss loaded."
    )


@app.command("team-fouls")
def team_fouls_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the team's foul tendency: does a defense foul more than its defenders' rates give?

    This is step 2.3b of the possession model for the fouls. For each finished regular season
    game from --from to --to, the rates of a chance, the fouls (C6, D7) and the team's foul
    tendency (E5) are built from what was known at the run's cutoff. The game is then scored
    twice: with the players' rates alone, and with what the defending team adds to them.

    Shooting fouls are whether each try drew one, by log loss. Fouls not on a shot are how many
    each team drew in the game, against the chance of one summed over its chances, by the loss of
    a count: what was expected, less what happened times its natural log. The feature is kept
    where the teams' numbers are better in 95 percent of resamples of the game dates.

    A second table sets what was expected against what happened, by how far the defending team
    was expected to move it. A try or a chance with other than five listed on a side is left
    out, with heaves and garbage time.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = team_fouls_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        scored = walk_team_fouls(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored the team foul tendency in {scored.games:,} games on {scored.dates:,} dates, {start} to "
        f"{end}, each game as known at the {scored.run} run."
    )
    typer.echo(
        f"{TEAM_SHOOTING_FOULS} is whether each try drew a shooting foul, by log loss. {TEAM_OTHER_FOULS} "
        "is how many a team drew in a game, by the loss of a count. With the players' rates alone and "
        "with what the defending team adds to them. Lower is better:"
    )
    _fouls_scored(scored, "Players alone", "with the teams", "the defending team", ("players", "teams"))
    typer.echo(
        f"{scored.without_numbers:,} games had no league number to start from and "
        f"{scored.without_chances:,} had no chance loaded."
    )


def _fouls_scored(
    scored: TeamFouled, reference: str, with_it: str, mover: str, columns: tuple[str, str]
) -> None:
    """Print a walk's two scores of the fouls, and what was expected against what happened by how
    far ``mover`` was expected to move it. ``reference`` and ``with_it`` name the two things
    scored, and ``columns`` head them in the second table, the reference first."""
    shooting, other = scored.names
    for name in scored.names:
        compared = scored.draws[name].compared()
        if compared is None:
            typer.echo(f"  {name:<26}nothing to score.")
            continue
        typer.echo(
            f"  {name:<26}{compared.rows:>9,} scored. {reference} {compared.old:.4f}, {with_it} "
            f"{compared.new:.4f}: {compared.difference:+.4f} ({compared.low:+.4f} to {compared.high:+.4f} "
            f"in 90% of resamples of the dates). Better in {compared.wins:.1%} of them."
        )
    typer.echo(f"What was expected under each and what happened, by how far {mover} was expected to move it:")
    heading = f"{'rows':>10}{columns[0]:>10}{columns[1]:>10}{'happened':>10}"
    typer.echo(f" {shooting}, the share of tries that drew one, a row a try:")
    typer.echo(f"  {'':<26}{heading}")
    for place in range(len(scored.bands[0]) + 1):
        words = _apart(scored.bands[0], place, "points", "below", "above", 100.0)
        typer.echo(_against(words, scored.by[shooting][place], ".1%"))
    typer.echo(f" {other}, the fouls a team drew, a row a team in a game:")
    typer.echo(f"  {'':<26}{heading}")
    for place in range(len(scored.bands[1]) + 1):
        words = _apart(scored.bands[1], place, "fouls", "fewer", "more")
        typer.echo(_against(words, scored.by[other][place], ".2f"))


@app.command("shot-profile")
def shot_profile_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the shot profile a defense allows: does a team keep shooters off the line, or away
    from the rim, more than its defenders give?

    This is step 2.3b of the possession model for the shot zone. For each finished regular season
    game from --from to --to, the rates of a chance, the defenders' three-point and rim deterrence
    (D5, D1) and the shot profile allowed (E4) are built from what was known at the run's cutoff.
    The game is then scored twice: with the shooter's own mix moved by the five defenders alone,
    and with what the defending team adds to them.

    Threes allowed is whether each attempt was a three, and twos at the rim allowed whether each
    two was at the rim, each by log loss. The feature is kept where the teams' numbers are better
    in 95 percent of resamples of the game dates.

    A second table sets what was expected against what happened, by how far the defending team
    was expected to move it. An attempt with other than five listed on defense is left out, with
    heaves and garbage time.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = shot_profile_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        scored = walk_shot_profile(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored the shot profile allowed in {scored.games:,} games on {scored.dates:,} dates, {start} to "
        f"{end}, each game as known at the {scored.run} run."
    )
    typer.echo(
        f"{TEAM_THREES} is whether each attempt was a three, and {TEAM_RIM} whether each two was at the "
        "rim, by log loss. With the five defenders alone and with what the defending team adds to them. "
        "Lower is better:"
    )
    for name in scored.names:
        compared = scored.draws[name].compared()
        if compared is None:
            typer.echo(f"  {name:<26}nothing to score.")
            continue
        typer.echo(
            f"  {name:<26}{compared.rows:>9,} scored. Players alone {compared.old:.4f}, with the teams "
            f"{compared.new:.4f}: {compared.difference:+.4f} ({compared.low:+.4f} to {compared.high:+.4f} "
            f"in 90% of resamples of the dates). Better in {compared.wins:.1%} of them."
        )
    typer.echo(
        "What was expected under each and what happened, by how far the defending team was expected to "
        "move it:"
    )
    heading = f"{'rows':>10}{'players':>10}{'teams':>10}{'happened':>10}"
    for name, what, bands in zip(
        scored.names,
        (
            "the share of attempts that were threes, a row an attempt",
            "the share of twos at the rim, a row a two",
        ),
        scored.bands,
        strict=True,
    ):
        typer.echo(f" {name}, {what}:")
        typer.echo(f"  {'':<26}{heading}")
        for place in range(len(bands) + 1):
            words = _apart(bands, place, "points", "below", "above", 100.0)
            typer.echo(_against(words, scored.by[name][place], ".1%"))
    typer.echo(
        f"{scored.without_numbers:,} games had no league number to start from and "
        f"{scored.without_chances:,} had no attempt loaded."
    )


@app.command("game-state")
def game_state_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the game state: does a team with a lead score less than its ten players give, and a team
    behind more, by the time left?

    This is H1 and H2 of the catalog. For each finished regular season game from --from to --to,
    player impact (I3) and the game state (H1) are built from what was known at the run's cutoff.
    Each stint of the game's regulation then gives each team's points for each 100 possessions,
    set against the ten players' impacts alone and with the game state's slope for the band of the
    clock times the margin the team with the ball had as the stint started. Each is scored by its
    squared miss, counted by its possessions. The game state is kept where it is better in 95
    percent of resamples of the game dates.

    A second table sets what was expected against what happened, by the margin, before the fourth
    quarter and in it. Garbage time is left out, as the feature leaves it out of the slopes, and
    scored apart: the stints from where both benches were emptied, set against the game state
    alone and with garbage time's points, and their pace beside the feature's.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = game_state_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        scored = walk_game_state(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored the game state in {scored.games:,} games on {scored.dates:,} dates, {start} to {end}, each "
        f"game as known at the {scored.run} run."
    )
    if scored.slopes:
        typer.echo(
            "The slopes as of the last date, in points for each 100 possessions for each point the team "
            "with the ball leads by: "
            + ", ".join(f"{band.replace('_', ' ')} {slope:+.3f}" for band, slope in scored.slopes.items())
            + "."
        )
    compared = scored.draw.compared()
    if compared is None:
        typer.echo("Nothing to score.")
    else:
        typer.echo(
            "Each team's points for each 100 possessions in each stint, by the squared miss counted by its "
            "possessions. Lower is better:"
        )
        typer.echo(
            f"  {compared.rows:,} rows. Players alone {compared.old:.2f}, with the game state "
            f"{compared.new:.2f}: {compared.difference:+.3f} ({compared.low:+.3f} to {compared.high:+.3f} "
            f"in 90% of resamples of the dates). Better in {compared.wins:.1%} of them."
        )
    typer.echo(
        "What was expected under each and what happened, in points for each 100 possessions beyond the "
        "ten players, by the margin of the team with the ball as the stint started:"
    )
    heading = f"{'possessions':>12}{'players':>10}{'state':>10}{'happened':>10}"
    for clock, words in enumerate(CLOCKS):
        typer.echo(f" {words[0].upper() + words[1:]}:")
        typer.echo(f"  {'':<26}{heading}")
        for place, margin in enumerate(MARGIN_WORDS):
            one = scored.by[(clock, place)]
            if not one.rows:
                typer.echo(f"  {margin:<26}{0:>12,}")
                continue
            league, teams, happened = (number / one.rows for number in (one.league, one.teams, one.happened))
            typer.echo(f"  {margin:<26}{one.rows:>12,}{league:>10.2f}{teams:>10.2f}{happened:>10.2f}")
    garbage = scored.garbage.compared()
    if garbage is None or scored.garbage_now is None:
        typer.echo("No garbage time to score.")
    else:
        points, pace = scored.garbage_now
        seconds, possessions, all_seconds, all_possessions = scored.garbage_seconds
        played = (seconds / possessions) / (all_seconds / all_possessions)
        typer.echo(
            f"Garbage time, once both benches were emptied, in {scored.garbage_games:,} games: as of the "
            f"last date it takes {-points:.2f} points from each 100 possessions and plays at {pace:.3f} of "
            f"the\n  seconds of a possession. These games played it at {played:.3f}. Each team's points for "
            "each 100 possessions in each of its stints, by the squared miss:"
        )
        typer.echo(
            f"  {garbage.rows:,} rows. The game state alone {garbage.old:.2f}, with garbage time "
            f"{garbage.new:.2f}: {garbage.difference:+.3f} ({garbage.low:+.3f} to {garbage.high:+.3f} in 90% "
            f"of resamples of the dates). Better in {garbage.wins:.1%} of them."
        )
    typer.echo(
        f"{scored.without_numbers:,} games had no game state to start from and {scored.without_stints:,} "
        "had no stint loaded."
    )


@app.command("referees")
def referees_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the referee crew: are more fouls called under a crew whose officials call more?

    This is step 2.6a of the possession model for the referees. For each finished regular season
    game from --from to --to, the rates of a chance, the fouls (C6, D7), the team's foul tendency
    (E5) and the referee crew (G5) are built from what was known at the run's cutoff. The game is
    then scored twice: with what the players' rates and the defending team give, and with what
    the crew adds to that.

    Shooting fouls are whether each try drew one, by log loss. Fouls not on a shot are how many
    each team drew in the game, against the chance of one summed over its chances, by the loss of
    a count: what was expected, less what happened times its natural log. The feature is kept
    where the crews' numbers are better in 95 percent of resamples of the game dates.

    A second table sets what was expected against what happened, by how far the crew was expected
    to move it. A game whose crew wasn't known at the cutoff isn't scored. A try or a chance with
    other than five listed on a side is left out, with heaves and garbage time.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = referees_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        scored = walk_referees(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored the referee crew in {scored.games:,} games on {scored.dates:,} dates, {start} to "
        f"{end}, each game as known at the {scored.run} run."
    )
    typer.echo(
        f"{CREW_SHOOTING_FOULS} is whether each try drew a shooting foul, by log loss. {CREW_OTHER_FOULS} "
        "is how many a team drew in a game, by the loss of a count. With the players' rates and the "
        "defending team alone, and with what the crew adds to them. Lower is better:"
    )
    _fouls_scored(scored, "Without the crew", "with it", "the crew", ("without", "with"))
    typer.echo(
        f"{scored.without_numbers:,} games had no crew known or no league number to start from and "
        f"{scored.without_chances:,} had no chance loaded."
    )


def _grid(half_life: str | None, k: str | None, tuned: list[str] | None) -> dict[str, list[float | None]]:
    """The values to try for each of a feature's numbers, from the tune command's options."""
    grid: dict[str, list[float | None]] = {}
    if half_life is not None:
        grid[HALF_LIFE] = _values(half_life, "--half-life", none=True)
    if k is not None:
        grid[K] = _values(k, "--k")
    for given in tuned or []:
        name, equals, values = given.partition("=")
        if not equals:
            raise BacktestError(f'"{given}" names no values. Write --set like offseason_games=6,12,24.')
        grid[name.strip()] = _values(values, "--set")
    return grid


# The draws a feature's numbers can be tuned by, as --draw names them.
DRAW_NAMES = {
    "who": WHO,
    "turnover": TURNOVER,
    "zone": ZONE,
    "foul": FOUL,
    "make": MAKE,
    "through": THROUGH,
    "free-throw": FREE_THROW,
    "assist": ASSIST,
    "block": BLOCK,
    "rebound": REBOUND,
    "stealer": STEALER,
    "fouler": FOULER,
    "turnover-against": TURNOVER_AGAINST,
    "foul-against": FOUL_AGAINST,
    "zone-against": ZONE_AGAINST,
    "make-against": MAKE_AGAINST,
    "length": LENGTH,
    "transition": TRANSITION,
    "crashing": CRASHING,
    "sizes": SIZES,
    "lineup-pace": LINEUP_PACE,
    "handling": HANDLING,
    "team-shooting-fouls": TEAM_SHOOTING_FOULS,
    "team-other-fouls": TEAM_OTHER_FOULS,
    "team-threes": TEAM_THREES,
    "team-rim": TEAM_RIM,
    "crew-shooting-fouls": CREW_SHOOTING_FOULS,
    "crew-other-fouls": CREW_OTHER_FOULS,
}
# What each of a team's tendencies is scored by, for the tune command's heading.
_TENDENCY_SCORES = {
    LENGTH: f"Absolute error in seconds on {LENGTH} with each team given its own numbers",
    TRANSITION: f"Log loss on {TRANSITION} with each team given its own numbers",
    CRASHING: "Log loss on whether a rebounded miss went to the offense, with what the two teams add",
    SIZES: "Log loss on whether a rebounded miss went to the offense, with what the two fives' sizes add",
    HANDLING: "Log loss on which of the five ended a chance, with the lean toward the five's ball handlers",
    LINEUP_PACE: "Squared error in seconds on how long a first chance took, with what the five on offense "
    "adds",
    TEAM_SHOOTING_FOULS: "Log loss on whether a try drew a shooting foul, with what the defending team adds",
    TEAM_OTHER_FOULS: "The loss of a count on the fouls not on a shot a team drew, with what the "
    "defending team adds",
    TEAM_THREES: "Log loss on whether an attempt was a three, with what the defending team adds",
    TEAM_RIM: "Log loss on whether a two was at the rim, with what the defending team adds",
    CREW_SHOOTING_FOULS: "Log loss on whether a try drew a shooting foul, with what the crew adds",
    CREW_OTHER_FOULS: "The loss of a count on the fouls not on a shot a team drew, with what the crew adds",
}
# The draws scored with a team's own tendency in: the feature each is tuned for, what is built to
# score it, and what walks it.
_WITH_THE_TEAMS: dict[
    str,
    tuple[
        tuple[str, ...],
        tuple[str, ...],
        Callable[..., Sequence[Drawn | Tended | Crashed | TeamFouled | Rebounded | Paced | Handled]],
    ],
] = {
    CRASHING: (("E3",), CRASHING_FEATURES, walk_crashing_each),
    SIZES: (("F5",), SIZE_FEATURES, walk_sizes_each),
    LINEUP_PACE: (("F8",), LINEUP_PACE_FEATURES, walk_lineup_pace_each),
    HANDLING: (("C11",), HANDLING_FEATURES, walk_handling_each),
    TEAM_SHOOTING_FOULS: (("E5",), TEAM_FOUL_FEATURES, walk_team_fouls_each),
    TEAM_OTHER_FOULS: (("E5",), TEAM_FOUL_FEATURES, walk_team_fouls_each),
    TEAM_THREES: (("E4",), SHOT_PROFILE_FEATURES, walk_shot_profile_each),
    TEAM_RIM: (("E4",), SHOT_PROFILE_FEATURES, walk_shot_profile_each),
    CREW_SHOOTING_FOULS: (("G5",), REFEREE_FEATURES, walk_referees_each),
    CREW_OTHER_FOULS: (("G5",), REFEREE_FEATURES, walk_referees_each),
}


def _tune_by_draw(
    runtime: Runtime,
    feature_id: str,
    start: date,
    end: date,
    run: str,
    draw: str,
    grid: dict[str, list[float | None]],
) -> None:
    """Score one draw of a chance under each setting of one feature's numbers, and list them."""
    if draw not in DRAW_NAMES:
        raise BacktestError(f"There is no draw called {draw}. The draws are {', '.join(DRAW_NAMES)}.")
    name = DRAW_NAMES[draw]
    of_a_team, with_the_teams = name in TENDENCY_READ_BY, _WITH_THE_TEAMS.get(name)
    read = with_the_teams[0] if with_the_teams else TENDENCY_READ_BY[name] if of_a_team else READ_BY[name]
    if feature_id not in read:
        raise BacktestError(
            f"The draw of {name} is scored from {', '.join(read)}, and {feature_id} isn't one of them, so "
            "no setting of it would change the score."
        )
    # A team's tendencies are read together, so both are built whichever is tuned.
    built = with_the_teams[1] if with_the_teams else TENDENCIES if of_a_team else read
    settings = settings_to_try(only(runtime.settings.features, built), feature_id, grid)
    registries = [setting.registry for setting in settings]
    walked: Sequence[Drawn | Tended | Crashed | TeamFouled | Rebounded | Paced | Handled]
    with read_copy(runtime.paths) as db:
        if with_the_teams:
            walked = with_the_teams[2](db, start, end, run, registries)
        elif of_a_team:
            walked = walk_tendencies_each(db, start, end, run, registries)
        else:
            walked = walk_draws_each(db, start, end, run, registries)
    if not walked[0].games:
        raise BacktestError(f"No finished regular season game from {start} to {end} is in the database.")
    typer.echo(
        f"Tried {len(settings):,} settings of {feature_id} over {start} to {end} at the "
        f"{run.replace('_', '-')} cutoff: {walked[0].games:,} games on {walked[0].dates:,} dates."
    )
    scores = [
        one.draw if isinstance(one, (Crashed, Rebounded, Paced, Handled)) else one.draws[name]
        for one in walked
    ]
    totals = [(sum(one.players.values()), sum(one.rows.values())) for one in scores]
    if any(not rows for _, rows in totals):
        raise BacktestError(
            f"No chance was scored on {name} under one of the settings, so there is none to list."
        )
    losses = [loss / rows for loss, rows in totals]
    order = sorted(range(len(settings)), key=lambda place: (losses[place], place))
    rows = totals[order[0]][1]
    scored_by = _TENDENCY_SCORES.get(name, f"Log loss on {name} with each player given his own rates")
    typer.echo(f"{scored_by}, on {rows:,} scored under each, the best first:")
    loss = (
        "error"
        if name == LENGTH
        else "squared error"
        if name == LINEUP_PACE
        else "loss"
        if name in (TEAM_OTHER_FOULS, CREW_OTHER_FOULS)
        else "log loss"
    )
    typer.echo("  " + "".join(f"{one:>18}" for one in [*(one for one, _ in settings[0].numbers), loss]))
    for place in order:
        numbers = "".join(f"{_shown(value):>18}" for _, value in settings[place].numbers)
        typer.echo(
            "  "
            + numbers
            + f"{losses[place]:>18.5f}"
            + ("   the registry's" if settings[place].is_registered else "")
        )
    [registered] = [place for place, setting in enumerate(settings) if setting.is_registered]
    best = order[0]
    if best == registered:
        typer.echo("The registry's setting is the best.")
    else:
        mine, its = scores[best], scores[registered]
        compared = compare_sums(mine.players, its.players, mine.rows)
        typer.echo(f"The best is {_named(settings[best])}.")
        typer.echo(_compared("it", "the registry's", compared, 5).replace("both projected", "both scored"))
    if len(settings) > 2:
        typer.echo(
            f"The best of {len(settings):,} settings looks better than it is. Change the registry only for "
            "one that is better in nearly every resample and whose neighbours in the list agree with it."
        )


@app.command("rotation")
def rotation_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score who is on the floor at each half minute, from each team's rotation templates.

    This is step 2.1a of the minutes and rotation model. For each team of each finished regular
    season game from --from to --to, its past rotations (B13) are weighed, edited for the players
    who were in uniform and fitted to their minutes, from what was known at the run's cutoff. Each
    player in uniform then has a chance of being on the floor at each half-minute step of
    regulation, and it is scored by log loss against whether he was, beside two references: every
    step alike, which knows a player's minutes and nothing of when he plays them, and the same
    rotations as they were played, with nobody replaced and no minutes fitted.

    The players in uniform are those who were available in the box score, so this scores the
    rotation and not the roster. Nothing answers the game yet: a blowout, foul trouble and a close
    finish are later steps, and overtime isn't scored.

    The realism checks follow: how long the starting five played together, in each quarter too
    and in the templates before they were edited, how long each pair of teammates shared the
    floor, how often a player came on and how long a spell lasted, in the templates and in what
    was played. Last is how far each player's minutes in the templates are
    from stage 1's, which the two stages must agree on, and from what he played.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = rotation_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        rotated = walk_rotations(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored the rotations of {rotated.teams:,} teams in {rotated.games:,} games on {rotated.dates:,} "
        f"dates, {start} to {end}, each as known at the {rotated.run} run and with who was in uniform known."
    )
    typer.echo(
        "Log loss on whether each player in uniform was on the floor at each half minute of regulation, "
        f"each chance held {FLOOR:.0%} from none and from certain. The edited templates are set against "
        "two references. Lower is better:"
    )
    for group, losses in rotated.losses.items():
        typer.echo(f" {'Every team-game' if group == 'all' else 'Where ' + group}:")
        for other in (FLAT, AS_PLAYED):
            compared = losses[other].compared()
            if compared is None:
                typer.echo(f"  {other:<26}nothing to score.")
                continue
            typer.echo(
                f"  {other:<26}{compared.rows:>11,} scored. Reference {compared.old:.4f}, templates "
                f"{compared.new:.4f}: {compared.difference:+.4f} ({compared.low:+.4f} to "
                f"{compared.high:+.4f} in 90% of resamples of the dates). Better in {compared.wins:.1%} "
                "of them."
            )
    typer.echo(f" By quarter, against {FLAT}:")
    for quarter, draw in enumerate(rotated.by_quarter, start=1):
        compared = draw.compared()
        if compared is not None:
            typer.echo(
                f"  quarter {quarter}  reference {compared.old:.4f}, templates {compared.new:.4f}: "
                f"{compared.difference:+.4f}. Better in {compared.wins:.1%} of resamples."
            )
    typer.echo("The realism checks, for each team-game on average:")
    typer.echo(f"  {'':<44}{'templates':>10}{'played':>10}{'apart':>10}")
    for check in CHECKS:
        measure = rotated.checks[check]
        if measure.rows:
            rows = measure.rows
            typer.echo(
                f"  {check:<44}{measure.templates / rows:>10.2f}{measure.played / rows:>10.2f}"
                f"{measure.apart / rows:>10.2f}"
            )
    typer.echo("A player's minutes in regulation, and how far apart the two are for a player on average:")
    for ours, theirs, name in (
        ("the templates", STAGE_1, STAGE_1),
        ("the templates", PLAYED, PLAYED),
        ("stage 1's minutes", PLAYED, FLAT),
    ):
        measure = rotated.minutes[name]
        if measure.rows:
            typer.echo(f"  {ours} and {theirs}: {measure.apart / measure.rows:.2f} minutes apart.")
    typer.echo(
        f"{rotated.without_stints:,} teams' games had no whole rotation loaded, and "
        f"{rotated.without_library:,} had no rotation of their own to start from. Neither is scored."
    )


@app.command("coaches")
def coaches_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = AFTERNOON,
    games: Annotated[
        int, typer.Option("--games", help="How many of a new coach's first games to score.")
    ] = 20,
    discounts: Annotated[
        str,
        typer.Option("--discounts", help="The discounts to try, such as 0.2,0.05: each above 0, at most 1."),
    ] = "0.2,0.05",
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score discounting the previous coach's rotations in a new coach's first games: coach tenure.

    This is coach tenure (E9) of step 2.1e. For each coaching change whose new coach took over from
    --from to --to, the team's first --games regular season games under him are walked. In each the
    templates are made for the players who were in uniform with the previous coach's rotations at
    full weight and at each discount, and each is scored by log loss on who was on the floor at
    each half-minute step, as `swish backtest rotation` scores them. Each discount is set against
    none, over every game and for the new coach's first game, his second to fifth and the rest. A
    difference below zero means the discount's templates did better.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end, run = _day(first, "--from"), _day(last, "--to"), _run(run)
    tried = [number for number in _values(discounts, "--discounts") if number is not None]
    registry = coach_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        coached = walk_coaches(db, start, end, run, registry, games=games, discounts=tried, holdout=holdout)
    typer.echo(
        f"Walked the first {games} games of {coached.changes} coaching changes from {start} to {end} at the "
        f"{run.replace('_', '-')} cutoff: {coached.teams:,} team-games, with feature set "
        f"{registry.feature_set_id}. {coached.without_stints:,} had no whole rotation loaded, and "
        f"{coached.without_library:,} had no rotation of the team's to start from."
    )
    for discount in coached.discounts:
        typer.echo(f"The previous coach's rotations at {discount:g} of their weight, against at full weight:")
        typer.echo(_compared("the discount", "none", overall(coached, discount).compared(), places=4))
        for name, _, _ in STRETCHES:
            typer.echo(f"  In {name}:")
            typer.echo("  " + _compared("the discount", "none", coached.losses[discount][name].compared(), 4))


@app.command("depth")
def depth_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = AFTERNOON,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score tonight's minutes moved for the kind of game and the season's phase, against stage 1's.

    This is step 2.1e of the minutes and rotation model. For each finished regular season, play-in
    and playoff game from --from to --to, every player on either team's roster as it was known at
    the run's cutoff is given his minutes if he plays twice: stage 1's, and stage 1's raised to the
    power that the kind of game (B11, G7) and the season's phase (G6) give his team, which are what
    its templates are fitted to. Each is set against the minutes of those who played.

    The scores are given for the playoff and play-in games, where the minutes tighten, for the
    regular season games of a team with nothing left to play for, where they ease, and for the rest,
    where nothing moves. For each are the average miss of the two and the moved minutes against stage
    1's on the same rows, and what each misses the top three players by stage 1's minutes and the
    ninth man on by, on average: above zero the minutes ran high.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end, run = _day(first, "--from"), _day(last, "--to"), _run(run)
    registry = depth_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        moved, kept = walk_each(
            db,
            start,
            end,
            run,
            [tonight_minutes(registry), tonight_minutes(registry, moved=False)],
            [MINUTES],
            season_types=("regular", "play_in", "playoffs"),
            holdout=holdout,
        )
    if not moved.games:
        raise BacktestError(f"No finished game from {start} to {end} is in the database.")
    typer.echo(
        f"Walked {start} to {end} at the {run.replace('_', '-')} cutoff: {moved.games:,} games on "
        f"{moved.dates:,} dates, with feature set {registry.feature_set_id}."
    )
    ranks = _ranks(kept.of(MINUTES))
    for group, words in (
        (POSTSEASON, "playoff and play-in games, where the minutes tighten"),
        (NOTHING_TO_PLAY_FOR, "games of a team with nothing left to play for, where they ease"),
        (AS_THEY_WERE, "every other game, where nothing moves"),
    ):
        ours = [row for row in moved.of(MINUTES) if row.group == group]
        theirs = [row for row in kept.of(MINUTES) if row.group == group]
        teams = len({(row.game_id, row.team_id) for row in ours})
        typer.echo(f"Minutes for each player who played, in {words}: {teams:,} team-games.")
        if not ours:
            typer.echo("  None in these games.")
            continue
        for name, rows in (("stage 1's minutes", theirs), ("the minutes moved", ours)):
            top = mean([row for row in rows if ranks[row.subject] <= _TOP_THREE], signed_error) or 0.0
            deep = mean([row for row in rows if ranks[row.subject] >= _NINTH], signed_error) or 0.0
            typer.echo(
                f"  {name.capitalize():<20}average miss {mean(rows, absolute_error) or 0.0:.3f} min, "
                f"top three {top:+.2f}, ninth on {deep:+.2f}"
            )
        if group != AS_THEY_WERE:
            compared = compare_by_date(ours, theirs, absolute_error)
            typer.echo(_compared("the minutes moved", "stage 1's", compared))


# The top three of a team's players by stage 1's minutes, and its ninth man on, as the depth
# backtest shows each.
_TOP_THREE, _NINTH = 3, 9


def _ranks(rows: Sequence[Scored]) -> dict[tuple[str, str, int, int], int]:
    """Each row's place in its team's game by its projected minutes, 1 for the most."""
    by_team: defaultdict[tuple[str, int | None], list[Scored]] = defaultdict(list)
    for row in rows:
        by_team[row.game_id, row.team_id].append(row)
    ranks = {}
    for team_rows in by_team.values():
        ordered = sorted(team_rows, key=lambda row: (-row.projected, row.player_id or 0))
        for place, row in enumerate(ordered, start=1):
            ranks[row.subject] = place
    return ranks


@app.command("benching")
def benching_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score when a team empties its bench, and what that does to the fourth quarter.

    This is step 2.1b of the minutes and rotation model. For each team of each finished regular
    season game from --from to --to, the game is followed along the margin it was played to, from
    what was known at the run's cutoff. A team's regulars are the five in uniform with the most
    minutes by stage 1.

    First is the chance, at each half-minute step of the second half with a team 15 points or more
    ahead or behind and a regular still to come, that it takes the last of them off for good: the
    league's table by side, margin and minutes left (B9), scored by log loss against one chance
    for every step, with how often a bench was expected to be emptied and how often it was.

    Then the fourth quarter: log loss on whether each player in uniform was on the floor at each
    half minute, from the rotation templates alone and from the templates with the bench emptied
    along the game's margin, and the regulars' minutes in the quarter under each beside what they
    played, by how far apart the teams were as the quarter began.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = rotation_registry(runtime.settings.features, also=("B9",))
    with read_copy(runtime.paths) as db:
        benched = walk_benches(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored the benches of {benched.teams:,} teams in {benched.games:,} games on {benched.dates:,} "
        f"dates, {start} to {end}, each as known at the {benched.run} run and along the margin its game "
        "was played to."
    )
    compared = benched.when.compared()
    if compared is None:
        typer.echo("No team had a step at which it could have emptied its bench.")
    else:
        typer.echo(
            f"A bench was emptied {benched.emptied:,} times. Log loss on whether a team emptied its bench "
            f"at each of {compared.rows:,} half-minute steps at which it could have. Lower is better: "
            f"one chance for every step {compared.old:.4f}, the table {compared.new:.4f}: "
            f"{compared.difference:+.4f} ({compared.low:+.4f} to {compared.high:+.4f} in 90% of resamples "
            f"of the dates). Better in {compared.wins:.1%} of them."
        )
        typer.echo("How often a bench was emptied at a step, and how often the table expected it:")
        typer.echo(f"  {'':<30}{'steps':>10}{'emptied':>10}{'expected':>10}")
        for by, names in (
            (
                benched.by_margin,
                [margin_of(side, band) for side in SIDES for band in range(len(MARGIN_BANDS))],
            ),
            (benched.by_time, [left_of(band) for band in reversed(range(len(MINUTES_LEFT_BANDS)))]),
        ):
            for name in names:
                if name in by:
                    cell = by[name]
                    typer.echo(f"  {name:<30}{cell.rows:>10,}{cell.happened:>10,}{cell.players:>10.1f}")
    typer.echo(
        "The fourth quarter. Log loss on whether each player in uniform was on the floor at each half "
        f"minute, each chance held {FLOOR:.0%} from none and from certain, by how far apart the teams "
        "were as it began. Lower is better:"
    )
    for group, draw in benched.fourth.items():
        scored = draw.compared()
        if scored is None:
            typer.echo(f"  {group:<20}nothing to score.")
            continue
        typer.echo(
            f"  {group:<20}{scored.rows:>10,} scored. Templates alone {scored.old:.4f}, with the bench "
            f"emptied {scored.new:.4f}: {scored.difference:+.4f} ({scored.low:+.4f} to {scored.high:+.4f}). "
            f"Better in {scored.wins:.1%} of resamples."
        )
    typer.echo(
        "The five regulars' minutes in the fourth quarter, of 60, for a team on average, and how far "
        "each version was from what they played:"
    )
    typer.echo(
        f"  {'':<20}{'teams':>8}{'played':>9}{'templates':>11}{'apart':>8}{'with bench':>12}{'apart':>8}"
    )
    for group, minutes in benched.regulars.items():
        if minutes.rows:
            rows = minutes.rows
            typer.echo(
                f"  {group:<20}{rows:>8,}{minutes.played / rows:>9.2f}{minutes.templates / rows:>11.2f}"
                f"{minutes.templates_apart / rows:>8.2f}{minutes.benched / rows:>12.2f}"
                f"{minutes.benched_apart / rows:>8.2f}"
            )
    typer.echo(
        f"{benched.without_stints:,} teams' games had no whole rotation or no possession loaded, "
        f"{benched.without_table:,} had no table of when benches are emptied yet, and "
        f"{benched.without_library:,} had no rotation of their own to start from, which leaves them out "
        "of the fourth quarter only."
    )


@app.command("fouls")
def fouls_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score what a coach does with a player who fouls, and the minutes it costs him.

    This is step 2.1c of the minutes and rotation model. For each team of each finished regular
    season game from --from to --to, the game is followed along the fouls that were called, from
    what was known at the run's cutoff.

    First is whether a player sat: for his second to his fifth personal foul, the league's share
    of such fouls after which the player was off the floor a minute later (E6), by which foul it
    was, the period and the minutes left in it, scored by log loss against one share for every
    foul, with how often a player sat and how often it was expected.

    Then the minutes after a foul that runs ahead of the period, such as a second in the first
    quarter: the player's minutes in the rest of the period, from the rotation templates alone and
    with the benching played, beside what he played.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = rotation_registry(runtime.settings.features, also=("E6",))
    with read_copy(runtime.paths) as db:
        troubled = walk_fouls(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored the fouls of {troubled.teams:,} teams in {troubled.games:,} games on {troubled.dates:,} "
        f"dates, {start} to {end}, each as known at the {troubled.run} run and along the fouls its game "
        "was played with."
    )
    compared = troubled.sat.compared()
    if compared is None:
        typer.echo("No player on the floor was charged with a second foul.")
    else:
        typer.echo(
            f"Log loss on whether a player was off the floor a minute after each of {compared.rows:,} "
            f"fouls, his second to his fifth. Lower is better: one share for every foul {compared.old:.4f}, "
            f"the table {compared.new:.4f}: {compared.difference:+.4f} ({compared.low:+.4f} to "
            f"{compared.high:+.4f} in 90% of resamples of the dates). Better in {compared.wins:.1%} of them."
        )
        typer.echo("How often a player sat after a foul, and how often the table expected it:")
        typer.echo(f"  {'':<36}{'fouls':>9}{'sat':>9}{'expected':>10}")
        for name, cell in troubled.by_foul.items():
            if cell.rows:
                typer.echo(f"  {name:<36}{cell.rows:>9,}{cell.happened:>9,}{cell.players:>10.1f}")
    typer.echo(
        "A player's minutes in the rest of the period after a foul that runs ahead of it, on average, and "
        "how far each version was from what he played:"
    )
    typer.echo(
        f"  {'':<36}{'fouls':>8}{'played':>9}{'templates':>11}{'apart':>8}{'with bench':>12}{'apart':>8}"
    )
    for name, minutes in troubled.after.items():
        if minutes.rows:
            rows = minutes.rows
            typer.echo(
                f"  {name:<36}{rows:>8,}{minutes.played / rows:>9.2f}{minutes.templates / rows:>11.2f}"
                f"{minutes.templates_apart / rows:>8.2f}{minutes.benched / rows:>12.2f}"
                f"{minutes.benched_apart / rows:>8.2f}"
            )
    typer.echo(
        f"{troubled.without_stints:,} teams' games had no whole rotation loaded, "
        f"{troubled.without_table:,} had no table of foul trouble yet, and {troubled.without_library:,} "
        "had no rotation of their own to start from, which leaves them out of the minutes only."
    )


@app.command("closing")
def closing_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score who a team has on the floor at the end of a close game.

    This is step 2.1d of the minutes and rotation model. For each team of each finished regular
    season game from --from to --to, the game is followed along the margin it was played with,
    from what was known at the run's cutoff. A team is scored from the first half-minute step
    inside the last five minutes at which it was within the close margin (B8) to the end of
    regulation.

    First is the share of that time played by a five's own players: the rotation templates' at
    each step, the fives the team has closed with by their weights, the likeliest of them alone,
    the five with the largest closing shares, and the five in uniform with the most minutes. The
    model closes with the second or the fourth, as B8's from_history says.

    Then log loss on whether each player in uniform was on the floor at each of those steps: the
    chance the model gives him, with its closing five held for a share of the finishes (B8's hold)
    and the templates playing on in the rest, against the chance the templates alone give him.
    Last is the same for each five held for each of four shares, to choose the two by.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = rotation_registry(runtime.settings.features, also=("B8",))
    with read_copy(runtime.paths) as db:
        closed = walk_closings(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored the close finishes of {closed.teams:,} teams in {closed.games:,} games on "
        f"{closed.dates:,} dates, {start} to {end}, each as known at the {closed.run} run and along the "
        "margin its game was played with."
    )
    if closed.steps:
        typer.echo(
            f"The share of {closed.steps / STEPS_A_MINUTE:,.0f} player-minutes of late, close-game time "
            "played by each five's own players. Higher is better:"
        )
        for version, played in closed.played.items():
            model = "  (the model's)" if version == closed.model else ""
            typer.echo(f"  {version:<34}{played / closed.steps:>8.1%}{model}")
    compared = closed.on.compared()
    if compared is not None:
        typer.echo(
            f"Log loss on whether each player in uniform was on the floor at each of {compared.rows:,} "
            f"half-minute steps of it. Lower is better: the templates alone {compared.old:.4f}, "
            f"{closed.model} held for {closed.hold:.0%} of the finishes {compared.new:.4f}: "
            f"{compared.difference:+.4f} ({compared.low:+.4f} to {compared.high:+.4f} in 90% of resamples "
            f"of the dates). Better in {compared.wins:.1%} of them."
        )
        typer.echo(
            f"The same with each five held for a share of the finishes and the templates playing on in "
            f"the rest, against {compared.old:.4f} for the templates alone:"
        )
        typer.echo(f"  {'':<34}" + "".join(f"{f'{hold:.0%}':>9}" for hold in CLOSING_HOLDS))
        for five in CLOSING_FIVES:
            losses = "".join(f"{closed.held[five, hold] / closed.cells:>9.4f}" for hold in CLOSING_HOLDS)
            typer.echo(f"  {five:<34}{losses}")
    typer.echo(
        f"{closed.not_close:,} teams' games were never close in the last five minutes, "
        f"{closed.without_stints:,} had no whole rotation or no possession loaded, and "
        f"{closed.without_library:,} had no rotation of their own to start from. {closed.without_fives:,} "
        "of the teams scored had no close finish of their own to take a closing five from."
    )


@app.command("other-fouls")
def other_fouls_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the fouls that aren't on a shot: how many a team draws, who is charged and who drew it.

    This is step 2.6a of the possession model. For each finished regular season game from --from
    to --to, the fouls drawn (C6) and committed (D7) are built from what was known at the run's
    cutoff, and the game's own chances and fouls are then read.

    First is how many such fouls each team drew in a game, against the chance of one summed over
    its chances with the fives that were on the floor: the players' own rates against the
    league's rate for every chance, by absolute error, with what was expected and drawn by how
    far from the league's a team was expected to be.

    Then which of the five defenders was charged with each, and which of the five on offense drew
    it, by log loss against one chance in five. Last, shown and not scored, the chances that ended
    at the line with no shooting foul against what the league's share gives.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = other_fouls_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        fouled = walk_other_fouls(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored the fouls not on a shot of {fouled.teams:,} teams in {fouled.games:,} games on "
        f"{fouled.dates:,} dates, {start} to {end}, each as known at the {fouled.run} run."
    )
    words = {
        FOULS_DRAWN: ("Mean absolute error on the fouls not on a shot a team drew in a game", "team-games"),
        WHO_IS_CHARGED: ("Log loss on which of the five defenders was charged", "fouls"),
        WHO_DREW_IT: ("Log loss on which of the five on offense drew it", "fouls"),
    }
    for name, (scored, rows) in words.items():
        compared = fouled.draws[name].compared()
        if compared is None:
            continue
        typer.echo(
            f"{scored}, over {compared.rows:,} {rows}. Lower is better: the league's {compared.old:.4f}, "
            f"the players' {compared.new:.4f}: {compared.difference:+.4f} ({compared.low:+.4f} to "
            f"{compared.high:+.4f} in 90% of resamples of the dates). Better in {compared.wins:.1%} of them."
        )
    if fouled.teams:
        typer.echo(
            "The fouls a team drew in a game, on average, by how far from the league's it was expected to be:"
        )
        typer.echo(f"  {'':<26}{'team-games':>12}{'league':>9}{'expected':>10}{'drawn':>8}")
        for place, cell in enumerate(fouled.by):
            if cell.rows:
                band = _apart(OTHER_FOUL_BANDS, place, "fouls", "fewer", "more")
                typer.echo(
                    f"  {band:<26}{cell.rows:>12,}{cell.league / cell.rows:>9.2f}"
                    f"{cell.teams / cell.rows:>10.2f}{cell.happened / cell.rows:>8.2f}"
                )
        line, teams = fouled.at_the_line, fouled.teams
        typer.echo(
            "Chances that ended at the line with no shooting foul, a team-game: "
            f"{line.teams / teams:.2f} expected, {line.league / teams:.2f} with the league's rates, "
            f"{line.happened / teams:.2f} played."
        )
    total, *kinds = fouled.kinds.values()
    typer.echo(
        f"Of the {total:,} personal fouls of these games, garbage time and all: {kinds[0]:,} shooting fouls, "
        f"{kinds[1]:,} not on a shot, {kinds[2]:,} offensive fouls, {kinds[3]:,} double fouls, and "
        f"{total - sum(kinds):,} others, which are the offense's own or in no possession."
    )
    typer.echo(
        f"{fouled.without_rates:,} games had no league rate yet and {fouled.without_chances:,} no chance "
        f"loaded. {fouled.unplaced:,} fouls were charged to a player not among the five on defense, and "
        f"{fouled.undrawn:,} name no player of the five on offense as drawing them."
    )


@app.command("tune")
def tune_command(
    context: typer.Context,
    feature_id: Annotated[str, typer.Argument(help="The feature whose numbers to try, such as I1.")],
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    half_life: Annotated[
        str | None,
        typer.Option("--half-life", help="Half-lives to try, in games, such as 10,20,40. none is no decay."),
    ] = None,
    k: Annotated[str | None, typer.Option("--k", help="Values of k to try, such as 8,15,30.")] = None,
    tuned: Annotated[
        list[str] | None,
        typer.Option("--set", help="Values to try for one tuned number, such as offseason_games=6,12,24."),
    ] = None,
    by: Annotated[
        str,
        typer.Option(
            help="What is scored: margin, total, minutes, available, started, five or entered, or a "
            "box score statistic such as points."
        ),
    ] = MARGIN,
    draw: Annotated[
        str | None,
        typer.Option(
            help="Score one draw of a chance in place of the baseline: who, turnover, zone, foul, make, "
            "through, free-throw, assist, block, rebound, stealer, fouler, turnover-against, "
            "foul-against, zone-against, make-against, length, transition, crashing, sizes, "
            "lineup-pace, team-shooting-fouls or team-other-fouls."
        ),
    ] = None,
    run: Annotated[
        str | None,
        typer.Option(
            help="The run whose cutoff is used: morning, afternoon or pre_tip. Afternoon unless it is "
            "given, and pre_tip with --draw."
        ),
    ] = None,
) -> None:
    """Score the baseline under each setting of one feature's numbers, over a stretch of past dates.

    Every combination of the values given is tried, with the registry's own setting among them. Each
    regular season game from --from to --to is projected under each, from what was known at the
    run's cutoff, and set against what happened. The settings are listed from the best, and the best
    is compared with the registry's on the same games.

    --by says what is scored. margin and total score the baseline's margin and total together, by
    absolute error. minutes scores the baseline's minutes for each player who played, by absolute
    error. available scores each rostered player's chance of playing, by log loss. started scores
    each rostered player's chance of starting, by the square of how far it was from whether he did.
    five scores each team's projected five, by how many of them didn't start. entered scores each
    available player's chance of entering, by log loss. points, rebounds, assists, threes, steals,
    blocks and turnovers score the baseline's box score lines together, by absolute error.

    --draw scores one draw of a chance in place of the baseline, by log loss with each player given
    his own rates, as `swish backtest draws` scores it: who ended the chance, turnover, zone, foul,
    make, through a foul, free-throw, assist, block or rebound, and of the five on defense stealer,
    fouler, turnover-against, foul-against, zone-against and make-against. length and transition
    score a team's tendencies as `swish backtest tendencies` does, and crashing its rebounding
    beyond its players as `swish backtest crashing` does. team-shooting-fouls and team-other-fouls
    score its fouls beyond its defenders as `swish backtest team-fouls` does, sizes the two fives'
    rebounding size as `swish backtest sizes` does, and lineup-pace what the five on offense adds
    to a chance's length as `swish backtest lineup-pace` does, by squared error. It is for the
    features the draw is scored from, and --by is then left aside.

    Nothing is changed: a better setting goes into config/features.toml by hand. It reads the working
    copy of the database, so run `swish db copy` first. The season held back is always refused, since
    it is never used to tune.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    run = _run(run if run is not None else AFTERNOON if draw is None else PRE_TIP)
    if draw is not None:
        _tune_by_draw(runtime, feature_id, start, end, run, draw, _grid(half_life, k, tuned))
        return
    if by not in (*GAME_TARGETS, MINUTES, AVAILABLE, STARTED, ENTERED, FIVE, *STAT_TARGETS):
        raise BacktestError(
            f"The settings are listed by {MARGIN} or by {TOTAL}, by {MINUTES}, by {AVAILABLE}, by "
            f"{STARTED}, by {FIVE}, by {ENTERED} or by a box score statistic such as {STAT_TARGETS[0]}, "
            f"not by {by}."
        )
    # What is projected under each setting, the targets scored, the loss, and how the scores are shown.
    project, targets, loss, places, scored = {
        MINUTES: (baseline_minutes, (MINUTES,), absolute_error, 3, "The baseline's mean absolute error"),
        AVAILABLE: (chance_of_playing, (AVAILABLE,), log_loss, 4, "The chance of playing's log loss"),
        ENTERED: (chance_of_entering, (ENTERED,), log_loss, 4, "The chance of entering's log loss"),
        STARTED: (
            projected_five,
            (STARTED,),
            squared_error,
            4,
            "The chance of starting's mean squared error",
        ),
        FIVE: (projected_five, (FIVE,), absolute_error, 3, "The starters wrong in a team's projected five"),
        **dict.fromkeys(
            STAT_TARGETS,
            (baseline_lines, STAT_TARGETS, absolute_error, 3, "The baseline's mean absolute error"),
        ),
    }.get(by, (baseline, GAME_TARGETS, absolute_error, 3, "The baseline's mean absolute error"))
    settings = settings_to_try(runtime.settings.features, feature_id, _grid(half_life, k, tuned))
    with read_copy(runtime.paths) as db:
        projectors = [project(setting.registry) for setting in settings]
        # The projected five are scored as one row for each team, made of the rows for its players.
        walked = walk_each(db, start, end, run, projectors, (STARTED,) if by == FIVE else targets)
    if not walked[0].games:
        raise BacktestError(f"No finished regular season game from {start} to {end} is in the database.")
    typer.echo(
        f"Tried {len(settings):,} settings of {feature_id} over {start} to {end} at the "
        f"{run.replace('_', '-')} cutoff: {walked[0].games:,} games on {walked[0].dates:,} dates."
    )
    rows = [
        {
            target: fives(one.of(STARTED), one.unscored) if target == FIVE else one.of(target)
            for target in targets
        }
        for one in walked
    ]
    errors = [{target: mean(one[target], loss) for target in targets} for one in rows]
    if any(error is None for scores in errors for error in scores.values()):
        raise BacktestError("Nothing was projected under one of the settings, so there is no error to list.")
    order = sorted(range(len(settings)), key=lambda place: (errors[place][by], place))
    names = [name for name, _ in settings[0].numbers]
    typer.echo(f"{scored} under each, the best on the {by} first:")
    typer.echo("  " + "".join(f"{name:>18}" for name in [*names, *targets]))
    for place in order:
        numbers = "".join(f"{_shown(value):>18}" for _, value in settings[place].numbers)
        scores = "".join(f"{errors[place][target]:>18.{places}f}" for target in targets)
        typer.echo("  " + numbers + scores + ("   the registry's" if settings[place].is_registered else ""))
    [registered] = [place for place, setting in enumerate(settings) if setting.is_registered]
    for target in targets:
        best = min(range(len(settings)), key=lambda place: (errors[place][target], place))
        if best == registered:
            typer.echo(f"{target.capitalize()}: the registry's setting is the best.")
            continue
        compared = compare_by_date(rows[best][target], rows[registered][target], loss)
        typer.echo(f"{target.capitalize()}: the best is {_named(settings[best])}.")
        typer.echo(_compared("it", "the registry's", compared, places))
    if len(settings) > 2:
        typer.echo(
            f"The best of {len(settings):,} settings looks better than it is. Change the registry only for "
            "one that is better in nearly every resample and whose neighbours in the list agree with it."
        )


@app.command("swings")
def swings_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the player's night: are a player's nights as far apart as the ranges say?

    This is the first part of step 2.6b of the possession model. For each finished regular season
    game from --from to --to, the players' own rates and the game-to-game swing (C13) are built
    from what was known at the run's cutoff, and the game's own chances are then read.

    Two counts are scored: the chances a player ended, given the fives he was on the floor with,
    and the shots he made, given his attempts from each zone. Each is set against four widths,
    each adding to the one before: chance alone, the uncertainty of his rate, the league's swing,
    and his own swing in place of the league's.

    For each width: the squared miss over the one expected, which is 1 for the right width and
    above 1 for a range too narrow, and how often the middle 50 and 80 percent of the range held
    the count. Then the log loss with the league's swing against none, and with his own against
    the league's, with the dates resampled.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = swings_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        swung = walk_swings(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored the players' nights of {swung.games:,} games on {swung.dates:,} dates, {start} to {end}, "
        f"each as known at the {swung.run} run."
    )
    words = {CHANCES_ENDED: "Chances ended", SHOTS_MADE: "Shots made"}
    for count, shown in words.items():
        widths = swung.widths[count]
        nights = next(iter(widths.values())).nights
        if not nights:
            continue
        typer.echo(
            f"{shown}, over {nights:,} player-games. The squared miss over the one expected, which is 1 "
            "for the right width, and how often the middle of the range held the count:"
        )
        ranges = "".join(f"{f'{share:.0%}':>9}" for share in SWING_RANGES)
        typer.echo(f"  {'':<30}{'ratio':>8}{ranges}")
        for place, (width, cell) in enumerate(widths.items()):
            held = "".join(
                f"{cell.held[at] / cell.ranged:>9.1%}" if cell.ranged else f"{'':>9}"
                for at in range(len(SWING_RANGES))
            )
            name = width if not place else f"and {width}"
            typer.echo(f"  {name:<30}{cell.ratio / cell.nights:>8.3f}{held}")
        for new, old in SWING_COMPARISONS:
            compared = swung.draws[count][new, old].compared()
            if compared is None:
                continue
            typer.echo(
                f"Log loss with {new} against {old}, over {compared.rows:,} player-games. Lower is "
                f"better: {compared.old:.4f} without it, {compared.new:.4f} with it: "
                f"{compared.difference:+.4f} ({compared.low:+.4f} to {compared.high:+.4f} in 90% of "
                f"resamples of the dates). Better in {compared.wins:.1%} of them."
            )
    typer.echo(
        f"{swung.without_rates:,} games had no rate or no swing yet and {swung.without_chances:,} no "
        "chance loaded."
    )


@app.command("creation")
def creation_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score creation: does the passing around a player move his turnovers and his assisted makes?

    This is part of step 2.5 of the possession model. For each finished regular season game from
    --from to --to, the players' own rates, the shares beside the shooter, the defenders' steals,
    the usage load (F1) and creation (F3) are built from what was known at the run's cutoff, and
    the game's own chances are then read.

    Two things are scored, by log loss: whether a chance a player ended was a turnover, from his
    own rate with the five defenders and the usage load in, and whether a shot he made was
    assisted, from his own share for the zone. Each is then scored with creation in as well. It
    is kept only where it lowers the log loss. The same scores are given once more for the fives
    that had seldom played together.

    Under each is how often the thing was expected and how often it happened, by how far the
    passing around the player was from what he usually has.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = creation_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        scored = walk_creation(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored creation on the chances of {scored.games:,} games on {scored.dates:,} dates, {start} to "
        f"{end}, each as known at the {scored.run} run."
    )
    if scored.sloped:
        typer.echo(
            f"The slopes the possession model used, averaged over {scored.sloped:,} games: what is added "
            "to the log odds for each 1 the passing around the player is above his usual."
        )
        for place, outcome in enumerate(CREATION_WORDS):
            typer.echo(f"  {CREATION_WORDS[outcome]:<54}{scored.slopes[place] / scored.sloped:>+10.3f}")
    heading = f"{'rows':>10}{'without':>10}{'with it':>10}{'happened':>10}"
    for outcome, words in CREATION_WORDS.items():
        compared = scored.draws[outcome].compared()
        if compared is None:
            continue
        typer.echo(
            f"Whether it was {words}, over {compared.rows:,} of them. Log loss, lower is better, "
            f"{compared.old:.5f} without creation:"
        )
        typer.echo(_with_the_five("creation", compared))
        new = scored.seldom[outcome].compared()
        if new is not None:
            typer.echo(
                f" on the fives with fewer than {NEW_TOGETHER} earlier chances together, over {new.rows:,} "
                f"of them, {new.old:.5f} without creation:"
            )
            typer.echo(_with_the_five("creation", new))
        typer.echo(" by how far the passing around the player was from his usual:")
        typer.echo(f"  {'':<24}{heading}")
        for name in far_bands():
            typer.echo(_expected(name, scored.by[outcome][name], 24))
    typer.echo(
        f"{scored.without_rates:,} games had no rate for the offense and {scored.without_chances:,} no "
        f"chance loaded. {scored.unplaced:,} chances were left out for who was on the floor."
    )


# What each slope of rebounding size is for, in the order of swish.features.sizes.SIZED.
_SIZE_WORDS = (
    "for each 1 the log of the offense's combined strength is above usual",
    "for each 1 the log of the defense's combined strength is above usual",
    "for each inch the offense's five is taller than the defense's",
)


@app.command("sizes")
def sizes_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score rebounding size: do the two fives' combined rebounding and height move a rebound?

    This is part of step 2.5 of the possession model. For each finished regular season game from
    --from to --to, the players' rebounding shares (C10, D6) and rebounding size (F5) are built
    from what was known at the run's cutoff. The game's own rebounded misses are then set against
    them twice: with the ten players' shares alone, and with what the two fives' sizes add to
    them. What is scored is whether each rebounded miss went to the offense, by log loss, over
    every miss and once more over the fives on offense with fewer than 50 earlier chances
    together, which is the design's test for this step. The feature is kept where it is better in
    95 percent of resamples of the game dates.

    A table sets what was expected against what happened, by how far the sizes were expected to
    move the offense's share. A miss with other than five listed on a side is left out, with
    heaves and garbage time.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = sizes_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        scored = walk_sizes(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored rebounding size in {scored.games:,} games on {scored.dates:,} dates, {start} to {end}, "
        f"each game as known at the {scored.run} run."
    )
    if scored.sloped:
        typer.echo(
            f"The slopes the possession model used, averaged over {scored.sloped:,} games: what is added "
            "to the log odds that a rebounded miss goes to the offense."
        )
        for place, words in enumerate(_SIZE_WORDS):
            typer.echo(f"  {words:<64}{scored.slopes[place] / scored.sloped:>+10.3f}")
    compared = scored.draw.compared()
    if compared is None:
        typer.echo("Nothing to score.")
    else:
        typer.echo(
            f"Whether each rebounded miss went to the offense, over {compared.rows:,} of them. Log loss, "
            f"lower is better, {compared.old:.5f} with the ten players' shares alone:"
        )
        typer.echo(_with_the_five("the sizes", compared))
        new = scored.seldom.compared()
        if new is not None:
            typer.echo(
                f" on the fives with fewer than {NEW_TOGETHER} earlier chances together, over {new.rows:,} "
                f"of them, {new.old:.5f} with the players' shares alone:"
            )
            typer.echo(_with_the_five("the sizes", new))
        typer.echo(
            "The offense's share of the rebounds expected under each and what happened, by how far the "
            "sizes were expected to move it:"
        )
        typer.echo(f"  {'':<26}{'rows':>10}{'players':>10}{'sizes':>10}{'happened':>10}")
        for place in range(len(SIZE_BANDS) + 1):
            words = _apart(SIZE_BANDS, place, "points", "below", "above", 100.0)
            typer.echo(_against(words, scored.by[place], ".1%"))
    typer.echo(
        f"{scored.without_numbers:,} games had no league number to start from and "
        f"{scored.without_rebounds:,} had no rebounded miss loaded."
    )


@app.command("lineup-pace")
def lineup_pace_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score lineup pace: does the five on offense play faster or slower than its team does?

    This is part of step 2.3 of the possession model. For each finished regular season game from
    --from to --to, the teams' pace (E1) and lineup pace (F8) are built from what was known at
    the run's cutoff. The game's own first chances are then set against them twice, by the five
    on offense: with the two teams' pace alone, and with what the five adds to it. What is scored
    is how many seconds each first chance took, by squared error, over every first chance and
    once more over the fives with fewer than 50 earlier chances together. The feature is kept
    where it is better in 95 percent of resamples of the game dates.

    A table sets the seconds expected against what they were, by how many the five was expected
    to add. A chance with other than five listed on offense is left out.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = lineup_pace_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        scored = walk_lineup_pace(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored lineup pace in {scored.games:,} games on {scored.dates:,} dates, {start} to {end}, each "
        f"game as known at the {scored.run} run."
    )
    compared = scored.draw.compared()
    if compared is None:
        typer.echo("Nothing to score.")
    else:
        typer.echo(
            f"How many seconds each first chance took, over {compared.rows:,} of them. Squared error, "
            f"lower is better, {compared.old:.5f} with the two teams' pace alone:"
        )
        typer.echo(_with_the_five("the five", compared))
        new = scored.seldom.compared()
        if new is not None:
            typer.echo(
                f" on the fives with fewer than {NEW_TOGETHER} earlier chances together, over {new.rows:,} "
                f"of them, {new.old:.5f} with the teams' pace alone:"
            )
            typer.echo(_with_the_five("the five", new))
        typer.echo(
            "The seconds expected under each and what a first chance took, by how many the five was "
            "expected to add:"
        )
        typer.echo(f"  {'':<26}{'rows':>10}{'teams':>10}{'the five':>10}{'took':>10}")
        for place in range(len(LINEUP_PACE_BANDS) + 1):
            words = _apart(LINEUP_PACE_BANDS, place, "seconds", "faster", "slower")
            typer.echo(_against(words, scored.by[place], ".2f"))
    typer.echo(
        f"{scored.without_numbers:,} games had no league number to start from and "
        f"{scored.without_chances:,} had no first chance loaded."
    )


@app.command("handling")
def handling_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score ball handling: does a five short of its usual touches lean on its ball handlers?

    This is part of step 2.5 of the possession model. For each finished regular season game from
    --from to --to, the rates of a chance and ball handling (C11) are built from what was known
    at the run's cutoff. The chances the players ended in the game are then set against them
    twice, by the five on offense: with the five's usage strengths alone, and with the lean
    toward its ball handlers. What is scored is which of the five ended each chance, by log loss,
    over every chance and once more over the fives with fewer than 50 earlier chances together.
    The feature is kept where it is better in 95 percent of resamples of the game dates.

    A table sets the share of a five's chances each player was expected to end against the share
    he ended, by how far his share was expected to move. A chance charged to the team is left
    out, with heaves and garbage time.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = handling_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        scored = walk_handling(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored ball handling in {scored.games:,} games on {scored.dates:,} dates, {start} to {end}, "
        f"each game as known at the {scored.run} run."
    )
    if scored.sloped:
        typer.echo(
            f"The slope the chances lean by was {scored.slope / scored.sloped:+.4f} on average over the "
            f"{scored.sloped:,} games that had one."
        )
    compared = scored.draw.compared()
    if compared is None:
        typer.echo("Nothing to score.")
    else:
        typer.echo(
            f"Which of the five ended each chance, over {compared.rows:,} of them. Log loss, lower is "
            f"better, {compared.old:.5f} with the five's usage strengths alone:"
        )
        typer.echo(_with_the_five("the lean", compared))
        new = scored.seldom.compared()
        if new is not None:
            typer.echo(
                f" on the fives with fewer than {NEW_TOGETHER} earlier chances together, over {new.rows:,} "
                f"of them, {new.old:.5f} with the strengths alone:"
            )
            typer.echo(_with_the_five("the lean", new))
        typer.echo(
            "The share of a five's chances a player was expected to end under each and the share he "
            "ended, by how far his share was expected to move, a row a player in a chance:"
        )
        typer.echo(f"  {'':<26}{'rows':>10}{'alone':>10}{'leaned':>10}{'ended':>10}")
        for place in range(len(HANDLING_BANDS) + 1):
            words = _apart(HANDLING_BANDS, place, "points", "below", "above", 100.0)
            typer.echo(_against(words, scored.by[place], ".1%"))
    typer.echo(
        f"{scored.without_numbers:,} games had no rate to start from and "
        f"{scored.without_chances:,} had no chance loaded."
    )


@app.command("role-priors")
def role_priors_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the role prior: should a player with little behind him start from his role's rates?

    Ten of the rates of a chance have a switch, role_prior: the shot mix, turnovers, shooting
    fouls drawn, the assisted share, assists, both rebounding shares, blocks, steals and shooting
    fouls committed. With it on, the oldest layer of a player's rate is pulled toward what the
    guards, the wings and the bigs do, by how far he is each, in place of the league's rate.

    This walks the finished regular season games from --from to --to once and scores every draw
    of a chance twice, with the switch off in all ten and with it on in all ten, each player
    given his own rates as known at the run's cutoff. For each draw it prints the log loss
    without and with, the difference with the dates resampled, and in how many of the seasons it
    was better with it on. Most chances are ended by players with a season behind them, whom the
    switch hardly moves, so a small gain is the most there is to see.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    features = runtime.settings.features
    registries = [registry_of(with_role_priors(features, on)) for on in (False, True)]
    with read_copy(runtime.paths) as db:
        without, with_them = walk_draws_each(db, start, end, _run(run), registries, holdout=holdout)
    typer.echo(
        f"Scored the draws of {without.games:,} games on {without.dates:,} dates, {start} to {end}, each "
        f"as known at the {without.run} run, with the role prior off and on in {', '.join(ROLE_PRIORS)}."
    )
    typer.echo("Log loss with each player given his own rates. Lower is better:")
    for draw in (*DRAWS, *DEFENDED):
        new, old = with_them.draws[draw].players, without.draws[draw].players
        compared = compare_sums(new, old, with_them.draws[draw].rows)
        if compared is None:
            continue
        better, seasons = _seasons_lower(new, old)
        typer.echo(
            f"  {draw}, over {compared.rows:,}: {compared.old:.5f} without, {compared.new:.5f} with: "
            f"{compared.difference:+.5f} ({compared.low:+.5f} to {compared.high:+.5f} in 90% of resamples "
            f"of the dates). Better in {compared.wins:.1%} of them, and in {better} of {seasons} seasons."
        )
    typer.echo(
        f"{without.without_rates:,} games had no rate yet, {without.without_shares:,} no share and "
        f"{without.without_defense:,} no defender's rate."
    )


@app.command("rim-protection")
def rim_protection_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score rim protection (F4): does a second rim protector help less than the first?

    The five defenders' effects at the rim (D1 on whether a two is at the rim, D2 on whether a
    shot there goes in) are fitted as adding up. With diminishing returns the strongest protector
    of a five counts in full and each other one by a weight below 1, D1's and D2's rest_weight.

    This walks the finished regular season games from --from to --to once, each player given his
    own rates as known at the run's cutoff, and scores the shot zone and the make at the rim
    against the five with each rest weight of 1, 0.75, 0.5, 0.25 and 0. For each it prints the
    log loss against the effects added up, which is 1, and the difference with the dates
    resampled. A weight is kept only where it lowers the log loss in 95% of resamples; the best of
    each draw is D1's and D2's rest_weight.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = registry_of(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        every = walk_draws_each(
            db,
            start,
            end,
            _run(run),
            [registry],
            holdout=holdout,
            defenses=[with_rest(rest) for rest in RESTS],
        )
    added, *others = every
    typer.echo(
        f"Scored the five on defense in {added.games:,} games on {added.dates:,} dates, {start} to {end}, "
        f"each as known at the {added.run} run, with each rim protector after the strongest counted "
        f"{', '.join(f'{rest:g}' for rest in RESTS[:-1])} and {RESTS[-1]:g} times."
    )
    typer.echo("Log loss with the five in, against their effects added up (1). Lower is better:")
    for draw, read_by in ((ZONE_AGAINST, "D1"), (MAKE_AGAINST, "D2")):
        rows = added.draws[draw].rows
        typer.echo(f"  {draw}, over {sum(rows.values()):,}, {read_by}'s rest_weight:")
        for rest, changed in zip(RESTS[1:], others, strict=True):
            compared = compare_sums(changed.draws[draw].players, added.draws[draw].players, rows)
            if compared is None:
                continue
            typer.echo(
                f"    {rest:<5g} {compared.new:.5f} against {compared.old:.5f}: {compared.difference:+.5f} "
                f"({compared.low:+.5f} to {compared.high:+.5f} in 90% of resamples of the dates). "
                f"Better in {compared.wins:.1%} of them."
            )
    typer.echo(f"{added.without_defense:,} games had no defender's rate.")


def _with_the_five(version: str, compared: Compared) -> str:
    """One line of a score with a part of the five on offense in, against the score without."""
    return (
        f"  with {version}: {compared.new:.5f}: {compared.difference:+.5f} ({compared.low:+.5f} to "
        f"{compared.high:+.5f} in 90% of resamples of the dates). Better in {compared.wins:.1%} of them."
    )


_EVERY = typer.Option(help="Score every this-many-th game, for a quicker look.")
_WORKERS = typer.Option(help="How many processes walk the dates side by side, each a stretch of its own.")


def _numbers(asked: str, name: str) -> list[float]:
    """The values an option lists, separated by commas."""
    try:
        values = [float(one) for one in asked.split(",") if one.strip()]
    except ValueError:
        values = []
    if not values or min(values) <= 0:
        raise BacktestError(f"{name} takes numbers above 0 separated by commas, and {asked!r} was given.")
    return values


def _flowed_stretch(
    walk: Callable[..., Flowed], paths: Paths, first: date, last: date, run: str, settings: object,
    every: int, holdout: bool,
) -> Flowed:  # fmt: skip
    """One stretch of the dates walked by a walk of stage 3's draws, in a process of its own."""
    with read_copy(paths) as db:
        return walk(db, first, last, run, settings, every=every, holdout=holdout)


def _flowed(
    walk: Callable[..., Flowed], runtime: Runtime, first: date, last: date, run: str, settings: object,
    every: int, workers: int, holdout: bool, what: str,
) -> Flowed:  # fmt: skip
    """The dates walked by a walk of stage 3's draws, in ``workers`` processes, with a line that says
    ``what`` was scored."""
    if every < 1 or workers < 1:
        raise BacktestError("--every and --workers are 1 or more.")
    began = time.perf_counter()
    if workers == 1:
        flowed = _flowed_stretch(walk, runtime.paths, first, last, run, settings, every, holdout)
    else:
        with read_copy(runtime.paths) as db:
            pieces = pieces_of(db, first, last, workers, every, holdout=holdout)
        parts: dict[int, Flowed] = {}
        with ProcessPoolExecutor(max_workers=min(workers, len(pieces))) as pool:
            running = {
                pool.submit(
                    _flowed_stretch, walk, runtime.paths, *piece, run, settings, every, holdout
                ): at
                for at, piece in enumerate(pieces)
            }  # fmt: skip
            for done, part in enumerate(as_completed(running), start=1):
                parts[running[part]] = part.result()
                typer.echo(f"  {done} of {len(pieces)} pieces walked")
        flowed = Flowed(run)
        for _, walked in sorted(parts.items()):
            flowed.add(walked)
    typer.echo(
        f"Scored {what} in {flowed.games:,} games on {flowed.dates:,} dates, {first} to {last}, each game as "
        f"known at the {flowed.run} run, in {(time.perf_counter() - began) / 60:.1f} minutes."
    )
    return flowed


def _show_flowed(
    flowed: Flowed, scores: Sequence[str], own: Mapping[str, float], *, errors: Mapping[str, str],
    before: Mapping[str, str], alone: str = "it in", named: Mapping[str, str] | None = None,
) -> None:  # fmt: skip
    """The scores of a walk of stage 3's draws, each under every value of its part's number and by the
    season, and then what was expected and what happened. ``own`` has the registry's own value of
    each score's number, ``errors`` what the scores that aren't a log loss are, ``before`` what each is
    set against where that isn't stage 2, ``alone`` names a score with no value of a number, and
    ``named`` is what a score's number is called where that isn't k."""
    seasons = sorted(set(flowed.seasons.values()))
    for scored in scores:
        values = sorted(
            (value for name, value in flowed.draws if name == scored),
            key=lambda one: -1.0 if one is None else one,
        )
        found = [(value, flowed.draws[scored, value].compared()) for value in values]
        shown = [(value, compared) for value, compared in found if compared is not None]
        if not shown:
            continue
        typer.echo("")
        first_one = shown[0][1]
        typer.echo(
            f"{scored[0].upper()}{scored[1:]}, over {first_one.rows:,} rows. "
            f"{errors.get(scored, 'Log loss')}, lower is better, {first_one.old:.5f} "
            f"{before.get(scored, 'at stage 2')}:"
        )
        number = (named or {}).get(scored, "k")
        for value, compared in shown:
            words = (
                alone if value is None else f"{number} {value:g}" + ("*" if value == own.get(scored) else "")
            )
            typer.echo(_with_the_five(words, compared))
            by_season = []
            for season in seasons:
                one_season = flowed.of_season(scored, value, season).compared()
                if one_season is not None:
                    by_season.append(f"{season}-{(season + 1) % 100:02d} {one_season.difference:+.5f}")
            if len(by_season) > 1:
                typer.echo(f"    by season: {', '.join(by_season)}")
            its_own = own.get(scored)
            if value not in (None, its_own) and (scored, its_own) in flowed.draws:
                mine, its = flowed.draws[scored, value], flowed.draws[scored, its_own]
                beside = compare_sums(mine.players, its.players, mine.rows)
                if beside is not None:
                    typer.echo(
                        f"    against {number} {its_own:g}: {beside.difference:+.5f} ({beside.low:+.5f} to "
                        f"{beside.high:+.5f}), better in {beside.wins:.1%}"
                    )
    typer.echo("")
    typer.echo("What was expected and what happened, for each row, under the registry's own numbers:")
    typer.echo(f"  {'':<58}{'rows':>10}{'without':>10}{'with it':>10}{'happened':>10}")
    for (scored, words), one in sorted(flowed.by.items()):
        if one.rows:
            typer.echo(
                f"  {scored + ', ' + words:<58}{one.rows:>10,}{one.league / one.rows:>10.3f}"
                f"{one.players / one.rows:>10.3f}{one.happened / one.rows:>10.3f}"
            )
    if flowed.slopes:
        typer.echo("")
        typer.echo("The slopes, on average over each season's games, under the registry's own numbers:")
        typer.echo(
            f"  {'':<40}" + "".join(f"{season}-{(season + 1) % 100:02d}".rjust(10) for season in seasons)
        )
        for name in sorted({name for name, _ in flowed.slopes}):
            each = (flowed.slopes.get((name, season)) for season in seasons)
            typer.echo(
                f"  {name:<40}"
                + "".join(f"{one[0] / one[1]:>+10.4f}" if one else f"{'none':>10}" for one in each)
            )
    typer.echo("")
    typer.echo(
        f"{flowed.without_numbers:,} games had no numbers to start from and {flowed.without_chances:,} had "
        f"no chance loaded. {flowed.short_handed:,} chances had other than five listed on a side, or were "
        "ended by a player who wasn't among them, and are left out."
    )


@app.command("flow")
def flow_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
    every: Annotated[int, _EVERY] = 1,
    workers: Annotated[int, _WORKERS] = 1,
    start_ks: Annotated[
        str, typer.Option("--start-k", help="H6's start_k to try, separated by commas.")
    ] = "1,3,5,10",
    shift_ks: Annotated[
        str, typer.Option("--shift-k", help="H6's shift_k to try, separated by commas.")
    ] = "50,100,300",
    second_ks: Annotated[
        str, typer.Option("--second-k", help="E8's k to try, separated by commas.")
    ] = "200,500,1000,2000",
) -> None:
    """Score how a possession flows: the start, the shot clock, second chances and the end of a period.

    This is step 3.1 of the possession model, whose three features stage 3 draws a chance with. For
    each finished regular season game from --from to --to, everything stage 2's draws read and the
    three features are built from what was known at the run's cutoff, and the game's own chances are
    set against them twice: as stage 2 has them, and with one part of the step in.

    The five parts are the seconds a chance takes by how it began and the two teams (H6), by absolute
    error; whether a possession won in play is in transition, by how it was won (H6); what the start
    and the band of the shot clock do to a turnover, the zone, the make and the assist (H6); what the
    two teams add after an offensive rebound (E8); and whether the horn ends a chance that began with
    less than a shot clock left (H7). The last four are by log loss. A part is kept where it is
    better in 95 percent of resamples of the game dates and in at least two seasons of three.

    A part with a number to tune is scored under each value of --start-k, --shift-k and --second-k,
    one part at a time, with the registry's own marked by a star. Each other value is set against the
    registry's own, as a larger one is taken where the two can't be told apart. What an offensive
    rebound does to the zone and to the make are each scored whole, and the two together as the
    registry's make_weight has the simulator use them. Tables then set how often each
    thing was expected against how often it happened, under the registry's own numbers.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    settings = flow_settings(
        runtime.settings.features,
        _numbers(start_ks, "--start-k"),
        _numbers(shift_ks, "--shift-k"),
        _numbers(second_ks, "--second-k"),
    )
    flowed = _flowed(
        walk_flow, runtime, start, end, _run(run), settings, every, workers, holdout,
        "how a possession flows",
    )  # fmt: skip
    own = {scored: settings.own[part] for scored, part in FLOW_PART_OF.items() if part in settings.own}
    _show_flowed(
        flowed, FLOW_SCORED, own, errors={FLOW_PACE: "Absolute error in seconds"}, before={},
    )  # fmt: skip


@app.command("penalty")
def penalty_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
    every: Annotated[int, _EVERY] = 1,
    workers: Annotated[int, _WORKERS] = 1,
    ks: Annotated[str, typer.Option("--k", help="H3's k to try, separated by commas.")] = "200,500,1000",
) -> None:
    """Score the penalty: how a defense fouls, and what its fouls give, by its fouls in the quarter.

    This is step 3.2 of the possession model. For each finished regular season game from --from to
    --to, what stage 2 draws a foul not on a shot from and the penalty (H3) are built from what was
    known at the run's cutoff, and the game's own chances are set against them twice: as stage 2 has
    them, the same however many fouls the defense has, and by its standing toward the penalty.

    The step is judged by what each chance's foul not on a shot was, none, one it went on after or one
    that ended it at the line, by log loss, and by the free throws those gave each team in each quarter,
    by absolute error. The two parts of the first are scored too, and so is what the clock adds to the
    shooting fouls and to the others: a defense fouls less as a game begins. It is kept where it is
    better in 95 percent of resamples of the game dates and in at least two seasons of three.

    H3 is scored under each value of --k, with the registry's own marked by a star. A table then sets how
    often each thing was expected against how often it happened, by the standing and the quarter.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    settings = penalty_settings(runtime.settings.features, _numbers(ks, "--k"))
    flowed = _flowed(
        walk_penalty, runtime, start, end, _run(run), settings, every, workers, holdout, "the penalty"
    )
    own = dict.fromkeys(PENALTY_SCORED, settings.own)
    _show_flowed(
        flowed, PENALTY_SCORED, own, errors={PENALTY_SHOTS: "Absolute error in free throws"},
        before={PENALTY_BY_CLOCK: "by the standing alone"},
    )  # fmt: skip


@app.command("late-game")
def late_game_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
    every: Annotated[int, _EVERY] = 1,
    workers: Annotated[int, _WORKERS] = 1,
    ks: Annotated[str, typer.Option("--k", help="E7's k to try, separated by commas.")] = "3,5,10,20",
) -> None:
    """Score the late game: fouls on purpose, the pace of the last five minutes and two-for-ones.

    This is step 3.3 of the possession model. For each finished regular season game from --from to
    --to, the late game (E7) and what it is drawn on top of are built from what was known at the run's
    cutoff, and the game's own chances are set against them with it and without.

    The parts are the fouls of a game's last two minutes, by log loss against the penalty's (H3); the
    seconds a first chance of its last five minutes takes, and one of each quarter before then, by
    absolute error against the usual at the two teams' pace (H6); whether a possession with 28 to 48
    seconds left in an earlier quarter goes for two, by log loss against the usual lengths; and how a
    game's last chances end by the margin, by log loss against the end of a period (H7) whatever the
    margin. Each is scored with the league's table alone. The fouls, the last five minutes and the
    two-for-ones are scored with each team's own ratio too, under each value of --k, the registry's own
    marked by a star, and the ratio is then set against the table alone. A part is kept where it is
    better in 95 percent of resamples of the game dates and in at least two seasons of three.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    settings = late_settings(runtime.settings.features, _numbers(ks, "--k"))
    flowed = _flowed(
        walk_late_game, runtime, start, end, _run(run), settings, every, workers, holdout, "the late game"
    )
    seconds = "Absolute error in seconds"
    _show_flowed(
        flowed, LATE_SCORED, dict.fromkeys(LATE_SCORED, settings.own),
        errors={LATE_PACE: seconds, LATE_REST: seconds, LATE_COACHED[LATE_PACE]: seconds},
        before={
            **dict.fromkeys(LATE_SCORED, "without it"),
            **dict.fromkeys(LATE_COACHED.values(), "with the league's table alone"),
        },
        alone="the league's table alone",
    )  # fmt: skip


@app.command("matchups")
def matchups_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
    every: Annotated[int, _EVERY] = 1,
    workers: Annotated[int, _WORKERS] = 1,
    meeting_ks: Annotated[
        str, typer.Option("--meeting-k", help="D8's meeting_k to try, separated by commas.")
    ] = "200,500,1000",
    shares_ks: Annotated[
        str, typer.Option("--shares-k", help="D8's k to try, separated by commas.")
    ] = "30,100,300",
    size_ks: Annotated[
        str, typer.Option("--size-k", help="F6's k to try, separated by commas.")
    ] = "1000,10000,30000",
) -> None:
    """Score two candidates: who guards whom (D8), and the size mismatch it makes (F6).

    This is part of step 3.4 of the possession model. For each finished regular season game from
    --from to --to, everything stage 2's draws read and the two candidates are built from what was
    known at the run's cutoff, and the game's own chances are set against them twice: as stage 2 has
    them, where each of the five defenders counts alike, and with a candidate in, all by log loss.

    D8 is scored first on who guarded each player, from the matchup box score, against any of the five
    alike, under each value of --meeting-k and --shares-k. Then on what the defenders do, with a
    quarter, half, 0.6 and all of their effect put on the player each guards: the turnover and who stole
    it (D4), the shooting foul and who was charged (D7), the three (D5), and, by themselves, the two at
    the rim (D1) and the make there (D2). F6 is scored on the zone and the make of an attempt under each
    value of --size-k. The registry's own values are marked by a star.

    A candidate is kept only where it is better in 99 percent of resamples of the game dates, in at
    least two seasons of three, and with the sign its purpose says.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    settings = matchup_settings(
        runtime.settings.features,
        _numbers(meeting_ks, "--meeting-k"),
        _numbers(shares_ks, "--shares-k"),
        _numbers(size_ks, "--size-k"),
    )
    flowed = _flowed(
        walk_matchups, runtime, start, end, _run(run), settings, every, workers, holdout,
        "who guards whom and the size mismatch",
    )  # fmt: skip
    _show_flowed(
        flowed, MATCHUP_SCORED, settings.own, errors={},
        before=dict.fromkeys((MATCHUP_WHO, MATCHUP_WHO_SHARES), "with any of the five alike"),
        named={MATCHUP_WHO: "meeting_k", **dict.fromkeys(LEANING, "a lean of")},
    )  # fmt: skip


@app.command("familiarity")
def familiarity_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
    every: Annotated[int, _EVERY] = 1,
    workers: Annotated[int, _WORKERS] = 1,
    ks: Annotated[str, typer.Option("--k", help="F7's k to try, separated by commas.")] = "1000,30000,100000",
) -> None:
    """Score a candidate: how long the five on offense have played together (F7).

    This is part of step 3.4 of the possession model. For each finished regular season game from
    --from to --to, everything stage 2's draws read and the candidate are built from what was known at
    the run's cutoff, and the game's own chances are set against them twice, by log loss: as stage 2 has
    them, and with what the five's possessions together add to a turnover, a three, a two at the rim
    and the makes. It is judged on the fives that had played fewer than 50 possessions together this
    season, which are scored first, and then every five is.

    F7 is scored under each value of --k, with the registry's own marked by a star. A candidate is kept
    only where it is better in 99 percent of resamples of the game dates, in at least two seasons of
    three, and with the sign its purpose says: the slopes are listed last.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    settings = familiar_settings(runtime.settings.features, _numbers(ks, "--k"))
    flowed = _flowed(
        walk_familiarity, runtime, start, end, _run(run), settings, every, workers, holdout, "familiarity"
    )
    _show_flowed(flowed, FAMILIAR_SCORED, dict.fromkeys(FAMILIAR_SCORED, settings.own), errors={}, before={})


@app.command("market-reference")
def market_reference_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score each version of the closing market probability against what happened.

    This is the pricer's build step P5. For each finished regular season game from --from to --to
    with a closing snapshot of game lines taken within 10 minutes of the start, the books' closing
    prices are read again four ways: the vig taken off in proportion or by the power method, with
    the sharp book (Pinnacle) counted once or twice in the median across books. Each way's chance of
    the home team on the moneyline and the spread, and of the over on the total, is scored by log
    loss against what happened, pushes left out, and each set against the one the pricer starts
    from, in proportion with the sharp book once, with the dates resampled. The moneylines are then
    shown by the favorite's chance, where the two methods differ most. Spreads and totals are read in
    proportion only. The best becomes the reference in config/pricer.toml: vig_method of
    [game_lines] and sharp_weight.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    with read_copy(runtime.paths) as db:
        found = walk_market_reference(db, start, end, runtime.settings.pricer, holdout=holdout)
    typer.echo(
        f"{found.games:,} finished regular season games from {start} to {end}; {found.closes:,} have a "
        "closing snapshot of game lines taken within 10 minutes of the start."
    )
    if not found.closes:
        typer.echo("Nothing to score: no closing odds of these games in the working copy.")
        return
    for line in found.report.lines():
        typer.echo(f"  {line}")
    typer.echo("")
    typer.echo("Log loss of each version against what happened, by market. Lower is better.")
    typer.echo(f"  {'':<34}" + "".join(f"{market_key:>16}" for market_key in GAME_LINES))
    for variant in VARIANTS:
        cells = []
        for market_key in GAME_LINES:
            scored = found.loss(market_key, variant)
            cells.append("--" if scored is None else f"{scored[1]:.5f} ({scored[0]:,})")
        typer.echo(f"  {variant.name:<34}" + "".join(f"{cell:>16}" for cell in cells))
    pushes = ", ".join(f"{found.pushes[key]:,} {key}" for key in GAME_LINES if found.pushes[key])
    typer.echo(f"  Pushes, left out: {pushes or 'none'}.")
    typer.echo("")
    typer.echo(
        f"Each against {VARIANTS[0].name}, on the same lines: the difference in log loss, its middle 90%\n"
        "over resamples of the dates, and the share of them in which it was lower."
    )
    for (market_key, variant, against), draw in sorted(
        found.draws.items(), key=lambda item: (GAME_LINES.index(item[0][0]), VARIANTS.index(item[0][1]))
    ):
        compared = draw.compared()
        if compared is None or (variant, against) not in PAIRS:
            continue
        typer.echo(
            f"  {market_key:<8}{variant.name:<34}{compared.difference:+.5f} "
            f"({compared.low:+.5f} to {compared.high:+.5f}), lower in {compared.wins:.1%}"
        )
    shown = favorites(found)
    if shown:
        typer.echo("")
        typer.echo(
            "The moneylines by the favorite's chance in proportion, the sharp book once: how many, the\n"
            "favorite's average chance each way, how often it won, and each way's log loss."
        )
        typer.echo(
            f"  {'chance from':>12}{'games':>8}{'proportional':>14}{'power':>8}{'won':>8}"
            f"{'loss, prop.':>13}{'loss, power':>13}"
        )
        for low, games, chance, by_power, won, loss, power_loss in shown:
            typer.echo(
                f"  {low:>12.0%}{games:>8,}{chance:>14.1%}{by_power:>8.1%}{won:>8.1%}"
                f"{loss:>13.5f}{power_loss:>13.5f}"
            )


@app.command("lineups")
def lineups_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
) -> None:
    """Score the five on offense: do a player's teammates on the floor move what he does?

    This is the first part of step 2.5 of the possession model. For each finished regular season
    game from --from to --to, the players' own rates, the defenders' and the two lineup features,
    the usage load (F1) and spacing (F2), are built from what was known at the run's cutoff, and
    the game's own chances are then read.

    Five things are scored: whether an attempt in the half court was a three, whether a two was
    at the rim, whether a shot at the rim that drew no foul went in, whether one from elsewhere
    did, and whether a chance a player ended was a turnover. Each is scored from the player's own
    rate with the five defenders in, and then with the usage load in as well, with spacing in,
    and with both. An adjustment is kept only where it lowers the log loss. The same scores are
    given once more for the fives that had seldom played together, which is where a player is
    furthest from what he is used to.

    Under each is how often the thing was expected and how often it happened, by how far the five
    was from what the player usually has. An adjustment that works brings what was expected
    closer to what happened in the lines far from the usual.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    registry = lineups_registry(runtime.settings.features)
    with read_copy(runtime.paths) as db:
        scored = walk_lineups(db, start, end, _run(run), registry, holdout=holdout)
    typer.echo(
        f"Scored the five on offense on the chances of {scored.games:,} games on {scored.dates:,} dates, "
        f"{start} to {end}, each as known at the {scored.run} run."
    )
    if scored.sloped:
        typer.echo(
            f"The slopes the possession model used, averaged over {scored.sloped:,} games: what is added "
            "to the log odds for each 1 the five is above the player's usual."
        )
        typer.echo(f"  {'':<54}{USAGE_LOAD:>16}{SPACING_AROUND:>10}")
        for place, outcome in enumerate(LINEUP_OUTCOMES):
            typer.echo(
                f"  {LINEUP_WORDS[outcome]:<54}{scored.load_slopes[place] / scored.sloped:>+16.3f}"
                f"{scored.room_slopes[place] / scored.sloped:>+10.3f}"
            )
    heading = f"{'rows':>10}{'without':>10}{'with it':>10}{'happened':>10}"
    for outcome in LINEUP_OUTCOMES:
        compared = {version: scored.draws[outcome, version].compared() for version in LINEUP_VERSIONS}
        both = compared[BOTH_PARTS]
        if both is None:
            continue
        typer.echo(
            f"Whether it was {LINEUP_WORDS[outcome]}, over {both.rows:,} of them. Log loss, lower is "
            f"better, {both.old:.5f} from the player's own rate with the defenders in:"
        )
        for version, one in compared.items():
            if one is not None:
                typer.echo(_with_the_five(version, one))
        seldom = {version: scored.seldom[outcome, version].compared() for version in LINEUP_VERSIONS}
        new = seldom[BOTH_PARTS]
        if new is not None:
            typer.echo(
                f" on the fives with fewer than {NEW_TOGETHER} earlier chances together, over {new.rows:,} "
                f"of them, {new.old:.5f} from the player's own rate:"
            )
            for version, one in seldom.items():
                if one is not None:
                    typer.echo(_with_the_five(version, one))
        for part in (USAGE_LOAD, SPACING_AROUND):
            by = scored.by[outcome, part]
            if not any(cell.rows for cell in by.values()):
                continue
            typer.echo(f" by how far {part} was from the player's usual:")
            typer.echo(f"  {'':<24}{heading}")
            for name in far_bands():
                typer.echo(_expected(name, by[name], 24))
    typer.echo(
        f"{scored.without_rates:,} games had no rate for the offense and {scored.without_chances:,} no "
        f"chance loaded. {scored.unplaced:,} chances were left out for who was on the floor."
    )


# Every backtest of stage 2, in the order `swish backtest stage-2` runs them. Those of the features
# dropped or switched off on 2024-25 are left out: the game-to-game swing (swings), the team foul
# tendency (team-fouls), rebounding size (sizes), ball handling (handling) and rim protection
# (rim-protection), whose weight stays at 1. Each still runs alone.
_STAGE_2: tuple[tuple[str, Callable[..., None]], ...] = (
    ("draws", draws_command),
    ("tendencies", tendencies_command),
    ("rotation", rotation_command),
    ("benching", benching_command),
    ("fouls", fouls_command),
    ("closing", closing_command),
    ("other-fouls", other_fouls_command),
    ("lineups", lineups_command),
    ("role-priors", role_priors_command),
    ("crashing", crashing_command),
    ("shot-profile", shot_profile_command),
    ("creation", creation_command),
    ("lineup-pace", lineup_pace_command),
    ("referees", referees_command),
    ("game-state", game_state_command),
)


@app.command("stage-2")
def stage_2_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
    only: Annotated[
        str | None,
        typer.Option(help="Run only these, by name and separated by commas, such as crashing,lineup-pace."),
    ] = None,
) -> None:
    """Run every backtest of stage 2, one after another, each as its own command would.

    They are draws, tendencies, rotation, benching, fouls, closing, other-fouls, lineups,
    role-priors, crashing, shot-profile, creation, lineup-pace and referees, in that order and
    each over --from to --to. Each one's output is printed under a line with its
    name, with the minutes it took. One that stops says why, and the rest still run, so one start gives the
    whole of stage 2 to read. The last line says how many ran to the end.

    To keep the output, send it to a file as well as the screen:
    `swish backtest stage-2 --from 2024-10-22 --to 2025-04-13 | tee stage-2.txt`.

    It reads the working copy of the database, so run `swish db copy` first. Nothing is written.
    Dates in the season held back are refused without --holdout.
    """
    names = [name for name, _ in _STAGE_2]
    asked = names if only is None else [name.strip() for name in only.split(",") if name.strip()]
    unknown = [name for name in asked if name not in names]
    if unknown or not asked:
        raise BacktestError(
            f"--only takes the names of stage 2's backtests, and {', '.join(unknown) or 'none'} was given. "
            f"They are {', '.join(names)}."
        )
    stopped = []
    for name, command in _STAGE_2:
        if name not in asked:
            continue
        typer.echo(f"=== swish backtest {name} ===")
        began = time.monotonic()
        try:
            command(context, first, last, run, holdout)
        except SwishError as error:
            stopped.append(name)
            typer.echo(f"Stopped: {error}")
        except Exception:  # One that breaks is shown whole, and the rest still run.
            stopped.append(name)
            typer.echo("Stopped by an error nobody raised on purpose:")
            typer.echo(traceback.format_exc().rstrip())
        typer.echo(f"({(time.monotonic() - began) / 60:.1f} minutes)")
        typer.echo("")
    typer.echo(
        f"{len(asked) - len(stopped)} of {len(asked)} ran to the end."
        + (f" Stopped: {', '.join(stopped)}." if stopped else "")
    )
    if stopped:
        raise typer.Exit(1)


def _switches_of(
    switch: str | None, events: bool, config: SimulatorSettings, stage: int = 2
) -> list[str] | None:
    """The switches --switch names, as the season check plays them: once each and in its own order,
    so the same ones named in another order are the same run. None plays every one."""
    if switch is None:
        return None
    offered = (*STAGE2_SWITCHES, *((*FEATURE_SWITCHES, *STAGE3_LAYERS) if stage == 3 else ()))
    named = {one.strip() for one in switch.split(",") if one.strip()}
    if not named or not named <= set(offered):
        raise BacktestError(
            f"--switch names some of {', '.join(offered)} at stage {stage}, and {switch!r} was given."
        )
    if not events:
        raise BacktestError("--switch plays the games again with each switched, and --no-events says not to.")
    played = [one for one in event_words(config, stage) if one in named]
    # The nights are played only where the settings draw any, and a layer only where the loop has it.
    idle = sorted(named - set(played))
    if idle:
        raise BacktestError(
            f"--switch names {', '.join(idle)}, which the settings or the loop leave off, so there is "
            "nothing to switch."
        )
    return played


def _walk_key(asked: dict[str, Any], runtime: Runtime, first: date, last: date, workers: int) -> str:
    """A name for one season check's settings, commit, working copy of the database and dates, which
    its kept pieces are filed under. Each `swish db copy` swaps in a new file, which may hold games
    or lines the old one didn't, so it is another name."""
    database = runtime.paths.database_working_file.stat()
    whole = {
        "first": first.isoformat(),
        "last": last.isoformat(),
        "workers": workers,
        "commit": runtime.checkout.commit,
        "database": [database.st_ino, database.st_size, database.st_mtime_ns],
        "feature_set_id": asked["registry"].feature_set_id,
        "config": asked["config"].model_dump(mode="json"),
        "pricer": asked["pricer"].model_dump(mode="json"),
        **{name: one for name, one in asked.items() if name not in ("registry", "config", "pricer")},
    }
    text = json.dumps(whole, sort_keys=True, default=str)
    return f"{first}-to-{last}-{asked['run']}-{hashlib.sha256(text.encode()).hexdigest()[:12]}"


def _pieces_kept(
    asked: dict[str, Any], runtime: Runtime, first: date, last: date, workers: int, under: str = "simulator"
) -> Path | None:
    """The folder one season check keeps its pieces in, or None when the checkout has changes its
    commit doesn't: a piece walked then can't be told from one of the commit's own, so none is
    read back or kept. ``under`` is the command's folder below the backtests folder."""
    if not runtime.checkout.is_clean:
        return None
    return runtime.paths.writable(
        runtime.paths.backtests / under / "pieces" / _walk_key(asked, runtime, first, last, workers)
    )


def _kept_piece(kept: Path, piece: tuple[date, date]) -> Any:
    """A piece this season check walked before, read back. Only ``_keep_piece`` writes the files, so
    the pickles read are the command's own."""
    file = kept / f"{piece[0]}-to-{piece[1]}.pickle"
    if not file.is_file():
        return None
    return pickle.loads(file.read_bytes())


def _keep_piece(kept: Path, piece: tuple[date, date], walked: Any) -> None:
    """Keep one walked piece, written whole or not at all."""
    file = kept / f"{piece[0]}-to-{piece[1]}.pickle"
    partial = file.with_suffix(".partial")
    partial.write_bytes(pickle.dumps(walked))
    partial.replace(file)


def _walk_stretch(paths: Paths, first: date, last: date, asked: dict[str, Any]) -> Simulated:
    """One stretch of the dates walked, in a process of its own."""
    with read_copy(paths) as db:
        walked = walk_simulator(
            db, first, last, asked["run"], asked["registry"], asked["config"],
            stage=asked["stage"], sims=asked["sims"], traced=asked["traced"], every=asked["every"],
            holdout=asked["holdout"], events=asked["events"], switches=asked["switches"],
            pricer=asked["pricer"],
        )  # fmt: skip
    return portable(walked)


def _gate(walked: Simulated) -> None:
    """The stage's gate, and the double-doubles and triple-doubles."""
    coverage = {"minutes": tuple(walked.minutes_coverage)} | {
        stat: tuple(counts) for stat, counts in walked.coverage.items()
    }
    for name in ("margin", "total"):
        inside = [in_middle(getattr(one, f"{name}_at")) for one in walked.ranged[ALL_IN]]
        coverage[name] = (sum(one[0] for one in inside), sum(one[1] for one in inside), len(inside))
    counts = {name: (one[0], one[1], one[2]) for name, one in coverage.items()}
    gate = stage3_gate_of(walked.gate, counts) if walked.stage == 3 else gate_of(walked.gate, counts)
    typer.echo("")
    if walked.stage == 3:
        typer.echo(
            "The stage 3 gate: stage 3 beats stage 2, played on the same games with its own settings, on\n"
            "the CRPS of the totals and on the CRPS and the absolute miss of the points in the fourth\n"
            f"quarters of games within {CLOSE_AFTER_THREE} after the third (each lower in {BETTER:.0%} of "
            "resamples of the dates).\n"
            "It is no worse on each absolute miss and each CRPS of minutes, statistics and margins, on the\n"
            "absolute miss of the totals and on the log loss of the props at the closing line (worse by no\n"
            f"more than {NO_WORSE_MARGIN:.0%} of stage 2's in 95% of the resamples), and its ranges hold "
            "within 3 points\n"
            "of 50% and 80%. Lower is better."
        )
    else:
        typer.echo(
            "The stage 2 gate: stage 2, its players anchored to stage 1's lines, is no worse than stage 1\n"
            "on each absolute miss and each CRPS of minutes, statistics, margins and totals, and on the log\n"
            "loss of the props at the closing line (worse by no more than "
            f"{NO_WORSE_MARGIN:.0%} of stage 1's in\n"
            "95% of resamples of the dates), and its ranges hold within 3 points of 50% and 80%. Lower is\n"
            "better."
        )
    for verdict in gate.verdicts:
        mark = {True: "pass", False: "FAIL", None: "--"}[verdict.passed]
        typer.echo(f"  {mark:<6}{verdict.what:<44}{verdict.shown}")
    said = {
        PASSED: "passes",
        FAILED: "does not pass",
        INCOMPLETE: "passes everything it scored, and is incomplete: a verdict above wasn't scored",
    }
    typer.echo(f"  The gate {said[gate.status]} on these games.")
    if isinstance(gate, Stage3Gate):
        _fourths(gate)
    _closing_lines(gate, walked.stage)
    for name, scored in gate.milestones.items():
        words = name.replace("_", "-")
        typer.echo("")
        if scored.compared is None:
            typer.echo(f"No {words} to score.")
            continue
        compared = scored.compared
        typer.echo(
            f"The {words} chance of each player who played, over the simulated games he entered, by log "
            "loss\n"
            f"  against his own rate before, pulled toward the league's: {scored.rows:,} player-games, "
            f"{compared.new:.4f} against {compared.old:.4f}, {compared.difference:+.4f} "
            f"({compared.low:+.4f} to {compared.high:+.4f}), better in {compared.wins:.1%}."
        )
        typer.echo(f"  {'chance from':>13}{'players':>10}{'expected':>10}{'happened':>10}")
        for low, rows, expected, happened in scored.bands:
            typer.echo(f"  {low:>13.0%}{rows:>10,}{expected:>10.1%}{happened:>10.1%}")


def _fourths(gate: Stage3Gate) -> None:
    """The fourth quarters of each set of games, stage 3's simulated games against stage 2's."""
    if not gate.fourths:
        return
    typer.echo("")
    typer.echo(
        "The points both teams score in the fourth quarter, stage 3 against stage 2. In the games close\n"
        "after the third, each is scored on its simulated games that were as close; in the rest, on them\n"
        "all. Only the first set is held by the gate."
    )
    words = {
        CLOSE: f"within {CLOSE_AFTER_THREE} after the third",
        EVEN: f"stage 1's margin {EVEN_BEFORE:.0f} or less",
        EVERY_GAME: "every game",
    }
    for name, one in gate.fourths.items():
        typer.echo(f"  {words[name]}: {one.games:,} games, {one.real:.1f} points real")
        for shown, compared in (("CRPS", one.ranged), ("absolute miss", one.miss)):
            typer.echo(
                f"    {shown:<15}{compared.new:.3f} against {compared.old:.3f}, {compared.difference:+.3f} "
                f"({compared.low:+.3f} to {compared.high:+.3f}), better in {compared.wins:.1%}"
            )
        typer.echo(
            f"    {'average':<15}{one.new:.1f} against {one.old:.1f}\n"
            f"    {'middle 50, 80':<15}{one.new_inside[0]:.1%}, {one.new_inside[1]:.1%} against "
            f"{one.old_inside[0]:.1%}, {one.old_inside[1]:.1%}"
        )
        if gate.left_out.get(name):
            typer.echo(f"    {gate.left_out[name]:,} more had too few simulated games as close to score.")


def _closing_lines(gate: Gate, stage: int) -> None:
    """The props against the closing line, and the market weight test of each market."""
    typer.echo("")
    if not gate.closing:
        typer.echo(
            "No closing props to score: the pricer hasn't read these games' closes into the working copy.\n"
            "Run `swish pricer consensus --all`, then `swish db copy`."
        )
    else:
        typer.echo(
            "Props against the closing line: each stage's log loss of the over at the closing line, less\n"
            "the closing line's own, on the same props of players who played. Below zero the model was the\n"
            "better forecaster, which is rare and isn't needed for an edge."
        )
        for name, words in ((NEW_CLOSE, f"stage {stage}"), (BEFORE_CLOSE, f"stage {stage - 1}")):
            compared = gate.closing.get(name)
            if compared is not None:
                typer.echo(
                    f"  {words}: {compared.new:.4f} against {compared.old:.4f}, {compared.difference:+.4f} "
                    f"({compared.low:+.4f} to {compared.high:+.4f}), over {compared.rows:,} props"
                )
    if not gate.weights:
        return
    typer.echo("")
    typer.echo(
        "The market weight test: by market, the results fitted on the closing line's log odds and stage\n"
        f"{stage}'s together. A model weight whose middle 90% over resamples of the dates is above zero "
        "says\nthe model knows something the market doesn't. The blend is the weight on the model, from 0 "
        "to\n1, with the lowest log loss: what config/pricer.toml's [blend] takes once it is trusted."
    )
    typer.echo(
        f"  {'':<34}{'Lines':>8}{'Pushes':>8}{'Model':>8}{'Market':>8}{'Market w':>10}{'Model w':>9}"
        f"{'Middle 90%':>18}{'Blend':>7}"
    )
    for market_key, weight in gate.weights.items():
        mark = "*" if weight.knows_more else " "
        typer.echo(
            f"  {market_key:<34}{weight.rows:>8,}{weight.pushes:>8,}{weight.model_loss:>8.4f}"
            f"{weight.market_loss:>8.4f}{weight.market_weight:>10.2f}{weight.model_weight:>9.2f}"
            f"{f'{weight.low:+.2f} to {weight.high:+.2f}':>18}{weight.blend:>7.2f}{mark}"
        )
    typer.echo("  * the model's weight is clearly above zero.")
    if gate.thin:
        thin = ", ".join(f"{count:,} {market_key}" for market_key, count in gate.thin.items())
        typer.echo(
            "  Thin closes, fewer than 3 books posting both sides, left out above and scored only stage "
            f"{stage}\n"
            f"  against stage {stage - 1}: {thin}."
        )


def _season_of(day: date) -> int:
    """The season a game date is in, by the year it starts."""
    return day.year if day.month >= 7 else day.year - 1


def _seasons_lower(new: Mapping[date, float], old: Mapping[date, float]) -> tuple[int, int]:
    """In how many seasons the new version's losses add up to less than the old one's on the same rows,
    and how many seasons there are, from each version's losses added up by date."""
    seasons: defaultdict[int, float] = defaultdict(float)
    for day, loss in new.items():
        seasons[_season_of(day)] += loss - old[day]
    return sum(difference < 0 for difference in seasons.values()), len(seasons)


def _backward_cell(draw: Draw, places: int) -> str:
    """Everything in against a switch flipped on one score: the difference, the middle 90% of the
    resamples of the dates, the share of them everything in won, and the seasons it was lower in."""
    compared = draw.compared()
    if compared is None:
        return "nothing to score"
    lower, seasons = _seasons_lower(draw.players, draw.league)
    return (
        f"{compared.difference:+.{places}f} ({compared.low:+.{places}f} to {compared.high:+.{places}f}), "
        f"{compared.wins:.0%}, {lower} of {seasons}"
    )


def _covered_pooled(walked: Simulated, variant: str, name: str) -> tuple[int, int, int]:
    """A variant's counts inside the middle 50 and 80 percent and placed, over every season."""
    counts = [walked.seasons_covered.get(variant, {}).get(season, {}).get(name, [0, 0, 0])
              for season in walked.seasons_covered.get(variant, {})]  # fmt: skip
    return (sum(one[0] for one in counts), sum(one[1] for one in counts), sum(one[2] for one in counts))


def _backward(walked: Simulated, words_of: dict[str, str]) -> None:
    """The backward pass: each switch flipped, against everything in."""
    flipped = [event for event in words_of if event in walked.backward]
    if not flipped:
        return
    typer.echo("")
    typer.echo(
        "The backward pass: the same games and random numbers with everything in, against each switch\n"
        "flipped in turn. Below 0 everything in is the better, so what the switch turns off helps. On\n"
        "each score, the difference, the middle 90% of resamples of the dates, the share of them in\n"
        "which everything in won, and the seasons in which everything in was lower. Then each range's\n"
        "share inside the middle 50 and 80 percent, everything in and flipped."
    )
    for event in flipped:
        rows = walked.backward[event]
        typer.echo(f"  {words_of[event]} ({event})")
        typer.echo(f"    {'':<11}{'Absolute miss':<46}{'CRPS':<46}Middle 50 and 80")
        for name in ("minutes", *COVERED, "margin", "total"):
            places = 3 if name in ("margin", "total") else 4
            miss = rows.games[name] if name in ("margin", "total") else rows.lines[name]
            ranges = ""
            if name not in ("margin", "total"):
                mine, theirs = _covered_pooled(walked, ALL_IN, name), _covered_pooled(walked, event, name)
                ranges = (
                    f"{_inside(mine[0], mine[2])}, {_inside(mine[1], mine[2])} against "
                    f"{_inside(theirs[0], theirs[2])}, {_inside(theirs[1], theirs[2])}"
                )
            crps_cell = _backward_cell(rows.ranged[name], places)
            typer.echo(f"    {name:<11}{_backward_cell(miss, places):<46}{crps_cell:<46}{ranges}")
        for name, shown in ((CLOSE, "close 4th"), (EVERY_GAME, "every 4th")):
            fourth = rows.fourths.sets[name]
            if fourth.games:
                typer.echo(
                    f"    {shown:<11}{_backward_cell(fourth.miss, 3):<46}{_backward_cell(fourth.ranged, 3)}"
                )


def _inside(inside: int, of: int) -> str:
    return f"{inside / of:.1%}" if of else "none"


def _margins_and_totals(walked: Simulated, words_of: dict[str, str]) -> None:
    """Step S4's table of each game's margin and total, with nothing switched and with each switch
    flipped."""
    variants = [ALL_IN] + [event for event in words_of if walked.ranged[event]]
    if not walked.ranged[ALL_IN]:
        return
    typer.echo("")
    typer.echo(
        "Step S4, the margin and the total of each game: how far what happened fell from the simulated\n"
        "average (the root of the mean square), each game's own simulated spread on average, and the\n"
        "share of what happened inside the middle 50 and 80 percent of the simulated games. A\n"
        "calibrated range holds 50% and 80%, and its spread is near the misses. In each column the\n"
        "players' anchor and the reconciliation stay on and are fitted again."
    )
    names = {ALL_IN: "All in", **words_of}
    typer.echo(f"  {'':<44}" + "".join(f"{names[variant]:>13}" for variant in variants))
    held = {variant: walked.ranged[variant] for variant in variants}

    def row(words: str, figure: Callable[[list[Ranged]], float], shown: str) -> None:
        typer.echo(f"  {words:<44}" + "".join(f"{format(figure(held[v]), shown):>13}" for v in variants))

    for name in ("margin", "total"):

        def miss(rows: list[Ranged], name: str = name) -> float:
            apart = [getattr(one, name) - getattr(one, f"{name}_mean") for one in rows]
            return float(np.sqrt(np.mean(np.square(apart))))

        def spread(rows: list[Ranged], name: str = name) -> float:
            return float(np.mean([getattr(one, f"{name}_spread") for one in rows]))

        def fifty(rows: list[Ranged], name: str = name) -> float:
            return float(np.mean([in_middle(getattr(one, f"{name}_at"))[0] for one in rows]))

        def eighty(rows: list[Ranged], name: str = name) -> float:
            return float(np.mean([in_middle(getattr(one, f"{name}_at"))[1] for one in rows]))

        row(f"{name}: real from the simulated average", miss, ".1f")
        row(f"{name}: simulated spread, a game", spread, ".1f")
        row(f"{name}: inside the middle 50", fifty, ".1%")
        row(f"{name}: inside the middle 80", eighty, ".1%")
    real = float(np.mean([abs(one.margin) >= DECIDED_BY for one in held[ALL_IN]]))
    row(
        f"decided by {DECIDED_BY} or more, simulated ({real:.1%} real)",
        lambda rows: float(np.mean([one.blowouts for one in rows])),
        ".1%",
    )


def _reconciliation(walked: Simulated, config: SimulatorSettings) -> None:
    """Step S5's figures: how far each forecast of the scoring rates, the pace, the margin and the
    total is from what happened, where the runs landed against their targets, and the weights the
    games ask for."""
    rows = walked.reconciled
    if not rows:
        return
    typer.echo("")
    typer.echo(
        f"Step S5, the reconciliation of {len(rows):,} games, with the weights {config.rate_weight:.2f} on "
        f"the scoring rates and {config.pace_weight:.2f} on the pace,\n"
        f"from pilots of {config.reconcile_sims:,} games. How far each forecast is from what happened "
        "(the root of the mean square): each\n"
        "team's points for each 100 possessions, a team's possessions, the margin and the total."
    )
    names = (
        ("bottom_up", "Bottom-up"),
        ("top_down", "Top-down"),
        ("target", "Target"),
        ("landed", "Landed"),
    )
    typer.echo(f"  {'':<30}" + "".join(f"{words:>11}" for _, words in names))

    def column(name: str, key: str) -> np.ndarray:
        return np.array([row[f"{name}_{key}"] for row in rows])

    def scores(name: str) -> tuple[np.ndarray, np.ndarray]:
        pace, home, away = column(name, "pace"), column(name, "home"), column(name, "away")
        return pace * (home - away) / 100, pace * (home + away) / 100

    real_margin, real_total = scores(REAL)
    lines: list[tuple[str, Callable[[str], np.ndarray]]] = [
        ("scoring rate", lambda name: np.concatenate([column(name, "home"), column(name, "away")])),
        ("possessions", lambda name: column(name, "pace")),
        ("margin", lambda name: scores(name)[0]),
        ("total", lambda name: scores(name)[1]),
    ]
    reals = {
        "scoring rate": np.concatenate([column(REAL, "home"), column(REAL, "away")]),
        "possessions": column(REAL, "pace"),
        "margin": real_margin,
        "total": real_total,
    }
    for words, of in lines:
        typer.echo(
            f"  {words:<30}"
            + "".join(f"{np.sqrt(np.mean(np.square(of(name) - reals[words]))):>11.2f}" for name, _ in names)
        )
    for words, of in lines[2:]:
        typer.echo(
            f"  {'spread of the ' + words + 's':<30}"
            + "".join(f"{np.std(of(name)):>11.2f}" for name, _ in names)
            + f"   ({np.std(reals[words]):.2f} real)"
        )
    home_edge = [float(np.mean(scores(name)[0])) for name, _ in names]
    typer.echo(
        f"  {'average margin':<30}"
        + "".join(f"{edge:>+11.2f}" for edge in home_edge)
        + f"   ({np.mean(real_margin):+.2f} real)"
    )
    rate_gap = np.concatenate([column("landed", key) - column("target", key) for key in ("home", "away")])
    pace_gap = column("landed", "pace") - column("target", "pace")
    typer.echo(
        f"  Landed less target: the scoring rates {rate_gap.mean():+.2f} on average and "
        f"{np.abs(rate_gap).mean():.2f} either way, the possessions {pace_gap.mean():+.2f} and "
        f"{np.abs(pace_gap).mean():.2f}.\n"
        f"  Each run's own games are few here, so either way is mostly their noise."
    )
    asked = weights_asked(rows, np.random.default_rng(config.base_seed))
    for name, words in (("rate", "scoring rates"), ("pace", "pace")):
        one = asked[name]
        typer.echo(
            f"  The weight these games ask for on the {words}: {one.weight:.2f} "
            f"({one.low:.2f} to {one.high:.2f} in 90% of resamples of the dates, {one.count:,} forecasts)."
        )


@app.command("simulator")
def simulator_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[str, _RUN] = PRE_TIP,
    holdout: Annotated[bool, _HOLDOUT] = False,
    sims: Annotated[int, typer.Option(help="How many times each game is played.")] = 100,
    every: Annotated[int, typer.Option(help="Play every this-many-th game, for a quicker look.")] = 1,
    traced: Annotated[
        int, typer.Option(help="How many of each game's simulated games the realism checks look at.")
    ] = 10,
    events: Annotated[
        bool,
        typer.Option(
            "--events/--no-events",
            help="Play each game again with the game state and each of the game's events switched in turn.",
        ),
    ] = True,
    pilot: Annotated[
        int,
        typer.Option(help="How many games each run's reconciliation pilot plays, in place of the settings'."),
    ] = 200,
    rate_weight: Annotated[
        float | None,
        typer.Option(help="The reconciliation's weight on the scoring rates, in place of the settings'."),
    ] = None,
    pace_weight: Annotated[
        float | None,
        typer.Option(help="The reconciliation's weight on the pace, in place of the settings'."),
    ] = None,
    workers: Annotated[
        int,
        typer.Option(help="How many processes walk the dates side by side, each a stretch of its own."),
    ] = 1,
    switch: Annotated[
        str | None,
        typer.Option(
            help="Play each game again only with these switched, comma-separated, of: "
            + ", ".join(STAGE2_SWITCHES)
            + ". With --stage 3 also: "
            + ", ".join((*FEATURE_SWITCHES, *STAGE3_LAYERS))
            + "."
        ),
    ] = None,
    stage: Annotated[int, typer.Option(help="The stage each game is played at, 2 or 3.")] = 2,
) -> None:
    """Play each game at stage 2 or 3 and set the simulated games against the real ones.

    These are the checks of the simulator's steps S3 and S4. For each finished regular season game
    from --from to --to with its play-by-play loaded, the game's context at the run's cutoff is
    built for the stage and the game is played --sims times with everything drawn: who is in
    uniform, the rotation and every chance, from the players' own rates. What no model of a
    player gives, such as the lengths of a chance, is the league's of the season before.

    It prints the run checks over every simulated game; each player's average simulated minutes
    beside stage 1's; the four realism checks of the rotation, as played and simulated; step S2's
    figures of the league, real and simulated, with the spread of the margin and the total and
    how far each game's average is from what happened beside stage 1's; and, for each player who
    played, the share of his real counts inside the middle 50 and 80 percent of his simulated
    ones. Last it writes a file with one row for each team of each game, its real points and
    possessions beside the simulated mean and variance of each, which step 2.6b sizes the team's
    night, the game's pace and the game's night from.

    Each game is also played with the reconciliation, the game state and each of the game's events
    switched the other way in turn: each team's makes and pace moved toward the team anchors, the
    margin moving the makes of the team with the ball, the closing five in a close finish, a bench
    emptied in a blowout, a player sat for his fouls, and, where any is drawn, the nights. The
    minutes, realism and margin tables then say what each does, and the backward pass sets the
    gate's scores and the ranges with everything in against each switched: the design's "each kept
    feature is turned off once in the finished model". --switch plays only the switches it names,
    and --no-events none, for a run a sixth as long.

    Each run is reconciled (step S5) from a pilot of --pilot games, fewer than a live run's, since a
    backtest's own games are few. --rate-weight and --pace-weight replace the settings' weights. It
    prints each forecast's miss of what happened, where the runs landed against their targets and
    the weights the games ask for.

    With --stage 3 each game is played at stage 3, and again at stage 2 with stage 2's own weights
    and nights. The gate is then stage 3's: better than stage 2 on the totals and on the fourth
    quarters of games within 8 points after the third, and no worse on the rest. The backward pass
    can switch stage 3's layers too, and the features of a chance stage 2 kept on one season.

    The margin and the total of each game are set against the simulated ones: how far what
    happened fell from the simulated average, each game's own simulated spread, and the share of
    what happened inside the middle 50 and 80 percent of the simulated games.

    With --workers the dates are cut into that many stretches of about as many games, and each
    stretch into pieces of about 50 games played, walked side by side in that many processes; what
    they found is put together before anything is printed. Each stretch plays every --every-th game
    of its own. Each piece is kept under the backtests folder as it is done, and the same command
    run again at the same commit and working copy of the database reads those back and walks only
    the rest, so a run cut short picks up where it stopped. A checkout with changes its commit
    doesn't have keeps none and reads none back.

    It reads the working copy of the database, so run `swish db copy` first. The file is the only
    thing written, under the backtests folder. Dates in the season held back are refused without
    --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    if sims < 1 or every < 1 or traced < 0 or pilot < 1 or workers < 1:
        raise BacktestError("--sims, --every, --pilot and --workers are 1 or more, and --traced 0 or more.")
    if stage not in (2, 3):
        raise BacktestError("--stage is 2 or 3.")
    registry = read_registry(runtime.settings.features)
    weights = {"rate_weight": rate_weight, "pace_weight": pace_weight}
    if any(weight is not None and not 0 <= weight <= 1 for weight in weights.values()):
        raise BacktestError("--rate-weight and --pace-weight are from 0 to 1.")
    # A weight asked for here is the run's own at either stage. The stage 2 a stage 3 run plays beside
    # itself keeps what it was signed off with.
    config_used = runtime.settings.simulator.at_stage(stage).model_copy(
        update={"reconcile_sims": pilot, **{name: one for name, one in weights.items() if one is not None}}
    )
    switches = _switches_of(switch, events, config_used, stage)

    def progress(done: int, of: int) -> None:
        if done % 50 == 0 or done == of:
            typer.echo(f"  {done:,} of {of:,} games played")

    if workers == 1:
        with read_copy(runtime.paths) as db:
            walked = walk_simulator(
                db, start, end, _run(run), registry, config_used,
                stage=stage, sims=sims, traced=min(traced, sims), every=every, holdout=holdout,
                events=events, switches=switches, pricer=runtime.settings.pricer, progress=progress,
            )  # fmt: skip
    else:
        began = time.perf_counter()
        with read_copy(runtime.paths) as db:
            pieces = pieces_of(db, start, end, workers, every, holdout=holdout)
        settings_of = {
            "run": _run(run), "registry": registry, "config": config_used, "stage": stage, "sims": sims,
            "traced": min(traced, sims), "every": every, "holdout": holdout, "events": events,
            "switches": switches, "pricer": runtime.settings.pricer,
        }  # fmt: skip
        kept = _pieces_kept(settings_of, runtime, start, end, workers)
        if kept is None:
            typer.echo("  The checkout has changes its commit doesn't, so no piece is read back or kept.")
        parts = {at: None if kept is None else _kept_piece(kept, piece) for at, piece in enumerate(pieces)}
        waiting = [at for at, part in parts.items() if part is None]
        if len(waiting) < len(pieces):
            before = len(pieces) - len(waiting)
            typer.echo(f"  {before} of {len(pieces)} pieces were walked before, and are read back.")
        if waiting:
            if kept is not None:
                kept.mkdir(parents=True, exist_ok=True)
            with ProcessPoolExecutor(max_workers=min(workers, len(waiting))) as pool:
                running = {
                    pool.submit(_walk_stretch, runtime.paths, *pieces[at], settings_of): at for at in waiting
                }
                for done, part in enumerate(as_completed(running), start=len(pieces) - len(waiting) + 1):
                    at = running[part]
                    piece = parts[at] = part.result()
                    if kept is not None:
                        _keep_piece(kept, pieces[at], piece)
                    typer.echo(f"  {done} of {len(pieces)} pieces walked")
        # Joined in date order, whichever finished first.
        walked = joined([part for _, part in sorted(parts.items()) if part is not None])
        walked.seconds = time.perf_counter() - began
    typer.echo(
        f"Played {walked.games:,} games on {walked.dates:,} dates, {start} to {end}, {walked.sims:,} times "
        f"each at stage {stage}, from what was known at the {walked.run} run, in "
        f"{walked.seconds / 60:.1f} minutes."
    )
    for reason, count in walked.skipped.items():
        typer.echo(f"  {count:,} couldn't be played ({reason}). The first: {walked.first_skip[reason]}")
    if not walked.games:
        raise typer.Exit(1)
    failed = {name: count for name, count in walked.failed.items() if count}
    typer.echo(
        "Every run check passed."
        if not failed
        else "Run checks failed: " + ", ".join(f"{name} in {count:,} games" for name, count in failed.items())
    )
    if walked.stocked:
        typer.echo(f"{walked.stocked:,} team-games had no rotation of their own and played the stock one.")

    typer.echo("")
    typer.echo("Step S3, the stage match: each player's average simulated minutes beside stage 1's.")
    held = np.asarray(walked.minutes, dtype=float).reshape(-1, 3)
    apart = np.abs(held[:, 2] - held[:, 0])
    typer.echo(
        f"  {len(apart):,} players: {apart.mean():.2f} minutes apart on average, within one minute "
        f"for {np.mean(apart <= 1):.1%} and within two for {np.mean(apart <= 2):.1%}. "
        f"The most: {apart.max():.1f}."
    )
    typer.echo(
        "  By stage 1's minutes: the average of stage 1's, of the templates drawn (regulation, before\n"
        "  a close finish, a blowout or fouls change them), and of the simulated games, and how far the\n"
        "  simulated are from stage 1's, on average and either way.\n"
    )
    typer.echo(
        f"  {'':<14}{'Players':>9}{'Stage 1':>9}{'Templates':>11}{'Simulated':>11}"
        f"{'Apart':>8}{'Either way':>12}"
    )
    edges = [low for low, _ in MINUTE_BANDS]
    band = np.searchsorted(edges, held[:, 0], side="right") - 1
    for at, (_, words) in enumerate(MINUTE_BANDS):
        mine = held[band == at]
        if len(mine):
            typer.echo(
                f"  {words:<14}{len(mine):>9,}{mine[:, 0].mean():>9.2f}{np.nanmean(mine[:, 1]):>11.2f}"
                f"{mine[:, 2].mean():>11.2f}{(mine[:, 2] - mine[:, 0]).mean():>+8.2f}"
                f"{np.abs(mine[:, 2] - mine[:, 0]).mean():>12.2f}"
            )
    typer.echo("")
    typer.echo(
        "Step S3, realism: each team-game's rotation as played, and in traced games as simulated and\n"
        "in the template each drew, before a close finish, a blowout or fouls changed it."
    )
    typer.echo(f"  {'':<58}{'Played':>9}{'Templates':>11}{'Simulated':>11}")
    for name, words in REALISM:
        real, drawn, alone = walked.realism[name]
        if real and drawn:
            templates = f"{np.mean(alone):>11.2f}" if alone else f"{'':>11}"
            typer.echo(f"  {words:<58}{np.mean(real):>9.2f}{templates}{np.mean(drawn):>11.2f}")
    words_of = event_words(config_used, stage)
    # Only the switches the walk played have a column.
    shown_of = {event: words for event, words in words_of.items() if walked.without_minutes[event]}
    if shown_of:
        typer.echo("")
        typer.echo(
            "Step S3, what the game state and each of the game's events do: the same games played with\n"
            "each switched the other way in turn. Each player's simulated minutes by stage 1's, how far\n"
            "they are from stage 1's either way, and the four realism figures. The players' anchor and\n"
            "the reconciliation stay on in each and are fitted again to it, so a column shows what a\n"
            "switch does once they have made up what they can of it, not all it does alone."
        )
        typer.echo(f"  {'':<58}{'All in':>9}" + "".join(f"{shown_of[event]:>14}" for event in shown_of))
        for at, (_, words) in enumerate(MINUTE_BANDS):
            row = f"  {'minutes, stage 1 ' + words:<58}{held[band == at, 2].mean():>9.2f}"
            for event in shown_of:
                one = np.asarray(walked.without_minutes[event], dtype=float).reshape(-1, 2)
                mine = one[np.searchsorted(edges, one[:, 0], side="right") - 1 == at, 1]
                row += f"{mine.mean():>14.2f}" if len(mine) else f"{'':>14}"
            typer.echo(row)
        row = f"  {'minutes apart from stage 1, either way':<58}{apart.mean():>9.2f}"
        for event in shown_of:
            one = np.asarray(walked.without_minutes[event], dtype=float).reshape(-1, 2)
            row += f"{np.abs(one[:, 1] - one[:, 0]).mean():>14.2f}" if len(one) else f"{'':>14}"
        typer.echo(row)
        for name, words in REALISM:
            simulated_now = walked.realism[name][1]
            if simulated_now:
                row = f"  {words:<58}{np.mean(simulated_now):>9.2f}"
                for event in shown_of:
                    figures = walked.without_realism[event][name]
                    row += f"{np.mean(figures):>14.2f}" if figures else f"{'':>14}"
                typer.echo(row)
        for words, now, without, shown in (
            (
                "players fouled out, a team-game",
                [simulated for _, simulated in walked.fouled_out],
                walked.without_fouled_out,
                ".3f",
            ),
            ("team-games with the bench emptied", walked.emptied, walked.without_emptied, ".1%"),
        ):
            if now:
                row = f"  {words:<58}{format(float(np.mean(now)), shown):>9}"
                for event in shown_of:
                    figures = without[event]
                    row += f"{format(float(np.mean(figures)), shown):>14}" if figures else f"{'':>14}"
                typer.echo(row)

    typer.echo("")
    typer.echo("Step S3, the game's facts, real and simulated.")
    if walked.blowouts:
        blown = np.asarray(walked.blowouts)
        typer.echo(
            f"  games decided by {DECIDED_BY} or more: {blown[:, 0].mean():.1%} real, "
            f"{blown[:, 1].mean():.1%} simulated"
        )
    if walked.fouled_out:
        out = np.asarray(walked.fouled_out)
        typer.echo(
            f"  players fouled out, a team-game: {out[:, 0].mean():.3f} real, "
            f"{out[:, 1].mean():.3f} simulated"
        )
    if walked.emptied:
        typer.echo(f"  team-games with the bench emptied, simulated: {np.mean(walked.emptied):.1%}")
    typer.echo("")
    typer.echo("The league: step S2's figures over these games, real and simulated.")
    typer.echo(f"  {'':<52}{'Real':>9}{'Simulated':>11}{'Apart':>9}")
    for _name, words, real_figure, drawn_figure, _within in figures_of(walked):
        typer.echo(
            f"  {words:<52}{real_figure:>9.3f}{drawn_figure:>11.3f}{drawn_figure - real_figure:>+9.3f}"
        )
    for name in ("margin", "total"):
        real_spread, drawn_spread = walked.spreads[name]
        if len(real_spread) > 1:
            typer.echo(
                f"  The {name}'s spread: {np.std(real_spread):.1f} real, "
                f"{np.std(drawn_spread):.1f} simulated."
            )
    for name, rows in (("margin", walked.margins), ("total", walked.totals)):
        if rows:
            held = np.asarray(rows)
            simulated_off = np.abs(held[:, 1] - held[:, 0]).mean()
            baseline_off = np.abs(held[:, 2] - held[:, 0]).mean()
            typer.echo(
                f"  The {name}: each game's simulated average is {simulated_off:.2f} from what happened "
                f"on average, and stage 1's {baseline_off:.2f}. Simulated {held[:, 1].mean():.1f} "
                f"against stage 1's {held[:, 2].mean():.1f} and {held[:, 0].mean():.1f} real."
            )

    _margins_and_totals(walked, words_of)
    _reconciliation(walked, config_used)

    typer.echo("")
    typer.echo(
        "Step S4, the ranges: of each player who played, the share of his real counts inside the middle "
        "50 and 80 percent of his simulated ones, in the games he played in. A calibrated range holds "
        "50% and 80%."
    )
    typer.echo(f"  {'':<14}{'Middle 50':>11}{'Middle 80':>11}{'Players':>10}")
    for name, (fifty, eighty, of) in (("minutes", walked.minutes_coverage), *walked.coverage.items()):
        typer.echo(f"  {name:<14}{_inside(fifty, of):>11}{_inside(eighty, of):>11}{of:>10,}")
    assert set(walked.coverage) == set(COVERED)
    below, above = walked.minutes_tails
    of = walked.minutes_coverage[2]
    typer.echo(
        f"  Of the minutes, {_inside(below, of)} fell below the middle 80 and {_inside(above, of)} above "
        "it, where a calibrated range has 10% each."
    )
    _gate(walked)
    _backward(walked, words_of)

    asked = nights_asked(
        walked.team_games,
        config_used.team_night_spread,
        config_used.game_pace_spread,
        config_used.game_night_spread,
    )
    if asked is not None:
        typer.echo("")
        typer.echo(
            f"Step 2.6b, the team's night, the game's pace and the game's night, from {asked.team_games:,} "
            f"team-games, with the spreads {config_used.team_night_spread:.2f}, "
            f"{config_used.game_pace_spread:.3f} and {config_used.game_night_spread:.2f}:\n"
            f"  a team's points miss their simulated average by {asked.missed:.2f} a game, and the "
            f"simulated games vary {asked.within:.2f}\n"
            f"  around it, which asks for a team's night of {asked.team_night:.2f} points for each 100 "
            f"possessions. A team's possessions\n"
            f"  miss by {asked.pace_missed:.1%} and vary {asked.pace_within:.1%}, which asks for a game's "
            f"pace of {asked.game_pace:.3f}. The two teams' misses\n"
            f"  of their points move together by {asked.link:+.2f}, and their simulated points by "
            f"{asked.simulated_link:+.2f}: in points, {asked.together:.1f} against\n"
            f"  {asked.simulated_together:.1f}, which asks for a game's night of {asked.game_night:.2f} "
            "points for each 100 possessions, shared by both teams."
        )
    table = "team-games" if stage == 2 else f"team-games-stage-{stage}"
    file = runtime.paths.writable(
        runtime.paths.backtests / "simulator" / f"{table}-{start}-to-{end}-{walked.run}.csv"
    )
    write_team_games(walked, file)
    typer.echo("")
    typer.echo(f"Each team-game's real and simulated points and possessions are in {file}")


def _runs_of(run: str) -> tuple[str, ...]:
    """The runs --run names: all three, or the ones listed, in the day's order."""
    if run == "all":
        return RUNS
    named = {one.strip() for one in run.split(",") if one.strip()}
    if not named or not named <= set(RUNS):
        raise BacktestError(f"--run is all, or some of {', '.join(RUNS)}, and {run!r} was given.")
    return tuple(one for one in RUNS if one in named)


def _replay_stretch(paths: Paths, first: date, last: date, asked: dict[str, Any], around: Around) -> Replayed:
    """One stretch of the dates replayed, in a process of its own."""
    with read_copy(paths) as db:
        return walk_edges(
            db, first, last, asked["runs"], asked["registry"], asked["config"], asked["pricer"], around,
            stage=asked["stage"], sims=asked["sims"], every=asked["every"], holdout=asked["holdout"],
        )  # fmt: skip


@app.command("edges")
def edges_command(
    context: typer.Context,
    first: Annotated[str, _FROM],
    last: Annotated[str, _TO],
    run: Annotated[
        str, typer.Option(help="The runs replayed: all, or some of morning, afternoon and pre_tip.")
    ] = "all",
    holdout: Annotated[bool, _HOLDOUT] = False,
    sims: Annotated[int, typer.Option(help="How many times each game is played at each cutoff.")] = 2000,
    every: Annotated[int, typer.Option(help="Play every this-many-th game, for a quicker look.")] = 1,
    pilot: Annotated[
        int,
        typer.Option(help="How many games each run's reconciliation pilot plays, in place of the settings'."),
    ] = 200,
    workers: Annotated[
        int,
        typer.Option(help="How many processes walk the dates side by side, each a stretch of its own."),
    ] = 1,
    hypothesis: Annotated[
        str, typer.Option(help="What the run is expected to show, written to its record before it starts.")
    ] = EDGE_HYPOTHESIS,
    record_run: Annotated[
        bool,
        typer.Option(
            "--record/--no-record",
            help="Write the run and its scores to output.backtest_runs and output.backtest_scores.",
        ),
    ] = True,
    stage: Annotated[int, typer.Option(help="The stage each game is played at, 2 or 3.")] = 2,
) -> None:
    """Replay the simulator and the pricer at past cutoffs, and score every priced side as a bet.

    For each finished regular season game from --from to --to, and each of the morning, afternoon
    and pre-tip runs, the game is played --sims times at --stage from what was known at the run's
    cutoff, and the pricer sets it beside the odds snapshots that decide the run's flags: the pull
    made 15 minutes after a morning or afternoon cutoff, and the pull made for the pre-tip cutoff.
    Every side a bettable book had a price for is a bet at the best price, and is scored against
    the game's closing market probability (closing line value) and against the box score (the
    profit of a flat one-unit stake, after the book's vig).

    It prints the closing line value and profit of the flagged bets, the props as one group and
    the game lines, and whether each passes the edge confirmation test; the flagged bets by cutoff
    and by market; what each hold keeps back (large_gap, thin_market, market_moved,
    starters_unconfirmed, one_sided) beside the sides with no edge; and the ways of choosing bets
    side by side: the pricer's flags, the blend of model and market above the best price's
    break-even by other margins, and the off-market prices the model agrees with. Ranges are over
    resamples of whole game dates. A prop of a player who didn't play is void and left out.

    A bet whose line had moved by the close is scored at its own line: from the close's alternate
    lines where they have it, and otherwise from how results have fallen around closing lines,
    counted from every finished game up to --to. With --holdout they are counted up to the day
    before --from instead, so nothing of the season held back goes into its own scoring.

    A flag needs the blend of model and market above the break-even by 3 points and by 3 of its
    sampling errors, which are the model's times the market's blend weight. With no weight above
    0.34 the 3 points decide from a few hundred simulated games up, so --sims moves a flag only by
    what it moves the model's chance. 2,000 is kept because the run the rule was chosen on was
    played at it, and the season held back is to be played the same way.

    --workers, --every and --pilot are `swish backtest simulator`'s, and the pieces of a run with
    workers are kept and read back the same way.

    Each stage is played with its own settings and flagged on its own blend weights: stage 2's are
    [stage_2] in config/simulator.toml and [blend_stage_2] in config/pricer.toml.

    It reads the working copy of the database, so run `swish db copy` first. It writes the bets to
    a Parquet file under the backtests folder and, unless --no-record, the run and its scores to
    this environment's database. Dates in the season held back are refused without --holdout.
    """
    runtime: Runtime = context.obj
    start, end = _day(first, "--from"), _day(last, "--to")
    if sims < 1 or every < 1 or pilot < 1 or workers < 1:
        raise BacktestError("--sims, --every, --pilot and --workers are 1 or more.")
    if stage not in REPLAY_STAGES:
        raise BacktestError(f"--stage is 2 or 3, and {stage} was asked for.")
    runs = _runs_of(run)
    registry = read_registry(runtime.settings.features)
    config_used = runtime.settings.simulator.at_stage(stage).model_copy(update={"reconcile_sims": pilot})
    pricer = runtime.settings.pricer.at_stage(stage)
    created = datetime.now().astimezone()
    if record_run:
        with visit(runtime.paths) as db:
            check_tables(db)

    def progress(done: int, of: int) -> None:
        if done % 50 == 0 or done == of:
            typer.echo(f"  {done:,} of {of:,} runs played")

    began = time.perf_counter()
    with read_copy(runtime.paths) as db:
        check_dates(db, start, end, holdout)
        markets = market_data(db).markets
        # The season held back gives nothing to its own scoring: its moved lines are read from how
        # results fell around closing lines before it began.
        around = read_around(db, start - timedelta(days=1) if holdout else end, markets)
        if workers == 1:
            replayed = walk_edges(
                db, start, end, runs, registry, config_used, pricer, around, stage=stage,
                sims=sims, every=every, holdout=holdout, progress=progress,
            )  # fmt: skip
        else:
            pieces = pieces_of(
                db, start, end, workers, every, holdout=holdout, size=max(PIECE_GAMES // len(runs), 10)
            )
    if workers > 1:
        settings_of = {
            "run": ",".join(runs), "runs": runs, "registry": registry, "config": config_used,
            "stage": stage, "sims": sims, "every": every, "holdout": holdout, "pricer": pricer,
        }  # fmt: skip
        kept = _pieces_kept(settings_of, runtime, start, end, workers, under="edges")
        if kept is None:
            typer.echo("  The checkout has changes its commit doesn't, so no piece is read back or kept.")
        parts = {at: None if kept is None else _kept_piece(kept, piece) for at, piece in enumerate(pieces)}
        waiting = [at for at, part in parts.items() if part is None]
        if len(waiting) < len(pieces):
            typer.echo(
                f"  {len(pieces) - len(waiting)} of {len(pieces)} pieces were walked before, "
                "and are read back."
            )
        if waiting:
            if kept is not None:
                kept.mkdir(parents=True, exist_ok=True)
            with ProcessPoolExecutor(max_workers=min(workers, len(waiting))) as pool:
                running = {
                    pool.submit(_replay_stretch, runtime.paths, *pieces[at], settings_of, around): at
                    for at in waiting
                }
                for done, part in enumerate(as_completed(running), start=len(pieces) - len(waiting) + 1):
                    at = running[part]
                    piece = parts[at] = part.result()
                    if kept is not None:
                        _keep_piece(kept, pieces[at], piece)
                    typer.echo(f"  {done} of {len(pieces)} pieces walked")
        walked = [part for _, part in sorted(parts.items()) if part is not None]
        replayed = joined_replays(walked) if walked else Replayed(runs, sims, stage)
        replayed.seconds = time.perf_counter() - began
    typer.echo(
        f"Replayed {replayed.games:,} games on {replayed.dates:,} dates, {start} to {end}, at the "
        f"{', '.join(runs)} cutoffs, {sims:,} times each at stage {stage}, in "
        f"{replayed.seconds / 60:.1f} minutes."
    )
    for reason, count in replayed.skipped.items():
        typer.echo(
            f"  {count:,} runs couldn't be played ({reason}). The first: {replayed.first_skip[reason]}"
        )
    for label in runs:
        typer.echo(
            f"  {label}: {replayed.played[label]:,} runs, {replayed.priced[label, 'game_lines']:,} priced "
            f"against game lines and {replayed.priced[label, 'props']:,} against props. "
            f"{replayed.failed[label]:,} failed their run checks and weren't priced. Of "
            f"{replayed.sides[label]:,} sides, {replayed.unpriced[label]:,} had no bettable price."
        )
        if replayed.unconfirmed[label]:
            typer.echo(
                f"    {replayed.unconfirmed[label]:,} of the priced {label} runs had fewer than two teams' "
                "starters confirmed by the cutoff, so the pricer holds their flags as starters_unconfirmed. "
                'They are under that status, and among "flagged, with the holds lifted".'
            )
    error = 0.5 / np.sqrt(sims)
    props = pricer.props
    if pricer.blend:
        # The blend's sampling error is its weight times the model's, so the most weight is the
        # most error.
        most = max(pricer.blend.values())
        typer.echo(
            f"At {sims:,} simulated games a chance near even has a sampling error of {error:.1%}, and "
            f"its blend with the market at most {most:.2f} of that. So a prop is flagged from "
            f"{max(props.flag_edge, props.flag_sampling_errors * most * error):.1%} above the "
            f"break-even, where a live run's 10,000 flag from "
            f"{max(props.flag_edge, props.flag_sampling_errors * most * 0.005):.1%}."
        )
    else:
        typer.echo("No market has a blend weight in config/pricer.toml, so nothing is flagged.")
    table = replayed.table
    if table is None or not len(table):
        typer.echo("No side had a price on offer, so there is no bet to score.")
        raise typer.Exit(1)
    typer.echo("")
    of_the_test = "part 2, the holdout" if holdout else "part 1, development"
    for line in report_lines(table, of_the_test):
        typer.echo(line)
    folder = runtime.paths.writable(runtime.paths.backtests / "edges")
    folder.mkdir(parents=True, exist_ok=True)
    at_stage = "" if stage == 2 else f"stage-{stage}-"
    file = folder / f"bets-{at_stage}{start}-to-{end}-{created:%Y%m%dT%H%M%S}.parquet"
    write_bets(table, file)
    typer.echo("")
    typer.echo(f"Each bet is in {file}")
    if record_run:
        backtest_run_id = f"edges_{created:%Y%m%dT%H%M%S}"
        with visit(runtime.paths) as db:
            record(
                db,
                BacktestRun(
                    backtest_run_id=backtest_run_id,
                    description=(
                        f"Stage {stage} and the pricer replayed at past cutoffs, every priced side scored "
                        "against the close and what happened."
                    ),
                    start_date=start,
                    end_date=end,
                    split=HOLDOUT if holdout else DEVELOPMENT,
                    created_at=created,
                    cutoff_rule=", ".join(runs),
                    layers={
                        "stage": stage,
                        "every": every,
                        "pilot": pilot,
                        # The settings file's own version, as a live run registers it.
                        "pricer": pricer_version(runtime.settings.pricer),
                    },
                    hypothesis=hypothesis,
                    feature_set_id=registry.feature_set_id,
                    n_sims=sims,
                    scores_path=relative(runtime.paths, file),
                    code_commit=runtime.checkout.commit,
                ),
                scores_of(table),
            )
        typer.echo(f"The run is {backtest_run_id} in output.backtest_runs, with its scores by segment.")


@app.command("live")
def live_command(
    context: typer.Context,
    day: Annotated[
        str | None,
        typer.Argument(help="The day the morning chain runs it for. The games before it are scored."),
    ] = None,
    days: Annotated[
        int, typer.Option(help="How many days before that day are scored, each again in its place.")
    ] = 3,
) -> None:
    """Score the live runs of the last days against the close and what happened: a step of the
    morning chain, after the parse step has loaded last night's games.

    For each game of each of the --days days before the day given, today by default, the newest
    live run at each of the morning, afternoon and pre-tip cutoffs is scored: its stored edges
    against the odds snapshots that decide its flags, each as a bet at the best price, against the
    game's closing market probability and its box score; and its stored projections against what
    each player and the game did. A game with no run at a cutoff is counted and scored at the
    cutoffs it has, and a run whose inputs were out of date is scored apart. Each day is scored
    again in its place, so a box score or a close that arrived late is picked up.

    Each day's bets are kept under the backtests folder and its scores written to
    output.backtest_runs and output.backtest_scores as live_ and the date. Every live day so far is
    then scored as one, under the ID live: its flagged bets and their closing line value are the
    third part of the edge confirmation test, read once there are 200 of them. The bets of the
    days before live_test_from in config/pricer.toml are left out of it, as an earlier rule's.

    Then the residual audit writes the misses of 2.5 standard deviations or more of the same days to
    output.residual_flags, each structural or shooting, and leaves the reviewed marks and the notes on
    them alone. The drift alarm works out the last 30 days' closing line value, coverage and bias
    into state/drift.json, which the health summary reads. Last, the working copy is made again, so
    that the Performance and Audit pages have all of it.
    """
    runtime: Runtime = context.obj
    if days < 1:
        raise BacktestError("--days is 1 or more.")
    now = datetime.now().astimezone()
    today = _day(day, "the day") if day is not None else now.astimezone(EASTERN).date()
    paths, pricer, commit = runtime.paths, runtime.settings.pricer, runtime.checkout.commit
    # How results have fallen around closing lines is read from the working copy, which lacks only
    # last night's games, so the database itself isn't held for it. Without a copy that this code
    # can read, it is read from the database a visit at a time, each of a few hundred games.
    yesterday = today - timedelta(days=1)
    try:
        with read_copy(paths) as history:
            around = read_around(history, yesterday, market_data(history).markets)
    except DatabaseError:
        with visit(paths) as db:
            markets, game_ids = market_data(db).markets, games_through(db, yesterday)
        rows: list[tuple[str, float, float]] = []
        for at in range(0, len(game_ids), CLOSES_AT_A_TIME):
            with visit(paths) as db:
                rows.extend(around_rows(db, game_ids[at : at + CLOSES_AT_A_TIME], markets))
        around = Around(rows)
    with visit(paths) as db:
        check_tables(db)
    # Each day visits the database to read its rows and again to write its scores, and scores with
    # it closed, so the lanes that pull and price odds beside this never wait long for it.
    found: list[LiveDay] = [
        score_day(paths, today - timedelta(days=back), pricer, around, now, commit)
        for back in range(days, 0, -1)
    ]
    table, _ = score_to_date(paths, now, commit, pricer.live_test_from)
    audited = audit_days(paths, today - timedelta(days=days), yesterday)
    drifted = drift.update(paths, today, now, pricer.live_test_from)
    # The history pages read the working copy, which the update step made before any of this was scored.
    refresh_working_copy(paths)
    bets = 0
    for one in found:
        if not one.games:
            typer.echo(f"{one.day}: no game with a live run at a cutoff.")
            continue
        count = 0 if one.table is None else len(one.table)
        bets += count
        made = ", ".join(f"{one.runs[label]:,} {label}" for label in RUNS)
        typer.echo(f"{one.day}: {one.games:,} games. Runs scored: {made}. {count:,} bets.")
        for label in RUNS:
            if one.missing[label]:
                typer.echo(f"  {one.missing[label]:,} games had no {label} run.")
            if one.unpriced[label]:
                typer.echo(
                    f"  {one.unpriced[label]:,} {label} runs had no price at the snapshots that decide "
                    "their flags."
                )
        if one.stale:
            typer.echo(f"  {one.stale:,} runs had inputs that were out of date, and are scored apart.")
        if one.pairs:
            typer.echo(f"  {one.pairs:,} runs had an override, and are scored beside the same run without.")
        if one.unsettled:
            typer.echo(f"  {one.unsettled:,} games have no final score yet. They are scored again tomorrow.")
        if one.unkept:
            typer.echo(
                f"  {one.unkept:,} runs no longer have their simulated games. How often their ranges held is "
                "read from the stored percentiles, which is low for a statistic with few values."
            )
    if audited.games:
        kinds = ", ".join(f"{audited.kinds[kind]:,} {kind}" for kind in (STRUCTURAL, SHOOTING))
        typer.echo(
            f"Audited {audited.games:,} finished games: {len(audited.flagged):,} misses of {FLAG_AT} "
            f"standard deviations or more. {kinds}."
        )
    typer.echo(f"The last {drift.DAYS} days, from {drifted.first} to {drifted.last}: {drifted.status}.")
    for check in drifted.checks:
        if check.status != "ok" or check.check == drift.CLV:
            typer.echo(f"  {check.says}")
    if table is not None:
        typer.echo("")
        if pricer.live_test_from is None:
            typer.echo("Every live day so far:")
        else:
            typer.echo(
                f"Every live day from {pricer.live_test_from}, the first flagged by the rule in "
                "config/pricer.toml:"
            )
        for line in report_lines(table, "part 3, live", least=LIVE_BETS):
            typer.echo(line)
    said = ", ".join(f"{one.day}: {sum(one.runs.values()):,} runs" for one in found if one.games)
    report_run(rows=bets, message=said or "no live run to score")
