"""H1 and H2 of the catalog, the game state: how a team's scoring moves with the margin and with the
time left, beyond what the ten players on the floor give. It enters at stage 2.

The design is in the Features tab, under "H. Game state": H1 is the margin ("trailing teams speed up
and shoot more threes late; leading teams slow down; big margins bring on reserves") and H2 the
time left. What was chosen is in docs/decisions/2026-12-13-the-game-state.md.

A simulated game whose possessions are drawn apart from one another ends further apart than real
games do: its margins spread about 17 points around the projection, and real ones about 13. Real
teams with a lead score a little less than their players do in general, and teams behind a little
more, so leads shrink. The reserves a big margin brings on are the rotation's, which the templates
and the bench emptied already play. H1 is what is left over with the ten players on the floor
accounted for.

**How it is measured.** Each stint of this season and last, garbage time left out, gives two
observations: each team's points for each 100 possessions in it. From each is taken what the five
on offense and the five on defense give, as player impact (I3) has them: the same regression, with
I3's own numbers, so the players are the ones the roster adjustment reads. What is left over is
then one weighted regression: a constant, plus or minus half a home edge, plus a slope on the
margin the team with the ball had as the stint started, one slope for each band of the clock.
The margin is held to ``MARGIN_CAP`` either way, past which a lead says no more. A stint counts by
its possessions.

The bands are H2: the first half, the third quarter, the fourth quarter to its last four minutes,
and those four minutes. A slope is in points for each 100 possessions, for each point the team with
the ball leads by, so it is below 0 where leads shrink.

**Garbage time** is what is left over once both benches are emptied: the design's "once both
benches are emptied, the league adjustment for those stretches applies to every draw". A team's
bench is emptied where blowout benching (B9, ``swish.features.rotations``) marks it, from the step
none of its regulars is on the floor again, in the second half with the margin 15 or more either
way. A stint of the same seasons is in garbage time where it is on the floor at the middle of the
step the second of the two benches was emptied at, or later. Its points for each 100 possessions,
with what its ten players give and what the regression above gives for its margin, clock and floor
taken off, are averaged by its possessions: ``garbage_time_points``. Its seconds for each
possession over those of every stint of regulation is ``garbage_time_pace``. Both are given only
where garbage time has ``GARBAGE_LEAST`` hundreds of possessions behind it.

**What the possession model reads.** The possession model moves the log odds that an attempt goes
in, as it moves a player's accuracy on his night. ``points_per_log_odds`` is what adding 1 to every
attempt's log odds adds to a possession: the league's attempts for each possession, each by what it
is worth times p(1 - p) at the league's accuracy for twos and for threes. ``weight`` is how much of
the slopes the possession model uses: 1 is as measured.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from swish.features import fits, queries
from swish.features.arithmetic import REGULATION_SECONDS
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.offense import garbage_time_rule
from swish.features.rotations import STEP_SECONDS, Regulars, decided_at, on_the_grid
from swish.features.team_strength import BOX_PRIOR, Impact, fit_impact

# This season's stints and last season's. The impacts are I3's, over its own three seasons.
SEASONS = 2
WEIGHT = "weight"
# A margin past this many points, either way, counts as this many.
MARGIN_CAP = 20
# Where each band of the clock starts, in seconds from the tip: the first half, the third quarter,
# the fourth quarter, and its last four minutes. Overtime is in the last.
BANDS: tuple[tuple[str, float], ...] = (
    ("first_half", 0.0),
    ("third_quarter", 1440.0),
    ("fourth_quarter", 2160.0),
    ("last_four_minutes", 2640.0),
)
# A slope is given only where its band has this many hundreds of possessions behind it.
LEAST_BEHIND = 1.0
# Garbage time is given only where it has this many hundreds of possessions behind it.
GARBAGE_LEAST = 10.0


def per_point_name(band: str) -> str:
    """The name of one band's slope."""
    return f"per_point_{band}"


