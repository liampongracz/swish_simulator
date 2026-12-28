"""H3 of the catalog, at stage 3: the penalty, step 3.2.

The design is in the Features tab, row H3: "Team fouls in the period, and whether the defense is in
the penalty: from the fifth team foul in a quarter, the fourth in overtime, or the second in the
last two minutes of a period", so that "non-shooting fouls become free throws in the penalty". The
penalty itself is a rule the simulator keeps with the team fouls of each simulated period. What the
league has to say is how the defense fouls, and what its fouls give, by where it stands toward the
penalty. What was chosen is in docs/decisions/2026-12-15-the-penalty.md.

**What is counted.** Each chance of this season and last before the latest Monday, garbage time and
heaves left out as C6 leaves them out, is placed by the defense's standing as it began: whether the
period is an overtime, whether two minutes or fewer are left in it, and how many fouls the defense
can still commit before the next gives free throws (``to_give``): four in a quarter with none yet,
none once it is in the penalty, and one at most in the last two minutes until it has fouled in
them. The standing is counted from the reader's personal fouls by the NBA's rule, the rule the
possession builder applies (``swish.parsers.game_state``), and ``flag_agrees`` says how often the
count and the builder's own mark on a possession's first chance agree. A foul at the second a
chance began is counted before it, unless it is the chance's own: a foul not on a shot it lists,
or the shooting foul it ended in, at the second it began. Counting the chance's own shooting foul
before it put the defense a foul further on, and was 36 of the 37 chances on which the count and
the builder disagreed on dev.

For each cell the table has the chances, the fouls not on a shot the defense was charged with during
them, and how many of the chances ended at the line with no shooting foul and with how many free
throws. A trip to the line with no shooting foul and no foul not on a shot listed beside it, which
the feed has now and then, can't make more trips than fouls: the share of fouls that send the
offense to the line is held at 1. A cell's rate of fouls is pulled toward the rate of every cell in
the penalty, or of every cell out of it, by k chances. ``relative`` is a cell's rate over the
league's rate over every chance, which is what C6's and D7's rates, counted over every chance, are
moved by.

The last two minutes of the first three quarters are counted once more by themselves
(``quarter_ends``). Nobody fouls on purpose in them, and a cell of the last two minutes has those of
the fourth quarter in it.

**By the clock** (``by_clock``, version 3). A defense fouls less as a game begins than at any time
after, on a shot and off it, which the standing can't say: it is the same with no foul before the chance
at the start of every quarter. For each four minutes of each quarter, and for overtime, the table has
the shooting fouls on its tries and the fouls not on a shot in its chances, against what the five
defenders' own rates would give (``swish.features.tendencies.foul_rates``), the second times the standing's
rate over the league's. Starters begin a game and foul less than the bench, and the five's rates have
that part. What is left is turned into log odds. The last two minutes are left out of the second, as
their cells are their own.
"""

import math
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace

from swish.features import fits, queries
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.offense import garbage_time_rule
from swish.features.tables import Given, Table
from swish.features.tendencies import foul_rates

SEASONS = 2
# Where a defense stands: whether the period is an overtime, whether it is in its last two minutes,
# and how many fouls it can commit before the next gives free throws.
Cell = tuple[bool, bool, int]
# A stretch of the clock: the period, with every overtime as ``OVERTIME``, and which four minutes of it.
Stretch = tuple[int, int]
OVERTIME, STRETCHES = 5, 3
# A stretch's fouls and what was expected of it each have this many more, a hundredth or so of a season's.
_STRETCH_FOULS = 50.0


@dataclass(frozen=True)
class PenaltyCell:
    """The chances of one standing: how many there were and how many fouls not on a shot the
    defense was charged with in them, its rate of such fouls for each chance, pulled, and that rate
    over the league's, how many of the chances ended at the line with no shooting foul, those trips
    for each such foul, held at 1 at most, and the free throws for each trip."""

    chances: int
    fouls: int
    rate: float
    relative: float
    trips: int
    line_share: float
    free_throws: float


@dataclass(frozen=True)
class StretchCell:
    """One stretch of the clock: its tries, the shooting fouls on them and how many the five defenders'
    rates give, its chances before the last two minutes, the fouls not on a shot in them and how many
    those rates and the standings give, and what each comes to as an addition to the log odds of one."""

    tries: int
    shooting: int
    shooting_expected: float
    chances: int
    others: int
    others_expected: float
    more_shooting: float
    more_others: float


