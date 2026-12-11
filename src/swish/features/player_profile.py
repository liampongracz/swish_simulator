"""Group P of the catalog: the player profile. Descriptive features that build priors.

The design is in the Features tab, under "P. Player profile". The choices it left open for the
position scores are in docs/decisions/2026-12-06-minutes.md.

Built so far: P3, position scores, which is part of step 1.3c, and the four priors of step 1.5b:
P5, the draft slot, P2, size, P1, age and experience, and P4, the role cluster. The minutes features
in ``swish.features.minutes`` take the position scores for the prior of a shift and for a team's
minutes by position. Per-minute box rates (C12) take the draft slot's rates as the prior of a player
with no season behind him, size's as the prior of a player's rebounds, steals and blocks, the role
cluster's as the prior of the rest, and age's to carry last season's rate into this one. The choices
the design left open are in docs/decisions/2026-12-09-the-draft-slot.md,
docs/decisions/2026-12-09-size.md, docs/decisions/2026-12-09-age-and-experience.md and
docs/decisions/2026-12-09-the-role-cluster.md.

**How a player's position scores are worked out:**

1. As of the latest Monday, each player's rates are counted over this season and last: his
   assists, rebounds and blocks for each 36 minutes, and the share of his shots that are threes.
   Each is pulled toward the league's by a few hundred minutes.
2. Each rate is set against the league's players, by how many spreads it is from their mean.
3. His size is the mean of four of those: rebounds and blocks count toward it, and assists and
   threes against it.
4. A guard is a player in the smallest two fifths of the league's minutes by size, a big one in the
   largest fifth, and a wing one between. The three scores add to 1 and change smoothly across each
   line, so a player near one is part each.

**How a draft slot's rates are worked out (P5):**

1. Every rookie season in the season totals on file, each finished before the season being played,
   is one line: what the rookie did for each minute, as a multiple of what the league did for each
   minute that season. A multiple carries over from a season when the league shot fewer threes.
2. For each statistic one curve is fitted through them, each line weighed by its minutes: a level,
   a step for each doubling of the overall pick, a level of its own for the undrafted, and a step
   for each year of age.
3. A player on tonight's rosters with no season on file is given the curve's value at his own pick
   and age, for each statistic.

**How a size's rates are worked out (P2):**

1. Every season's totals on file of a player whose height and weight are on file, each finished
   before the season being played, is one line: what he did for each minute in rebounds, steals
   and blocks, as a multiple of what the league did that season.
2. For each of the three one curve is fitted through them, each line weighed by its minutes: a
   level, a step for each inch of height and one for its square, and a step for each ten pounds.
3. A player on tonight's rosters is given the curve's value at his own height and weight.

**How a rate is carried from one season to the next (P1):**

1. Every pair of seasons on file that a player played one after the other, both finished before
   the season being played, is one line: what he did for each minute in each, as a multiple of
   what the league did that season.
2. For each statistic one line is fitted through them, each pair weighed by the minutes of its
   thinner season: the later season's multiple is a level, plus the earlier season's times a
   number that has a step for each year of his age from ``PRIME_AGE`` and a step where the earlier
   season was his first.
3. A player on tonight's rosters is given that number at his own age, and the levels are given
   whole, as the table ``AgeLevels``.

**How a role's rates are worked out (P4):**

1. The roles are the three positions. Each of the league's players belongs to each by his position
   score (P3), so the three are groups of similar players with soft edges.
2. A role's rate in a statistic is what the league's players did for each minute over this season
   and last, as of the latest Monday, each counted by his score for the role. It is kept as a
   multiple of the league's rate.
3. A player on tonight's rosters belongs to each role by his own scores where he has played, and by
   his listed position where he hasn't. With few minutes he is part each: his scores count by his
   minutes and his listed position by ``PRIOR_MINUTES``.
4. He is given each role's multiple, counted by how far he belongs to it.
"""

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from swish.features import fits, queries
from swish.features.box_rates import STATS, AgeLevels, Level, carried_of, times_league_of
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.tables import Given