@dataclass(frozen=True)
class Garbage:
    """What garbage time leaves over: the points for each 100 possessions beyond the players and the
    regression, its seconds for each possession over every stint's, and the hundreds of possessions
    behind it."""

    points: float
    pace: float
    behind: float


@dataclass(frozen=True)
class State:
    """What one fit of the game state gives: the constant left over beyond the players and the
    home edge, each in points for each 100 possessions, the slope of each band of ``BANDS`` in
    points for each 100 possessions for each point of margin, the hundreds of possessions behind
    each, and what adding 1 to every attempt's log odds adds to a possession. A slope is None where
    its band has too little behind it. The conversion is None before the league has a counted box
    score, and garbage time None where it has too little behind it."""

    constant: float
    home: float
    per_point: tuple[float | None, ...]
    behind: tuple[float, ...]
    conversion: float | None
    garbage: Garbage | None = None


@dataclass(frozen=True)
class Observed:
    """The stints a fit reads, two rows to a stint, one for each team with the ball: points for
    each 100 possessions beyond what its ten players give, the hundreds of possessions, the margin
    of the team with the ball as the stint started, the seconds from the tip it started at, and
    the home edge's part, a half either way or nothing on a neutral floor."""

    beyond: np.ndarray
    weights: np.ndarray
    margins: np.ndarray
    seconds: np.ndarray
    home: np.ndarray


def band_of(seconds: np.ndarray) -> np.ndarray:
    """The band of ``BANDS`` each time falls in, in seconds from the tip."""
    starts = np.array([start for _, start in BANDS])
    return np.clip(np.searchsorted(starts, seconds, side="right") - 1, 0, len(BANDS) - 1)


def fit_state(observed: Observed) -> tuple[float, float, tuple[float | None, ...], tuple[float, ...]]:
    """The constant, the home edge, each band's slope and the hundreds of possessions behind it: one
    regression of what the players leave over on the margin, as the module's docstring says."""
    band = band_of(observed.seconds)
    capped = np.clip(observed.margins, -MARGIN_CAP, MARGIN_CAP).astype(float)
    behind = tuple(float(observed.weights[band == place].sum()) for place in range(len(BANDS)))
    fitted = [place for place in range(len(BANDS)) if behind[place] >= LEAST_BEHIND]
    columns = [np.ones(observed.beyond.size), observed.home.astype(float)]
    columns += [np.where(band == place, capped, 0.0) for place in fitted]
    design = np.column_stack(columns)
    root = np.sqrt(observed.weights)
    solved = np.linalg.lstsq(design * root[:, None], observed.beyond * root, rcond=None)[0]
    slopes: list[float | None] = [None] * len(BANDS)
    for column, place in enumerate(fitted, start=2):
        slopes[place] = round(float(solved[column]), fits.DECIMALS) + 0.0
    return (
        round(float(solved[0]), fits.DECIMALS) + 0.0,
        round(float(solved[1]), fits.DECIMALS) + 0.0,
        tuple(slopes),
        tuple(round(one, fits.DECIMALS) for one in behind),
    )


def conversion_of(
    attempts: float, threes: float, makes: float, threes_made: float, possessions: float
) -> float | None:
    """What adding 1 to the log odds of every attempt adds to a possession's points: the attempts
    of each value for each possession, each by its value times p(1 - p) at the league's accuracy
    for it. None without an attempt or a possession."""
    twos, twos_made = attempts - threes, makes - threes_made
    if possessions <= 0 or attempts <= 0:
        return None
    total = 0.0
    for value, tried, made in ((2, twos, twos_made), (3, threes, threes_made)):
        if tried > 0:
            chance = made / tried
            total += value * tried * chance * (1.0 - chance)
    return round(total / possessions, fits.DECIMALS)


