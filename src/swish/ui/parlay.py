"""The chance that several bets all win, counted from the simulated games.

The design is in the UI tab, under "Parlay view". This is the only place where the UI works out a
probability, since the combinations can't be stored ahead of time. What was chosen is in
docs/decisions/2026-12-30-the-parlay-page.md.

A leg is settled in every simulated game of its game's run as the pricer settles it
(``swish.pricer.settle``), and tests/ui/test_parlay.py holds the two together:

- The legs of one game are counted game by game, so legs that tend to win together are handled.
- Different games are simulated separately, so their chances are multiplied.
- A leg on a player is over the games he takes the floor in, as a prop is void where he doesn't. The legs
  of a game are therefore counted over the games in which all of them stand. For one leg that is the
  pricer's own chance.
- A push takes its leg out and leaves the others, which the fair price allows for (``_break_even``).

There is nothing here but numpy, and no page: a page gives the legs and shows what comes back.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import numpy as np

from swish.simulator.files import PLAYERS_FILE
from swish.ui import queries
from swish.ui.queries import ParlaySide
from swish.ui.sim_charts import read_game_distribution, read_rows, run_file, statistic

# How a leg ends in one simulated game. It is void where its player never takes the floor.
WIN, PUSH, LOSS, VOID = 1, 0, -1, -2
# A combination that wins in fewer simulated games than this is shown with a warning.
SMALL_COUNT = 30
# How many legs one parlay takes.
MOST_LEGS = 12
# Which way each side wins, on the number its market settles on: above the line or below it.
WAYS = {"home": 1, "away": -1, "over": 1, "under": -1, "yes": 1, "no": -1}
# The line of a market that has none.
_NO_LINE = {"moneyline": 0.0, "player_yes_no": 0.5}
# The five counts a double-double and a triple-double are made of, what each has to reach, and how many.
CATEGORIES: tuple[tuple[str, ...], ...] = (("points",), ("oreb", "dreb"), ("ast",), ("stl",), ("blk",))
DOUBLE = 10
MILESTONES = {"double_double": 2, "triple_double": 3}


@dataclass(frozen=True)
class SimulatedGames:
    """What the legs of one game are settled on: the home team's margin and both teams' points in every
    simulated game, and each named player's line in those he took the floor in."""

    margin: np.ndarray
    total: np.ndarray
    lines: Mapping[int, Mapping[str, np.ndarray]]

    @property
    def games(self) -> int:
        return len(self.margin)


@dataclass(frozen=True)
class Count:
    """Some legs of one game, counted together."""

    # The simulated games in which every one of the legs stands, and those left out because one is void.
    games: int
    void: int
    # The games in which they all win.
    wins: int
    # The games in which none loses and at least one pushes.
    pushes: int
    # The decimal price at which they break even together, a push taking its leg out. None where they never
    # all win, and where what the pushes pay is the stake or more, which leaves no price to break even at.
    fair_decimal: float | None

    @property
    def chance(self) -> float:
        """The share of the games in which they all win."""
        return self.wins / self.games

    @property
    def push(self) -> float:
        return self.pushes / self.games

    @property
    def sampling_error(self) -> float:
        """The binomial standard error of the chance."""
        return math.sqrt(self.chance * (1 - self.chance) / self.games)

    @property
    def is_small(self) -> bool:
        return self.wins < SMALL_COUNT


@dataclass(frozen=True)
class GameLegs:
    """The legs of one game: each by itself in the order given, and all of them together. One is None
    where the run has nothing to count it on, and ``together`` where the legs can't be counted together."""

    alone: tuple[Count | None, ...]
    together: Count | None
    # Whether the run's files are gone.
    is_dropped: bool = False

    @property
    def apart(self) -> float | None:
        """The product of the single chances: what the chance would be if no leg told of another."""
        chances = [one.chance for one in self.alone if one is not None]
        return math.prod(chances) if len(chances) == len(self.alone) else None


def _error(chances: Sequence[float], games: Sequence[int]) -> float:
    """The standard error of a product of chances, each counted over some games of its own."""
    squares = [chance**2 for chance in chances]
    errors = [chance * (1 - chance) / count for chance, count in zip(chances, games, strict=True)]
    both = math.prod(square + error for square, error in zip(squares, errors, strict=True))
    return math.sqrt(max(both - math.prod(squares), 0.0))


