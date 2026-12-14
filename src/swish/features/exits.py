"""B14 of the catalog at stage 2: early exits, how often a player leaves a game for good, through
injury, ejection or his coach's call, before the game was ever decided.

The design is in the Minutes and rotation tab, under "Part 5: game events": "Early exit. A small
chance each minute of injury or ejection. The player leaves for good." The Features tab has B14 as
a league rate per minute, a candidate "kept only if range coverage improves". What was chosen is in
docs/decisions/2026-12-13-fatigue-and-early-exits.md.

**What counts as an exit.** The play-by-play says nothing of an injury, and an ejection doesn't say
whether it cost the player any time. So an exit is read off the minutes: a player whose last spell
of a game ended before the fourth quarter, with the game within ``WITHIN`` points as he left, and
who played under ``SHARE`` of his usual minutes, without fouling out. His usual minutes are the
average of his last ``USUAL_GAMES`` games he played in, and only a player with ``LEAST_USUAL``
seconds or more over ``LEAST_GAMES`` games or more is counted, as one who plays a short night by his
coach's plan can't be told from one who left.

**The rate** is the exits of the league's games of this season and last before the latest Monday,
over the minutes the players counted played in their first three quarters, where an exit can be
seen. The simulator applies it in every minute a player is on the floor.
"""

from collections import defaultdict, deque
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from swish.features import fits, queries
from swish.features.arithmetic import REGULATION_SECONDS
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day

# The rate reads this season's games and last season's.
SEASONS = 2
# A player's usual minutes are his average over his last this many games he played in, and he is
# counted only with this many behind it and this many seconds a game or more.
USUAL_GAMES = 10
LEAST_GAMES = 5
LEAST_USUAL = 15 * 60
# An exit: the last spell ended before the fourth quarter, with the game within this many points,
# and the player played under this share of his usual minutes. The sixth foul is the loop's own.
BEFORE = 3 * 12 * 60
WITHIN = 15
SHARE = 0.5
FOULED_OUT = 6

__all__ = ["Exits", "count_exits", "early_exit"]


@dataclass(frozen=True)
class Exits:
    """What the league's games give: how many exits, and the minutes they were counted over."""

    exits: int
    minutes: float


def _last_spells(
    stints: Sequence[tuple[Any, ...]],
) -> dict[tuple[str, int], tuple[float, float, int]]:
    """For each player of each game of ``EVERY_STINT``'s rows: when his last stint ended, his seconds
    before the fourth quarter, and the margin as he left, either way: the margin as the next stint
    started, or where none started the moment his ended, the margin his own ended at."""
    found: dict[tuple[str, int], tuple[float, float, int]] = {}
    starts: dict[str, dict[float, int]] = defaultdict(dict)
    for row in stints:
        starts[row[0]][float(row[2])] = abs(int(row[3] or 0))
    for row in stints:
        game_id, start, end = row[0], float(row[2]), float(row[10])
        early = max(0.0, min(end, BEFORE) - start)
        ended_at = abs(int(row[3] or 0) + int(row[7] or 0) - int(row[9] or 0))
        for player_id in (*row[4], *row[5]):
            last, before, margin = found.get((game_id, int(player_id)), (0.0, 0.0, 0))
            if end >= last:
                last, margin = end, ended_at
            found[game_id, int(player_id)] = (last, before + early, margin)
    return {
        key: (last, before, starts[key[0]].get(last, margin)) for key, (last, before, margin) in found.items()
    }


def count_exits(lines: Sequence[tuple[Any, ...]], stints: Sequence[tuple[Any, ...]]) -> Exits:
    """The exits of the league's games and the minutes they were counted over, from ``EXIT_LINES``
    and ``EVERY_STINT``, both in the order the games were played."""
    spells = _last_spells(stints)
    usual: defaultdict[int, deque[float]] = defaultdict(lambda: deque(maxlen=USUAL_GAMES))
    exits, seconds = 0, 0.0
    for game_id, player_id, played, fouls in lines:
        before = usual[int(player_id)]
        spell = spells.get((game_id, int(player_id)))
        if spell is not None and len(before) >= LEAST_GAMES:
            average = sum(before) / len(before)
            if average >= LEAST_USUAL:
                last, early, margin = spell
                seconds += early
                exits += (
                    last <= BEFORE
                    and margin < WITHIN
                    and float(played) < SHARE * average
                    and int(fouls or 0) < FOULED_OUT
                )
        before.append(float(played))
    return Exits(exits, seconds / 60)


def _fit(asked: Asked) -> Exits:
    season = asked.game.season
    parameters = [season - SEASONS + 1, season, refit_day(asked.cutoff)]
    lines = asked.known.rows(queries.EXIT_LINES, parameters)
    stints = asked.known.rows(queries.EVERY_STINT, [*parameters, REGULATION_SECONDS])
    return count_exits(lines, stints)


@feature("B14")
def early_exit(asked: Asked) -> Iterator[Value]:
    """Early exit (B14): the league's chance each minute on the floor that a player leaves the game
    for good.

    The game has ``per_minute``, the exits of the league's games of this season and last before the
    latest Monday over the minutes they were counted over, as the module's docstring says, with
    those minutes as its sample, and ``exits``, how many there were. Both are missing before the
    league has a minute counted.
    """
    counted = fits.fitted_once(asked, _fit)
    if counted.minutes <= 0:
        return
    yield asked.value(
        "per_minute", round(counted.exits / counted.minutes, 8), sample=round(counted.minutes, fits.DECIMALS)
    )
    yield asked.value("exits", counted.exits)