# A player's rates are read from this season's games and last season's, which count for half.
SEASONS = 2
LAST_SEASON_WEIGHT = 0.5
# A rate for each 36 minutes is pulled toward the league's by this many minutes, and the share of a
# player's shots that are threes by this many shots.
PRIOR_MINUTES = 300.0
PRIOR_SHOTS = 100.0
# The shares of the league's minutes that are a guard's and a big's. A lineup of two guards, two
# wings and a big has them.
GUARD_SHARE = 0.4
BIG_SHARE = 0.2
# How wide the change from one position to the next is, as a share of the wings' range of sizes.
BLEND = 0.25
POSITIONS = ("guard", "wing", "big")
# The position each letter of a listed position stands for.
LISTED = {"G": "guard", "F": "wing", "C": "big"}
# A rookie's age is counted from this many years in the curves of the draft slot, and a player whose
# birth date isn't on file is taken to be this old.
ROOKIE_AGE = 21.0
# The day of a season a player's age is taken on, as month and day of its second year. The season
# totals give a whole number of years.
AGE_DAY = (2, 1)
DAYS_IN_A_YEAR = 365.25
# A player's age is counted from this many years in the lines that carry a rate from one season to
# the next, and a player whose birth date isn't on file is taken to be this old.
PRIME_AGE = 27.0
# The share of last season's rate that is carried is held between these.
CARRIED_BETWEEN = (0.5, 1.5)
# The statistics a player's size is a prior for, as the design lists them.
SIZE_STATS = ("rebounds", "steals", "blocks")
# A player's height is counted in inches from this, and his weight in tens of pounds from this, in
# the curves of size. They are near the league's average, so a curve's level is an average player's.
USUAL_HEIGHT, USUAL_WEIGHT = 78.0, 215.0
# No size's multiple of the league's rate is below this. A curve bends, and the shortest players
# are few.
LEAST_BY_SIZE = 0.1


@dataclass(frozen=True)
class Position:
    """One player's position scores, which add to 1, and the minutes they were counted over."""

    guard: float
    wing: float
    big: float
    minutes: float

    @property
    def scores(self) -> tuple[float, float, float]:
        return (self.guard, self.wing, self.big)


# A player nothing is known of is counted as the league's minutes are shared.
NO_POSITION = Position(GUARD_SHARE, round(1 - GUARD_SHARE - BIG_SHARE, 6), BIG_SHARE, 0.0)


def overlap(one: Position, other: Position) -> float:
    """How far two players play the same positions, from 0 to 1: the scores they share."""
    return math.fsum(min(mine, his) for mine, his in zip(one.scores, other.scores, strict=True))


def _chance(odds: float) -> float:
    return 1 / (1 + math.exp(-max(min(odds, 30.0), -30.0)))


def positions(asked: Asked) -> dict[int, Position]:
    """Every player's position scores as of the latest Monday, by player. A player who hasn't
    played this season or last has none. Worked out once for each reader, or once a week where
    readers share fits."""
    season = asked.game.season

    def work() -> dict[int, Position]:
        # Each player's whole counts of the earlier seasons and of this one, the earlier counted
        # for less. The weighing is done here, where the order of the adding is fixed.
        weighed: dict[int, list[float]] = {}
        for player, of_this_season, *counts in asked.known.rows(
            queries.PLAYED_BY_PLAYER, [season, season - SEASONS + 1, season, refit_day(asked.cutoff)]
        ):
            weight = 1.0 if of_this_season else LAST_SEASON_WEIGHT
            mine = weighed.setdefault(player, [0.0] * len(counts))
            for place, count in enumerate(counts):
                mine[place] += weight * count
        rows: list[tuple[Any, ...]] = [
            (player, seconds / 60, *rest) for player, (seconds, *rest) in sorted(weighed.items())
        ]
        minutes = {player: float(played) for player, played, *_ in rows}
        league = math.fsum(minutes.values())
        if league <= 0:
            return {}
        # Each player's four rates, pulled toward the league's.
        shots, threes = math.fsum(row[2] for row in rows), math.fsum(row[3] for row in rows)
        of_league = [
            threes / shots if shots > 0 else 0.0,
            *(36 * math.fsum(row[place] for row in rows) / league for place in (4, 5, 6)),
        ]
        rates: dict[int, list[float]] = {}
        for player, played, fga, fg3a, *counts in rows:
            mine = [(fg3a + PRIOR_SHOTS * of_league[0]) / (fga + PRIOR_SHOTS)]
            for count, usual in zip(counts, of_league[1:], strict=True):
                mine.append((36 * count + PRIOR_MINUTES * usual) / (played + PRIOR_MINUTES))
            rates[player] = mine
        # How many spreads each is from the mean of the league's players, each counted by his minutes.
        sizes = dict.fromkeys(rates, 0.0)
        for place, sign in enumerate((-1.0, -1.0, 1.0, 1.0)):
            mean = math.fsum(minutes[player] * mine[place] for player, mine in rates.items()) / league
            squares = math.fsum(minutes[player] * (mine[place] - mean) ** 2 for player, mine in rates.items())
            spread = math.sqrt(squares / league)
            if spread > 0:
                for player, mine in rates.items():
                    sizes[player] += sign * (mine[place] - mean) / spread / 4
        # The sizes below which two fifths and four fifths of the league's minutes are played.
        lines: list[float] = []
        passed = 0.0
        marks = [GUARD_SHARE * league, (1 - BIG_SHARE) * league]
        for size, played in sorted((sizes[player], minutes[player]) for player in sizes):
            passed += played
            while len(lines) < len(marks) and passed >= marks[len(lines)] - 1e-9:
                lines.append(size)
        small, large = lines
        width = BLEND * (large - small)
        found = {}
        for player, size in sizes.items():
            if width <= 0:
                # Nothing tells the league's players apart, so each is counted as its minutes are.
                found[player] = Position(*NO_POSITION.scores, minutes[player])
                continue
            guard = round(_chance((small - size) / width), fits.DECIMALS)
            big = round(_chance((size - large) / width), fits.DECIMALS)
            found[player] = Position(guard, round(1 - guard - big, fits.DECIMALS) + 0.0, big, minutes[player])
        return found

    return asked.known.weekly(("position scores", season), work)


