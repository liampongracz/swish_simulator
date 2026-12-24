"""Group F of the catalog at stage 2: how the five on offense move what a player does with a
chance. So far F1, the usage load, F2, spacing, and F3, creation.

The design is in the Features tab, under "F. Lineup interactions", and in the Possession model
tab, under "How an adjustment is fitted" and "Lineup effects". The choices it left open are in
docs/decisions/2026-12-11-the-five-on-offense.md, and for F3 in
docs/decisions/2026-12-11-creation.md.

A player's rates are earned beside the teammates he usually plays with. Beside others they move:
with shooters around him the lane is open, and with four players who seldom shoot he has to
create more than he is used to. Each feature here is a number worked out for a five, entered as
the design has it: tonight's value less the value the player's rate was earned at, so a player
in his usual lineup gets no adjustment.

- **F1, the usage load**: the sum of the five's usage strengths. A low sum means every player
  ends more chances than he is used to.
- **F2, spacing**: for a player, the made threes for each field goal attempt of his four
  teammates, added up, which is each one's three-point attempt rate times his accuracy.
- **F3, creation**: for a player, the assist rates of his four teammates, added up: how much
  passing he has around him. It moves whether a chance he ended was a turnover, and whether a
  shot he made was assisted.

**What each moves** is fitted across the league, once a week: the log odds of what a player did
with a chance are those of his own rate, plus a slope times the feature's distance from his
usual. Five things are fitted, as the possession model draws them: whether an attempt in the
half court was a three, whether a two was at the rim, whether an attempt at the rim that drew no
foul went in, whether one from elsewhere did, and whether a chance he ended was a turnover.

**His own rate and his usual are of one season.** A player's rate, and the usual load and
spacing around him, are his own over a season, so a slope is read only from how he did beside
different teammates within it. Who he is, and how he changed from one season to the next, are
not in it.

**Spacing is fitted on top of the load.** A five of starters has more of both, so the two would
share one effect between them. The load's slopes are fitted first, and spacing's with the load's
part already in, so spacing is what is left once the load is known. A weight in each entry says
how much of its slopes the possession model uses.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from swish.features import fits, queries
from swish.features.context import Value
from swish.features.define import Asked, feature, tuning_of
from swish.features.known import refit_day
from swish.features.offense import (
    EVEN,
    ON_THE_FLOOR,
    ZONES,
    EndedByFives,
    ended_by_fives,
    fit_strengths,
    garbage_time_rule,
)
from swish.features.shares import LINEUP_WEIGHT

# This season's chances and last season's.
SEASONS = 2
THREE, RIM, RIM_MAKE, OTHER_MAKE, TURNOVER = "three", "rim", "rim_make", "other_make", "turnover"
ASSISTED = "assisted"
# What a slope is fitted for, and the ones spacing has: the design gives it no part in turnovers.
OUTCOMES = (THREE, RIM, RIM_MAKE, OTHER_MAKE, TURNOVER)
SPACED = (THREE, RIM, RIM_MAKE, OTHER_MAKE)
# What creation has a slope for: the turnover, and whether a make was assisted, which the load
# and spacing have none for.
CREATED = (TURNOVER, ASSISTED)
# A player's own rate of a season is pulled toward the league's by this many tries, and his made
# threes for each attempt by this many attempts: next to nothing, as each is his own average.
_OWN_K = 10.0
_SPACING_K = 50.0
# And his assist rate of a season by this many makes of his teammates, as C9's k has it.
_CREATION_K = 60.0
# A season's strengths, for the load, are pulled toward an average player's by this many chances
# and fitted until none moves by this much, as C13's are.
_STRENGTH_K = 1.0
_SETTLED = 1e-7
_RIM_AT = ZONES.index(queries.RIM)
_THREES_AT = tuple(place for place, zone in enumerate(ZONES) if zone.endswith("three"))


def load_effect_on(outcome: str) -> str:
    """The name of the value that gives the usage load's slope for one outcome."""
    return f"load_effect_on_{outcome}"