@dataclass(frozen=True)
class Parlay:
    """Every leg of every game together."""

    # Each game's legs counted together, and the product of each game's single chances.
    games: tuple[Count, ...]
    aparts: tuple[float, ...]

    @property
    def apart(self) -> float:
        """The product of all the single chances."""
        return math.prod(self.aparts)

    @property
    def chance(self) -> float:
        """The chance that every leg wins: each game's own, multiplied."""
        return math.prod(one.chance for one in self.games)

    @property
    def sampling_error(self) -> float:
        """The standard error of the chance."""
        return _error([one.chance for one in self.games], [one.games for one in self.games])

    @property
    def fair_decimal(self) -> float | None:
        """The decimal price at which the parlay breaks even. None where the legs of a game have none."""
        found = [one.fair_decimal for one in self.games if one.fair_decimal is not None]
        return math.prod(found) if len(found) == len(self.games) else None

    @property
    def lift(self) -> float | None:
        """How many times as likely the legs are to win together as the single chances alone would say."""
        return self.chance / self.apart if self.apart else None

    @property
    def is_linked(self) -> bool:
        """Whether that is further from one than the games counted would leave by chance: two sampling
        errors, of the count itself or of the one independent legs would have, which has some where the
        legs never win at all."""
        if_apart = _error(self.aparts, [one.games for one in self.games])
        return abs(self.chance - self.apart) > 2 * max(self.sampling_error, if_apart)

    @property
    def is_small(self) -> bool:
        """Whether the legs of some game win together in too few simulated games to rest much on."""
        return any(one.is_small for one in self.games)


# Settling a leg.


def read_games(sims_folder: str | Path | None, player_ids: Sequence[int] = ()) -> SimulatedGames | None:
    """A run's simulated games, with the lines of some players, or None where its files are gone."""
    scores, players = read_game_distribution(sims_folder), run_file(sims_folder, PLAYERS_FILE)
    if scores is None or players is None:
        return None
    lines = {one: read_rows(queries.SIMULATED_LINES, players, one) for one in player_ids}
    return SimulatedGames(*scores, lines)


def _reached(lines: Mapping[str, np.ndarray], stat_name: str) -> np.ndarray | None:
    """Whether a player has a double-double or a triple-double in each game he took the floor in. None for
    a run that has no such counts, or draws them apart, as the baseline does."""
    if not all(name in lines for names in CATEGORIES for name in names):
        return None
    counts = [np.sum([lines[name].astype(np.int64) for name in names], axis=0) for names in CATEGORIES]
    enough: np.ndarray = np.sum([count >= DOUBLE for count in counts], axis=0) >= MILESTONES[stat_name]
    return enough


def _number(games: SimulatedGames, leg: ParlaySide) -> tuple[np.ndarray, np.ndarray] | None:
    """The number a leg is settled on in every simulated game, and the games it stands in."""
    if leg.player_id is None:
        found = {"margin": games.margin, "total_points": games.total}.get(leg.stat_name)
        return None if found is None else (found.astype(float), np.ones(games.games, dtype=bool))
    lines = games.lines.get(leg.player_id)
    if lines is None:
        return None
    if leg.stat_name in MILESTONES:
        reached = _reached(lines, leg.stat_name)
        his = None if reached is None else (reached, np.ones(len(reached), dtype=bool))
    else:
        his = statistic(lines, leg.stat_name)
    if his is None:
        return None
    values, stands = np.zeros(games.games), np.zeros(games.games, dtype=bool)
    # His rows are of the games he took the floor in, each with its number, and the games count from zero.
    at = lines["sim"][his[1]]
    values[at], stands[at] = his[0][his[1]], True
    return values, stands


def way_and_line(leg: ParlaySide) -> tuple[int, float] | None:
    """Which way a leg wins, 1 above the line and -1 below it, and the line on the number it settles on. A
    spread's line is from the side of its team and its number is the home margin. None for a leg without the
    line it needs."""
    way, line = WAYS.get(leg.outcome), _NO_LINE.get(leg.settle_rule, leg.line)
    if way is None or line is None:
        return None
    return way, -line if leg.settle_rule == "spread" and leg.outcome == "home" else line