@feature("P3")
def position_scores(asked: Asked) -> Iterator[Value]:
    """Position scores: how far each player on the two rosters is a guard, a wing and a big.

    ``guard``, ``wing`` and ``big`` add to 1. They come from his rebounds, blocks, assists and
    threes over this season and last, as of the latest Monday, set against the league's players.
    The sample is the minutes they were counted over. Each is missing for a player who hasn't
    played in that time.
    """
    scores = positions(asked)
    for team_id, player_id in asked.known.rows(queries.ROSTERS_OF, [asked.game.game_id]):
        mine = scores.get(player_id)
        for name in POSITIONS:
            yield asked.value(
                name,
                None if mine is None else getattr(mine, name),
                team_id=team_id,
                player_id=player_id,
                sample=None if mine is None else round(mine.minutes, fits.DECIMALS),
            )


# The draft slot.


@dataclass(frozen=True)
class SlotCurve:
    """How a rookie's rate in one statistic has gone with his draft slot and age, as a multiple of
    the league's rate: ``level`` for the first pick at ``ROOKIE_AGE``, ``per_doubling`` more for each
    doubling of the overall pick, ``undrafted`` more than the level for a player nobody drafted, and
    ``per_year`` more for each year of age. ``seasons`` is the number of rookie seasons behind it."""

    level: float
    per_doubling: float
    undrafted: float
    per_year: float
    seasons: int

    def at(self, pick: int | None, age: float | None) -> float:
        """The multiple for a rookie taken with this overall pick, or undrafted with none, at this
        age. It is never below none."""
        slot = self.undrafted if pick is None else self.per_doubling * math.log2(pick)
        years = 0.0 if age is None else age - ROOKIE_AGE
        return max(self.level + slot + self.per_year * years, 0.0)


def drafted_at(pick: int | None) -> int | None:
    """A player's overall pick, or None for one nobody drafted. A pick from before the picks were
    numbered overall is on file as 0, and counts as none."""
    return pick if pick is not None and pick >= 1 else None


def age_in(birth_date: date | None, season: int) -> float | None:
    """A player's age in a season, in whole years, as the season totals count it: on ``AGE_DAY`` of
    the season's second year. None with no birth date."""
    if birth_date is None:
        return None
    month, day = AGE_DAY
    return float(season + 1 - birth_date.year - ((month, day) < (birth_date.month, birth_date.day)))


