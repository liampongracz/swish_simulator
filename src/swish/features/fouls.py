"""E6 of the catalog at stage 2: what a coach does with a player in foul trouble.

The design is in the Minutes and rotation tab, under "Part 5: game events": a player whose "fouls
run ahead of the period, such as two in the first quarter or four in the third", "is likely benched
until the next period, or until late in a close game". What was chosen is in
docs/decisions/2026-12-11-foul-trouble.md.

**Foul-trouble policy (E6)** is a league table, fitted each Monday on the games of this season and
last. Every personal foul of regulation charged to a player on the floor, his first to his fifth,
is counted by which of his it was, the period, and the minutes left in the period, with whether he
**sat**: whether he was off the floor ``WITHIN`` half-minute steps later. A foul with fewer steps
than that left in its period isn't counted, since the period's end takes players off for reasons of
its own. The table is the share of the fouls after which he sat. A cell is pulled toward its
foul's and period's share over every time by k fouls, and that toward the foul's own.

A player's first foul is in the table for what it says of the others: after it he sits about as
often as a player sits at that point of a period for any reason. The model reads a later foul's
share against it.

A player's sixth foul puts him out (H4), which is a rule and not a share. ``late_minutes``, as the
registry has it, is how long before the end a player benched in the fourth quarter comes back.
"""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from swish.features import fits, queries
from swish.features.arithmetic import REGULATION_SECONDS
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.rotations import SEASONS, STEP_SECONDS, STEPS, band_of, on_the_grid
from swish.features.tables import Given, Table

# A player's sixth personal foul puts him out of the game.
FOULS_OUT = 6
# The fouls a player can be benched for: his first to his fifth.
COUNTED = FOULS_OUT - 1
PERIODS = 4
PERIOD_STEPS = STEPS // PERIODS
# A player sat for a foul if he is off the floor this many steps after it.
WITHIN = 2
# The bands a foul is counted in by the minutes left in its period.
MINUTES_LEFT_BANDS = (0.0, 3.0, 6.0)
# The number the model is handed with the table: a player benched in the fourth quarter comes back
# with this many minutes left.
LATE_MINUTES = "late_minutes"

# A foul's cell: which of the player's it was less one, the period less one, and the band of the
# minutes left in the period.
Cell = tuple[int, int, int]
Shares = tuple[tuple[tuple[float, ...], ...], ...]
Counts = tuple[tuple[tuple[int, ...], ...], ...]


@dataclass(frozen=True)
class FoulTrouble(Table):
    """What the league's coaches have done with a player who fouls. ``sat`` is by which of his
    fouls it was, his first at place 0, then the period, the first quarter at place 0, and then the
    band of the minutes left in the period: the share of those fouls after which he was off the
    floor ``within`` steps later. ``fouls`` is how many each was counted from, and ``overall`` the
    share over every foul past a player's first."""

    within: int
    minutes_left: tuple[float, ...]
    sat: Shares
    fouls: Counts
    overall: float


