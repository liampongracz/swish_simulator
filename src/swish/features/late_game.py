"""E7 of the catalog, at stage 3: late-game tactics, step 3.3.

The design is in the Features tab, row E7: "Rates of intentional fouling when trailing late, by
margin and time left, and of two-for-one attempts at the end of periods", a "league model with a
coach adjustment", since "late fouling adds free throws and possessions, which moves totals". The
step adds the late game's pace, a leading team milking the clock. What was chosen is in
docs/decisions/2026-12-15-late-game-tactics.md, and what the simulator changed in
docs/decisions/2026-12-22-the-penalty-and-the-late-game.md.

Garbage time is left out of all three, by the design's rule. Each of the three is a league table, as
of the latest Monday from this season and last, and a ratio
for each of tonight's teams: what it did over what the league's table expected of it in the same
spots, pulled toward 1 by k of what was expected. A team's spots are those of its games under
tonight's coach, from the hand-kept list of who coached when (``known_coaches``), so a new coach
starts from the league. Last season's spots count for half. ``coach_weight`` is how much of the
ratios the possession model uses.

- **Intentional fouls.** In the last two minutes of the fourth quarter or of an overtime, a chance
  whose defense is behind, or ahead by three, is fouled on purpose where the defense was charged
  with a foul not on a shot within ``QUICK_SECONDS`` of the chance's start. The table is the share
  of chances so fouled by the offense's margin and the seconds left, each cell pulled toward its
  margin's share. A team's ratio is over its chances on defense. Beside it are how long after the
  chance's start such a foul comes, how often a defense that still had a foul to give fouls again,
  and how often a chance that wasn't fouled so has a foul not on a shot later: a defense that
  chases the ball first and fouls after ten seconds, which is far more often than in the rest of
  a period.
- **Milking the clock.** In the last five minutes of the fourth quarter or an overtime, with more
  than a shot clock left, how long a possession's first chance takes against what the same start
  takes over the whole game, by the offense's margin. A chance fouled on purpose, one the
  horn ended and a heave are left out, and so is garbage time: a margin of 20 or more, where the
  benches are in and the game state's garbage-time pace (H1) has the game. So the widest margins
  counted are 9 to 19 either way, and a game in garbage time takes none of E7's pace. A team's ratio
  is over its first chances on offense while leading.
- **The pace of each quarter.** The same for the rest of the game, for the league alone: the first three
  quarters, whatever the margin, and the fourth before its last five minutes, by the margin, with one
  of 20 or more by itself: until garbage time begins, eight minutes before the end, a team so far ahead
  plays on. Teams slow down as the fourth begins, and not only once they lead late. Every one of these
  paces is over the same usual seconds, those of all the game's first chances, so together they leave a
  game as long as it was.
- **Two-for-ones.** In the first three quarters, a possession that begins with 28 to 48 seconds left
  goes for two where its first chance ends with ``TAKEN_LEFT`` seconds or more left, so the other
  team's next possession leaves time for one more. The table is the share that did, by the seconds
  left, beside the share whose first chance would end that soon at the pace of the whole game. A
  team's ratio is over its own such possessions.
"""

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from swish.features import fits, queries
from swish.features.arithmetic import GARBAGE_TIME_MARGIN
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.offense import garbage_time_rule
from swish.features.tables import Given, Table

SEASONS = 2
LAST_SEASON = 0.5
# The late game: the last five minutes of the fourth quarter and of an overtime. Fouls on purpose are
# counted in its last two, a foul being quick within this many seconds of the chance's start.
LATE_SECONDS = 300.0
FOUL_SECONDS = 120.0
QUICK_SECONDS = 6.0
# The bands of the seconds left a fouled chance is counted in, and of the offense's margin.
FOUL_LEFT_EDGES = (0.0, 24.0, 60.0)
FOUL_MARGINS = ((-3, -3), (1, 3), (4, 6), (7, 10), (11, 15))
# The margins of the team with the ball a late first chance's length is counted by, up to garbage
# time's.
_WIDEST = GARBAGE_TIME_MARGIN - 1
PACE_MARGINS = ((-_WIDEST, -9), (-8, -4), (-3, -1), (0, 0), (1, 3), (4, 8), (9, _WIDEST))
# Those the fourth quarter before then is counted by, a margin past the last held to it.
FOURTH_MARGINS = (
    (-GARBAGE_TIME_MARGIN, -GARBAGE_TIME_MARGIN),
    *PACE_MARGINS,
    (GARBAGE_TIME_MARGIN, GARBAGE_TIME_MARGIN),
)
# A first chance's length is counted only with more than a shot clock left.
SHOT_CLOCK = 24.0
# The quarters whose pace is counted whatever the margin.
EARLY_QUARTERS = (1, 2, 3)
# Two-for-ones: the seconds left a possession begins with, in bands, and the seconds left its first
# chance must end with.
TWO_FOR_ONE_EDGES = (28.0, 32.0, 36.0, 40.0, 44.0)
TWO_FOR_ONE_TO = 48.0
TAKEN_LEFT = 26.0
# Each cell of a table is pulled toward the share of its row by this many chances.
_CELL_K = 20.0
# How many usual first chances a late margin's pace is pulled toward the usual by, and the seconds
# of a usual first chance.
_PACE_K = 10.0
USUAL_SECONDS = 14.0
FOULS, MILK, TWO_FOR_ONE = "intentional_foul", "clock_milk", "two_for_one"
# E7's tuned number: how much of a team's own ratios the possession model uses, 0 for the league's
# tables alone and 1 for all of them.
COACH_WEIGHT = "coach_weight"