def _league_by_season(asked: Asked) -> dict[int, list[float]]:
    """The league's rate for each statistic, in the order of ``STATS``, in each season that was over
    before the latest Monday: every player's counts over every player's minutes. The totals are
    fractions, so they are added up here and not in the statement, in the order the rows come.

    Like the curves fitted against it, it reads the seasons over before the Monday and not those
    over at the cutoff, so that it is the same for every cutoff of the week it is kept for.
    """

    def work() -> dict[int, list[float]]:
        by_season: dict[int, list[list[float]]] = {}
        for season, *totals in asked.known.rows(queries.SEASON_TOTALS, [refit_day(asked.cutoff)]):
            columns = by_season.setdefault(season, [[] for _ in totals])
            for column, total in zip(columns, totals, strict=True):
                column.append(float(total))
        found = {}
        for season, (minutes, *counts) in by_season.items():
            played = math.fsum(minutes)
            if played:
                found[season] = [math.fsum(count) / played for count in counts]
        return found

    return asked.known.weekly(("league rates by season",), work)


def slot_curves(asked: Asked) -> tuple[SlotCurve, ...] | None:
    """The curve of each statistic, in the order of ``STATS``, fitted on every rookie season in the
    totals on file. None where there is no rookie season to fit on."""

    def work() -> tuple[SlotCurve, ...] | None:
        league = _league_by_season(asked)
        design: list[dict[fits.Column, float]] = []
        weights: list[float] = []
        multiples: tuple[list[float], ...] = tuple([] for _ in STATS)
        for season, pick, age, minutes, *counts in asked.known.rows(
            queries.ROOKIE_SEASONS, [refit_day(asked.cutoff)]
        ):
            rates = league.get(season)
            if rates is None or not all(rate > 0 for rate in rates):
                continue
            row: dict[fits.Column, float] = {
                ("level",): 1.0,
                ("age",): 0.0 if age is None else float(age) - ROOKIE_AGE,
            }
            if drafted_at(pick) is None:
                row[("undrafted",)] = 1.0
            else:
                row[("pick",)] = math.log2(pick)
            design.append(row)
            weights.append(float(minutes))
            for place, count in enumerate(counts):
                multiples[place].append(float(count) / float(minutes) / rates[place])
        if not design:
            return None
        found = []
        for outcomes in multiples:
            fitted = fits.ridge(design, outcomes, weights, {})
            found.append(
                SlotCurve(
                    level=fitted[("level",)],
                    per_doubling=fitted.get(("pick",), 0.0),
                    undrafted=fitted.get(("undrafted",), 0.0),
                    per_year=fitted[("age",)],
                    seasons=len(design),
                )
            )
        return tuple(found)

    return asked.known.weekly(("draft slot curves", asked.game.season), work)


@feature("P5")
def draft_slot(asked: Asked) -> Iterator[Value]:
    """The draft slot: where each player on the two rosters was drafted, and what a rookie drafted
    there has done.

    ``overall_pick`` is his pick, missing for a player nobody drafted, and ``undrafted`` is 1 for
    him and 0 for the rest. A player who isn't on file has neither.

    A player with no season's totals on file, a rookie, also has ``points_times_league`` and the same
    for rebounds, assists, threes, steals, blocks and turnovers: what rookies at his pick and age
    did for each minute, as a multiple of what the league did. They come from every rookie season
    on file that was over before this season began. The sample is the number of those seasons.
    """
    curves = slot_curves(asked)
    for team_id, player_id, pick, birth_date, has_played in asked.known.rows(
        queries.DRAFTS_OF_ROSTERS, [asked.game.game_id]
    ):
        drafted = drafted_at(pick)
        yield asked.value("overall_pick", drafted, team_id=team_id, player_id=player_id)
        yield asked.value("undrafted", 1.0 if drafted is None else 0.0, team_id=team_id, player_id=player_id)
        if has_played or curves is None:
            continue
        age = age_in(birth_date, asked.game.season)
        for stat, curve in zip(STATS, curves, strict=True):
            yield asked.value(
                times_league_of(stat),
                round(curve.at(drafted, age), fits.DECIMALS),
                team_id=team_id,
                player_id=player_id,
                sample=float(curve.seasons),
            )


# Size.


@dataclass(frozen=True)
class SizeCurve:
    """How a player's rate in one statistic has gone with his size, as a multiple of the league's
    rate: ``level`` for a player of ``USUAL_HEIGHT`` and ``USUAL_WEIGHT``, ``per_inch`` more for each
    inch of height above it and ``per_inch_squared`` more for the square of those inches, and
    ``per_ten_pounds`` more for each ten pounds. ``seasons`` is the number of players' seasons
    behind it."""

    level: float
    per_inch: float
    per_inch_squared: float
    per_ten_pounds: float
    seasons: int

    def at(self, height: float, weight: float) -> float:
        """The multiple for a player of this height in inches and weight in pounds. It is never
        below ``LEAST_BY_SIZE``."""
        inches, tens = height - USUAL_HEIGHT, (weight - USUAL_WEIGHT) / 10
        curve = (
            self.level
            + self.per_inch * inches
            + self.per_inch_squared * inches**2
            + self.per_ten_pounds * tens
        )
        return max(curve, LEAST_BY_SIZE)


