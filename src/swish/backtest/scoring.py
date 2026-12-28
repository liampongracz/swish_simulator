"""Scores: how far a projection was from what happened, and whether one version beats another.

A ``Scored`` row is one projected number set against the result. A loss turns a row into a penalty,
lower being better: ``absolute_error`` for a projected number such as minutes or a margin, and
``log_loss`` for a probability. ``calibration`` sets probabilities against how often the thing
happened. ``compare_by_date`` sets two versions against each other on the rows
both projected, and resamples whole game dates to say how sure the difference is. The design is in the
Backtest and scoring tab, under "Scores by target" and "Deciding keep or drop".

Nothing here reads a database or a clock. The resampling draws from a seed, so the same rows give the
same range every time.
"""

import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np

from swish.backtest.errors import BacktestError

# How many times the game dates are drawn again, as the design sets it.
RESAMPLES = 2000
# The seed of the resampling, fixed so a comparison can be repeated.
SEED = 20261205
# The share of resampled differences inside the range a comparison reports.
RANGE = 0.90
# A probability is held this far from 0 and 1 before its log is taken, so one sure miss can't cost
# without limit.
PROBABILITY_FLOOR = 1e-6


@dataclass(frozen=True)
class Scored:
    """One projection set against what happened. A row about a game names no player, and a row about
    a whole game no team. ``group`` is the word its projector put on it, if it put one."""

    game_date: date
    game_id: str
    target: str
    team_id: int | None
    player_id: int | None
    projected: float
    actual: float
    group: str | None = None

    @property
    def subject(self) -> tuple[str, str, int, int]:
        """What the row is of and about. Two versions are paired on it."""
        return (self.game_id, self.target, self.team_id or 0, self.player_id or 0)


Loss = Callable[[Scored], float]


def absolute_error(row: Scored) -> float:
    """How far the projected number was from the result, either way."""
    return abs(row.projected - row.actual)


def squared_error(row: Scored) -> float:
    """The square of how far the projected number was from the result. For a chance set against
    whether the thing happened it is the Brier score, which is lowest for the true chance, as the
    absolute error is not."""
    return (row.projected - row.actual) ** 2


def signed_error(row: Scored) -> float:
    """The projected number less the result. Its mean is the bias: above zero, the projections ran
    high."""
    return row.projected - row.actual


def log_loss(row: Scored) -> float:
    """The penalty for the probability given to what happened: minus its natural log.

    ``projected`` is the probability that the thing would happen, and ``actual`` is 1 if it did and 0
    if it didn't. Raises BacktestError for anything else.
    """
    probability = _probability(row)
    given = probability if row.actual == 1.0 else 1.0 - probability
    return -math.log(min(max(given, PROBABILITY_FLOOR), 1.0 - PROBABILITY_FLOOR))


def _probability(row: Scored) -> float:
    if row.actual not in (0.0, 1.0) or not 0.0 <= row.projected <= 1.0:
        raise BacktestError(
            f"This score takes a probability from 0 to 1 and a result of 0 or 1. The row for {row.target} "
            f"in game {row.game_id} has {row.projected!r} and {row.actual!r}."
        )
    return row.projected


@dataclass(frozen=True)
class Band:
    """The rows whose probability fell in one band, from ``low`` up to ``high``: how many, the mean
    probability given, and the share of them in which the thing happened. The two are close where
    the probabilities are calibrated."""

    low: float
    high: float
    rows: int
    given: float
    happened: float


@dataclass(frozen=True)
class Grouped:
    """The rows of one group: how many, the mean probability given, the share of them in which the
    thing happened, and their mean log loss."""

    group: str
    rows: int
    given: float
    happened: float
    log_loss: float


def calibration_by_group(rows: Iterable[Scored]) -> list[Grouped]:
    """Set probabilities against how often the thing happened, for each group the rows were put in,
    in the groups' order. A row in no group is left out."""
    held: defaultdict[str, list[Scored]] = defaultdict(list)
    for row in rows:
        if row.group is not None:
            held[row.group].append(row)
    return [
        Grouped(
            group=group,
            rows=len(within),
            given=math.fsum(_probability(row) for row in within) / len(within),
            happened=math.fsum(row.actual for row in within) / len(within),
            log_loss=math.fsum(log_loss(row) for row in within) / len(within),
        )
        for group, within in sorted(held.items())
    ]


