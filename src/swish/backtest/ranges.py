"""The baseline's ranges as projectors, and how often a range held what happened.

- ``range_ends``: the two ends of the 50 percent range and of the 80 percent range of each rostered
  player's minutes and of each statistic of his line, each end as a projector of its own, since a
  walk sets one number against each result.
- ``held``: how much of one result fell in a range, below it and above it.
- ``coverage``: those three as shares of some results.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from swish.backtest.scoring import Scored
from swish.backtest.walk import MINUTES, PLAYER_TARGETS, Projection, Projector
from swish.features import Game, Registry, context_from
from swish.features.known import Known
from swish.models import PlayerRanges, player_ranges
from swish.models.ranges import RANGES


def end_names() -> tuple[str, ...]:
    """The ends ``range_ends`` gives, in its order: the low and the high end of each of ``RANGES``."""
    return tuple(f"{side}_{round(share * 100)}" for share in RANGES for side in ("low", "high"))


def range_ends(registry: Registry) -> list[Projector]:
    """The baseline's ranges under one registry: a projector for each of ``end_names``, which gives
    that end of the range of each rostered player's minutes and of each statistic the context has
    what it takes for. The four share one reading of each date's games."""
    read: dict[int, dict[str, list[PlayerRanges]]] = {}

    def ranges_of(known: Known, games: Sequence[Game]) -> dict[str, list[PlayerRanges]]:
        if id(known) not in read:
            read.clear()
            read[id(known)] = {
                game.game_id: player_ranges(context_from(known, registry, game.game_id)) for game in games
            }
        return read[id(known)]

    def end(share: float, side: int) -> Projector:
        def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
            for game_id, players in ranges_of(known, games).items():
                for player in players:
                    for target in PLAYER_TARGETS:
                        ends = player.middle(target, share)
                        if ends is not None:
                            yield Projection(game_id, target, ends[side], player.player_id)

        return project

    return [end(share, side) for share in RANGES for side in (0, 1)]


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
