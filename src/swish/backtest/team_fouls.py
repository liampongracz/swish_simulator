"""Scoring the team's foul tendency: step 2.3b of the possession model for the fouls, on games held
out.

The design is in the Features tab, under "E. Team tendencies": E5 is a team's defensive fouls
beyond the players' own rates. Each game's context is built from what was known at the run's
cutoff, and the game's own tries, chances and fouls are then read and set against it twice: with
the players' rates alone, and with what the defending team adds to them. The first is the
reference the teams' numbers have to beat. What was chosen is in
docs/decisions/2026-12-11-the-team-foul-tendency.md.

- ``SHOOTING``: whether each try drew a shooting foul, against the shooter's own rate moved by the
  five defenders' (``swish.models.against.fouled_on``). One row for each try, by log loss.
- ``OTHER``: how many fouls not on a shot each team drew in the game, against the chance of one
  summed over its chances with the fives that were on the floor
  (``swish.models.other_fouls.foul_chance``). One row for each team in each game, by the loss of
  a count: what was expected, less what happened times its natural log. It is lowest where what
  was expected is what happens on average.

A try or a chance with other than five listed on a side is left out, with heaves and garbage
time, as the features leave them out.
"""

import math
from collections import defaultdict
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.draws import RATE_FEATURES, Draw, registry_of
from swish.backtest.errors import BacktestError
from swish.backtest.tendencies import Against, _loss, band_of
from swish.backtest.walk import HOLDOUT_SEASON, REGULAR_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Context, Registry, context_from
from swish.features.known import Known
from swish.features.offense import garbage_time_rule
from swish.models import against
from swish.models.draws import Offense, offense
from swish.models.other_fouls import foul_chance, other_fouls_of
from swish.models.team_fouls import more_other_fouls, more_shooting_fouls, team_fouls

SHOOTING, OTHER = "team shooting fouls", "team fouls not on a shot"
SCORED = (SHOOTING, OTHER)
FEATURES = (*RATE_FEATURES, "C6", "D4", "D7", "E5")
STAGE = 2
# How far the defending team was expected to move things from what the players' rates give, in
# the bands what was expected is shown by: the chance that a try draws a shooting foul, and the
# fouls not on a shot a team draws in a game.
SHOOTING_BANDS = (-0.02, -0.005, 0.005, 0.02)
OTHER_BANDS = (-1.0, -0.3, 0.3, 1.0)
_READ_AT = time(12)
# An expected count is held this far off nothing, so that its log is a number.
_LEAST = 1e-6


def team_fouls_registry(features: FeaturesSettings, keep: Sequence[str] = FEATURES) -> Registry:
    """The registry with only the rates of a chance, the fouls and the team's tendency built."""
    return registry_of(features, keep)


def count_loss(expected: float, happened: int) -> float:
    """The loss of a count against what was expected of it: the expected, less the count times its
    natural log. It is a Poisson count's log loss, less a part that is the same whatever was
    expected."""
    held = max(expected, _LEAST)
    return held - happened * math.log(held)


@dataclass(frozen=True)
class Added:
    """What is added to the log odds of each kind of foul against one defense: under what is
    scored, and under the reference it is scored against, which adds nothing unless it says so."""

    shooting: float
    other: float
    shooting_before: float = 0.0
    other_before: float = 0.0


# What is added against each defending team in one game, by the team.
Adds = Callable[[int], Added]


def of_the_teams(context: Context) -> Adds | None:
    """What a game's context adds for each defending team: the team's own tendency, against the
    players' rates alone. None where the context has no number of E5."""
    teams = team_fouls(context)
    if teams is None:
        return None
    return lambda defense_team_id: Added(
        more_shooting_fouls(teams, defense_team_id), more_other_fouls(teams, defense_team_id)
    )


@dataclass
class TeamFouled:
    """What a walk of the team's foul tendency gives, or a walk of anything else that moves the
    two kinds of foul.

    ``names`` are what the two scores are called, the shooting fouls first, and ``bands`` the
    edges each is shown by. ``draws`` has each of ``names``: with what is scored in under
    ``players``, and the reference under ``league``. For the team's tendency that is the
    defending team's own against the players' rates alone. ``by`` has, for each, what was
    expected under each and what happened by the band it was expected to be moved by: ``teams``
    with it in and ``league`` without. For the shooting fouls a row is a try and for the others a
    team in a game.

    ``games`` counts the games walked, ``without_numbers`` those whose context had no number to
    add or no rate to start from, and ``without_chances`` those with no chance loaded.
    """

    run: str
    names: tuple[str, str] = SCORED
    bands: tuple[tuple[float, ...], tuple[float, ...]] = (SHOOTING_BANDS, OTHER_BANDS)
    draws: dict[str, Draw] = field(default_factory=dict)
    by: dict[str, defaultdict[int, Against]] = field(default_factory=dict)
    games: int = 0
    dates: int = 0
    without_numbers: int = 0
    without_chances: int = 0

    def __post_init__(self) -> None:
        for name in self.names:
            self.draws.setdefault(name, Draw())
            self.by.setdefault(name, defaultdict(Against))


def score_tries(
    scored: TeamFouled,
    day: date,
    rates: Offense,
    defended: against.Defense,
    added: Added,
    defenders: Sequence[int],
    player_id: int,
    value: int,
    tries: int,
    fouls: int,
) -> None:
    """Score one player's tries of one value against one five: ``fouls`` of ``tries`` drew a
    shooting foul."""
    alone = against.fouled_on(rates, defended, player_id, value, defenders, added.shooting_before)
    moved = against.fouled_on(rates, defended, player_id, value, defenders, added.shooting)
    name = scored.names[0]
    scored.draws[name].add_losses(day, _loss(moved, fouls, tries), _loss(alone, fouls, tries), tries)
    band = band_of(moved - alone, scored.bands[0])
    scored.by[name][band].add(moved * tries, alone * tries, fouls, tries)