@dataclass(frozen=True)
class Counts:
    """How many of a team's players a thing didn't happen to in a game, over many teams and games,
    against how many the probabilities gave.

    ``expected`` and ``happened`` are the mean number a team, as given and as it was. ``given`` and
    ``actual`` are the shares of teams with none, one, two and so on, and the last of each is of
    that many or more. The given shares take each player to be drawn on his own, so teams that had
    several at once more often than given are a sign that players don't sit independently.
    """

    teams: int
    expected: float
    happened: float
    given: tuple[float, ...]
    actual: tuple[float, ...]


def counts_missing(rows: Iterable[Scored], most: int = 4) -> Counts | None:
    """Count, for each team in each game, the players a thing didn't happen to, and set the counts
    against what the players' probabilities gave. Counts of ``most`` or more are kept together.

    Gives None with no row. Raises BacktestError for a row that names no team, or isn't a
    probability with a result of 0 or 1, or if ``most`` is below 1.
    """
    if most < 1:
        raise BacktestError(f"The counts are kept apart up to 1 or more, and were asked up to {most}.")
    held: defaultdict[tuple[str, int], list[Scored]] = defaultdict(list)
    for row in rows:
        if row.team_id is None:
            raise BacktestError(
                f"A count by team takes rows that name a team. The {row.target} row in game {row.game_id} "
                "names none."
            )
        held[row.game_id, row.team_id].append(row)
    if not held:
        return None
    given, actual = [0.0] * (most + 1), [0.0] * (most + 1)
    expected = happened = 0.0
    for within in held.values():
        # The chance of each count, built up a player at a time.
        chances = [1.0] + [0.0] * most
        for row in within:
            misses = 1.0 - _probability(row)
            moved = [chance * misses for chance in chances]
            chances = [chance - gone for chance, gone in zip(chances, moved, strict=True)]
            for count, gone in enumerate(moved):
                chances[min(count + 1, most)] += gone
            expected += misses
        missed = sum(1 for row in within if row.actual == 0.0)
        happened += missed
        actual[min(missed, most)] += 1.0
        given = [total + chance for total, chance in zip(given, chances, strict=True)]
    teams = len(held)
    return Counts(
        teams=teams,
        expected=expected / teams,
        happened=happened / teams,
        given=tuple(total / teams for total in given),
        actual=tuple(total / teams for total in actual),
    )


def calibration(rows: Iterable[Scored], bands: int = 10) -> list[Band]:
    """Set probabilities against how often the thing happened, in bands of equal width.

    A probability of exactly 1 is in the top band. A band with no row is left out. Raises
    BacktestError for a row that isn't a probability with a result of 0 or 1.
    """
    if bands < 1:
        raise BacktestError(f"Calibration takes 1 band or more, and was asked for {bands}.")
    held: defaultdict[int, list[Scored]] = defaultdict(list)
    for row in rows:
        # A probability on the line between two bands is in the upper one, whatever its last digit.
        held[min(math.floor(_probability(row) * bands + 1e-9), bands - 1)].append(row)
    return [
        Band(
            low=place / bands,
            high=(place + 1) / bands,
            rows=len(within),
            given=math.fsum(row.projected for row in within) / len(within),
            happened=math.fsum(row.actual for row in within) / len(within),
        )
        for place, within in sorted(held.items())
    ]


def crps(simulated: np.ndarray, real: float) -> float:
    """The continuous ranked probability score of a range given by simulated numbers, against what
    happened: the mean distance of the simulated numbers from it, less half the mean distance between
    two of them. It is in the units of the number, it is the absolute error where every simulated
    number is the same, and lower is better. The design is in the Backtest and scoring tab, under
    "Scores by target".

    Raises BacktestError with no simulated number.
    """
    drawn = np.sort(np.asarray(simulated, dtype=float).ravel())
    count = drawn.size
    if not count:
        raise BacktestError("A range needs at least one simulated number to be scored.")
    near = float(np.abs(drawn - real).mean())
    # Over every pair, the sorted number at place i is above i of the others and below the rest.
    places = 2 * np.arange(count) - count + 1
    apart = 2 * float(places @ drawn) / count**2
    return near - apart / 2


def mean(rows: Iterable[Scored], loss: Loss) -> float | None:
    """The mean of a loss over rows, or None with no rows."""
    losses = [loss(row) for row in rows]
    return math.fsum(losses) / len(losses) if losses else None


def placed(real: float, simulated: np.ndarray, uniform: float) -> float:
    """Where a real count falls among simulated ones, between 0 and 1: the share of them below it,
    and a uniform share of those equal to it."""
    below = float((simulated < real).mean())
    level = float((simulated == real).mean())
    return below + uniform * level