def _band(number: float, edges: Sequence[float]) -> int:
    band = 0
    for place, edge in enumerate(edges):
        if number >= edge:
            band = place
    return band


def margin_band(margin: int, bands: Sequence[tuple[int, int]]) -> int | None:
    """Which band of margins ``margin`` is in, or None."""
    for place, (low, high) in enumerate(bands):
        if low <= margin <= high:
            return place
    return None


@dataclass(frozen=True)
class LateGame(Table):
    """The league's late game, this season and last as of the latest Monday.

    ``fouled`` is, for each band of the offense's margin in ``foul_margins`` and each band of the
    seconds left starting at ``foul_left``, the share of chances in the last ``foul_seconds`` of
    the fourth quarter or an overtime that the defense fouled on purpose within ``quick_seconds``.
    ``pace`` is, for each band of the offense's margin in ``pace_margins``, how long a first chance
    in the last ``late_seconds`` took over what the same start takes over the whole game, with more than
    a shot clock left. ``fourth_pace`` is the same of the fourth quarter before then, by the bands of
    ``fourth_margins``, where those at either end have every wider margin too, and ``quarter_pace`` of
    each of the first three quarters.
    ``usual_seconds`` is what all of these are over: the seconds of a first chance by how it began.
    ``foul_after`` is, for each band of the seconds left, how many seconds after the
    chance's start a foul on purpose came, and ``again`` how often a defense whose foul on purpose
    gave no free throws was charged with another in the chance. ``later`` is, by margin and seconds
    left as ``fouled`` is, the share of the chances not fouled on purpose with a foul not on a shot
    after that. ``two_for_one`` is, for each band of the seconds left starting at
    ``two_for_one_left``, the share of possessions whose first chance ended with ``taken_left``
    seconds or more left, and ``usual`` the share the pace of the whole game gives. Each
    share and ratio counts last season's chances for half; ``fouled_chances``, ``pace_chances``,
    ``fourth_chances``, ``quarter_chances`` and ``two_for_one_chances`` are how many chances of the two
    seasons each was counted over, each counted once. Garbage time is in none of them but
    ``usual_seconds``."""

    foul_seconds: float
    quick_seconds: float
    foul_margins: tuple[tuple[int, int], ...]
    foul_left: tuple[float, ...]
    fouled: tuple[tuple[float, ...], ...]
    fouled_chances: tuple[tuple[int, ...], ...]
    foul_after: tuple[float, ...]
    again: tuple[float, ...]
    later: tuple[tuple[float, ...], ...]
    late_seconds: float
    pace_margins: tuple[tuple[int, int], ...]
    pace: tuple[float, ...]
    pace_chances: tuple[int, ...]
    fourth_margins: tuple[tuple[int, int], ...]
    fourth_pace: tuple[float, ...]
    fourth_chances: tuple[int, ...]
    quarter_pace: tuple[float, ...]
    quarter_chances: tuple[int, ...]
    usual_seconds: dict[str, float]
    two_for_one_left: tuple[float, ...]
    taken_left: float
    two_for_one: tuple[float, ...]
    usual: tuple[float, ...]
    two_for_one_chances: tuple[int, ...]


@dataclass(frozen=True)
class _Spot:
    """One spot a team was in: the season, the date, the team, what the league's table expects of
    it and what happened, the second in the units of the first."""

    season: int
    game_date: date
    team_id: int
    kind: str
    expected: float
    happened: float


@dataclass(frozen=True)
class _Late:
    table: LateGame | None
    spots: tuple[_Spot, ...]


