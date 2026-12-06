"""Group P of the catalog: the player profile. Descriptive features that build priors.

The design is in the Features tab, under "P. Player profile". The choices it left open for the
position scores are in docs/decisions/2026-12-06-minutes.md.

Built so far: P3, position scores, which is part of step 1.3c. The minutes features in
``swish.features.minutes`` take the same scores for the prior of a shift and for a team's minutes by
position.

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
"""

import math
from collections.abc import Iterator
from dataclasses import dataclass

from swish.features import fits, queries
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
