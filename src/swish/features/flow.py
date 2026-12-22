"""Step 3.1 of the catalog, at stage 3: how a possession flows. H6, the start type and the time in
the chance, E8, second-chance shots, and H7, the end of a period.

The design is in the Features tab, rows E1, E2, E8, H6 and H7, in the Possession model tab, where
"each stage 3 term is fitted with the stage 2 log-odds, transition included, as a fixed starting
point", and in the Simulator tab, where a chance cut short by the end of a period "is drawn from a
league table" at stage 2 and stage 3 "replaces this with two-for-ones and heaves". What was chosen
is in docs/decisions/2026-12-15-the-flow-of-a-possession.md.

- **H6, the start type.** Pace (E1) and transition (E2) by how the possession began, which the
  catalog has at stage 3 and E1 and E2 give pooled at stage 2. They are H6's, so E1's and E2's
  values, and every stage 2 context, stay as they were. Each is one ridge regression as E1's is: a
  team's seconds to the end of a chance that began one way, in one game, are the league's for that
  start, plus its effect on offense, plus the opponent's on defense, plus an effect of each team for
  that start, which is pulled toward nothing harder (``start_k``), so a team with few chances of one
  kind keeps its own pace. With them, ``StartShifts``: what the start type and the band of the shot
  clock a chance ended in do to the log odds of a turnover, a three, a two at the rim, a make and an
  assisted make, beyond the player's own rate of the season in the half court or in transition, and
  the league's turnovers charged to no player, a shot clock violation among them, by start and
  band. Its shift for a chance after an offensive rebound is the league's, and E8 doesn't give it
  again.
- **E8, second-chance shots.** On a chance after an offensive rebound, what each team on offense
  and on defense adds to the log odds of a three, of a two at the rim and of a make, beyond the
  shooter's own rates and the league's shift for a second chance, which is H6's. With it
  ``SecondChances``, the league's shot mix and accuracy by zone on first chances and on second
  ones.
- **H7, the end of a period.** ``EndOfPeriod``: for the chances that begin with less than a shot
  clock left in a period, by the seconds left, how often the horn ends them, how often they end in
  a heave and in each other way, how long they take, how much of what is left they leave to the
  next chance and what they score, for the first three quarters and for the fourth and overtime
  apart, and for those two by the margin of the team with the ball too: a team ahead lets the clock
  run out and one behind shoots at once. The chances a defense fouled on purpose are in none of
  those, since they are E7's. How often a heave is thrown is fitted from 2025-26 on for a game of
  that season or later, since the NBA stopped charging a missed heave to the shooter then and heaves
  doubled; an earlier game reads the seasons before.

The shot clock isn't in the play-by-play. A chance begins with 24 seconds, or 14 after an offensive
rebound, and its length stands in for the time it has run. It ended early before a third of that
clock had run (``EARLY_SHARE``), and late from five sixths of it on (``LATE_SHARE``). A chance the
horn ended is left out of every count but H7's, since the clock chose how it ended, and so is a
later chance of a possession after a dead ball, mostly one the offense kept the ball for after free
throws (``queries.A_FRESH_START``), whose start type isn't the first chance's.

**Transition** (E2) enters every one of the shifts' offsets the same way: each player's own rate of
each outcome is his rate in the half court or his rate in transition, as the chance was, the second
pulled toward his first moved as the league's moves in transition. So a start's shift and an early
band's are what is left beyond transition for every outcome, and ``StartShifts`` gives the league's
own move in transition beside them, for a starting point that has none of it.
"""

from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, cast

from swish.features import fits, queries
from swish.features.context import Value
from swish.features.define import Asked, feature, tuning_of
from swish.features.known import refit_day
from swish.features.late_game import FOUL_MARGINS, QUICK_SECONDS, margin_band
from swish.features.offense import OFFSEASON_GAMES, garbage_time_rule
from swish.features.tables import Given, Table
from swish.features.team_strength import PLAYOFFS

# How a possession or a chance begins, as the possession builder has it.
START_TYPES = (
    "made_shot",
    "defensive_rebound",
    "live_turnover",
    "dead_ball",
    "period_start",
    "offensive_rebound",
)
# The starts with the ball won in play, which transition (E2) is about.
WON_IN_PLAY = ("defensive_rebound", "live_turnover")
SECOND_CHANCE = "offensive_rebound"
# The bands of the shot clock a chance ended in, and the two clocks.
BANDS = ("early", "middle", "late")
MIDDLE = 1
CLOCKS = (24, 14)
EARLY_SHARE = 1 / 3
LATE_SHARE = 5 / 6
# What the shifts are on: whether a chance a player ended was a turnover, whether an attempt was a
# three, whether a two was at the rim, whether an attempt that drew no foul went in, and whether a
# make was assisted.
TURNOVER, THREE, RIM, MAKE, ASSISTED = "turnover", "three", "rim", "make", "assisted"
OUTCOMES = (TURNOVER, THREE, RIM, MAKE, ASSISTED)
ZONE_OUTCOMES = (THREE, RIM, MAKE)
# This season's games and last season's.
SEASONS = 2
# Last season counts for this much of a chance in a shift's fit.
LAST_SEASON = 0.5
# A player's own rate of a season is pulled toward the league's by this many trials.
_OWN_K = 20.0
# H6's tuned numbers: how many games a team's own effect for one start is pulled toward its effect
# over every start by, and how many trials each shift is pulled toward nothing by.
START_K = "start_k"
SHIFT_K = "shift_k"
# How many chances, and how many possessions won in play, count as one game in the fits of pace and
# transition, as in E1 and E2.
A_GAME_OF_CHANCES = 100.0
A_GAME_WON_IN_PLAY = 40.0
OFFENSE, DEFENSE = "offense", "defense"
_BY_START = "by_start"
THREES = ("corner_three", "above_break_three")
TWOS = ("restricted_area", "paint", "midrange")
ZONES = queries.SHOT_ZONES


