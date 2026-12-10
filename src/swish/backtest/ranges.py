"""The baseline's ranges as projectors, and how often a range held what happened.

- ``range_ends``: the two ends of the 50 percent range and of the 80 percent range of each rostered
  player's minutes and of each statistic of his line, each end as a projector of its own, since a
  walk sets one number against each result.
- ``ends_and_parts``: those four with what each statistic's range was made of, each as a projector
  too: the count expected, and each number of the model's ``Made``, the player's rate and the
  league's spread and growth of the count among them.
- ``held``: how much of one result fell in a range, below it and above it.
- ``coverage``: those three as shares of some results.
- ``ends_given_minutes``: the ends each count's ranges would have had if the minutes the player went
  on to play had been known, which leaves the spread of the count alone.
- ``thirds``: the players of one statistic split in three by how many the baseline expected.
"""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

import duckdb

from swish.backtest.scoring import Scored
from swish.backtest.walk import MINUTES, PLAYER_TARGETS, Projection, Projector, Walked, results
from swish.features import Game, Registry, context_from
from swish.features.known import Known
from swish.models import Made, PlayerRanges, player_ranges
from swish.models.ranges import RANGES, middle

# What ``ends_and_parts`` gives of each statistic besides the ends, in its order: the count
# expected, and then what its chances were made of.
PARTS = ("expected", *Made.NAMES)


def end_names() -> tuple[str, ...]:
    """The ends ``range_ends`` gives, in its order: the low and the high end of each of ``RANGES``."""
    return tuple(f"{side}_{round(share * 100)}" for share in RANGES for side in ("low", "high"))


def range_ends(registry: Registry) -> list[Projector]:
    """The baseline's ranges under one registry: a projector for each of ``end_names``, which gives
    that end of the range of each rostered player's minutes and of each statistic the context has
    what it takes for. The four share one reading of each date's games."""
    return ends_and_parts(registry)[0]


def ends_and_parts(registry: Registry) -> tuple[list[Projector], list[Projector]]:
    """``range_ends``, and with them a projector for each of ``PARTS``: for each statistic a player
    has a range for, the count the baseline expects of him, and then each number its chances were
    made of. All share one reading of each date's games."""

    def ranges_of(known: Known, games: Sequence[Game]) -> dict[str, list[PlayerRanges]]:
        # Kept by the reader itself, so the ranges are of this reader's cutoff and are dropped
        # when it closes.
        ids = tuple(game.game_id for game in games)
        return known.once(
            ("backtest ranges", registry.feature_set_id, ids),
            lambda: {game_id: player_ranges(context_from(known, registry, game_id)) for game_id in ids},
        )

    def end(share: float, side: int) -> Projector:
        def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
            for game_id, players in ranges_of(known, games).items():
                for player in players:
                    for target in PLAYER_TARGETS:
                        ends = player.middle(target, share)
                        if ends is not None:
                            yield Projection(game_id, target, ends[side], player.player_id)

        return project

    def part(place: int | None) -> Projector:
        """The count expected, with no place, or the part of a statistic at one place."""

        def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
            for game_id, players in ranges_of(known, games).items():
                for player in players:
                    for stat, made in player.parts.items():
                        number = player.minutes * made.rate if place is None else made.numbers()[place]
                        yield Projection(game_id, stat, number, player.player_id)

        return project

    parts = [part(None), *(part(place) for place in range(len(Made.NAMES)))]
    return [end(share, side) for share in RANGES for side in (0, 1)], parts


def held(low: float, high: float, actual: float, *, whole: bool) -> tuple[float, float, float]:
    """How much of one result fell inside a range, below it and above it. The three add to 1.

    A count is a whole number and a range's ends fall between them, so a count is taken as spread
    evenly from half below it to half above, as the range was made: a count of 2 against a range
    from 1.75 up is three quarters inside. Minutes are inside or not.
    """
    if not whole:
        return (float(low <= actual <= high), float(actual < low), float(actual > high))
    below = min(max(low - (actual - 0.5), 0.0), 1.0)
    above = min(max((actual + 0.5) - high, 0.0), 1.0)
    return (max(1.0 - below - above, 0.0), below, above)


@dataclass(frozen=True)
class Coverage:
    """How often a range held what happened: the results it was set against, and the share of them
    inside it, below it and above it."""

    rows: int
    inside: float
    below: float
    above: float


def coverage(lows: Sequence[Scored], highs: Sequence[Scored], target: str) -> Coverage | None:
    """How often the range between two walks' projections of one target held what happened, on the
    results both gave an end for. None where there is none."""
    top = {row.subject: row.projected for row in highs}
    found = [
        held(row.projected, top[row.subject], row.actual, whole=target != MINUTES)
        for row in lows
        if row.subject in top
    ]
    if not found:
        return None
    inside, below, above = (sum(part) / len(found) for part in zip(*found, strict=True))
    return Coverage(len(found), inside, below, above)


Played = Mapping[tuple[str, int | None], float]


def minutes_played(
    db: duckdb.DuckDBPyConnection, walks: Iterable[Walked]
) -> dict[tuple[str, int | None], float]:
    """The minutes each player played in the games of some walks' rows, by game and player, read
    from the box scores as a walk reads them. A walk's own rows of the minutes have only the players
    it gave minutes for, and a registry with no range of minutes gives none."""
    game_ids = sorted({row.game_id for walked in walks for row in walked.rows})
    happened = results(db, game_ids, [MINUTES])
    return {(game_id, player_id): minutes for (game_id, _, player_id), (_, minutes) in happened.items()}


def ends_given_minutes(made: Sequence[Sequence[Scored]], played: Played) -> list[list[Scored]]:
    """The ends of one statistic's ranges, in the order of ``end_names``, as they would have been had
    the minutes each player went on to play been known: the middle of the chances of his count at
    those minutes, as the model makes them.

    ``made`` is the walks' rows of each number the statistic's chances were made of, in the order
    of the model's ``Made.NAMES``, and ``played`` the minutes each player played by game and
    player, as ``minutes_played`` gives them. A player lacking any of them is left out.
    """
    first, *rest = made
    others = [{row.subject: row.projected for row in rows} for rows in rest]
    ends: list[list[Scored]] = [[] for _ in end_names()]
    for row in first:
        his = played.get((row.game_id, row.player_id))
        if his is None or any(row.subject not in other for other in others):
            continue
        numbers = [row.projected, *(other[row.subject] for other in others)]
        chances = Made.of(numbers).chances((his,))
        found = [end for share in RANGES for end in middle(chances, share)]
        for place, end in enumerate(found):
            ends[place].append(replace(row, projected=end))
    return ends


def thirds(expected: Sequence[Scored]) -> list[set[tuple[str, int | None]]]:
    """The games and players of one statistic's rows in three parts of the same size, by how many
    the baseline expected: the lowest third, the middle and the highest. Players expected the same
    are kept in the order of game and player."""
    ordered = sorted(expected, key=lambda row: (row.projected, row.game_id, row.player_id or 0))
    cuts = [round(len(ordered) * part / 3) for part in range(4)]
    return [{(row.game_id, row.player_id) for row in ordered[first:last]} for first, last in pairwise(cuts)]