def size_curves(asked: Asked) -> tuple[SizeCurve, ...] | None:
    """The curve of each of ``SIZE_STATS``, in their order, fitted on every season's totals on file
    of a player whose size is. None where there is none to fit on."""
    places = [STATS.index(stat) for stat in SIZE_STATS]

    def work() -> tuple[SizeCurve, ...] | None:
        league = _league_by_season(asked)
        design: list[dict[fits.Column, float]] = []
        weights: list[float] = []
        multiples: tuple[list[float], ...] = tuple([] for _ in SIZE_STATS)
        for season, height, weight, minutes, *counts in asked.known.rows(
            queries.SEASONS_BY_SIZE, [refit_day(asked.cutoff)]
        ):
            rates = league.get(season)
            if rates is None or not all(rates[place] > 0 for place in places):
                continue
            inches = float(height) - USUAL_HEIGHT
            design.append(
                {
                    ("level",): 1.0,
                    ("inch",): inches,
                    ("inch squared",): inches**2,
                    ("ten pounds",): (float(weight) - USUAL_WEIGHT) / 10,
                }
            )
            weights.append(float(minutes))
            for found, place in zip(multiples, places, strict=True):
                found.append(float(counts[place]) / float(minutes) / rates[place])
        if not design:
            return None
        curves = []
        for outcomes in multiples:
            fitted = fits.ridge(design, outcomes, weights, {})
            curves.append(
                SizeCurve(
                    level=fitted[("level",)],
                    per_inch=fitted[("inch",)],
                    per_inch_squared=fitted[("inch squared",)],
                    per_ten_pounds=fitted[("ten pounds",)],
                    seasons=len(design),
                )
            )
        return tuple(curves)

    return asked.known.weekly(("size curves", asked.game.season), work)


@feature("P2")
def size(asked: Asked) -> Iterator[Value]:
    """Size: how big each player on the two rosters is, and what players of his size have done.

    ``height_in``, ``weight_lb`` and ``wingspan_in`` are as they are on file, the wingspan only for
    a player the draft combine measured. A player who isn't on file has none of them.

    A player whose height and weight are on file also has ``rebounds_times_league``, and the same
    for steals and blocks: what players of his height and weight did for each minute, as a multiple
    of what the league did. They come from every season's totals on file that was over before this
    season began. The sample is the number of players' seasons behind them.
    """
    curves = size_curves(asked)
    for team_id, player_id, height, weight, wingspan in asked.known.rows(
        queries.SIZES_OF_ROSTERS, [asked.game.game_id]
    ):
        for name, number in (("height_in", height), ("weight_lb", weight), ("wingspan_in", wingspan)):
            yield asked.value(
                name, None if number is None else float(number), team_id=team_id, player_id=player_id
            )
        if curves is None or height is None or weight is None:
            continue
        for stat, curve in zip(SIZE_STATS, curves, strict=True):
            yield asked.value(
                times_league_of(stat),
                round(curve.at(float(height), float(weight)), fits.DECIMALS),
                team_id=team_id,
                player_id=player_id,
                sample=float(curve.seasons),
            )


# Age and experience.


@dataclass(frozen=True)
class AgeLine:
    """How a player's rate in one statistic has gone from one season to the next, as multiples of
    the league's rate: the later season's is ``level`` plus the earlier season's times ``carried``,
    which is ``at_prime`` for a player of ``PRIME_AGE``, ``per_year`` more for each year above it,
    and ``second_year`` more where the earlier season was his first. ``pairs`` is the number of
    pairs of seasons behind it."""

    level: float
    at_prime: float
    per_year: float
    second_year: float
    pairs: int

    def carried(self, age: float | None, second: bool) -> float:
        """The share of his rate last season that a player of this age carries, held between
        ``CARRIED_BETWEEN``. With no age he is taken to be ``PRIME_AGE``."""
        years = 0.0 if age is None else age - PRIME_AGE
        share = self.at_prime + self.per_year * years + (self.second_year if second else 0.0)
        low, high = CARRIED_BETWEEN
        return min(max(share, low), high)


