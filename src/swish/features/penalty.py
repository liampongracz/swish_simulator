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
"""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from swish.features import fits, queries
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.offense import garbage_time_rule
from swish.features.tables import Given, Table

SEASONS = 2
# Where a defense stands: whether the period is an overtime, whether it is in its last two minutes,
# and how many fouls it can commit before the next gives free throws.
Cell = tuple[bool, bool, int]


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
class Penalty(Table):
    """The penalty, as the league's chances of this season and last as of the latest Monday have it:
    the rule (``quarter_fouls``, ``overtime_fouls``, ``late_seconds``, ``late_fouls``), the league's
    rate of fouls not on a shot for each chance, a ``PenaltyCell`` for each standing, keyed by
    whether the period is an overtime, whether two minutes or fewer are left and the fouls to give,
    one for every chance in the penalty and one for every chance out of it, one for the last two
    minutes of the first three quarters by the fouls to give, and the share of a possession's first
    chances on which the count and the possession builder agree whether the defense was in the
    penalty."""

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


def _fit_penalty(asked: Asked) -> Penalty | None:
    season = asked.game.season
    rows = asked.known.rows(
        queries.PENALTY_CHANCES, [season - SEASONS + 1, season, refit_day(asked.cutoff), *garbage_time_rule()]
    )
    return penalty_table(rows, fits.penalty_of(asked))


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