# One team's chances in a game against one five: the team on defense, the two fives and the count.
Chances = tuple[int, Sequence[int], Sequence[int], int]


def score_chances(
    scored: TeamFouled, day: date, context: Context, adds: Adds, chances: Sequence[Chances], drawn: int
) -> bool:
    """Score the fouls not on a shot one team drew in one game, ``drawn`` of them, over its
    chances by the fives on the floor. False where the context has no rate for them."""
    player_ids = sorted({int(player) for _, mine, theirs, _ in chances for player in (*mine, *theirs)})
    given = other_fouls_of(context, player_ids)
    if given is None:
        return False
    place_of = {player_id: place for place, player_id in enumerate(given.player_ids)}

    def places(fives: Sequence[Sequence[int]]) -> np.ndarray:
        return np.array([[place_of[int(player)] for player in five] for five in fives], dtype=np.int64)

    attacking = places([mine for _, mine, _, _ in chances])
    defending = places([theirs for _, _, theirs, _ in chances])
    counts = np.array([count for *_, count in chances], dtype=float)
    added = [adds(defense_team_id) for defense_team_id, *_ in chances]
    before = np.array([one.other_before for one in added])
    more = np.array([one.other for one in added])
    alone = float((foul_chance(given, attacking, defending, before) * counts).sum())
    moved = float((foul_chance(given, attacking, defending, more) * counts).sum())
    name = scored.names[1]
    scored.draws[name].add_losses(day, count_loss(moved, drawn), count_loss(alone, drawn))
    scored.by[name][band_of(moved - alone, scored.bands[1])].add(moved, alone, drawn)
    return True


def walk_team_fouls_each(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registries: Sequence[Registry],
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
    adds: Callable[[Context], Adds | None] = of_the_teams,
    names: tuple[str, str] = SCORED,
    bands: tuple[tuple[float, ...], tuple[float, ...]] = (SHOOTING_BANDS, OTHER_BANDS),
) -> list[TeamFouled]:
    """Score the team's foul tendency on the finished games from ``first`` to ``last``, date by
    date, each game from its context at the run's cutoff, once under each registry.

    ``db`` is a connection from ``swish.db.read_copy``. Each registry is one from
    ``team_fouls_registry``, or any that builds the features scored. The registries share one
    reader. A date's tries, chances and fouls are read only once its contexts are built, through
    the feature builder's reader opened the day after.

    ``adds`` gives what a game's context adds against each defending team, and the reference it
    is scored against: the team's own tendency against the players' rates alone, unless another
    is handed in. ``names`` and ``bands`` are what the two scores are called and shown by.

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

    every = [TeamFouled(run, names, bands) for _ in registries]
    fits: dict[Hashable, Any] = {}
    for game_date in sorted(by_date):
        contexts: list[dict[str, Context]] = [{} for _ in registries]
        for cutoff, game_ids in sorted(by_date[game_date].items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    for under, registry in zip(contexts, registries, strict=True):
                        under[game_id] = context_from(known, registry, game_id, stage=STAGE)
        # Only now is the date's truth read.
        games = sorted(game_id for game_ids in by_date[game_date].values() for game_id in game_ids)
        after = datetime.combine(game_date + timedelta(days=1), _READ_AT, tzinfo=EASTERN)
        chances: defaultdict[tuple[str, int], list[Chances]] = defaultdict(list)
        with Known(db, after) as known:
            tries = known.rows(queries.TRIES_PLAYED, [games, *garbage_time_rule()])
            for game_id, team_id, defense_team_id, mine, theirs, count in known.rows(
                queries.CHANCES_BY_FIVES_PLAYED, [games, *garbage_time_rule()]
            ):
                chances[game_id, int(team_id)].append((int(defense_team_id), mine, theirs, int(count)))
            drawn = {
                (game_id, int(team_id)): int(count)
                for game_id, team_id, count in known.rows(
                    queries.OTHER_FOULS_DRAWN_PLAYED, [games, *garbage_time_rule()]
                )
            }
        seen = {game_id for game_id, _ in chances}
        for scored, under in zip(every, contexts, strict=True):
            read = {game_id: adds(context) for game_id, context in under.items()}
            unread = {game_id for game_id, added in read.items() if added is None}
            for game_id, defense_team_id, defenders, player_id, value, count, fouls in tries:
                context, added = under[game_id], read[game_id]
                rates, defended = offense(context), against.defense(context)
                if added is None or rates is None or defended is None:
                    unread.add(game_id)
                    continue
                score_tries(
                    scored, game_date, rates, defended, added(int(defense_team_id)),
                    [int(player) for player in defenders], int(player_id), int(value), int(count), int(fouls),
                )  # fmt: skip
            for (game_id, team_id), mine in sorted(chances.items()):
                added = read[game_id]
                if added is None or not score_chances(
                    scored, game_date, under[game_id], added, mine, drawn.get((game_id, team_id), 0)
                ):
                    unread.add(game_id)
            scored.games += len(games)
            scored.dates += 1
            scored.without_numbers += len(unread)
            scored.without_chances += len(set(games) - seen)
    return every


def walk_team_fouls(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> TeamFouled:
    """Score the team's foul tendency under one registry, as ``walk_team_fouls_each`` does under
    each of several."""
    [scored] = walk_team_fouls_each(
        db, first, last, run, [registry], season_types=season_types, holdout=holdout
    )
    return scored