@dataclass(frozen=True)
class _Usual:
    """How long the first chances of possessions take over whole games. ``sums`` are the seconds they
    took between them and how many they were, by season and start: a season's own chances are held
    against its own average. ``lengths`` are how many chances of each start took each number of tenths,
    in both seasons together."""

    sums: dict[tuple[int, str], tuple[float, int]]
    lengths: dict[str, list[tuple[int, int]]]

    def seconds(self, season: int, start: str) -> float:
        """The average of one season's, or 0 where it has none."""
        return _over(*self.sums.get((season, start), (0.0, 0)))


def _usual_lengths(rows: Sequence[Sequence[Any]]) -> _Usual:
    """The usual lengths from ``queries.FIRST_CHANCE_LENGTHS``."""
    sums: defaultdict[tuple[int, str], list[int]] = defaultdict(lambda: [0, 0])
    lengths: defaultdict[str, list[tuple[int, int]]] = defaultdict(list)
    for season, start, tenths, many in rows:
        sums[int(season), str(start)][0] += int(tenths) * int(many)
        sums[int(season), str(start)][1] += int(many)
        lengths[str(start)].append((int(tenths), int(many)))
    return _Usual({which: (spent / 10, many) for which, (spent, many) in sums.items()}, dict(lengths))


def _over(some: float, many: float) -> float:
    return some / many if many > 0 else 0.0


def _pulled(counted: Sequence[float], toward: float) -> float:
    """What was counted over how many, pulled toward a share or an average by ``_CELL_K`` of them."""
    some, many = counted
    return (some + _CELL_K * toward) / (many + _CELL_K)


def _paces(paced: Mapping[int, Sequence[float]]) -> dict[int, float]:
    """The seconds first chances took over what they usually take, pulled toward 1 by ``_PACE_K``
    usual ones."""
    return {
        place: (spent + _PACE_K * USUAL_SECONDS) / (expected + _PACE_K * USUAL_SECONDS)
        for place, (spent, expected, _) in paced.items()
    }


def _share_within(counts: Sequence[tuple[int, int]], seconds: float) -> float:
    """The share of first chances that took ``seconds`` or less, from the tenths counted."""
    total = sum(n for _, n in counts)
    if total <= 0:
        return 0.0
    return sum(n for tenths, n in counts if tenths <= 10 * seconds + 1e-6) / total


