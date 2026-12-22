"""F7 of the catalog, at stage 3: familiarity. Step 3.4, a candidate.

The design is in the Features tab, row F7: the possessions the five and each pair of them have
played together. A lineup that has played together a lot may do better than its players' own
numbers add up to, and one thrown together may do worse; whether it does is for the backtest of
stage 3 to say. What was chosen is in docs/decisions/2026-12-15-matchups-and-familiarity.md.

- **F7, familiarity.** For each of the two teams, ``possessions``: the possessions of both teams in
  its games of this season whose results were known, the preseason's left out. The table
  ``Familiarity`` has, for each five of each team whose players are all on tonight's roster, the
  possessions they have played together this season, and the same for each pair of players. A
  possession is counted at both ends: the team's own and the other team's, as a stint gives them.

**What it does to a chance** is fitted across the league once a week, as the usage load (F1) and
spacing (F2) are, for the same five things: the log odds of what a player did with a chance are those of
his own rate of the season, plus a slope times how far his five's familiarity is from what he usually
had around him, with the parts of the load and spacing already in. A five has two numbers: ``of_pairs``,
the average over its ten pairs of the log of 1 plus their possessions together, and ``of_five``, the log
of 1 plus its own. Logs, because the first possessions together should count for more than the
thousandth. The pairs' slope is fitted first, as every five but a season's first has some, and the
five's on top of it. In the fit each is as it was before the game the chance was played in.
"""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations

import numpy as np

from swish.features import fits, queries
from swish.features.context import Value
from swish.features.define import Asked, feature, tuning_of
from swish.features.known import refit_day
from swish.features.lineups import (
    OUTCOMES,
    SEASONS,
    Rows,
    around,
    from_usual,
    laid_rows,
    load_effect_on,
    load_of,
    spacing_effect_on,
    spacing_of,
    tried_for,
)
from swish.features.offense import garbage_time_rule
from swish.features.tables import Given, Table


def five_effect_on(outcome: str) -> str:
    """The name of the value that gives the five's own slope for one outcome."""
    return f"five_effect_on_{outcome}"


def pairs_effect_on(outcome: str) -> str:
    """The name of the value that gives the slope of a five's pairs for one outcome."""
    return f"pairs_effect_on_{outcome}"


def of_five(possessions: float) -> float:
    """A five's familiarity: the log of 1 plus the possessions it has played together."""
    return float(np.log1p(possessions))


def of_pairs(possessions: Sequence[float]) -> float:
    """The familiarity of a five's pairs: the average of the log of 1 plus each one's possessions."""
    return float(np.log1p(np.asarray(possessions, dtype=float)).mean())


@dataclass(frozen=True)
class Familiarity(Table):
    """The possessions players of tonight's two rosters have played together this season, at both
    ends of the floor. ``fives`` is keyed by the team and its five from the lowest id up, and
    ``pairs`` by the team and the two players, the lower id first. A five or a pair that hasn't
    played together has no entry: its possessions are none."""

    fives: dict[tuple[int, ...], int]
    pairs: dict[tuple[int, int, int], int]


def familiarity(
    stints: list[tuple[int, tuple[int, ...], int]], rosters: dict[int, frozenset[int]]
) -> tuple[dict[int, int], Familiarity]:
    """Each team's possessions, and its fives' and pairs' possessions together, from its stints:
    the team, the five on the floor, and the possessions of both teams. Only fives and pairs of
    players on the team's roster are kept, each from the lowest id up whatever order it came in."""
    totals: dict[int, int] = {}
    fives: dict[tuple[int, ...], int] = {}
    pairs: dict[tuple[int, int, int], int] = {}
    for team, five, possessions in stints:
        totals[team] = totals.get(team, 0) + possessions
        roster = rosters.get(team, frozenset())
        on_it = tuple(sorted(player for player in five if player in roster))
        if len(on_it) == len(five) == 5:
            fives[(team, *on_it)] = fives.get((team, *on_it), 0) + possessions
        for one, other in combinations(on_it, 2):
            pairs[team, one, other] = pairs.get((team, one, other), 0) + possessions
    return totals, Familiarity(dict(sorted(fives.items())), dict(sorted(pairs.items())))


@dataclass(frozen=True)
class _Fitted:
    """F7's fit: each outcome's slope for the five and for its pairs, with the tries behind them, and
    each player's usual familiarity this season, his five's and its pairs', by player."""

    five: dict[str, float]
    pairs: dict[str, float]
    tries: dict[str, int]
    usual: dict[int, tuple[float, float]]


_NOT_FITTED = _Fitted({}, {}, {}, {})


def _by_five(asked: Asked) -> tuple[Rows, np.ndarray, np.ndarray] | None:
    """What each player did beside each four teammates in each game of this season and last before the
    refit day, with the familiarity of the five and of its pairs before that game, a number a row.
    Read once for a reader, as the lineup slopes' rows are."""
    season = asked.game.season
    window = [season - SEASONS + 1, season, refit_day(asked.cutoff)]

    def read() -> tuple[Rows, np.ndarray, np.ndarray] | None:
        shots = asked.known.rows(queries.SHOTS_BY_FIVES_AND_GAMES, [*window, *garbage_time_rule()])
        if not shots:
            return None
        before = {
            (str(game_id), tuple(five)): (of_five(together), of_pairs(pairs))
            for game_id, five, together, pairs in asked.known.rows(queries.TOGETHER_BEFORE, window)
        }
        found = np.array([before.get((str(row[-1]), tuple(row[1:6])), (0.0, 0.0)) for row in shots])
        return laid_rows([row[:-1] for row in shots]), found[:, 0], found[:, 1]

    return asked.known.once(("shots by fives and games", season), read)