def step_of(period: int, elapsed_seconds: float) -> int:
    """The step of regulation a foul was called in. One called as a period ends is in its last."""
    first, last = (period - 1) * PERIOD_STEPS, period * PERIOD_STEPS - 1
    return min(max(int(elapsed_seconds // STEP_SECONDS), first), last)


def cell_of(number: int, step: int) -> Cell:
    """The cell a foul is counted in, from which of the player's it was and its step."""
    period = step // PERIOD_STEPS
    left = ((period + 1) * PERIOD_STEPS - step) * STEP_SECONDS / 60
    return (number - 1, period, band_of(left, MINUTES_LEFT_BANDS))


def fouls_counted(
    fives: Sequence[Sequence[int]], fouls: Sequence[tuple[int, float, int]]
) -> list[tuple[int, int, int, bool]]:
    """One team's fouls of one game that the table counts: the player, which of his it was, the
    step, and whether he sat. ``fouls`` are the team's personal fouls in the order they were
    called, each the period, the seconds from the tip and the player.

    A foul is counted where the player was on the floor at its step or the one before, it was his
    fifth or an earlier one, and its period has ``WITHIN`` steps left after it.
    """
    so_far: defaultdict[int, int] = defaultdict(int)
    found = []
    for period, elapsed, player_id in fouls:
        so_far[player_id] += 1
        number = so_far[player_id]
        if not 1 <= period <= PERIODS:
            continue
        step = step_of(period, elapsed)
        later = step + WITHIN
        on = player_id in fives[step] or (step > 0 and player_id in fives[step - 1])
        if on and number <= COUNTED and later // PERIOD_STEPS == step // PERIOD_STEPS:
            found.append((player_id, number, step, player_id not in fives[later]))
    return found


def trouble_table(counted: dict[Cell, tuple[int, int]], k: float) -> FoulTrouble:
    """The table from what was counted in each cell: how many fouls, and after how many of them
    the player sat."""
    bands = range(len(MINUTES_LEFT_BANDS))
    sat, fouls = [], []
    later = [count for cell, count in counted.items() if cell[0] > 0]
    for number in range(COUNTED):
        of_number = [count for cell, count in counted.items() if cell[0] == number]
        called, benched = sum(one for one, _ in of_number), sum(one for _, one in of_number)
        share = benched / called if called else 0.0
        by_period, sample = [], []
        for period in range(PERIODS):
            cells = [counted.get((number, period, band), (0, 0)) for band in bands]
            in_period, sat_in_period = sum(one for one, _ in cells), sum(one for _, one in cells)
            pooled = (sat_in_period + k * share) / (in_period + k) if in_period + k > 0 else 0.0
            by_period.append(
                tuple(
                    round((did + k * pooled) / (at + k), fits.DECIMALS) if at + k > 0 else 0.0
                    for at, did in cells
                )
            )
            sample.append(tuple(at for at, _ in cells))
        sat.append(tuple(by_period))
        fouls.append(tuple(sample))
    called = sum(one for one, _ in later)
    overall = round(sum(one for _, one in later) / called, fits.DECIMALS) if called else 0.0
    return FoulTrouble(WITHIN, MINUTES_LEFT_BANDS, tuple(sat), tuple(fouls), overall)


def _count_fouls(asked: Asked) -> dict[Cell, tuple[int, int]]:
    """The league's fouls in the games a fit reads, and after how many the player sat, by cell."""
    season = asked.game.season
    parameters = [season - SEASONS + 1, season, refit_day(asked.cutoff), REGULATION_SECONDS]
    called: defaultdict[tuple[str, int], list[tuple[int, float, int]]] = defaultdict(list)
    for game_id, team_id, player_id, period, elapsed in asked.known.rows(queries.TROUBLE_FOULS, parameters):
        called[game_id, int(team_id)].append((int(period), float(elapsed), int(player_id)))
    stints: defaultdict[tuple[str, int], list[tuple[float, float, Sequence[int]]]] = defaultdict(list)
    for game_id, home, away, start, end, home_five, away_five in asked.known.rows(
        queries.BENCH_STINTS, parameters
    ):
        stints[game_id, int(home)].append((float(start), float(end), home_five))
        stints[game_id, int(away)].append((float(start), float(end), away_five))
    counted: defaultdict[Cell, list[int]] = defaultdict(lambda: [0, 0])
    for key, fouls in called.items():
        fives = on_the_grid(stints.get(key, []))
        if fives is None:
            continue
        for _, number, step, sat in fouls_counted(fives, fouls):
            cell = counted[cell_of(number, step)]
            cell[0] += 1
            cell[1] += sat
    return {cell: (fouls, sat) for cell, (fouls, sat) in sorted(counted.items())}


@feature("E6", tuned=(LATE_MINUTES,))
def foul_trouble_policy(asked: Asked) -> Iterator[Value | Given]:
    """Foul-trouble policy (E6): how often a player sits after a foul.

    Gives the table ``FoulTrouble``, the league's as of the latest Monday: the share of a player's
    first to fifth fouls after which he was off the floor a minute later, by which of his fouls it
    was, the period and the minutes left in it. No table is given before the league has a foul to
    count. With it is ``late_minutes``, as the registry has it: how long before the end a player
    benched in the fourth quarter comes back.
    """
    yield asked.value(LATE_MINUTES, asked.tuned(LATE_MINUTES))
    k = fits.penalty_of(asked)
    counted = asked.known.weekly(("foul trouble", asked.game.season), lambda: _count_fouls(asked))
    if counted:
        yield asked.table(trouble_table(counted, k))