def clock_of(start_type: str) -> int:
    """The shot clock a chance that began this way began with."""
    return 14 if start_type == SECOND_CHANCE else 24


def _logit(won: float, tried: float, prior: float, k: float = _OWN_K) -> float:
    return fits.log_odds((won + k * prior) / (tried + k))


def seconds_name(side: str, start: str) -> str:
    """The name of a team's seconds to the end of a chance that began one way, on one side."""
    return f"{side}_seconds_{start}"


def transition_name(side: str, start: str) -> str:
    """The name of a team's share in transition of the possessions that began one way."""
    return f"{side}_transition_share_{start}"


# The rows the shifts and the second chances are counted from.


@dataclass(frozen=True)
class FlowRows:
    """The chances of this season and last before the refit day, as ``queries.ENDINGS_BY_START``
    and ``queries.SHOTS_BY_START`` count them, each row as the statement gives it."""

    endings: tuple[tuple[int, int, str, int, bool, int, int], ...]
    shots: tuple[tuple[int, int, str, int, bool, str, int, int, int, int, int], ...]


def flow_rows(asked: Asked) -> FlowRows:
    """The rows of the shifts' fits, read once for the week."""
    season = asked.game.season

    def read() -> FlowRows:
        parameters = [
            season - SEASONS + 1, season, refit_day(asked.cutoff), *garbage_time_rule(), EARLY_SHARE,
            LATE_SHARE,
        ]  # fmt: skip
        endings = asked.known.rows(queries.ENDINGS_BY_START, parameters)
        shots = asked.known.rows(queries.SHOTS_BY_START, parameters)
        return FlowRows(
            tuple(
                (int(a), int(b), str(c), int(d), bool(e), int(f), int(g)) for a, b, c, d, e, f, g in endings
            ),
            tuple(
                (int(a), int(b), str(c), int(d), bool(e), str(f), int(g), int(h), int(i), int(j), int(k))
                for a, b, c, d, e, f, g, h, i, j, k in shots
            ),
        )

    return asked.known.weekly(("flow rows", season), read)


@dataclass(frozen=True)
class OwnRates:
    """Each player's own rates of each season in the half court and in transition, as log odds, each
    key's last place saying which: turnovers over chances ended, threes over attempts, rim attempts
    over twos, and by zone makes over attempts that drew no foul and assisted makes over makes. A
    rate in the half court is pulled toward the league's in the half court by a few trials, and one
    in transition toward the player's own in the half court moved as the league's moves in
    transition, so a player who seldom runs keeps his own habits. Over everybody's trials of a season
    the rates in each state come to what happened. ``league`` has the league's rate of each outcome over
    every row, ``moves`` what transition does to the league's log odds of each of
    ``TURNOVER``, ``THREE`` and ``RIM``, and ``zone_moves`` the same for ``MAKE`` and ``ASSISTED`` in
    each zone."""

    turnover: dict[tuple[int, int, bool], float]
    three: dict[tuple[int, int, bool], float]
    rim: dict[tuple[int, int, bool], float]
    make: dict[tuple[int, int, str, bool], float]
    assisted: dict[tuple[int, int, str, bool], float]
    league: dict[str, float]
    moves: dict[str, float]
    zone_moves: dict[str, dict[str, float]]


def _over(won: float, tried: float) -> float:
    return won / tried if tried > 0 else 0.0


def _move(states: Mapping[bool, float]) -> float:
    """What transition does to a league's log odds: its rate in transition against its rate in the
    half court, as log odds. Nothing where either is 0 or 1."""
    running, half_court = states[True], states[False]
    if not (0 < running < 1 and 0 < half_court < 1):
        return 0.0
    return fits.log_odds(running) - fits.log_odds(half_court)


def _own[Key: tuple[Any, ...]](
    counts: Mapping[Key, tuple[int, int]], states: Mapping[bool, float]
) -> dict[Key, float]:
    """Each key's own log odds from its successes and trials, its first place saying the season and
    its last whether it is in transition: in the half court pulled toward the league's rate there
    (``states``), in transition toward the key's own rate in the half court moved by the league's move,
    and then levelled (``_levelled``)."""
    move = _move(states)
    rates: dict[Key, float] = {
        key: _logit(won, tried, states[False]) for key, (won, tried) in counts.items() if not key[-1]
    }
    for key, (won, tried) in counts.items():
        if key[-1]:
            slow = cast(Key, (*key[:-1], False))
            half_court = rates.get(slow, fits.log_odds(states[False]))
            rates[key] = _logit(won, tried, fits.chance_of(half_court + move))
    return _levelled(counts, states, rates)


def _levelled[Key: tuple[Any, ...]](
    counts: Mapping[Key, tuple[int, int]], states: Mapping[bool, float], rates: Mapping[Key, float]
) -> dict[Key, float]:
    """The rates moved by one number for each season and state, so that over everybody's trials they
    come to what happened.

    The pull moves the players with few trials most, and those aren't like the ones with many: they
    are assisted on more of their makes. So the pulled rates came to fewer assists than there were, and
    every start's shift made up for it, on top of a player's rate that has nothing to make up for."""
    keys = [key for key, (_, tried) in counts.items() if tried > 0]
    level: dict[Key, fits.Term] = {key: ("level", str(key[0]), str(key[-1])) for key in keys}
    moves = fits.logistic(
        [[level[key]] for key in keys],
        [counts[key][0] for key in keys],
        [counts[key][1] for key in keys],
        [rates[key] for key in keys],
        {level[key]: _OWN_K * max(states[key[-1]] * (1 - states[key[-1]]), 1e-3) for key in keys},
    )
    return {key: rate + moves.get(("level", str(key[0]), str(key[-1])), 0.0) for key, rate in rates.items()}