def observed_of(impact: Impact, rows: Sequence[tuple[Any, ...]]) -> Observed:
    """The two rows of each stint of ``STATE_STINTS``, with what the players give taken off."""
    count = len(rows)
    neutral = np.array([bool(row[1]) for row in rows], dtype=bool)
    seconds = np.array([float(row[2]) for row in rows]) if count else np.zeros(0)
    margins = np.array([int(row[3]) for row in rows], dtype=np.int64)
    fives = np.array([[*row[4], *row[5]] for row in rows], dtype=np.int64).reshape(count, 10)
    counted = np.array([row[6:10] for row in rows], dtype=float).reshape(count, 4)
    players, places = np.unique(fives, return_inverse=True)
    effects = np.array([impact.of(int(player_id)) for player_id in players], dtype=float).reshape(-1, 2)
    places = places.reshape(fives.shape)
    offense, defense = effects[places, 0], effects[places, 1]
    home_five, away_five = slice(0, 5), slice(5, 10)
    parts = []
    for side, (attack, guard, possessions, points) in enumerate(
        (
            (home_five, away_five, counted[:, 0], counted[:, 1]),
            (away_five, home_five, counted[:, 2], counted[:, 3]),
        )
    ):
        played = possessions > 0
        given = offense[:, attack].sum(axis=1) + defense[:, guard].sum(axis=1)
        rate = 100 * points[played] / possessions[played]
        sign = 1 - 2 * side
        parts.append(
            (
                rate - given[played],
                possessions[played] / 100,
                sign * margins[played],
                seconds[played],
                np.where(neutral[played], 0.0, 0.5 * sign),
            )
        )
    joined = [np.concatenate([part[column] for part in parts]) for column in range(5)]
    return Observed(*joined)


def both_emptied(rows: Sequence[tuple[Any, ...]], regulars: Regulars | None = None) -> dict[str, float]:
    """For each game of ``EVERY_STINT``'s rows in which both teams emptied their benches, as B9 marks
    it, the second from the tip from which a stint is in garbage time: the middle of the step the
    second bench was emptied at. A team's regulars are counted over its games before, so the rows
    are in the order the games were played, and ``regulars`` can carry them on from games read
    before. A game with a step that hasn't five on a side is passed over, as B9 passes it over."""
    by_game: dict[str, list[tuple[Any, ...]]] = {}
    for row in rows:
        by_game.setdefault(row[0], []).append(row)
    regulars = Regulars() if regulars is None else regulars
    found: dict[str, float] = {}
    for game_id, stints in by_game.items():
        steps: list[int | None] = []
        for team_id, five_at, sign in ((int(stints[0][11]), 4, 1), (int(stints[0][12]), 5, -1)):
            fives = on_the_grid([(float(stint[2]), float(stint[10]), stint[five_at]) for stint in stints])
            if fives is None:
                steps.append(None)
                continue
            margins = [(float(stint[2]), sign * int(stint[3] or 0)) for stint in stints]
            steps.append(decided_at(fives, margins, regulars.of(team_id, fives)))
            regulars.add(team_id, fives)
        if steps[0] is not None and steps[1] is not None:
            found[game_id] = max(steps[0], steps[1]) * STEP_SECONDS + STEP_SECONDS / 2
    return found


def in_garbage_time(rows: Sequence[tuple[Any, ...]], starts: dict[str, float]) -> list[tuple[Any, ...]]:
    """The rows of ``EVERY_STINT`` in garbage time, from where ``both_emptied`` says it starts, with
    five on each side, in ``STATE_STINTS``'s form."""
    return [
        row[:10]
        for row in rows
        if row[0] in starts and float(row[10]) > starts[row[0]] and len(row[4]) == 5 and len(row[5]) == 5
    ]


def seconds_a_possession(rows: Sequence[tuple[Any, ...]]) -> tuple[float, int]:
    """The seconds and the possessions of ``EVERY_STINT``'s rows."""
    seconds = sum(float(row[10]) - float(row[2]) for row in rows)
    return seconds, sum(int(row[6]) + int(row[8]) for row in rows)


