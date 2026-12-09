"""Group P of the catalog: the player profile. Descriptive features that build priors.

The design is in the Features tab, under "P. Player profile". The choices it left open for the
position scores are in docs/decisions/2026-12-06-minutes.md.

Built so far: P3, position scores, which is part of step 1.3c, and P5, the draft slot, which is
the first part of step 1.5b. The minutes features in ``swish.features.minutes`` take the position
scores for the prior of a shift and for a team's minutes by position. Per-minute box rates (C12) take
the draft slot's rates as the prior of a player with no season behind him. The choices the design
left open for the draft slot are in docs/decisions/2026-12-09-the-draft-slot.md.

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
"""

import math
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date

from swish.features import fits, queries
from swish.features.box_rates import STATS, times_league_of
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day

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
# A rookie's age is counted from this many years in the curves of the draft slot, and a player whose
# birth date isn't on file is taken to be this old.
ROOKIE_AGE = 21.0
# The day of a season a player's age is taken on, as month and day of its second year. The season
# totals give a whole number of years.
AGE_DAY = (2, 1)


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
        rows = asked.known.rows(
            queries.PLAYED_BY_PLAYER,
            [season, LAST_SEASON_WEIGHT, season - SEASONS + 1, season, refit_day(asked.cutoff)],
        )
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


def slot_curves(asked: Asked) -> tuple[SlotCurve, ...] | None:
    """The curve of each statistic, in the order of ``STATS``, fitted on every rookie season in the
    totals on file. None where there is no rookie season to fit on."""

    def work() -> tuple[SlotCurve, ...] | None:
        league = {
            season: [float(count) / float(minutes) for count in counts]
            for season, minutes, *counts in asked.known.rows(queries.SEASON_TOTALS)
            if minutes
        }
        design: list[dict[fits.Column, float]] = []
        weights: list[float] = []
        multiples: tuple[list[float], ...] = tuple([] for _ in STATS)
        for season, pick, age, minutes, *counts in asked.known.rows(queries.ROOKIE_SEASONS):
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