def age_lines(asked: Asked) -> tuple[AgeLine, ...] | None:
    """The line of each statistic, in the order of ``STATS``, fitted on every pair of seasons on
    file that a player played one after the other. None where there is no pair to fit on."""

    def work() -> tuple[AgeLine, ...] | None:
        league = _league_by_season(asked)
        many = len(STATS)
        designs: tuple[list[dict[fits.Column, float]], ...] = tuple([] for _ in STATS)
        outcomes: tuple[list[float], ...] = tuple([] for _ in STATS)
        weights: list[float] = []
        for season, age, second, *totals in asked.known.rows(queries.SEASON_PAIRS, [refit_day(asked.cutoff)]):
            before, after = league.get(season - 1), league.get(season)
            if before is None or after is None or not all(rate > 0 for rate in (*before, *after)):
                continue
            minutes_before, counts_before = float(totals[0]), totals[1 : 1 + many]
            minutes_after, counts_after = float(totals[1 + many]), totals[2 + many :]
            years = 0.0 if age is None else float(age) - PRIME_AGE
            # A pair says as much as its thinner season does.
            weights.append(2 * minutes_before * minutes_after / (minutes_before + minutes_after))
            for place in range(many):
                earlier = float(counts_before[place]) / minutes_before / before[place]
                row: dict[fits.Column, float] = {
                    ("level",): 1.0,
                    ("carried",): earlier,
                    ("year",): earlier * years,
                }
                if second:
                    row[("second",)] = earlier
                designs[place].append(row)
                outcomes[place].append(float(counts_after[place]) / minutes_after / after[place])
        if not weights:
            return None
        found = []
        for design, outcome in zip(designs, outcomes, strict=True):
            fitted = fits.ridge(design, outcome, weights, {})
            found.append(
                AgeLine(
                    level=fitted[("level",)],
                    at_prime=fitted[("carried",)],
                    per_year=fitted[("year",)],
                    second_year=fitted.get(("second",), 0.0),
                    pairs=len(weights),
                )
            )
        return tuple(found)

    return asked.known.weekly(("age lines", asked.game.season), work)


@feature("P1")
def age_and_experience(asked: Asked) -> Iterator[Value | Given]:
    """Age and experience: how old each player on the two rosters is, how many seasons he has
    behind him, and how much of last season's rates a player like him carries into this one.

    ``age`` is his age on the day of the game, in years, missing where his birth date isn't on file,
    and ``seasons`` the number of seasons' totals on file of his. A player who isn't on file has
    neither.

    Each also has ``points_carried``, and the same for the other six statistics: the share of his
    rate last season, as a multiple of the league's, that players of his age have carried into the
    next season, with more for one whose last season was his first. With them is the table
    ``AgeLevels``, the league's: the level of each statistic, which is what every player's rate
    starts from before his own is added. A player's rate this season is expected to be the league's
    rate times the level, plus his rate last season times the share. They come from every pair of
    seasons on file that was over before this season began. The sample is the number of those pairs.
    """
    lines = age_lines(asked)
    if lines is not None:
        yield asked.table(
            AgeLevels(
                {
                    stat: Level(round(line.level, fits.DECIMALS), line.pairs)
                    for stat, line in zip(STATS, lines, strict=True)
                }
            )
        )
    for team_id, player_id, birth_date, seasons, second in asked.known.rows(
        queries.AGES_OF_ROSTERS, [asked.game.game_id]
    ):
        on_the_day = (
            None
            if birth_date is None
            else round((asked.game.game_date - birth_date).days / DAYS_IN_A_YEAR, fits.DECIMALS)
        )
        yield asked.value("age", on_the_day, team_id=team_id, player_id=player_id)
        yield asked.value("seasons", float(seasons), team_id=team_id, player_id=player_id)
        if lines is None:
            continue
        age = age_in(birth_date, asked.game.season)
        for stat, line in zip(STATS, lines, strict=True):
            yield asked.value(
                carried_of(stat),
                round(line.carried(age, bool(second)), fits.DECIMALS),
                team_id=team_id,
                player_id=player_id,
                sample=float(line.pairs),
            )


# The role cluster.