@dataclass(frozen=True)
class Penalty(Table):
    """The penalty, as the league's chances of this season and last as of the latest Monday have it:
    the rule (``quarter_fouls``, ``overtime_fouls``, ``late_seconds``, ``late_fouls``), the league's
    rate of fouls not on a shot for each chance, a ``PenaltyCell`` for each standing, keyed by
    whether the period is an overtime, whether two minutes or fewer are left and the fouls to give,
    one for every chance in the penalty and one for every chance out of it, one for the last two
    minutes of the first three quarters by the fouls to give, the share of a possession's first
    chances on which the count and the possession builder agree whether the defense was in the
    penalty, and a ``StretchCell`` for each stretch of the clock."""

    quarter_fouls: int
    overtime_fouls: int
    late_seconds: int
    late_fouls: int
    overall: float
    cells: dict[Cell, PenaltyCell]
    in_penalty: PenaltyCell
    out_of_penalty: PenaltyCell
    quarter_ends: dict[int, PenaltyCell]
    flag_agrees: float
    by_clock: dict[Stretch, StretchCell] = field(default_factory=dict)


def to_give(is_overtime: bool, is_late: bool, fouls: int, late: int) -> int:
    """How many fouls a defense can commit before the next gives free throws, from its fouls toward
    the penalty in the period and those of them in its last two minutes."""
    limit = queries.OVERTIME_FOULS if is_overtime else queries.QUARTER_FOULS
    give = max(limit - fouls, 0)
    if is_late:
        give = min(give, max(queries.LATE_FOULS - late, 0))
    return give


def _cell(counts: Sequence[int], prior: float, k: float, overall: float) -> PenaltyCell:
    chances, fouls, trips, free_throws = counts
    rate = (fouls + k * prior) / (chances + k) if chances + k > 0 else prior
    return PenaltyCell(
        chances,
        fouls,
        round(rate, fits.DECIMALS),
        round(rate / overall, fits.DECIMALS) if overall > 0 else 1.0,
        trips,
        round(min(trips / fouls, 1.0), fits.DECIMALS) if fouls else 0.0,
        round(free_throws / trips, fits.DECIMALS) if trips else 0.0,
    )