def settled(games: SimulatedGames, leg: ParlaySide) -> np.ndarray | None:
    """How a leg ends in every simulated game: WIN, PUSH, LOSS or VOID. None where the run has nothing to
    settle it on."""
    found, side = _number(games, leg), way_and_line(leg)
    if found is None or side is None:
        return None
    (values, stands), (way, line) = found, side
    return np.where(stands, way * np.sign(values - line), VOID).astype(np.int8)


# Counting legs together.


def _break_even(marks: np.ndarray) -> float | None:
    """The decimal price at which some legs break even together, given how each ends in every game: a row
    for each game and a column for each leg.

    A push takes its leg out, and the parlay goes on as one of the legs left. A sportsbook then pays what
    that smaller parlay pays, so here it is paid at its own fair price, which is worked out the same way,
    and with no leg left the stake comes back. For one leg this is the pricer's fair price, and for legs that
    tell nothing of each other it is the product of theirs. Where no leg can push it is one over the chance.

    There is none where the legs never all win. There is none either where legs that push in each other's
    wins are paid the whole stake back by the smaller parlays alone, for some of the legs or for all of them:
    what is left for a win is then nothing or less, and two such games multiplied would look like a price.
    """

    # Each game's wins and losses as one number, a bit for each leg, which makes twelve legs quick to count.
    bits = 1 << np.arange(marks.shape[1])
    won, lost = (marks == WIN) @ bits, (marks == LOSS) @ bits

    @cache
    def price(legs: int) -> float | None:
        if not legs:
            return 1.0
        left, games = np.unique(won[(lost & legs) == 0] & legs, return_counts=True)
        wins, paid = 0, 0.0
        for still, number in zip(left.tolist(), games.tolist(), strict=True):
            if still == legs:
                wins = number
            else:
                smaller = price(still)
                if smaller is None:
                    return None
                paid += number * smaller
        return (len(marks) - paid) / wins if wins and paid < len(marks) else None

    return price(int(bits.sum()))


def count(marks: np.ndarray) -> Count | None:
    """Some legs of one game counted together, given how each ends in every simulated game: a row for each
    game and a column for each leg. None where they never all stand in one."""
    standing = marks[(marks != VOID).all(axis=1)]
    if not len(standing):
        return None
    wins = int((standing == WIN).all(axis=1).sum())
    unlost = int((standing != LOSS).all(axis=1).sum())
    return Count(len(standing), len(marks) - len(standing), wins, unlost - wins, _break_even(standing))


def _as_stored(leg: ParlaySide) -> Count | None:
    """A leg by itself as the pricer stored it, for a run whose files are gone."""
    if leg.model_prob is None or leg.push_prob is None or not leg.n_games:
        return None
    wins, pushes = round(leg.model_prob * leg.n_games), round(leg.push_prob * leg.n_games)
    # Two shares that are each rounded up can come to a game more than there are.
    losses = max(leg.n_games - wins - pushes, 0)
    return count(np.repeat([WIN, PUSH, LOSS], [wins, pushes, losses])[:, None])


def of_game(games: SimulatedGames | None, legs: Sequence[ParlaySide]) -> GameLegs:
    """The legs of one game, each alone and all together. ``games`` is None where the run's files are gone:
    a leg is then as the pricer stored it, and more than one can't be counted together."""
    if games is None:
        alone = tuple(_as_stored(leg) for leg in legs)
        return GameLegs(alone, alone[0] if len(alone) == 1 else None, is_dropped=True)
    marks = [settled(games, leg) for leg in legs]
    held = [one for one in marks if one is not None]
    return GameLegs(
        tuple(None if one is None else count(one[:, None]) for one in marks),
        count(np.stack(held, axis=1)) if held and len(held) == len(marks) else None,
    )


def together(games: Sequence[GameLegs]) -> Parlay | None:
    """The parlay of every game's legs, or None where the legs of one can't be counted."""
    counts = [one.together for one in games if one.together is not None]
    apart = [one.apart for one in games if one.apart is not None]
    if not games or len(counts) < len(games) or len(apart) < len(games):
        return None
    return Parlay(tuple(counts), tuple(apart))
