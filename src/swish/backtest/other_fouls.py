"""Step 2.6a scored: the fouls that aren't on a shot, on games held out.

The design is in the Possession model tab, under "Build steps and tests": step 2.6a is judged by
fouls and free throws per game, which wait for simulated games. This scores what the draw starts
from. Each game's context is built from what was known at the run's cutoff, and the game's own
chances and fouls are then read, through the feature builder's reader opened the day after. What
was chosen is in docs/decisions/2026-12-11-other-fouls.md.

- ``FOULS``: how many fouls not on a shot each team drew in the game, against the chance of one
  summed over its chances with the fives that were on the floor (``swish.models.other_fouls``).
  One row for each team in each game, by absolute error, with the players' own rates against the
  league's rate for every chance.
- ``CHARGED``: which of the five defenders was charged, and ``DRAWER``: which of the five on
  offense drew it. One row for each such foul with the player among the five, by log loss, each
  player's own rate against one chance in five.
- ``AT_THE_LINE``: how many of a team's chances ended at the line with no shooting foul, against
  the chance of a foul times the league's share of them that do. It is shown and not scored: the
  penalty is stage 3's.

- ``KINDS``: every personal foul of the games walked by its kind, so that the kinds the
  possession model draws can be seen to add up to the box scores' personal fouls: shooting fouls,
  fouls not on a shot, offensive fouls, double fouls, and the rest, which are the offense's own
  that aren't offensive fouls or are in no possession.

A chance that was a heave or in garbage time is left out, as the features leave it out, and so is
a foul in garbage time. Only C6 and D7 are built, so a season takes a few minutes.
"""

from collections import defaultdict
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.draws import Draw, registry_of
from swish.backtest.errors import BacktestError
from swish.backtest.tendencies import Against
from swish.backtest.walk import HOLDOUT_SEASON, REGULAR_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Context, Registry, context_from
from swish.features.known import Known
from swish.features.offense import ON_THE_FLOOR, garbage_time_rule
from swish.models.other_fouls import OtherFouls, charged, drawer, foul_chance, of_the_league, other_fouls_of
from swish.models.other_fouls import to_the_line as share_to_the_line

FOULS, CHARGED, DRAWER, AT_THE_LINE = "fouls drawn", "who is charged", "who drew it", "at the line"
SCORED = (FOULS, CHARGED, DRAWER)
FEATURES = ("C6", "D7")
STAGE = 2
# How far from the league's a team was expected to be, in fouls drawn in a game, in the bands what
# was expected is shown by.
BANDS = (-1.0, -0.4, 0.4, 1.0)
# Every personal foul is one of these, the first being all of them.
KINDS = ("personal fouls", "shooting fouls", "fouls not on a shot", "offensive fouls", "double fouls")
_READ_AT = time(12)

# A chance as it was played: the team with the ball, the five on offense and the five on defense,
# and whether it ended at the line with no shooting foul.
Chance = tuple[int, Sequence[int], Sequence[int], bool]
# A foul not on a shot: the team with the ball, the two fives, who was charged and who drew it.
Foul = tuple[int, Sequence[int], Sequence[int], int, int | None]


def other_fouls_registry(features: FeaturesSettings) -> Registry:
    """The registry with only the fouls drawn (C6) and committed (D7) built."""
    return registry_of(features, FEATURES)


def band_of(apart: float) -> int:
    """The place of the band a difference from the league's falls in."""
    return sum(apart >= edge for edge in BANDS)


@dataclass
class Fouled:
    """What a walk of the fouls not on a shot gives.

    ``draws`` has each of ``SCORED`` with the players' rates as a ``Draw``'s players and the
    league's as its league. ``by`` has the fouls a team was expected to draw and drew, by the band
    of ``BANDS`` it was expected in, and ``at_the_line`` the chances that ended at the line with
    no shooting foul, expected and played.

    ``teams`` counts the team-games scored, ``without_rates`` the games whose context had no
    league rate, and ``without_chances`` those with no chance loaded. ``unplaced`` counts the
    fouls whose player charged wasn't among the five on defense, and ``undrawn`` those the feed
    names no player of the five on offense for. ``kinds`` has how many personal fouls the games
    had, by ``KINDS``.
    """

    run: str
    draws: dict[str, Draw] = field(default_factory=lambda: {name: Draw() for name in SCORED})
    by: list[Against] = field(default_factory=lambda: [Against() for _ in range(len(BANDS) + 1)])
    at_the_line: Against = field(default_factory=Against)
    kinds: dict[str, int] = field(default_factory=lambda: dict.fromkeys(KINDS, 0))
    games: int = 0
    dates: int = 0
    teams: int = 0
    without_rates: int = 0
    without_chances: int = 0
    unplaced: int = 0
    undrawn: int = 0