def in_middle(where: float) -> tuple[bool, bool]:
    """Whether a place among simulated games, as ``placed`` gives it, is inside the middle 50 and
    the middle 80 percent."""
    return 0.25 <= where < 0.75, 0.1 <= where < 0.9


@dataclass(frozen=True)
class Compared:
    """Two versions scored on the rows both projected.

    ``difference`` is the new version's mean loss less the old one's, so below zero the new one is
    better. ``low`` and ``high`` bound the middle 90 percent of that difference over the resamples of
    the game dates, and ``wins`` is the share of resamples in which the new version had the lower
    loss. ``unpaired`` counts the rows only one of the two projected, which are left out.
    """

    rows: int
    dates: int
    unpaired: int
    new: float
    old: float
    difference: float
    low: float
    high: float
    wins: float


def compare_by_date(
    new: Sequence[Scored],
    old: Sequence[Scored],
    loss: Loss,
    *,
    resamples: int = RESAMPLES,
    seed: int = SEED,
) -> Compared | None:
    """Score two versions on the same rows and resample the game dates to see how often the new wins.

    Rows from one night rise and fall together, so whole dates are drawn, never single rows. Each
    resample draws as many dates as there are, with replacement, and takes the difference in mean
    loss over the rows of the dates drawn.

    Returns None when the two share no row. Raises BacktestError if a version has a row twice.
    """
    paired = _paired(new, old)
    if not paired:
        return None
    ours_by_date: defaultdict[date, list[float]] = defaultdict(list)
    theirs_by_date: defaultdict[date, list[float]] = defaultdict(list)
    for ours, theirs in paired:
        ours_by_date[ours.game_date].append(loss(ours))
        theirs_by_date[ours.game_date].append(loss(theirs))
    return compare_sums(
        {day: math.fsum(losses) for day, losses in ours_by_date.items()},
        {day: math.fsum(losses) for day, losses in theirs_by_date.items()},
        {day: len(losses) for day, losses in ours_by_date.items()},
        unpaired=len(new) + len(old) - 2 * len(paired),
        resamples=resamples,
        seed=seed,
    )


def compare_sums(
    new: Mapping[date, float],
    old: Mapping[date, float],
    counts: Mapping[date, int],
    *,
    unpaired: int = 0,
    resamples: int = RESAMPLES,
    seed: int = SEED,
) -> Compared | None:
    """``compare_by_date`` for two versions already added up by date: each date's sum of the new
    version's losses, of the old one's on the same rows, and how many rows they are. It is for
    rows too many to hold one by one, as the chances of a season are.

    Returns None with no row. Raises BacktestError if the three don't have the same dates.
    """
    if not new.keys() == old.keys() == counts.keys():
        raise BacktestError("The two versions and the counts handed to compare_sums have different dates.")
    dates = sorted(day for day in counts if counts[day] > 0)
    if not dates:
        return None
    ours_sum = np.array([new[day] for day in dates])
    theirs_sum = np.array([old[day] for day in dates])
    rows = np.array([counts[day] for day in dates], dtype=np.float64)

    drawn = np.random.default_rng(seed).integers(0, len(dates), size=(resamples, len(dates)))
    differences = (ours_sum[drawn].sum(axis=1) - theirs_sum[drawn].sum(axis=1)) / rows[drawn].sum(axis=1)
    low, high = np.quantile(differences, [(1 - RANGE) / 2, (1 + RANGE) / 2])
    total = int(rows.sum())
    new_mean = math.fsum(ours_sum) / total
    old_mean = math.fsum(theirs_sum) / total
    return Compared(
        rows=total,
        dates=len(dates),
        unpaired=unpaired,
        new=new_mean,
        old=old_mean,
        difference=new_mean - old_mean,
        low=float(low),
        high=float(high),
        wins=float(np.mean(differences < 0)),
    )


def _paired(new: Sequence[Scored], old: Sequence[Scored]) -> list[tuple[Scored, Scored]]:
    """The rows both versions have, each with its twin, in a stated order."""
    theirs = _by_subject(old)
    return [(row, theirs[subject]) for subject, row in sorted(_by_subject(new).items()) if subject in theirs]


def _by_subject(rows: Sequence[Scored]) -> dict[tuple[str, str, int, int], Scored]:
    found: dict[tuple[str, str, int, int], Scored] = {}
    for row in rows:
        if row.subject in found:
            raise BacktestError(
                f"A version has two rows for {row.target} in game {row.game_id} (team {row.team_id}, "
                f"player {row.player_id})."
            )
        found[row.subject] = row
    return found