def listed_scores(position: str | None) -> tuple[float, float, float] | None:
    """How far a listed position is a guard's, a wing's and a big's: each of its letters an equal
    part, so "G-F" is half a guard's and half a wing's. None where it has no letter that is known."""
    letters = [LISTED[letter] for letter in (position or "").upper() if letter in LISTED]
    if not letters:
        return None
    return tuple(letters.count(name) / len(letters) for name in POSITIONS)  # type: ignore[return-value]


def role_multiples(
    scores: Mapping[int, Position], totals: Sequence[Sequence[float]]
) -> tuple[tuple[float, ...], ...] | None:
    """Each role's rate in each of ``STATS`` as a multiple of the league's, for the roles in the
    order of ``POSITIONS``.

    ``totals`` has a row for each player: the player, his minutes and his counts. Each counts
    toward a role by his score for it, and one with no scores is left out of the roles and the
    league both. A role nobody belongs to, and a statistic the league has none of, are at the
    league's rate. None where no player with scores has played.
    """
    many = len(STATS)
    minutes = [0.0] * len(POSITIONS)
    counts = [[0.0] * many for _ in POSITIONS]
    for player, played, *did in totals:
        mine = scores.get(int(player))
        if mine is None:
            continue
        for role, score in enumerate(mine.scores):
            minutes[role] += score * float(played)
            for place in range(many):
                counts[role][place] += score * float(did[place])
    league_minutes = math.fsum(minutes)
    if league_minutes <= 0:
        return None
    league = [math.fsum(counts[role][place] for role in range(len(POSITIONS))) for place in range(many)]
    return tuple(
        tuple(
            counts[role][place] / minutes[role] / (league[place] / league_minutes)
            if minutes[role] > 0 and league[place] > 0
            else 1.0
            for place in range(many)
        )
        for role in range(len(POSITIONS))
    )


def role_shares(mine: Position | None, listed: tuple[float, float, float] | None) -> tuple[float, ...] | None:
    """How far a player belongs to each role: his position scores counted by his minutes, and his
    listed position by ``PRIOR_MINUTES``. One of the two alone is taken as it is, and with neither
    there is None."""
    if mine is None:
        return listed
    if listed is None:
        return mine.scores
    weight = mine.minutes / (mine.minutes + PRIOR_MINUTES)
    return tuple(weight * own + (1 - weight) * told for own, told in zip(mine.scores, listed, strict=True))


def _role_multiples(asked: Asked) -> tuple[tuple[float, ...], ...] | None:
    season = asked.game.season

    def work() -> tuple[tuple[float, ...], ...] | None:
        rows = asked.known.rows(
            queries.BOX_TOTALS_BY_PLAYER, [season - SEASONS + 1, season, refit_day(asked.cutoff)]
        )
        return role_multiples(positions(asked), rows)

    return asked.known.weekly(("role multiples", season), work)


@feature("P4")
def role_cluster(asked: Asked) -> Iterator[Value]:
    """The role cluster: the group of similar players each player on the two rosters belongs to, and
    what that group does.

    The roles are the guards, the wings and the bigs. ``guard_share``, ``wing_share`` and
    ``big_share`` say how far he belongs to each and add to 1: his position scores (P3) where he
    has played, his listed position where he hasn't, and with few minutes some of each. The sample
    is the minutes his scores were counted over. A player with neither has no value.

    ``points_times_league``, and the same for the other six statistics, is what the players of his
    roles do for each minute, as a multiple of what the league does: each role's rate over this
    season and last, as of the latest Monday, counted by how far he belongs to it.
    """
    scores, multiples = positions(asked), _role_multiples(asked)
    for team_id, player_id, position in asked.known.rows(
        queries.LISTED_POSITIONS_OF_ROSTERS, [asked.game.game_id]
    ):
        mine = scores.get(player_id)
        shares = role_shares(mine, listed_scores(position))
        if shares is None:
            continue
        behind = 0.0 if mine is None else round(mine.minutes, fits.DECIMALS)
        for name, share in zip(POSITIONS, shares, strict=True):
            yield asked.value(
                f"{name}_share",
                round(share, fits.DECIMALS),
                team_id=team_id,
                player_id=player_id,
                sample=behind,
            )
        if multiples is None:
            continue
        for place, stat in enumerate(STATS):
            mixed = math.fsum(share * role[place] for share, role in zip(shares, multiples, strict=True))
            yield asked.value(
                times_league_of(stat),
                round(mixed, fits.DECIMALS),
                team_id=team_id,
                player_id=player_id,
                sample=behind,
            )