def _states(counts: Mapping[tuple[Any, ...], Sequence[int]], won: int, tried: int) -> dict[bool, float]:
    """The league's rate in the half court and in transition, from counts whose key's last place
    says which."""
    found: dict[bool, float] = {}
    for running in (False, True):
        chosen = [one for key, one in counts.items() if key[-1] == running]
        found[running] = _over(sum(one[won] for one in chosen), sum(one[tried] for one in chosen))
    return found


def own_rates(rows: FlowRows) -> OwnRates:
    """Each player's own rate of each outcome in each season, in the half court and in transition,
    from every chance of the rows."""
    ended: defaultdict[tuple[int, int, bool], list[int]] = defaultdict(lambda: [0, 0])
    for season, player, _, _, running, chances, turnovers in rows.endings:
        ended[season, player, running][0] += turnovers
        ended[season, player, running][1] += chances
    mix: defaultdict[tuple[int, int, bool], list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    zone: defaultdict[tuple[int, int, str, bool], list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for season, player, _, _, running, where, attempts, clean, made, makes, helped in rows.shots:
        kept = mix[season, player, running]
        kept[0] += attempts * (where in THREES)
        kept[1] += attempts
        kept[2] += attempts * (where == queries.RIM)
        kept[3] += attempts * (where in TWOS)
        counts = zone[season, player, where, running]
        counts[0] += made
        counts[1] += clean
        counts[2] += helped
        counts[3] += makes

    def pair[Key](table: Mapping[Key, Sequence[int]], won: int, tried: int) -> dict[Key, tuple[int, int]]:
        return {key: (one[won], one[tried]) for key, one in table.items()}

    def total(table: Mapping[Any, Sequence[int]], won: int, tried: int) -> float:
        return _over(sum(one[won] for one in table.values()), sum(one[tried] for one in table.values()))

    league = {
        TURNOVER: total(ended, 0, 1),
        THREE: total(mix, 0, 1),
        RIM: total(mix, 2, 3),
        MAKE: total(zone, 0, 1),
        ASSISTED: total(zone, 2, 3),
    }
    states = {TURNOVER: _states(ended, 0, 1), THREE: _states(mix, 0, 1), RIM: _states(mix, 2, 3)}
    make: dict[tuple[int, int, str, bool], float] = {}
    assisted: dict[tuple[int, int, str, bool], float] = {}
    zone_moves: dict[str, dict[str, float]] = {MAKE: {}, ASSISTED: {}}
    for where in ZONES:
        here = {key: one for key, one in zone.items() if key[2] == where}
        for outcome, found, won, tried in ((MAKE, make, 0, 1), (ASSISTED, assisted, 2, 3)):
            by_state = _states(here, won, tried)
            found.update(_own(pair(here, won, tried), by_state))
            zone_moves[outcome][where] = round(_move(by_state), fits.DECIMALS)
    return OwnRates(
        turnover=_own(pair(ended, 0, 1), states[TURNOVER]),
        three=_own(pair(mix, 0, 1), states[THREE]),
        rim=_own(pair(mix, 2, 3), states[RIM]),
        make=make,
        assisted=assisted,
        league=league,
        moves={outcome: round(_move(by_state), fits.DECIMALS) for outcome, by_state in states.items()},
        zone_moves=zone_moves,
    )


# H6: pace and transition by start type.


@dataclass(frozen=True)
class _ByStart:
    """One fit of a number by start type: each column's effect, the weights behind each team's
    effect for each start on each side, and the games read."""

    effects: dict[fits.Column, float]
    behind: dict[tuple[str, int, int], list[float]]
    games: int

    def _league(self, start: int, *, playoffs: bool) -> float | None:
        league = self.effects.get(("start", start))
        if league is None:
            return None
        return league + (self.effects.get(PLAYOFFS, 0.0) if playoffs else 0.0)

    def league(self, start: int, *, playoffs: bool) -> float | None:
        league = self._league(start, playoffs=playoffs)
        return None if league is None else round(league, fits.DECIMALS)

    def of(self, side: str, team_id: int, start: int, *, playoffs: bool) -> float | None:
        league = self._league(start, playoffs=playoffs)
        if league is None:
            return None
        own = self.effects.get((side, team_id), 0.0) + self.effects.get(
            (f"{side}_start", team_id, start), 0.0
        )
        return round(league + own, fits.DECIMALS)


def _counted_by_start(asked: Asked) -> dict[tuple[str, int, str], tuple[int, float, int]]:
    """Each team's chances in each game by how they began: how many, their seconds and how many
    ended within 8 seconds. Read once for the week."""
    season = asked.game.season

    def read() -> dict[tuple[str, int, str], tuple[int, float, int]]:
        rows = asked.known.rows(
            queries.CHANCES_BY_START, [season - SEASONS + 1, season, refit_day(asked.cutoff)]
        )
        return {
            (str(game_id), int(team), str(start)): (int(chances), float(Decimal(seconds or 0)), int(quick))
            for game_id, team, start, chances, seconds, quick in rows
        }

    return asked.known.weekly(("chances by start", season), read)


def _fit_by_start(asked: Asked, starts: Sequence[str], *, quick: bool) -> _ByStart:
    """Fit the seconds to the end of a chance, or the share ended within 8 seconds, by start type."""
    game, k = asked.game, fits.penalty_of(asked)
    counted = _counted_by_start(asked)
    games = fits.games_before(asked.known, game.season, SEASONS)
    recency = fits.weights_by_game(
        games, game.season, asked.settings.half_life_games, asked.tuned(OFFSEASON_GAMES)
    )
    a_game = A_GAME_WON_IN_PLAY if quick else A_GAME_OF_CHANCES
    rows: list[dict[fits.Column, float]] = []
    outcomes: list[float] = []
    weights: list[float] = []
    behind: defaultdict[tuple[str, int, int], list[float]] = defaultdict(list)
    read = 0
    for played, weight in zip(games, recency, strict=True):
        before = len(rows)
        for team, opponent in (
            (played.home_team_id, played.away_team_id),
            (played.away_team_id, played.home_team_id),
        ):
            for place, start in enumerate(starts):
                chances, seconds, ran = counted.get((played.game_id, team, start), (0, 0.0, 0))
                if not chances:
                    continue
                row: dict[fits.Column, float] = {
                    ("start", place): 1.0,
                    (OFFENSE, team): 1.0,
                    (DEFENSE, opponent): 1.0,
                    ("offense_start", team, place): 1.0,
                    ("defense_start", opponent, place): 1.0,
                }
                if played.is_playoff:
                    row[PLAYOFFS] = 1.0
                rows.append(row)
                outcomes.append((ran if quick else seconds) / chances)
                weights.append(weight * chances / a_game)
                behind[OFFENSE, team, place].append(weights[-1])
                behind[DEFENSE, opponent, place].append(weights[-1])
        read += len(rows) > before
    start_k = asked.tuned(START_K)
    penalties = {OFFENSE: k, DEFENSE: k, "offense_start": start_k, "defense_start": start_k}
    return _ByStart(fits.ridge(rows, outcomes, weights, penalties), dict(behind), read)


def _given_by_start(
    asked: Asked,
    fitted: _ByStart,
    starts: Sequence[str],
    league_name: str,
    name_of: Callable[[str, str], str],
    *,
    share: bool,
) -> Iterator[Value]:
    """The league's number for each start, and each team's on each side. A share is held between
    0 and 1, which a sum of effects needn't be. A team's sample is the weight of its games of that
    start, in games of chances, with the pull of its effect for the start (``start_k``) beside it."""
    game = asked.game
    playoffs = game.season_type in fits.PLAYOFF_TYPES
    start_k = asked.tuned(START_K)
    for place, start in enumerate(starts):
        usual = fitted.league(place, playoffs=playoffs)
        yield asked.value(f"{league_name}_{start}", usual, sample=fitted.games if usual is not None else None)
        for team in (game.home_team_id, game.away_team_id):
            for side in (OFFENSE, DEFENSE):
                number = fitted.of(side, team, place, playoffs=playoffs)
                if share and number is not None:
                    number = min(max(number, 0.0), 1.0)
                sample = (
                    fits.sample(fitted.behind.get((side, team, place), []), start_k)
                    if number is not None
                    else None
                )
                yield asked.value(name_of(side, start), number, team_id=team, sample=sample)


# H6: the shifts by start type and band of the shot clock.


@dataclass(frozen=True)
class StartShifts(Table):
    """What how a chance began, and the band of its shot clock it ended in, do to the log odds of
    each of ``OUTCOMES``, beyond the player's own rate of the season in the half court or in
    transition, as the chance was. ``by_start`` has, for each outcome, a shift for each of
    ``starts``, and ``by_band`` for each outcome and each clock the shifts of the early, middle and
    late bands, the middle's 0. The shift for ``offensive_rebound`` with the 14-second clock's bands
    is the league's for a second chance: E8 gives only what each team adds to it. ``trials`` is how
    many trials stood behind each start's shift, last season's counted for half.

    ``transition`` is what a chance in transition does to the league's log odds of a turnover, a
    three and a two at the rim, and ``transition_by_zone`` the same for a make and an assisted make
    in each zone: none of it is in the shifts, so a starting point with no transition in it adds it
    on a chance in transition, and one with it already, as C2's shot mix has, doesn't.

    ``team_turnovers`` is, for each start, the league's share of chances in each band that ended in
    a turnover charged to no player, and ``chances`` how many chances each was counted over. A band
    ends at ``early_share`` and begins at ``late_share`` of its clock."""

    starts: tuple[str, ...]
    bands: tuple[str, ...]
    early_share: float
    late_share: float
    by_start: dict[str, tuple[float, ...]]
    by_band: dict[str, dict[int, tuple[float, float, float]]]
    trials: dict[str, tuple[float, ...]]
    transition: dict[str, float]
    transition_by_zone: dict[str, dict[str, float]]
    team_turnovers: dict[str, tuple[float, float, float]]
    chances: dict[str, tuple[int, int, int]]


Grouped = dict[tuple[object, ...], list[float]]


def shift_rows(rows: FlowRows, rates: OwnRates, season: int) -> dict[str, Grouped]:
    """For each outcome, its trials grouped by everything that sets the offset and the terms: the
    offset, the start and the band, each with the successes and the trials, last season's counted
    for ``LAST_SEASON``."""
    grouped: dict[str, defaultdict[tuple[object, ...], list[float]]] = {
        outcome: defaultdict(lambda: [0.0, 0.0]) for outcome in OUTCOMES
    }

    def add(
        outcome: str, offset: float, start: str, band: int, won: float, tried: float, weight: float
    ) -> None:
        if tried <= 0:
            return
        kept = grouped[outcome][round(offset, fits.DECIMALS), start, band]
        kept[0] += weight * won
        kept[1] += weight * tried

    for year, player, start, band, running, chances, turnovers in rows.endings:
        weight = 1.0 if year == season else LAST_SEASON
        add(TURNOVER, rates.turnover[year, player, running], start, band, turnovers, chances, weight)
    mixed: defaultdict[tuple[int, int, str, int, bool], list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for year, player, start, band, running, where, attempts, clean, made, makes, assisted in rows.shots:
        weight = 1.0 if year == season else LAST_SEASON
        kept = mixed[year, player, start, band, running]
        kept[0] += attempts * (where in THREES)
        kept[1] += attempts
        kept[2] += attempts * (where == queries.RIM)
        kept[3] += attempts * (where in TWOS)
        add(MAKE, rates.make[year, player, where, running], start, band, made, clean, weight)
        add(ASSISTED, rates.assisted[year, player, where, running], start, band, assisted, makes, weight)
    for (year, player, start, band, running), (threes, attempts, rim, twos) in mixed.items():
        weight = 1.0 if year == season else LAST_SEASON
        add(THREE, rates.three[year, player, running], start, band, threes, attempts, weight)
        add(RIM, rates.rim[year, player, running], start, band, rim, twos, weight)
    return {outcome: dict(rows_of) for outcome, rows_of in grouped.items()}


def _band_term(start: str, band: int) -> fits.Term | None:
    if band == MIDDLE:
        return None
    return ("band", str(clock_of(start)), BANDS[band])


def fit_shifts(
    grouped: Mapping[tuple[object, ...], Sequence[float]], usual: float, k: float
) -> dict[fits.Term, float]:
    """One outcome's shifts: a term for each start and for the early and late bands of each clock,
    on top of each row's offset, each pulled toward nothing by about ``k`` trials at the league's
    rate ``usual``."""
    terms: list[list[fits.Term]] = []
    successes: list[float] = []
    trials: list[float] = []
    offsets: list[float] = []
    for (offset, start, band), (won, tried) in sorted(grouped.items(), key=lambda pair: str(pair[0])):
        assert isinstance(offset, float) and isinstance(start, str) and isinstance(band, int)
        row: list[fits.Term] = [("start", start)]
        term = _band_term(start, band)
        if term is not None:
            row.append(term)
        terms.append(row)
        successes.append(won)
        trials.append(tried)
        offsets.append(offset)
    pull = k * max(usual * (1 - usual), 1e-3)
    penalties = {term: pull for row in terms for term in row}
    return fits.logistic(terms, successes, trials, offsets, penalties)


def _team_turnovers(
    asked: Asked,
) -> tuple[dict[str, tuple[float, float, float]], dict[str, tuple[int, int, int]]]:
    season = asked.game.season
    rows = asked.known.rows(
        queries.TEAM_TURNOVERS_BY_START,
        [
            season - SEASONS + 1,
            season,
            refit_day(asked.cutoff),
            *garbage_time_rule(),
            EARLY_SHARE,
            LATE_SHARE,
        ],
    )
    counted: dict[str, list[list[int]]] = {start: [[0, 0] for _ in BANDS] for start in START_TYPES}
    for start, band, many, turnovers in rows:
        if start in counted:
            counted[start][int(band)][0] += int(many)
            counted[start][int(band)][1] += int(turnovers)
    shares: dict[str, tuple[float, float, float]] = {}
    chances: dict[str, tuple[int, int, int]] = {}
    for start, ((early, lost_early), (middle, lost_middle), (late, lost_late)) in counted.items():
        shares[start] = (
            round(_over(lost_early, early), fits.DECIMALS),
            round(_over(lost_middle, middle), fits.DECIMALS),
            round(_over(lost_late, late), fits.DECIMALS),
        )
        chances[start] = (early, middle, late)
    return shares, chances


def _fit_start_shifts(asked: Asked) -> StartShifts | None:
    rows = flow_rows(asked)
    if not rows.endings and not rows.shots:
        return None
    rates = own_rates(rows)
    grouped = shift_rows(rows, rates, asked.game.season)
    k = asked.tuned(SHIFT_K)
    by_start: dict[str, tuple[float, ...]] = {}
    by_band: dict[str, dict[int, tuple[float, float, float]]] = {}
    trials: dict[str, tuple[float, ...]] = {}
    for outcome in OUTCOMES:
        effects = fit_shifts(grouped[outcome], rates.league[outcome], k)
        by_start[outcome] = tuple(effects.get(("start", start), 0.0) for start in START_TYPES)
        by_band[outcome] = {
            clock: (
                effects.get(("band", str(clock), BANDS[0]), 0.0),
                0.0,
                effects.get(("band", str(clock), BANDS[2]), 0.0),
            )
            for clock in CLOCKS
        }
        behind: defaultdict[str, float] = defaultdict(float)
        for (_, start, _), (_, tried) in grouped[outcome].items():
            behind[str(start)] += tried
        trials[outcome] = tuple(round(behind[start], fits.DECIMALS) for start in START_TYPES)
    team_turnovers, chances = _team_turnovers(asked)
    return StartShifts(
        START_TYPES, BANDS, round(EARLY_SHARE, fits.DECIMALS), round(LATE_SHARE, fits.DECIMALS), by_start,
        by_band, trials, rates.moves, rates.zone_moves, team_turnovers, chances,
    )  # fmt: skip


@feature("H6", tuned=(OFFSEASON_GAMES, START_K, SHIFT_K))
def start_type(asked: Asked) -> Iterator[Value | Given]:
    """The start type (H6), with pace (E1) and transition (E2) by how the possession began.

    For each start of ``START_TYPES`` the game has ``league_seconds_<start>``, and each team
    ``offense_seconds_<start>`` and ``defense_seconds_<start>``: the seconds a chance that began that
    way takes to its end, against an average opponent, chances after an offensive rebound counted
    from the rebound. For the two starts with the ball won in play the game has
    ``league_transition_share_<start>`` and each team ``offense_transition_share_<start>`` and
    ``defense_transition_share_<start>``: the share of those possessions whose first chance ended
    within 8 seconds. Each is fitted as E1 and E2 are, with an effect of each team for each start
    pulled toward nothing by ``start_k`` games on top of its effect over every start, pulled by k.

    With them the table ``StartShifts``, once the league has a chance to count.
    """
    pace = _once(asked, "pace", lambda: _fit_by_start(asked, START_TYPES, quick=False))
    yield from _given_by_start(asked, pace, START_TYPES, "league_seconds", seconds_name, share=False)
    running = _once(asked, "transition", lambda: _fit_by_start(asked, WON_IN_PLAY, quick=True))
    yield from _given_by_start(
        asked, running, WON_IN_PLAY, "league_transition_share", transition_name, share=True
    )
    shifts = _once(asked, "shifts", lambda: _fit_start_shifts(asked))
    if shifts is not None:
        yield asked.table(shifts)


def _once[Fit](asked: Asked, what: str, fit: Callable[[], Fit]) -> Fit:
    """One of a feature's several fits, worked out once for the week as ``fits.fitted_once`` works
    out a feature's one fit."""
    key = ("fit", asked.feature_id, what, asked.game.season, tuning_of(asked.settings))
    return asked.known.weekly(key, fit)


# E8: second-chance shots.

LEAGUE: fits.Term = ("league",)
# How few trials the league's own shift is pulled toward nothing by: it is the league's, and the
# pull only keeps it finite.
_LEAGUE_K = 1.0


@dataclass(frozen=True)
class SecondChances(Table):
    """The league's shots on first chances and on chances after an offensive rebound, this season
    and last as of the latest Monday, garbage time and heaves left out: for each zone of ``zones``
    the share of attempts from it, and its makes over its attempts that drew no foul."""

    zones: tuple[str, ...]
    first_mix: tuple[float, ...]
    second_mix: tuple[float, ...]
    first_accuracy: tuple[float, ...]
    second_accuracy: tuple[float, ...]
    first_attempts: int
    second_attempts: int


def _second_chance_table(rows: FlowRows) -> SecondChances | None:
    counted = {second: {where: [0, 0, 0] for where in ZONES} for second in (False, True)}
    for _, _, start, _, _, where, attempts, clean, made, _, _ in rows.shots:
        kept = counted[start == SECOND_CHANCE][where]
        kept[0] += attempts
        kept[1] += clean
        kept[2] += made
    totals = {second: sum(one[0] for one in by_zone.values()) for second, by_zone in counted.items()}
    if not totals[True] or not totals[False]:
        return None

    def mix(second: bool) -> tuple[float, ...]:
        return tuple(round(counted[second][where][0] / totals[second], fits.DECIMALS) for where in ZONES)

    def accuracy(second: bool) -> tuple[float, ...]:
        return tuple(
            round(_over(counted[second][where][2], counted[second][where][1]), fits.DECIMALS)
            for where in ZONES
        )

    return SecondChances(
        ZONES, mix(False), mix(True), accuracy(False), accuracy(True), totals[False], totals[True]
    )


@dataclass(frozen=True)
class _Second:
    """E8's fits: for each of ``ZONE_OUTCOMES`` each term's effect and the trials behind each
    team's effect on each side."""

    effects: dict[str, dict[fits.Term, float]]
    behind: dict[str, dict[fits.Term, float]]
    table: SecondChances | None


def _fit_second_chances(asked: Asked) -> _Second:
    season, k = asked.game.season, fits.penalty_of(asked)
    rows = flow_rows(asked)
    rates = own_rates(rows)
    shots = asked.known.rows(
        queries.SECOND_CHANCE_SHOTS,
        [season - SEASONS + 1, season, refit_day(asked.cutoff), *garbage_time_rule()],
    )
    grouped: dict[str, defaultdict[tuple[float, int, int], list[float]]] = {
        outcome: defaultdict(lambda: [0.0, 0.0]) for outcome in ZONE_OUTCOMES
    }
    mixed: defaultdict[tuple[int, int, int, int], list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for year, offense, defense, player, where, attempts, clean, made in shots:
        year, offense, defense, player = int(year), int(offense), int(defense), int(player)
        weight = 1.0 if year == season else LAST_SEASON
        kept = mixed[year, offense, defense, player]
        kept[0] += int(attempts) * (where in THREES)
        kept[1] += int(attempts)
        kept[2] += int(attempts) * (where == queries.RIM)
        kept[3] += int(attempts) * (where in TWOS)
        offset = rates.make.get((year, player, str(where), False))
        if offset is not None and clean:
            cell = grouped[MAKE][round(offset, fits.DECIMALS), offense, defense]
            cell[0] += weight * int(made)
            cell[1] += weight * int(clean)
    for (year, offense, defense, player), (threes, attempts, rim, twos) in mixed.items():
        weight = 1.0 if year == season else LAST_SEASON
        for outcome, won, tried, kind in (
            (THREE, threes, attempts, rates.three),
            (RIM, rim, twos, rates.rim),
        ):
            offset = kind.get((year, player, False))
            if offset is None or not tried:
                continue
            cell = grouped[outcome][round(offset, fits.DECIMALS), offense, defense]
            cell[0] += weight * won
            cell[1] += weight * tried
    effects: dict[str, dict[fits.Term, float]] = {}
    behind: dict[str, dict[fits.Term, float]] = {}
    for outcome in ZONE_OUTCOMES:
        usual = rates.league[outcome]
        pull = max(usual * (1 - usual), 1e-3)
        terms: list[list[fits.Term]] = []
        successes, trials, offsets = [], [], []
        weights: defaultdict[fits.Term, float] = defaultdict(float)
        for (offset, offense, defense), (did, many) in sorted(grouped[outcome].items()):
            row: list[fits.Term] = [LEAGUE, (OFFENSE, str(offense)), (DEFENSE, str(defense))]
            terms.append(row)
            successes.append(did)
            trials.append(many)
            offsets.append(offset)
            for term in row[1:]:
                weights[term] += many
        penalties = {term: (_LEAGUE_K if term == LEAGUE else k) * pull for row in terms for term in row}
        effects[outcome] = fits.logistic(terms, successes, trials, offsets, penalties)
        behind[outcome] = {term: round(many, fits.DECIMALS) for term, many in weights.items()}
    return _Second(effects, behind, _second_chance_table(rows))


# E8's tuned number: how much of what the teams add to a make the possession model uses, 0 for none of
# it and 1 for all.
MAKE_WEIGHT = "make_weight"


@feature("E8", tuned=(MAKE_WEIGHT,))
def second_chances(asked: Asked) -> Iterator[Value | Given]:
    """Second-chance shots (E8): on a chance after an offensive rebound, what the team with the ball
    and the team defending add to the log odds of a three (``three``), of a two at the rim (``rim``)
    and of a make on an attempt that drew no foul (``make``), beyond the shooter's own rate of the
    season in the half court, or in the zone for a make, and beyond the league's shift for a second
    chance. The league's shift is fitted with them, so that theirs are what a team adds to it, and
    isn't given: it is H6's, in ``StartShifts`` for ``offensive_rebound`` with the bands of its
    14-second clock, and a model takes it from there once.

    Each team has ``offense_<outcome>_shift`` and ``defense_<outcome>_shift`` with the attempts
    behind each as its sample: a team's effect is pulled toward nothing by k attempts. A team with no
    second chance in the window has 0. Each is missing before the league has one. With them is the
    weight the possession model gives the makes, ``make_weight``, and the table ``SecondChances``.
    """
    fitted = fits.fitted_once(asked, _fit_second_chances)
    game = asked.game
    for outcome in ZONE_OUTCOMES:
        effects = fitted.effects[outcome]
        if not effects:
            continue
        for team in (game.home_team_id, game.away_team_id):
            for side in (OFFENSE, DEFENSE):
                term = (side, str(team))
                yield asked.value(
                    f"{side}_{outcome}_shift",
                    effects.get(term, 0.0),
                    team_id=team,
                    sample=fitted.behind[outcome].get(term, 0.0),
                )
    yield asked.value(MAKE_WEIGHT, asked.tuned(MAKE_WEIGHT))
    if fitted.table is not None:
        yield asked.table(fitted.table)


# H7: the end of a period.

# The first season in which a missed heave is the team's and not the shooter's, and heaves doubled.
HEAVES_CHANGED = 2025
# Where each band of the seconds left in a period starts, as a chance begins. A chance that begins
# with a shot clock or more left isn't counted.
LEFT_EDGES = (0.0, 2.0, 4.0, 6.0, 9.0, 13.0, 18.0)
WINDOW_SECONDS = 24.0
# H7's tuned number: how many times the odds of a heave over the horn after the change are those
# before it, which a game after it starts from until the new seasons have their own.
HEAVE_CHANGE = "heave_change"
# The margins of the team with the ball that the end of a game is counted by, a widest one being
# every margin past it, and how many chances a margin's own shares are pulled toward every margin's
# by. How a team plays the last shot clock turns on whether it leads, trails or is tied, and by
# whether one shot can change that.
END_MARGINS = (
    (-queries.MOST_MARGIN, -9), (-8, -4), (-3, -1), (0, 0), (1, 3), (4, 6), (7, queries.MOST_MARGIN),
)  # fmt: skip
_MARGIN_K = 10.0


@dataclass(frozen=True)
class PeriodEnd:
    """The chances that began in one band of the seconds left in a period: how many there were, and
    of them the share the horn ended with no shot, the share that ended in a heave, in another
    field goal attempt, in a turnover and at the line, the share of heaves and of other attempts
    that went in, the seconds a chance took and the seconds left as it began, on average, and the
    points a chance scored. ``used`` is of the chances that ended in neither the horn nor a heave: the
    share that took each twentieth of the seconds left, up to the start of the next chance, and last
    the share that nothing began after. It is empty where the band has none."""

    chances: int
    horn: float
    heave: float
    shot: float
    turnover: float
    line: float
    heave_made: float
    shot_made: float
    seconds: float
    left: float
    points: float
    used: tuple[float, ...] = ()


@dataclass(frozen=True)
class EndOfPeriod(Table):
    """The end of a period: for the first three quarters (``quarters``) and for the fourth quarter and
    overtime (``last``), a ``PeriodEnd`` for each band of the seconds left that starts at
    ``edges``, the last ending at ``window``. ``after_change`` says whether the heaves are those of
    2025-26 on. ``by_margin`` has the same bands of the fourth quarter and overtime for each band of
    the margin of the team with the ball in ``margins``, over the chances the defense didn't foul on
    purpose (E7), each pulled toward every margin's together."""

    edges: tuple[float, ...]
    window: float
    after_change: bool
    quarters: tuple[PeriodEnd, ...]
    last: tuple[PeriodEnd, ...]
    margins: tuple[tuple[int, int], ...]
    by_margin: tuple[tuple[PeriodEnd, ...], ...]


def _band_of_left(left: int) -> int:
    band = 0
    for place, edge in enumerate(LEFT_EDGES):
        if left >= edge:
            band = place
    return band


def changed(share: float, change: float) -> float:
    """A share of heaves from before the change of 2025-26 as it would be after it: its odds times
    ``change``."""
    if share <= 0 or share >= 1:
        return share
    odds = change * share / (1 - share)
    return odds / (1 + odds)


# What ``queries.PERIOD_ENDINGS`` counts of each kind of chance, in its order, with the seconds left
# the chances began with added up in the last place.
_USED = tuple(f"used_{part}" for part in range(queries.USED_PARTS + 1))
_COUNTS = (
    "chances", "horn", "heaves", "heaves_made", "shots", "made", "turnovers", "line", "seconds", "points",
    *_USED, "left",
)  # fmt: skip
_Counted = dict[str, float]


def _sum(*counted: Mapping[str, float]) -> _Counted:
    return {name: sum(one[name] for one in counted) for name in _COUNTS}


def _ending(counts: Mapping[str, float], heave_part: float) -> PeriodEnd:
    """One band's ``PeriodEnd`` from its counts, with ``heave_part`` the share of the chances the horn
    would end that ended in a heave."""
    chances = counts["chances"]
    if chances <= 0:
        return PeriodEnd(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    def share(count: float) -> float:
        return round(count / chances, fits.DECIMALS)

    ended, played = counts["horn"] + counts["heaves"], sum(counts[part] for part in _USED)
    return PeriodEnd(
        int(chances), share(ended * (1 - heave_part)), share(ended * heave_part), share(counts["shots"]),
        share(counts["turnovers"]), share(counts["line"]),
        round(_over(counts["heaves_made"], counts["heaves"]), fits.DECIMALS),
        round(_over(counts["made"], counts["shots"]), fits.DECIMALS), share(counts["seconds"]),
        share(counts["left"]), share(counts["points"]),
        tuple(round(counts[part] / played, fits.DECIMALS) for part in _USED) if played else (),
    )  # fmt: skip


def _odds(share: float) -> float:
    return share / (1 - share)


def end_of_period_table(
    rows: Sequence[Sequence[object]], season: int, change: float, k: float
) -> EndOfPeriod | None:
    """The table from ``queries.PERIOD_ENDINGS``'s rows for a game of ``season``.

    Every share but the heave's is over every season the rows have. The heaves and the horn's
    chances together are too, and the share of them that were heaves is the regime's of tonight's
    game: of 2025-26 on, or of before. A game after the change pulls it toward the share before the
    change with its odds times ``change`` by ``k`` such chances, and the seasons before have no
    regime to wait for.

    A margin's own band is over the chances of both regimes that weren't fouled on purpose, pulled
    toward every margin's by ``_MARGIN_K`` chances, and its heaves have their odds moved as far as
    tonight's regime moves every margin's.
    """
    after = season >= HEAVES_CHANGED
    # By whether the period was the fourth or an overtime, the band of the seconds left and whether
    # the season's rule is tonight's, and by the band of margins and that of the seconds left.
    sums: defaultdict[tuple[bool, int, bool], _Counted] = defaultdict(_sum)
    apart: defaultdict[tuple[int, int], _Counted] = defaultdict(_sum)
    for year, is_last, left, margin, is_quick, *counts in rows:
        assert isinstance(year, int) and isinstance(left, int) and isinstance(margin, int)
        numbers = [float(Decimal(str(count or 0))) for count in counts]
        counted = dict(zip(_COUNTS, [*numbers, numbers[0] * (left + 0.5)], strict=True))
        place = _band_of_left(left)
        key = bool(is_last), place, (year >= HEAVES_CHANGED) == after
        sums[key] = _sum(sums[key], counted)
        if is_last and not (is_quick and margin_band(margin, FOUL_MARGINS) is not None):
            band = margin_band(margin, END_MARGINS)
            assert band is not None
            apart[band, place] = _sum(apart[band, place], counted)
    if not sums:
        return None

    def heaves_of(is_last: bool, place: int) -> float:
        """The share of the chances the horn would end that end in a heave tonight."""
        own, other = sums[is_last, place, True], sums[is_last, place, False]
        own_ended, other_ended = own["horn"] + own["heaves"], other["horn"] + other["heaves"]
        if after and other_ended > 0:
            prior = changed(other["heaves"] / other_ended, change)
        else:
            prior = _over(own["heaves"], own_ended)
        return _over(own["heaves"] + k * prior, own_ended + k)

    def every(is_last: bool, place: int) -> _Counted:
        return _sum(sums[is_last, place, True], sums[is_last, place, False])

    def of_margin(band: int, place: int) -> PeriodEnd:
        """One band of margins and of the seconds left."""
        mine = apart[band, place]
        others = _sum(*(apart[one, place] for one in range(len(END_MARGINS))))
        if others["chances"] <= 0:
            return _ending(mine, 0.0)
        pull = _MARGIN_K / others["chances"]
        pulled = {name: mine[name] + pull * others[name] for name in _COUNTS}
        part = _over(pulled["heaves"], pulled["heaves"] + pulled["horn"])
        both = every(True, place)
        was, now = _over(both["heaves"], both["heaves"] + both["horn"]), heaves_of(True, place)
        if 0 < was < 1 and 0 < now < 1:
            part = changed(part, _odds(now) / _odds(was))
        return replace(_ending(pulled, part), chances=int(mine["chances"]))

    lefts = range(len(LEFT_EDGES))
    return EndOfPeriod(
        LEFT_EDGES,
        WINDOW_SECONDS,
        after,
        tuple(_ending(every(False, place), heaves_of(False, place)) for place in lefts),
        tuple(_ending(every(True, place), heaves_of(True, place)) for place in lefts),
        END_MARGINS,
        tuple(tuple(of_margin(band, place) for place in lefts) for band in range(len(END_MARGINS))),
    )


def _fit_end_of_period(asked: Asked) -> EndOfPeriod | None:
    season = asked.game.season
    rows = asked.known.rows(
        queries.PERIOD_ENDINGS,
        [season - SEASONS + 1, season, refit_day(asked.cutoff), WINDOW_SECONDS, QUICK_SECONDS],
    )
    return end_of_period_table(rows, season, asked.tuned(HEAVE_CHANGE), fits.penalty_of(asked))


@feature("H7", tuned=(HEAVE_CHANGE,))
def end_of_period(asked: Asked) -> Iterator[Value | Given]:
    """The end of a period (H7): the table ``EndOfPeriod``, the league's as of the latest Monday,
    once the league has a chance that began with less than a shot clock left. With it the game has
    ``after_heave_change``, 1 where its heaves are those of 2025-26 on and 0 where they are of
    before."""
    yield asked.value("after_heave_change", float(asked.game.season >= HEAVES_CHANGED))
    table = fits.fitted_once(asked, _fit_end_of_period)
    if table is not None:
        yield asked.table(table)
