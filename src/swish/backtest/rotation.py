"""Step 2.1a scored: who is on the floor at each half minute, from a team's edited templates.

The design is in the Minutes and rotation tab, under "Order of building" and "Evaluation". Step
2.1a is scored by log loss on who is on the floor by game minute, and by the realism checks. What
was chosen here is in docs/decisions/2026-12-11-rotation-templates.md.

**What is scored.** For each team of each finished game, the templates are made from the game's
context at the run's cutoff, for the players who were in uniform: who was available in the box
score, which is what the simulator's own draw of the roster stands in for. So this scores the
rotation given the roster, and not the roster. Each player in uniform is then given a chance of
being on the floor at each half-minute step of regulation, the share of the templates' weight
that has him on, and it is set against whether he was.

**Three versions** are scored on the same rows, by log loss for each player and step:

- ``FLAT``: every step alike. A player's chance is his share of the game's minutes, from stage
  1's minutes and his chance of entering. It knows how long he plays and nothing of when.
- ``AS_PLAYED``: the same rotations with the same weights, as they were played: nobody replaced
  and no minutes fitted.
- ``EDITED``: the templates.

A template says a player is on the floor or isn't, and thirty of them can give a chance of none
to something that happens. Every version's chance is held ``FLOOR`` away from none and from
certain, the same for the three.

**The realism checks** set the templates beside what was played on four things a loss can miss:
how long the five who started were on the floor together, how long each pair of teammates were,
how many times a player came on, and how long a spell lasts. The first is also given by quarter,
and for the templates as they were played before they were edited for tonight, which says how
much of what the edits lose is theirs. And each player's minutes in the
templates are set beside what stage 1 gave him, which the stages must agree on, and beside what
he played.
"""

import math
from collections import defaultdict
from collections.abc import Hashable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.draws import Draw, only
from swish.backtest.errors import BacktestError
from swish.backtest.templates import ENOUGH
from swish.backtest.walk import HOLDOUT_SEASON, REGULAR_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Context, Registry, context_from, read_registry
from swish.features.arithmetic import REGULATION_SECONDS
from swish.features.known import Known
from swish.features.rotations import (
    ON_THE_FLOOR,
    STEPS,
    Rotations,
    margins_on_the_grid,
    on_the_grid,
    spells_of,
)
from swish.models.baseline import REGULATION_MINUTES
from swish.models.errors import RotationError
from swish.models.rotation import STEPS_A_MINUTE, Templates, fits, on_the_floor, templates_for, tonight

STAGE = 2
FLAT, AS_PLAYED, EDITED = "every step alike", "the rotations as played", "the edited templates"
# Every chance of being on the floor is held this far from none and from certain.
FLOOR = 0.02
# The two groups a team's game is scored in: by whether enough of its library fit.
COVERED, SHORT = f"{ENOUGH} or more rotations fit", f"fewer than {ENOUGH} fit"
# A game's truth is read through the feature builder's reader, opened at this time the day after.
_READ_AT = time(12)


def rotation_registry(features: FeaturesSettings, also: Sequence[str] = ()) -> Registry:
    """The registry with stage 1's features and the rotations (B13) built, and nothing else of
    stage 2 but the features of ``also``: the templates read no other. The feature set it names
    is its own."""
    keep = [
        feature_id
        for feature_id, entry in features.features.items()
        if entry.stage == 1 or feature_id == "B13" or feature_id in also
    ]
    kept = [feature_id for feature_id in keep if features.features[feature_id].status != "dropped"]
    return read_registry(only(features, kept))


@dataclass
class Measure:
    """One thing measured in the templates and in what was played, over some team-games: the sum
    of each, the sum of how far apart they were, and how many were measured."""

    templates: float = 0.0
    played: float = 0.0
    apart: float = 0.0
    rows: int = 0

    def add(self, templates: float, played: float, rows: int = 1, apart: float | None = None) -> None:
        self.templates += templates
        self.played += played
        self.apart += abs(templates - played) if apart is None else apart
        self.rows += rows


TOGETHER, PAIRS, ENTRIES, SPELL, SPELL_SPREAD = (
    "minutes the starting five played together",
    "minutes a pair of teammates shared",
    "times a player came on",
    "length of a spell, in minutes",
    "spread of a spell's length, in minutes",
)
QUARTERS_TOGETHER = tuple(f"  in quarter {quarter}" for quarter in range(1, 5))
UNEDITED = "  before the templates were edited"
CHECKS = (TOGETHER, *QUARTERS_TOGETHER, UNEDITED, PAIRS, ENTRIES, SPELL, SPELL_SPREAD)
STAGE_1, PLAYED = "stage 1's minutes", "the minutes played"