def _places(given: OtherFouls, fives: Sequence[Sequence[int]]) -> np.ndarray:
    place_of = {player_id: place for place, player_id in enumerate(given.player_ids)}
    return np.array([[place_of[int(player_id)] for player_id in five] for five in fives], dtype=np.int64)


def score_game(
    fouled: Fouled, day: date, context: Context, chances: Sequence[Chance], fouls: Sequence[Foul]
) -> None:
    """Score one game: the fouls each team drew, who was charged and who drew each."""
    whole = [chance for chance in chances if len(chance[1]) == len(chance[2]) == ON_THE_FLOOR]
    player_ids = sorted(
        {int(player_id) for _, offense, defense, _ in whole for player_id in (*offense, *defense)}
    )
    given = other_fouls_of(context, player_ids)
    if given is None:
        fouled.without_rates += 1
        return
    league = of_the_league(given)
    by_team: defaultdict[int, list[Chance]] = defaultdict(list)
    for chance in whole:
        by_team[chance[0]].append(chance)
    drawn: defaultdict[int, int] = defaultdict(int)
    known = set(player_ids)
    for offense_team_id, offense, defense, charged_id, drawn_id in fouls:
        drawn[offense_team_id] += 1
        if len(defense) == ON_THE_FLOOR and charged_id in defense and set(map(int, defense)) <= known:
            place = [int(player_id) for player_id in defense].index(charged_id)
            share = float(charged(given, _places(given, [defense]))[0, place])
            fouled.draws[CHARGED].add(day, share, 1.0 / ON_THE_FLOOR)
        else:
            fouled.unplaced += 1
        if (
            drawn_id is not None
            and len(offense) == ON_THE_FLOOR
            and drawn_id in offense
            and set(map(int, offense)) <= known
        ):
            place = [int(player_id) for player_id in offense].index(drawn_id)
            share = float(drawer(given, _places(given, [offense]))[0, place])
            fouled.draws[DRAWER].add(day, share, 1.0 / ON_THE_FLOOR)
        else:
            fouled.undrawn += 1
    to_the_line = share_to_the_line(given)
    for team_id, mine in sorted(by_team.items()):
        attacking = _places(given, [chance[1] for chance in mine])
        defending = _places(given, [chance[2] for chance in mine])
        expected = float(foul_chance(given, attacking, defending).sum())
        usual = float(foul_chance(league, attacking, defending).sum())
        happened = drawn.get(team_id, 0)
        fouled.draws[FOULS].add_losses(day, abs(expected - happened), abs(usual - happened))
        fouled.by[band_of(expected - usual)].add(expected, usual, happened)
        ended = sum(chance[3] for chance in mine)
        fouled.at_the_line.add(expected * to_the_line, usual * to_the_line, ended, len(mine))
        fouled.teams += 1


def walk_other_fouls(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Fouled:
    """Score the fouls not on a shot of the finished games from ``first`` to ``last``, date by
    date, each game from its context at the run's cutoff.

    ``db`` is a connection from ``swish.db.read_copy``, and the registry one from
    ``other_fouls_registry``. A date's chances and fouls are read only once its contexts are
    built, through the feature builder's reader opened the day after.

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

    fouled = Fouled(run)
    fits: dict[Hashable, Any] = {}
    for game_date in sorted(by_date):
        contexts: dict[str, Context] = {}
        for cutoff, game_ids in sorted(by_date[game_date].items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    contexts[game_id] = context_from(known, registry, game_id, stage=STAGE)
        # Only now is the date's truth read.
        games = sorted(contexts)
        after = datetime.combine(game_date + timedelta(days=1), _READ_AT, tzinfo=EASTERN)
        chances: defaultdict[str, list[Chance]] = defaultdict(list)
        fouls: defaultdict[str, list[Foul]] = defaultdict(list)
        with Known(db, after) as known:
            for game_id, team_id, offense, defense, at_the_line in known.rows(
                queries.OTHER_CHANCES_PLAYED, [games, *garbage_time_rule()]
            ):
                chances[game_id].append((int(team_id), offense, defense, bool(at_the_line)))
            for game_id, team_id, offense, defense, charged_id, drawn_id in known.rows(
                queries.OTHER_FOULS_PLAYED, [games, *garbage_time_rule()]
            ):
                fouls[game_id].append((int(team_id), offense or (), defense or (), int(charged_id), drawn_id))
            ((*counts,),) = known.rows(queries.FOUL_KINDS_PLAYED, [games])
            for kind, count in zip(KINDS, counts, strict=True):
                fouled.kinds[kind] += int(count or 0)
        for game_id in games:
            if game_id in chances:
                score_game(fouled, game_date, contexts[game_id], chances[game_id], fouls[game_id])
            else:
                fouled.without_chances += 1
        fouled.games += len(games)
        fouled.dates += 1
    return fouled