def creation_effect_on(outcome: str) -> str:
    """The name of creation's slope for one of ``CREATED``."""
    return f"creation_effect_on_{outcome}"


def spacing_effect_on(outcome: str) -> str:
    """The name of the value that gives spacing's slope for one outcome."""
    return f"spacing_effect_on_{outcome}"


@dataclass(frozen=True)
class Rows:
    """What each player did beside each four teammates in a season, a row for each: the place of
    the player's season among ``own``, which has each player and season once, the five by their
    places in ``own`` (a teammate with no row of his own in the season is at -1), and the counts
    as ``queries.SHOTS_BY_FIVES`` has them, ``clean`` and ``made`` with a column for each zone,
    and ``makes`` and ``assisted`` the same of his made field goals and the ones assisted."""

    own: np.ndarray
    shooter: np.ndarray
    five: np.ndarray
    ended: np.ndarray
    turnovers: np.ndarray
    attempts: np.ndarray
    threes: np.ndarray
    at_rim: np.ndarray
    clean: np.ndarray
    made: np.ndarray
    makes: np.ndarray
    assisted: np.ndarray


def laid_rows(rows: Sequence[Sequence[Any]]) -> Rows:
    """What ``queries.SHOTS_BY_FIVES`` gives, as arrays: one row or more, in its order."""
    counted = np.array(rows, dtype=np.int64).reshape(len(rows), -1)
    played, five, player = counted[:, 0], counted[:, 1:6], counted[:, 6]
    # A player's season as one number, so that each has a place.
    span = int(counted[:, 1:7].max()) + 1
    own, shooter = np.unique(played * span + player, return_inverse=True)
    five_at = np.searchsorted(own, played[:, None] * span + five)
    inside = np.minimum(five_at, len(own) - 1)
    five_at = np.where(own[inside] == played[:, None] * span + five, inside, -1)
    width = 2 * len(ZONES)
    zones = counted[:, 12 : 12 + width].reshape(len(rows), len(ZONES), 2).astype(np.float64)
    credits = counted[:, 12 + width :].reshape(len(rows), len(ZONES), 2).astype(np.float64)
    ended, turnovers, attempts, threes, at_rim = (
        counted[:, place].astype(np.float64) for place in range(7, 12)
    )
    return Rows(
        np.column_stack([own % span, own // span]),
        shooter.ravel(),
        five_at,
        ended,
        turnovers,
        attempts,
        threes,
        at_rim,
        zones[:, :, 0],
        zones[:, :, 1],
        credits[:, :, 0],
        credits[:, :, 1],
    )


def rows_of(asked: Asked) -> Rows | None:
    """The rows of this season and last, as of the refit day. None before any chance. They are
    read once for a reader and not kept from week to week: what is kept is each fit."""
    season = asked.game.season

    def read() -> Rows | None:
        rows = asked.known.rows(
            queries.SHOTS_BY_FIVES,
            [season - SEASONS + 1, season, refit_day(asked.cutoff), *garbage_time_rule()],
        )
        return laid_rows(rows) if rows else None

    return asked.known.once(("shots by fives", season), read)


def _own_rate(own: np.ndarray, won: np.ndarray, tried: np.ndarray, many: int) -> np.ndarray:
    """Each row's player's own log odds over his season, pulled toward the league's by a few
    tries. Where the league has none, even odds."""
    league = float(won.sum() / tried.sum()) if tried.sum() > 0 else 0.5
    league = min(max(league, 1e-6), 1 - 1e-6)
    rate = (np.bincount(own, won, many) + _OWN_K * league) / (np.bincount(own, tried, many) + _OWN_K)
    odds: np.ndarray = np.log(rate / (1.0 - rate))[own]
    return odds


@dataclass(frozen=True)
class Tried:
    """One outcome's rows: whose season each is, how many tries and successes, and each row's
    player's own log odds."""

    own: np.ndarray
    won: np.ndarray
    tried: np.ndarray
    odds: np.ndarray
    # The rows of ``Rows`` these are, in their order.
    at: np.ndarray


def tried_for(rows: Rows, outcome: str) -> Tried:
    """The tries and successes of one outcome, with each player's own rate of his season."""
    many, every = len(rows.own), np.arange(len(rows.shooter))
    if outcome in (OTHER_MAKE, ASSISTED):
        # Each zone has a rate of its own, and its rows are laid end to end: for a make, each
        # zone away from the rim, and for the assist, every zone.
        parts = []
        for place in range(len(ZONES)):
            if outcome == ASSISTED:
                won, tried = rows.assisted[:, place], rows.makes[:, place]
            elif place != _RIM_AT:
                won, tried = rows.made[:, place], rows.clean[:, place]
            else:
                continue
            parts.append((rows.shooter, won, tried, _own_rate(rows.shooter, won, tried, many), every))
        own, won, tried, odds, at = (np.concatenate(columns) for columns in zip(*parts, strict=True))
        return Tried(own, won, tried, odds, at)
    won, tried = {
        THREE: (rows.threes, rows.attempts),
        RIM: (rows.at_rim, rows.attempts - rows.threes),
        RIM_MAKE: (rows.made[:, _RIM_AT], rows.clean[:, _RIM_AT]),
        TURNOVER: (rows.turnovers, rows.ended),
    }[outcome]
    return Tried(rows.shooter, won, tried, _own_rate(rows.shooter, won, tried, many), every)


def from_usual(rows: Rows, around: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """A number of each row's five, as its distance from what its player usually had around him
    in his season, and each player's usual: the average over his rows, by the chances he ended."""
    many = len(rows.own)
    ended = np.bincount(rows.shooter, rows.ended, many)
    usual = np.bincount(rows.shooter, rows.ended * around, many) / np.where(ended > 0, ended, 1.0)
    return around - usual[rows.shooter], usual


def strengths_by_season(asked: Asked) -> dict[tuple[int, int], float]:
    """Each player's usage strength of each of his seasons, by the player and the season: fitted
    for the season with every game alike, as of the refit day. It is worked out once for the
    week, for every feature that sets a five against its players' strengths."""

    def fit() -> dict[tuple[int, int], float]:
        read: EndedByFives | None = ended_by_fives(asked)
        of: dict[tuple[int, int], float] = {}
        if read is None:
            return of
        chances = read.ended.sum(axis=1)
        for season in np.unique(read.season):
            mine = (read.season == season) & (chances > 0)
            if not mine.any():
                continue
            players, places = np.unique(read.fives[mine], return_inverse=True)
            places = places.reshape(-1, ON_THE_FLOOR)
            prior = np.full(len(players), EVEN)
            fitted = fit_strengths(
                places, read.ended[mine], np.ones(places.shape), prior, _STRENGTH_K, _SETTLED
            ).strength
            for player, strength in zip(players.tolist(), fitted.tolist(), strict=True):
                of[int(player), int(season)] = float(strength)
        return of

    return asked.known.weekly(("usage strengths of seasons", asked.game.season), fit)


def season_strengths(asked: Asked, rows: Rows) -> np.ndarray:
    """Each player's usage strength of each of his seasons, in the order of ``rows.own``: fitted
    for the season with every game alike. ``EVEN`` for a player the fit of his season hasn't."""
    of = strengths_by_season(asked)
    return np.array([of.get((int(player), int(season)), EVEN) for player, season in rows.own], dtype=float)


def load_of(asked: Asked, rows: Rows) -> np.ndarray:
    """The usage load of each row's five: the sum of its players' strengths of the season."""
    strengths = season_strengths(asked, rows)
    each = np.where(rows.five >= 0, strengths[np.maximum(rows.five, 0)], EVEN)
    load: np.ndarray = each.sum(axis=1)
    return load


@dataclass(frozen=True)
class Spacing:
    """Each player's made threes for each attempt in each of his seasons, in the order of
    ``Rows.own``, and the league's."""

    of: np.ndarray
    league: float


def spacing_of(rows: Rows) -> Spacing:
    """What each player gives his teammates in room: the threes he made for each field goal
    attempt that drew no foul, over his season, pulled toward the league's by a few attempts."""
    many = len(rows.own)
    threes = rows.made[:, _THREES_AT].sum(axis=1)
    attempts = rows.clean.sum(axis=1)
    league = float(threes.sum() / attempts.sum()) if attempts.sum() > 0 else 0.0
    mine = np.bincount(rows.shooter, threes, many) + _SPACING_K * league
    return Spacing(mine / (np.bincount(rows.shooter, attempts, many) + _SPACING_K), league)


def around(rows: Rows, spacing: "Spacing | Creation") -> np.ndarray:
    """The spacing around each row's player, or the creation: his four teammates' added up. A
    teammate with no row of his own in the season has the league's."""
    each = np.where(rows.five >= 0, spacing.of[np.maximum(rows.five, 0)], spacing.league)
    summed: np.ndarray = each.sum(axis=1) - spacing.of[rows.shooter]
    return summed


@dataclass(frozen=True)
class Slopes:
    """What one fit gives: each outcome's slope, and the tries it was read from."""

    of: dict[str, float]
    tries: dict[str, int]


_NO_SLOPES = Slopes({}, {})


def _fit_load(asked: Asked) -> Slopes:
    rows = rows_of(asked)
    if rows is None:
        return _NO_SLOPES
    apart, _ = from_usual(rows, load_of(asked, rows))
    k = fits.penalty_of(asked)
    slopes, tries = {}, {}
    for outcome in OUTCOMES:
        tried = tried_for(rows, outcome)
        slopes[outcome] = fits.slope(apart[tried.at], tried.won, tried.tried, tried.odds, k)
        tries[outcome] = int(tried.tried.sum())
    return Slopes(slopes, tries)


@feature("F1", tuned=(LINEUP_WEIGHT,))
def usage_load(asked: Asked) -> Iterator[Value]:
    """Usage sum (F1): what the sum of a five's usage strengths does to the player who ends a
    chance.

    The sum itself is worked out by the possession model from the five's strengths (C1), which
    also gives each player the sum he usually plays in. Here are the slopes: for each of
    ``OUTCOMES``, ``load_effect_on_`` and its name is how far the log odds move for each 1 the
    five's sum is above the player's usual. A five of average players sums to 1. Each is fitted
    across the league on this season and last as of the latest Monday, from how each player did
    beside different teammates within a season, and pulled toward nothing by k tries. The sample
    is the tries it was read from.

    The game has ``lineup_weight``, how much of the slopes the possession model uses. A slope is
    missing before the league has a chance.
    """
    fitted = fits.fitted_once(asked, _fit_load)
    yield asked.value(LINEUP_WEIGHT, asked.tuned(LINEUP_WEIGHT))
    for outcome in OUTCOMES:
        yield asked.value(load_effect_on(outcome), fitted.of.get(outcome), sample=fitted.tries.get(outcome))


@dataclass(frozen=True)
class Spaced:
    """What spacing's fit gives: its slopes, each player's made threes for each attempt this
    season and the spacing he usually has around him, by player, and the league's."""

    slopes: Slopes
    spacing: dict[int, float]
    usual: dict[int, float]
    league: float | None


_NOT_SPACED = Spaced(_NO_SLOPES, {}, {}, None)


def _fit_spacing(asked: Asked, load: dict[str, float]) -> Spaced:
    rows = rows_of(asked)
    if rows is None:
        return _NOT_SPACED
    room = spacing_of(rows)
    apart, usual = from_usual(rows, around(rows, room))
    loaded, _ = from_usual(rows, load_of(asked, rows))
    k = fits.penalty_of(asked)
    slopes, tries = {}, {}
    for outcome in SPACED:
        tried = tried_for(rows, outcome)
        # The load's part is already in, so spacing is what is left once the load is known.
        odds = tried.odds + load.get(outcome, 0.0) * loaded[tried.at]
        slopes[outcome] = fits.slope(apart[tried.at], tried.won, tried.tried, odds, k)
        tries[outcome] = int(tried.tried.sum())
    now = np.flatnonzero(rows.own[:, 1] == asked.game.season)
    ended = np.bincount(rows.shooter, rows.ended, len(rows.own))
    return Spaced(
        Slopes(slopes, tries),
        {int(rows.own[place, 0]): float(room.of[place]) for place in now},
        {int(rows.own[place, 0]): float(usual[place]) for place in now if ended[place] > 0},
        room.league,
    )


@feature("F2", needs=("F1",), tuned=(LINEUP_WEIGHT,))
def spacing(asked: Asked) -> Iterator[Value]:
    """Spacing (F2): the room a player's four teammates give him, and what it does to his shots.

    ``spacing`` is given for every player on either roster: the threes he made for each field goal
    attempt this season, which is his three-point attempt rate times his accuracy, pulled toward
    the league's by a few attempts. A player with no attempt this season has the league's,
    ``league_spacing``. ``usual_spacing`` is what his four teammates' added up to over the chances
    he ended this season: the room his rates were earned in. It is missing for a player who ended
    none.

    For each of ``SPACED``, ``spacing_effect_on_`` and its name is how far the log odds move for
    each 1 the spacing around him is above his usual. Each is fitted across the league on this
    season and last as of the latest Monday, with the usage load's part (F1) already in, and
    pulled toward nothing by k tries. The sample is the tries it was read from.

    The game has ``lineup_weight``, how much of the slopes the possession model uses. Everything
    but the weight is missing before the league has a chance.
    """
    load = {
        outcome: value.number
        for value in asked.built.get("F1", ())
        for outcome in OUTCOMES
        if value.name == load_effect_on(outcome) and value.number is not None
    }
    key = ("fit", asked.feature_id, asked.game.season, tuning_of(asked.settings), tuple(sorted(load.items())))
    fitted = asked.known.weekly(key, lambda: _fit_spacing(asked, load))
    yield asked.value(LINEUP_WEIGHT, asked.tuned(LINEUP_WEIGHT))
    league = fitted.league
    yield asked.value("league_spacing", None if league is None else round(league, fits.DECIMALS))
    for outcome in SPACED:
        yield asked.value(
            spacing_effect_on(outcome), fitted.slopes.of.get(outcome), sample=fitted.slopes.tries.get(outcome)
        )
    if league is None:
        return
    for team_id, player_id in asked.known.rows(queries.ROSTERS_OF, [asked.game.game_id]):
        yield asked.value(
            "spacing",
            round(fitted.spacing.get(player_id, league), fits.DECIMALS),
            team_id=team_id,
            player_id=player_id,
        )
        usual = fitted.usual.get(player_id)
        yield asked.value(
            "usual_spacing",
            None if usual is None else round(usual, fits.DECIMALS),
            team_id=team_id,
            player_id=player_id,
        )


# F3: creation.


@dataclass(frozen=True)
class Creation:
    """Each player's assist rate in each of his seasons, in the order of ``Rows.own``, and the
    league's."""

    of: np.ndarray
    league: float


def creation_of(asked: Asked, rows: Rows) -> Creation:
    """What each player gives his teammates in passing: the share of their makes he assisted
    while he was on the floor, over his season, pulled toward the league's by a few makes."""
    season = asked.game.season
    read = asked.known.rows(
        queries.ASSISTS_BY_SEASON,
        [season - SEASONS + 1, season, refit_day(asked.cutoff), *garbage_time_rule()],
    )
    made = sum(int(teammates) for _, _, teammates, _ in read)
    league = sum(int(assists) for *_, assists in read) / made if made else 0.0
    counted = {
        (int(player), int(played)): (int(teammates), int(assists))
        for played, player, teammates, assists in read
    }
    rates = np.full(len(rows.own), league)
    for place, (player, played) in enumerate(rows.own.tolist()):
        teammates, assists = counted.get((player, played), (0, 0))
        rates[place] = (assists + _CREATION_K * league) / (teammates + _CREATION_K)
    return Creation(rates, league)


@dataclass(frozen=True)
class Created:
    """What creation's fit gives: its slopes, each player's assist rate this season and the
    creation he usually has around him, by player, and the league's."""

    slopes: Slopes
    creation: dict[int, float]
    usual: dict[int, float]
    league: float | None


_NOT_CREATED = Created(_NO_SLOPES, {}, {}, None)


def _fit_creation(asked: Asked, load: float) -> Created:
    rows = rows_of(asked)
    if rows is None:
        return _NOT_CREATED
    passing = creation_of(asked, rows)
    apart, usual = from_usual(rows, around(rows, passing))
    loaded, _ = from_usual(rows, load_of(asked, rows))
    k = fits.penalty_of(asked)
    slopes, tries = {}, {}
    for outcome in CREATED:
        tried = tried_for(rows, outcome)
        # The load's part of the turnover is already in. It has none of the assist.
        odds = tried.odds + (load * loaded[tried.at] if outcome == TURNOVER else 0.0)
        slopes[outcome] = fits.slope(apart[tried.at], tried.won, tried.tried, odds, k)
        tries[outcome] = int(tried.tried.sum())
    now = np.flatnonzero(rows.own[:, 1] == asked.game.season)
    ended = np.bincount(rows.shooter, rows.ended, len(rows.own))
    return Created(
        Slopes(slopes, tries),
        {int(rows.own[place, 0]): float(passing.of[place]) for place in now},
        {int(rows.own[place, 0]): float(usual[place]) for place in now if ended[place] > 0},
        passing.league,
    )


@feature("F3", needs=("F1",), tuned=(LINEUP_WEIGHT,))
def creation(asked: Asked) -> Iterator[Value]:
    """Creation (F3): the passing a player's four teammates give him, and what it does to his
    turnovers and to how many of his makes are assisted.

    ``creation`` is given for every player on either roster: the share of his teammates' makes he
    assisted while he was on the floor this season, pulled toward the league's by a few makes. A
    player with no chance this season has the league's, ``league_creation``. ``usual_creation``
    is what his four teammates' added up to over the chances he ended this season: the passing
    his rates were earned in. It is missing for a player who ended none.

    For each of ``CREATED``, ``creation_effect_on_`` and its name is how far the log odds move
    for each 1 the creation around him is above his usual: whether a chance he ended was a
    turnover, and whether a shot he made was assisted. Each is fitted across the league on this
    season and last as of the latest Monday, on top of each player's own rate of a season, with
    the usage load's part of the turnover (F1) already in, and pulled toward nothing by k tries.
    The sample is the tries it was read from.

    The game has ``lineup_weight``, how much of the slopes the possession model uses. Everything
    but the weight is missing before the league has a chance.
    """
    load = next(
        (
            value.number
            for value in asked.built.get("F1", ())
            if value.name == load_effect_on(TURNOVER) and value.number is not None
        ),
        0.0,
    )
    key = ("fit", asked.feature_id, asked.game.season, tuning_of(asked.settings), load)
    fitted = asked.known.weekly(key, lambda: _fit_creation(asked, load))
    yield asked.value(LINEUP_WEIGHT, asked.tuned(LINEUP_WEIGHT))
    league = fitted.league
    yield asked.value("league_creation", None if league is None else round(league, fits.DECIMALS))
    for outcome in CREATED:
        yield asked.value(
            creation_effect_on(outcome),
            fitted.slopes.of.get(outcome),
            sample=fitted.slopes.tries.get(outcome),
        )
    if league is None:
        return
    for team_id, player_id in asked.known.rows(queries.ROSTERS_OF, [asked.game.game_id]):
        yield asked.value(
            "creation",
            round(fitted.creation.get(player_id, league), fits.DECIMALS),
            team_id=team_id,
            player_id=player_id,
        )
        usual = fitted.usual.get(player_id)
        yield asked.value(
            "usual_creation",
            None if usual is None else round(usual, fits.DECIMALS),
            team_id=team_id,
            player_id=player_id,
        )