def penalty_table(rows: Sequence[Sequence[object]], k: float) -> Penalty | None:
    """The table from ``queries.PENALTY_CHANCES``'s rows."""
    counted: defaultdict[Cell, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    ends: defaultdict[int, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    agree = flagged = 0
    for is_overtime, is_late, is_early, fouls, late, said, chances, others, trips, free_throws in rows:
        give = to_give(bool(is_overtime), bool(is_late), int(fouls), int(late))  # type: ignore[call-overload]
        kept = [counted[bool(is_overtime), bool(is_late), give]]
        if is_early and is_late:
            kept.append(ends[give])
        for place, count in enumerate((chances, others, trips, free_throws)):
            for counts in kept:
                counts[place] += int(count or 0)  # type: ignore[call-overload]
        if said is not None:
            flagged += int(chances)  # type: ignore[call-overload]
            agree += int(chances) * (bool(said) == (give == 0))  # type: ignore[call-overload]
    if not counted:
        return None
    pooled = {side: [0, 0, 0, 0] for side in (True, False)}
    for (_, _, give), counts in counted.items():
        for place, count in enumerate(counts):
            pooled[give == 0][place] += count
    every = [pooled[True][place] + pooled[False][place] for place in range(4)]
    overall = every[1] / every[0] if every[0] else 0.0
    rates = {side: (counts[1] / counts[0] if counts[0] else overall) for side, counts in pooled.items()}
    cells = {cell: _cell(counts, rates[cell[2] == 0], k, overall) for cell, counts in sorted(counted.items())}
    return Penalty(
        queries.QUARTER_FOULS,
        queries.OVERTIME_FOULS,
        queries.LATE_SECONDS,
        queries.LATE_FOULS,
        round(overall, fits.DECIMALS),
        cells,
        _cell(pooled[True], rates[True], 0.0, overall),
        _cell(pooled[False], rates[False], 0.0, overall),
        {give: _cell(counts, rates[give == 0], k, overall) for give, counts in sorted(ends.items())},
        round(agree / flagged, fits.DECIMALS) if flagged else 1.0,
    )


def _more(happened: float, expected: float, usual: float) -> float:
    """What is added to the log odds of a foul whose usual chance is ``usual``, where ``happened`` came
    in place of ``expected``."""
    chance = min(usual * (happened + _STRETCH_FOULS) / (expected + _STRETCH_FOULS), 0.5)
    if not 0 < usual < 1:
        return 0.0
    return round(math.log(chance / (1 - chance)) - math.log(usual / (1 - usual)), fits.DECIMALS)


def stretches(
    rows: Sequence[Sequence[object]], rates: Callable[[int], tuple[float, float]], table: Penalty
) -> dict[Stretch, StretchCell]:
    """The fouls of each stretch of the clock from ``queries.FOULS_BY_CLOCK``'s rows, against the
    defenders' ``rates`` of a shooting foul on a try and of a foul not on a shot in a chance, and the
    standings of ``table``. What was expected is brought to what the league did over every stretch
    together first, so the stretches say when it fouls and not how often."""
    own: dict[int, tuple[float, float]] = {}
    counts: defaultdict[Stretch, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    expected: defaultdict[Stretch, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for period, stretch, is_late, fouls, late, five, chances, tries, shooting, others in rows:
        at = int(period), int(stretch)  # type: ignore[call-overload]
        on_a_try = in_a_chance = 0.0
        for player in five:  # type: ignore[attr-defined]
            if player not in own:
                own[player] = rates(int(player))
            on_a_try += own[player][0]
            in_a_chance += own[player][1]
        counted, given = counts[at], expected[at]
        counted[0] += int(tries)  # type: ignore[call-overload]
        counted[1] += int(shooting)  # type: ignore[call-overload]
        given[0] += int(tries) * on_a_try  # type: ignore[call-overload]
        if is_late:
            continue
        overtime = at[0] == OVERTIME
        give = to_give(overtime, False, int(fouls), int(late))  # type: ignore[call-overload]
        cell = table.cells.get(
            (overtime, False, give), table.in_penalty if give == 0 else table.out_of_penalty
        )
        counted[2] += int(chances)  # type: ignore[call-overload]
        counted[3] += int(others or 0)  # type: ignore[call-overload]
        given[1] += int(chances) * in_a_chance * cell.relative  # type: ignore[call-overload]
    whole = [sum(one[place] for one in counts.values()) for place in range(4)]
    usual = [whole[1] / whole[0] if whole[0] else 0.0, whole[3] / whole[2] if whole[2] else 0.0]
    in_all = [sum(one[place] for one in expected.values()) for place in range(2)]
    level = [whole[2 * place + 1] / total if total else 0.0 for place, total in enumerate(in_all)]
    found = {}
    for at, (tried, fouled, had, off_it) in sorted(counts.items()):
        on_shots, off_shots = (one * level[place] for place, one in enumerate(expected[at]))
        found[at] = StretchCell(
            tried, fouled, round(on_shots, fits.DECIMALS), had, off_it, round(off_shots, fits.DECIMALS),
            _more(fouled, on_shots, usual[0]), _more(off_it, off_shots, usual[1]),
        )  # fmt: skip
    return found


def _fit_penalty(asked: Asked) -> Penalty | None:
    season = asked.game.season
    asks = [season - SEASONS + 1, season, refit_day(asked.cutoff), *garbage_time_rule()]
    table = penalty_table(asked.known.rows(queries.PENALTY_CHANCES, asks), fits.penalty_of(asked))
    if table is None:
        return None
    by_clock = stretches(asked.known.rows(queries.FOULS_BY_CLOCK, asks), foul_rates(asked).of, table)
    return replace(table, by_clock=by_clock)


@feature("H3")
def penalty(asked: Asked) -> Iterator[Value | Given]:
    """The penalty (H3): the table ``Penalty``, the league's as of the latest Monday, once the league
    has a chance to count. With it the game has ``penalty_free_throws``, the free throws a foul not
    on a shot gives in the penalty, as the league's trips to the line from such fouls have it, and
    ``in_penalty_relative`` and ``out_of_penalty_relative``, how many times the league's rate of
    such fouls a defense commits in the penalty and out of it. The free throws' sample is the trips
    they are counted over, and each rate's the chances."""
    table = fits.fitted_once(asked, _fit_penalty)
    if table is None:
        return
    yield asked.value("penalty_free_throws", table.in_penalty.free_throws, sample=table.in_penalty.trips)
    yield asked.value("in_penalty_relative", table.in_penalty.relative, sample=table.in_penalty.chances)
    yield asked.value(
        "out_of_penalty_relative", table.out_of_penalty.relative, sample=table.out_of_penalty.chances
    )
    yield asked.table(table)