def garbage_of(
    impact: Impact,
    rows: Sequence[tuple[Any, ...]],
    constant: float,
    home: float,
    slopes: Sequence[float | None],
) -> Garbage | None:
    """What garbage time leaves over in ``EVERY_STINT``'s rows, beyond the players and the
    regression's constant, home edge and slopes, as the module's docstring says. None where it has
    too little behind it."""
    starts = both_emptied(rows)
    late = [row for row in rows if row[0] in starts and float(row[10]) > starts[row[0]]]
    observed = observed_of(impact, in_garbage_time(rows, starts))
    behind = float(observed.weights.sum())
    if behind < GARBAGE_LEAST:
        return None
    capped = np.clip(observed.margins, -MARGIN_CAP, MARGIN_CAP).astype(float)
    per_point = np.array([0.0 if slope is None else slope for slope in slopes])
    expected = constant + home * observed.home + per_point[band_of(observed.seconds)] * capped
    points = float((observed.beyond - expected) @ observed.weights / behind)
    (late_seconds, late_possessions), (seconds, possessions) = map(seconds_a_possession, (late, rows))
    pace = (late_seconds / late_possessions) / (seconds / possessions)
    return Garbage(
        round(points, fits.DECIMALS) + 0.0, round(pace, fits.DECIMALS), round(behind, fits.DECIMALS)
    )


def _fit(asked: Asked) -> State | None:
    season = asked.game.season
    impact = fit_impact(asked)
    if not impact.stints:
        return None
    day = refit_day(asked.cutoff)
    rows = asked.known.rows(
        queries.STATE_STINTS,
        [season - SEASONS + 1, season, day, *garbage_time_rule(), REGULATION_SECONDS],
    )
    if not rows:
        return None
    constant, home, slopes, behind = fit_state(observed_of(impact, rows))
    [shooting] = asked.known.rows(queries.STATE_SHOOTING, [season - SEASONS + 1, season, day])
    conversion = None if shooting[0] is None else conversion_of(*(float(count) for count in shooting))
    every = asked.known.rows(queries.EVERY_STINT, [season - SEASONS + 1, season, day, REGULATION_SECONDS])
    garbage = garbage_of(impact, every, constant, home, slopes)
    return State(constant, home, slopes, behind, conversion, garbage)


@feature("H1", tuned=("offseason_games", BOX_PRIOR, WEIGHT))
def game_state(asked: Asked) -> Iterator[Value]:
    """The game state (H1 and H2): how many more points for each 100 possessions a team scores for
    each point it leads by, beyond what its five and the other five give, in each band of the
    clock.

    For each band of ``BANDS`` the game has ``per_point_<band>``, with the hundreds of possessions
    behind it as its sample. It has ``margin_cap``, the margin past which a lead says no more,
    ``beyond_the_players`` and ``home_edge``, the regression's constant and home edge, and
    ``points_per_log_odds``, what adding 1 to every attempt's log odds adds to a possession. It has
    ``weight``, how much of the slopes the possession model uses. Where garbage time has enough
    behind it, it has ``garbage_time_points`` and ``garbage_time_pace``, with the hundreds of
    possessions behind them as their sample. The impacts taken off are I3's, fitted with this
    entry's k, half-life and tuned numbers, which are kept the same as I3's. Everything but the
    weight is missing before the league has a stint.
    """
    yield asked.value(WEIGHT, asked.tuned(WEIGHT))
    state = fits.fitted_once(asked, _fit)
    if state is None:
        return
    total = sum(state.behind)
    yield asked.value("margin_cap", MARGIN_CAP)
    yield asked.value("beyond_the_players", state.constant, sample=total)
    yield asked.value("home_edge", state.home, sample=total)
    for (band, _), slope, behind in zip(BANDS, state.per_point, state.behind, strict=True):
        if slope is not None:
            yield asked.value(per_point_name(band), slope, sample=behind)
    if state.conversion is not None:
        yield asked.value("points_per_log_odds", state.conversion)
    if state.garbage is not None:
        yield asked.value("garbage_time_points", state.garbage.points, sample=state.garbage.behind)
        yield asked.value("garbage_time_pace", state.garbage.pace, sample=state.garbage.behind)