@dataclass
class Rotated:
    """What a walk of the rotations gives.

    ``losses`` has, for all the team-games and for each of ``COVERED`` and ``SHORT``, the edited
    templates against each of the other two versions: the edited as a ``Draw``'s players and the
    other as its league. ``by_quarter`` has the edited against every step alike for each quarter.
    ``checks`` has each realism check, and ``minutes`` how far a player's minutes in the
    templates were from stage 1's and from what he played, with stage 1's own distance from what
    he played under ``FLAT``.

    ``teams`` counts the team-games scored, ``without_stints`` those whose game has no whole
    rotation loaded, and ``without_library`` those the templates couldn't be made for.
    """

    run: str
    losses: dict[str, dict[str, Draw]] = field(
        default_factory=lambda: {
            group: {other: Draw() for other in (FLAT, AS_PLAYED)} for group in ("all", COVERED, SHORT)
        }
    )
    by_quarter: list[Draw] = field(default_factory=lambda: [Draw() for _ in range(4)])
    checks: dict[str, Measure] = field(default_factory=lambda: {check: Measure() for check in CHECKS})
    minutes: dict[str, Measure] = field(
        default_factory=lambda: {name: Measure() for name in (STAGE_1, PLAYED, FLAT)}
    )
    games: int = 0
    dates: int = 0
    teams: int = 0
    without_stints: int = 0
    without_library: int = 0


def _losses(chance: np.ndarray, on: np.ndarray) -> np.ndarray:
    """The penalty for each player and step: minus the log of the chance given to what happened."""
    held = np.clip(chance, FLOOR, 1.0 - FLOOR)
    lost: np.ndarray = -np.log(np.where(on, held, 1.0 - held))
    return lost


def _spells(fives: np.ndarray) -> list[int]:
    """The length in steps of every spell of one rotation, from its fives by step."""
    return [stop - start for _, start, stop in spells_of(fives.tolist())]


def _shared(on: np.ndarray) -> np.ndarray:
    """The steps each pair of players were on the floor together, from who was on at each step."""
    floor = on.astype(float)
    together: np.ndarray = floor @ floor.T
    return together


def score_team(
    rotated: Rotated,
    day: date,
    context: Context,
    team_id: int,
    in_uniform: Sequence[int],
    played: Sequence[Sequence[int]],
) -> None:
    """Score one team's templates against the fives it had on the floor at each step. A player
    who was on the floor is counted as in uniform, whatever the box score has of him."""
    player_ids = sorted({*in_uniform, *(player_id for five in played for player_id in five)})
    try:
        templates = templates_for(context, team_id, player_ids, [True] * len(player_ids))
    except RotationError:
        rotated.without_library += 1
        return
    night = tonight(context, team_id, dict.fromkeys(player_ids, True))
    place_of = {player_id: place for place, player_id in enumerate(player_ids)}
    on = np.zeros((len(player_ids), STEPS), dtype=bool)
    for step, five in enumerate(played):
        on[[place_of[player_id] for player_id in five], step] = True

    # The three versions' chances.
    edited = on_the_floor(templates)
    expected = np.array([night.minutes[player_id] * night.chances[player_id] for player_id in player_ids])
    expected[[place_of[player_id] for player_id in night.starters]] = [
        night.minutes[player_id] for player_id in night.starters
    ]
    share = expected * ON_THE_FLOOR / expected.sum() if expected.sum() > 0 else expected
    flat = np.repeat(np.minimum(share, 1.0)[:, None], STEPS, axis=1)
    library = context.table("B13", Rotations)
    assert library is not None
    by_game = {rotation.game_id: rotation for rotation in library.by_team[team_id]}
    as_played = np.zeros_like(edited)
    for game_id, weight in zip(templates.game_ids, templates.weights, strict=True):
        for player_id, start, stop in by_game[game_id].spells:
            if player_id in place_of:
                as_played[place_of[player_id], start:stop] += weight

    fitting = sum(fits(rotation, night.starters, player_ids) for rotation in library.by_team[team_id])
    lost = _losses(edited, on)
    rows = int(on.size)
    for group in ("all", COVERED if fitting >= ENOUGH else SHORT):
        for other, chance in ((FLAT, flat), (AS_PLAYED, as_played)):
            rotated.losses[group][other].add_losses(
                day, float(lost.sum()), float(_losses(chance, on).sum()), rows
            )
    quarter = STEPS // 4
    for place, draw in enumerate(rotated.by_quarter):
        steps = slice(place * quarter, (place + 1) * quarter)
        draw.add_losses(
            day, float(lost[:, steps].sum()), float(_losses(flat, on)[:, steps].sum()), int(on[:, steps].size)
        )
    unedited = np.array([by_game[game_id].fives() for game_id in templates.game_ids])
    _check(rotated, templates, on, np.array(played), unedited)
    in_templates = edited.sum(axis=1) / STEPS_A_MINUTE
    actual = on.sum(axis=1) / STEPS_A_MINUTE
    stage_1 = share * REGULATION_MINUTES
    compared: tuple[tuple[str, np.ndarray, np.ndarray], ...] = (
        (STAGE_1, in_templates, stage_1),
        (PLAYED, in_templates, actual),
        (FLAT, stage_1, actual),
    )
    for name, ours, theirs in compared:
        rotated.minutes[name].add(
            float(ours.sum()), float(theirs.sum()), len(player_ids), float(np.abs(ours - theirs).sum())
        )
    rotated.teams += 1