def _fit_late_game(asked: Asked) -> _Late:
    season = asked.game.season
    day = refit_day(asked.cutoff)
    seasons = [season - SEASONS + 1, season, day]
    late = asked.known.rows(queries.LATE_CHANCES, [*seasons, LATE_SECONDS, *garbage_time_rule()])
    usually = _usual_lengths(asked.known.rows(queries.FIRST_CHANCE_LENGTHS, [*seasons, SHOT_CLOCK]))
    quarters = asked.known.rows(
        queries.QUARTER_LENGTHS,
        [*seasons, SHOT_CLOCK, LATE_SECONDS, *garbage_time_rule(), GARBAGE_TIME_MARGIN],
    )
    twos = asked.known.rows(queries.TWO_FOR_ONE_CHANCES, [*seasons, TWO_FOR_ONE_EDGES[0], TWO_FOR_ONE_TO])
    if not late and not twos:
        return _Late(None, ())

    def weight(year: int) -> float:
        return 1.0 if year == season else LAST_SEASON

    # Fouls on purpose: the chances fouled and all of them, last season's for half, and how many.
    fouled: defaultdict[tuple[int, int], list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    foul_rows: list[tuple[int, date, int, tuple[int, int], bool]] = []
    # Of those: the seconds to the foul, the fouls that gave no free throws and those followed by
    # another, by the seconds left, and the chances not fouled on purpose that had a foul later.
    after: defaultdict[int, list[float]] = defaultdict(lambda: [0.0, 0.0])
    more: defaultdict[int, list[float]] = defaultdict(lambda: [0.0, 0.0])
    slower: defaultdict[tuple[int, int], float] = defaultdict(float)
    paced: defaultdict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    pace_rows: list[tuple[int, date, int, int, float, float]] = []
    for (
        year, day_of, offense, defense, margin, left, seq, start, seconds, end, heave, trip, fouls, first,
    ) in late:  # fmt: skip
        year, margin, left, fouls = int(year), int(margin), float(left), int(fouls)
        quick = first is not None and float(first) <= QUICK_SECONDS
        if left <= FOUL_SECONDS:
            place = margin_band(margin, FOUL_MARGINS)
            if place is not None:
                cell = (place, _band(left, FOUL_LEFT_EDGES))
                fouled[cell][0] += weight(year) * bool(quick)
                fouled[cell][1] += weight(year)
                fouled[cell][2] += 1
                if quick:
                    after[cell[1]][0] += weight(year) * float(first)
                    after[cell[1]][1] += weight(year)
                    # The first foul gave none where another came, or where the chance went on.
                    if fouls > 1 or not trip:
                        more[cell[1]][0] += weight(year) * (fouls > 1)
                        more[cell[1]][1] += weight(year)
                elif fouls:
                    slower[cell] += weight(year)
                foul_rows.append((year, day_of, int(defense), cell, bool(quick)))
        if int(seq) == 1 and left > SHOT_CLOCK and not quick and not heave and end != "period_end":
            place = margin_band(margin, PACE_MARGINS)
            usual = usually.seconds(year, str(start))
            if place is not None and usual:
                paced[place][0] += weight(year) * float(seconds)
                paced[place][1] += weight(year) * usual
                paced[place][2] += 1
                pace_rows.append((year, day_of, int(offense), place, float(seconds), usual))
    by_margin = {
        place: sum(fouled[place, band][0] for band in range(len(FOUL_LEFT_EDGES)))
        / max(sum(fouled[place, band][1] for band in range(len(FOUL_LEFT_EDGES))), 1e-9)
        for place in range(len(FOUL_MARGINS))
    }
    shares = {
        cell: (did + _CELL_K * by_margin[cell[0]]) / (many + _CELL_K)
        for cell, (did, many, _) in fouled.items()
    }
    # The chances not fouled on purpose, each cell pulled toward its margin's share as above.
    spared = {cell: many - did for cell, (did, many, _) in fouled.items()}
    slow_by_margin = {
        place: sum(slower[place, band] for band in range(len(FOUL_LEFT_EDGES)))
        / max(sum(spared.get((place, band), 0.0) for band in range(len(FOUL_LEFT_EDGES))), 1e-9)
        for place in range(len(FOUL_MARGINS))
    }
    after_all = _over(sum(one for one, _ in after.values()), sum(many for _, many in after.values()))
    more_all = _over(sum(one for one, _ in more.values()), sum(many for _, many in more.values()))
    pace = _paces(paced)
    # The rest of the game: the first three quarters by the quarter, and the fourth by the margin.
    early: defaultdict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    fourth: defaultdict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    for year, period, margin, start, many, seconds in quarters:
        usual = usually.seconds(int(year), str(start))
        place = margin_band(int(margin), FOURTH_MARGINS)
        if usual and place is not None:
            counted = fourth[place] if int(period) > EARLY_QUARTERS[-1] else early[int(period)]
            counted[0] += weight(int(year)) * float(seconds)
            counted[1] += weight(int(year)) * int(many) * usual
            counted[2] += int(many)
    quarter_pace, fourth_pace = _paces(early), _paces(fourth)
    whole: defaultdict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for (year, start), (spent, many) in usually.sums.items():
        whole[start][0] += weight(year) * spent
        whole[start][1] += weight(year) * many
    # Two-for-ones: those that went for two and all of them, last season's for half, what the usual
    # pace gives them, and how many.
    taken: defaultdict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0])
    two_rows: list[tuple[int, date, int, int, bool]] = []
    for year, day_of, offense, start, left_start, left_end, _ in twos:
        band = _band(float(left_start), TWO_FOR_ONE_EDGES)
        did = float(left_end) >= TAKEN_LEFT
        taken[band][0] += weight(int(year)) * did
        taken[band][1] += weight(int(year))
        taken[band][2] += weight(int(year)) * _share_within(
            usually.lengths.get(str(start), []), float(left_start) - TAKEN_LEFT
        )
        taken[band][3] += 1
        two_rows.append((int(year), day_of, int(offense), band, did))
    two_share = {band: did / many for band, (did, many, _, _) in taken.items() if many > 0}

    spots: list[_Spot] = []
    for year, day_of, team, cell, quick in foul_rows:
        spots.append(_Spot(year, day_of, team, FOULS, shares[cell], float(quick)))
    for year, day_of, team, place, seconds, usual in pace_rows:
        if PACE_MARGINS[place][0] >= 1:
            spots.append(_Spot(year, day_of, team, MILK, pace[place] * usual, seconds))
    for year, day_of, team, band, did in two_rows:
        spots.append(_Spot(year, day_of, team, TWO_FOR_ONE, two_share.get(band, 0.0), float(did)))

    def rounded(number: float) -> float:
        return round(number, fits.DECIMALS)

    foul_bands = range(len(FOUL_LEFT_EDGES))

    table = LateGame(
        FOUL_SECONDS, QUICK_SECONDS, FOUL_MARGINS, FOUL_LEFT_EDGES,
        tuple(
            tuple(rounded(shares.get((place, band), by_margin[place])) for band in foul_bands)
            for place in range(len(FOUL_MARGINS))
        ),
        tuple(
            tuple(int(fouled[place, band][2]) for band in foul_bands)
            for place in range(len(FOUL_MARGINS))
        ),
        tuple(rounded(_pulled(after[band], after_all)) for band in foul_bands),
        tuple(rounded(_pulled(more[band], more_all)) for band in foul_bands),
        tuple(
            tuple(
                rounded(_pulled([slower[place, band], spared.get((place, band), 0.0)], slow_by_margin[place]))
                for band in foul_bands
            )
            for place in range(len(FOUL_MARGINS))
        ),
        LATE_SECONDS, PACE_MARGINS,
        tuple(rounded(pace.get(place, 1.0)) for place in range(len(PACE_MARGINS))),
        tuple(int(paced[place][2]) for place in range(len(PACE_MARGINS))),
        FOURTH_MARGINS,
        tuple(rounded(fourth_pace.get(place, 1.0)) for place in range(len(FOURTH_MARGINS))),
        tuple(int(fourth[place][2]) for place in range(len(FOURTH_MARGINS))),
        tuple(rounded(quarter_pace.get(quarter, 1.0)) for quarter in EARLY_QUARTERS),
        tuple(int(early[quarter][2]) for quarter in EARLY_QUARTERS),
        {start: rounded(_over(*both)) for start, both in sorted(whole.items())},
        TWO_FOR_ONE_EDGES, TAKEN_LEFT,
        tuple(rounded(two_share.get(band, 0.0)) for band in range(len(TWO_FOR_ONE_EDGES))),
        tuple(
            rounded(taken[band][2] / taken[band][1]) if taken[band][1] > 0 else 0.0
            for band in range(len(TWO_FOR_ONE_EDGES))
        ),
        tuple(int(taken[band][3]) for band in range(len(TWO_FOR_ONE_EDGES))),
    )  # fmt: skip
    return _Late(table, tuple(spots))