def _fit(asked: Asked, load: Mapping[str, float], room: Mapping[str, float]) -> _Fitted:
    read = _by_five(asked)
    if read is None:
        return _NOT_FITTED
    rows, five, pairs = read
    k = fits.penalty_of(asked)
    loaded, _ = from_usual(rows, load_of(asked, rows))
    spaced, _ = from_usual(rows, around(rows, spacing_of(rows)))
    apart_five, usual_five = from_usual(rows, five)
    apart_pairs, usual_pairs = from_usual(rows, pairs)
    of_the_five, of_the_pairs, tries = {}, {}, {}
    for outcome in OUTCOMES:
        tried = tried_for(rows, outcome)
        # The load's and spacing's parts are in, so familiarity is what is left once they are known.
        odds = (
            tried.odds + load.get(outcome, 0.0) * loaded[tried.at] + room.get(outcome, 0.0) * spaced[tried.at]
        )
        by_pairs = fits.slope(apart_pairs[tried.at], tried.won, tried.tried, odds, k)
        odds = odds + by_pairs * apart_pairs[tried.at]
        of_the_pairs[outcome] = by_pairs
        of_the_five[outcome] = fits.slope(apart_five[tried.at], tried.won, tried.tried, odds, k)
        tries[outcome] = int(tried.tried.sum())
    ended = np.bincount(rows.shooter, rows.ended, len(rows.own))
    now = np.flatnonzero((rows.own[:, 1] == asked.game.season) & (ended > 0))
    return _Fitted(
        of_the_five,
        of_the_pairs,
        tries,
        {
            int(rows.own[place, 0]): (
                round(float(usual_five[place]), fits.DECIMALS),
                round(float(usual_pairs[place]), fits.DECIMALS),
            )
            for place in now
        },
    )


def _slopes(asked: Asked, feature_id: str, name_of: Mapping[str, str]) -> dict[str, float]:
    """The slopes another feature gave, by outcome."""
    given = {value.name: value.number for value in asked.built.get(feature_id, ())}
    return {outcome: number for outcome, name in name_of.items() if (number := given.get(name)) is not None}


@feature("F7", needs=("F1", "F2"))
def lineup_familiarity(asked: Asked) -> Iterator[Value | Given]:
    """Familiarity (F7): for each of the two teams, ``possessions``, the possessions of both teams in
    its games of this season so far, and ``fives_played``, how many fives of tonight's roster have
    played together. With them the table ``Familiarity``, once a five or a pair of the two rosters
    has played together: a table with nothing in it isn't given.

    For each of ``swish.features.lineups.OUTCOMES``, ``pairs_effect_on_`` and its name is how far the
    log odds move for each 1 that the familiarity of the five's pairs (``of_pairs``) is above what the
    player usually has around him, and ``five_effect_on_`` and its name the same for the five's own
    (``of_five``) on top of that. Each is pulled toward nothing by k tries, and its sample is the tries
    it was read from. ``usual_pairs`` and ``usual_five`` are what each player on the two rosters has
    had around him over the chances he ended this season, missing for one who ended none.
    """
    rosters: dict[int, set[int]] = {asked.game.home_team_id: set(), asked.game.away_team_id: set()}
    for team, player in asked.known.rows(queries.ROSTERS_OF, [asked.game.game_id]):
        rosters.setdefault(int(team), set()).add(int(player))
    stints = [
        (int(team), tuple(int(player) for player in five), int(possessions))
        for team, five, possessions in asked.known.rows(queries.STINTS_OF_THE_TEAMS, [asked.game.game_id])
    ]
    totals, table = familiarity(stints, {team: frozenset(players) for team, players in rosters.items()})
    for team in (asked.game.home_team_id, asked.game.away_team_id):
        yield asked.value("possessions", totals.get(team, 0), team_id=team)
        yield asked.value("fives_played", sum(1 for five in table.fives if five[0] == team), team_id=team)

    load = _slopes(asked, "F1", {outcome: load_effect_on(outcome) for outcome in OUTCOMES})
    room = _slopes(asked, "F2", {outcome: spacing_effect_on(outcome) for outcome in OUTCOMES})
    key = (
        "fit", asked.feature_id, asked.game.season, tuning_of(asked.settings),
        tuple(sorted(load.items())), tuple(sorted(room.items())),
    )  # fmt: skip
    fitted = asked.known.weekly(key, lambda: _fit(asked, load, room))
    for outcome in OUTCOMES:
        tries = fitted.tries.get(outcome)
        yield asked.value(pairs_effect_on(outcome), fitted.pairs.get(outcome), sample=tries)
        yield asked.value(five_effect_on(outcome), fitted.five.get(outcome), sample=tries)
    for team, players in sorted(rosters.items()):
        for player in sorted(players):
            five, pairs = fitted.usual.get(player, (None, None))
            yield asked.value("usual_five", five, team_id=team, player_id=player)
            yield asked.value("usual_pairs", pairs, team_id=team, player_id=player)
    if table.fives or table.pairs:
        yield asked.table(table)