def _together(fives: np.ndarray) -> np.ndarray:
    """At each step of each rotation, whether the five on the floor is the five that started."""
    ordered = np.sort(fives, axis=-1)
    together: np.ndarray = (ordered == ordered[..., :1, :]).all(axis=-1)
    return together


def _check(
    rotated: Rotated, templates: Templates, on: np.ndarray, played: np.ndarray, unedited: np.ndarray
) -> None:
    """The realism checks of one team's game: each thing in the templates, by their weights, and
    in what was played. ``unedited`` are the templates' fives as they were played."""
    weights = templates.weights
    together = _together(templates.fives)
    actual = _together(played)
    rotated.checks[TOGETHER].add(
        float(weights @ together.sum(axis=1)) / STEPS_A_MINUTE, float(actual.sum()) / STEPS_A_MINUTE
    )
    quarter = STEPS // 4
    for place, check in enumerate(QUARTERS_TOGETHER):
        steps = slice(place * quarter, (place + 1) * quarter)
        rotated.checks[check].add(
            float(weights @ together[:, steps].sum(axis=1)) / STEPS_A_MINUTE,
            float(actual[steps].sum()) / STEPS_A_MINUTE,
        )
    rotated.checks[UNEDITED].add(
        float(weights @ _together(unedited).sum(axis=1)) / STEPS_A_MINUTE,
        float(actual.sum()) / STEPS_A_MINUTE,
    )
    players = on.shape[0]
    shared = np.zeros((players, players))
    lengths: list[tuple[float, int]] = []
    entries = 0.0
    for fives, weight in zip(templates.fives, weights, strict=True):
        floor = np.zeros((players, STEPS), dtype=bool)
        floor[fives, np.arange(STEPS)[:, None]] = True
        shared += weight * _shared(floor)
        spells = _spells(fives)
        lengths += [(weight, length) for length in spells]
        entries += weight * (len(spells) - ON_THE_FLOOR)
    pairs = np.triu_indices(players, 1)
    truth = _shared(on)
    rotated.checks[PAIRS].add(
        float(shared[pairs].sum()) / STEPS_A_MINUTE,
        float(truth[pairs].sum()) / STEPS_A_MINUTE,
        len(pairs[0]),
        float(np.abs(shared - truth)[pairs].sum()) / STEPS_A_MINUTE,
    )
    real = _spells(played)
    rotated.checks[ENTRIES].add(entries, float(len(real) - ON_THE_FLOOR))
    weight_sum = math.fsum(weight for weight, _ in lengths)
    mean = math.fsum(weight * length for weight, length in lengths) / weight_sum
    spread = math.sqrt(math.fsum(weight * (length - mean) ** 2 for weight, length in lengths) / weight_sum)
    rotated.checks[SPELL].add(mean / STEPS_A_MINUTE, float(np.mean(real)) / STEPS_A_MINUTE)
    rotated.checks[SPELL_SPREAD].add(spread / STEPS_A_MINUTE, float(np.std(real)) / STEPS_A_MINUTE)


@dataclass(frozen=True)
class TeamGame:
    """One team's game of a walk: its game's context at the run's cutoff, and what the day after
    showed. ``in_uniform`` are the players who were available in the box score. ``played`` is the
    five it had on the floor at each step, None where the game has no whole rotation loaded, and
    ``margins`` its own margin as each step began, None where the game has no possession loaded.
    ``fouls`` are its personal fouls of regulation in the order they were called: the period, the
    seconds from the tip and the player.
    """

    day: date
    context: Context
    team_id: int
    in_uniform: tuple[int, ...]
    played: list[list[int]] | None
    margins: list[int] | None
    fouls: tuple[tuple[int, float, int], ...] = ()