def _coaches_since(asked: Asked) -> dict[int, date]:
    """The day tonight's coach of each team took over, where the hand-kept list has one."""
    game = asked.game
    rows = asked.known.rows(queries.COACH_TENURE, [game.game_date, game.home_team_id, game.away_team_id])
    # The spells come in the order they began, so a team's last is the one in charge.
    return {int(team_id): from_date for team_id, _, from_date, _ in rows}


@feature("E7", tuned=(COACH_WEIGHT,))
def late_game_tactics(asked: Asked) -> Iterator[Value | Given]:
    """Late-game tactics (E7): the table ``LateGame``, the league's as of the latest Monday, and for
    each team ``intentional_foul_ratio``, ``clock_milk_ratio`` and ``two_for_one_ratio``: what it
    did in the late game's spots over what the league's table expected, in its games under
    tonight's coach, pulled toward 1 by k of what was expected, which is each one's sample. A team
    with no such spot is at 1. With them is ``coach_weight``, how much of them the possession model
    uses. Nothing is given before the league has a late game to count.
    """
    fitted = fits.fitted_once(asked, _fit_late_game)
    if fitted.table is None:
        return
    since = _coaches_since(asked)
    k = fits.penalty_of(asked)
    season = asked.game.season
    for team in (asked.game.home_team_id, asked.game.away_team_id):
        sums = {kind: [0.0, 0.0] for kind in (FOULS, MILK, TWO_FOR_ONE)}
        start = since.get(team)
        for spot in fitted.spots:
            if spot.team_id != team or (start is not None and spot.game_date < start):
                continue
            weight = 1.0 if spot.season == season else LAST_SEASON
            sums[spot.kind][0] += weight * spot.happened
            sums[spot.kind][1] += weight * spot.expected
        for kind, (happened, expected) in sums.items():
            # The pace's spots are in seconds, so its pull is k usual first chances of them.
            pull = k * (USUAL_SECONDS if kind == MILK else 1.0)
            yield asked.value(
                f"{kind}_ratio",
                round((happened + pull) / (expected + pull), fits.DECIMALS),
                team_id=team,
                sample=round(expected, fits.DECIMALS),
            )
    yield asked.value(COACH_WEIGHT, asked.tuned(COACH_WEIGHT))
    yield asked.table(fitted.table)