def walked(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Iterator[list[TeamGame]]:
    """Walk the finished games from ``first`` to ``last`` date by date: each date's team-games,
    two for a game, each with its game's context at the run's cutoff. A date's truth is read only
    once its contexts are built.

    ``db`` is a connection from ``swish.db.read_copy``.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``.
    """
    by_date: defaultdict[date, defaultdict[datetime, list[str]]] = defaultdict(lambda: defaultdict(list))
    for game_date, game_id, tip_at, season in db.execute(
        queries.GAMES_TO_WALK, [first, last, list(season_types)]
    ).fetchall():
        if season == HOLDOUT_SEASON and not holdout:
            raise BacktestError(
                f"{first} to {last} reaches into {season}-{(season + 1) % 100:02d}, the season held back. "
                "It is scored once, when a stage is finished, and never to tune or to choose."
            )
        if tip_at is not None:
            by_date[game_date][cutoff_of(run, game_date, tip_at)].append(game_id)

    remembered: dict[Hashable, Any] = {}
    for game_date in sorted(by_date):
        contexts: dict[str, Context] = {}
        for cutoff, game_ids in sorted(by_date[game_date].items()):
            with Known(db, cutoff, remembered) as known:
                for game_id in game_ids:
                    contexts[game_id] = context_from(known, registry, game_id, stage=STAGE)
        # Only now is the date's truth read.
        games = sorted(contexts)
        after = datetime.combine(game_date + timedelta(days=1), _READ_AT, tzinfo=EASTERN)
        with Known(db, after) as known:
            stints = known.rows(queries.ROTATIONS_PLAYED, [games, REGULATION_SECONDS])
            scores = known.rows(queries.MARGINS_PLAYED, [games, REGULATION_SECONDS])
            called = known.rows(queries.FOULS_PLAYED, [games, REGULATION_SECONDS])
        available: defaultdict[tuple[str, int], list[int]] = defaultdict(list)
        for game_id, team_id, player_id, was_available in db.execute(
            queries.WHO_WAS_AVAILABLE, [games]
        ).fetchall():
            if was_available:
                available[game_id, team_id].append(player_id)
        by_team: defaultdict[tuple[str, int], list[tuple[float, float, Sequence[int]]]] = defaultdict(list)
        for game_id, home, away, start, end, home_five, away_five in stints:
            by_team[game_id, home].append((float(start), float(end), home_five))
            by_team[game_id, away].append((float(start), float(end), away_five))
        possessions: defaultdict[str, list[tuple[float, int]]] = defaultdict(list)
        for game_id, start, margin in scores:
            possessions[game_id].append((float(start), int(margin)))
        fouls: defaultdict[tuple[str, int], list[tuple[int, float, int]]] = defaultdict(list)
        for game_id, team_id, player_id, period, elapsed in called:
            fouls[game_id, int(team_id)].append((int(period), float(elapsed), int(player_id)))
        team_games = []
        for game_id in games:
            game = contexts[game_id].game
            home_margins = margins_on_the_grid(possessions[game_id]) if game_id in possessions else None
            for team_id, sign in ((game.home_team_id, 1), (game.away_team_id, -1)):
                team_games.append(
                    TeamGame(
                        game_date,
                        contexts[game_id],
                        team_id,
                        tuple(available[game_id, team_id]),
                        on_the_grid(by_team.get((game_id, team_id), [])),
                        None if home_margins is None else [sign * margin for margin in home_margins],
                        tuple(fouls[game_id, team_id]),
                    )
                )
        yield team_games


def walk_rotations(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Rotated:
    """Score the templates of every team in the finished games from ``first`` to ``last``, date by
    date, each from its game's context at the run's cutoff.

    ``db`` is a connection from ``swish.db.read_copy``, and the registry one from
    ``rotation_registry``. A date's rotations are read only once its templates are made.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``.
    """
    rotated = Rotated(run)
    for team_games in walked(db, first, last, run, registry, season_types=season_types, holdout=holdout):
        for one in team_games:
            if one.played is None:
                rotated.without_stints += 1
            else:
                score_team(rotated, one.day, one.context, one.team_id, one.in_uniform, one.played)
        rotated.games += len(team_games) // 2
        rotated.dates += 1
    return rotated
