"""A player's statistics, read the same way from every stage's simulated games.

The design is in the Pricer tab, under "From simulated games to projections". What was chosen is in
docs/decisions/2026-12-16-the-pricer.md.

The stages hand over different columns (``swish.simulator.output``). Stage 1 draws the seven
statistics the baseline has a rate for under their own names, rebounds among them as one number, and
puts ``NOTHING_DRAWN`` in every game a player enters where it had no rate of his. The loop of stages
2 and 3 gives the box score's columns, rebounds as offensive and defensive. ``counted`` reads a
statistic by the name the market seed file and ``output.projections`` use, from whichever columns a
stage has, and adds up the combinations, so the summaries and the settle rules never ask which stage
played the games.
"""

from dataclasses import dataclass

import numpy as np

from swish.simulator.output import Simulations

__all__ = [
    "BASE_STATS",
    "COMBINATIONS",
    "MINUTES",
    "NOTHING_DRAWN",
    "PLAYER_STATS",
    "Counted",
    "counted",
    "entered",
    "gives",
]

# What stage 1 puts in a player's line for a statistic it had no rate of his for. It is
# swish.simulator.stage1.NOTHING_DRAWN, which the pricer may not import.
NOTHING_DRAWN = -1
MINUTES = "minutes"

# Each statistic by its name in market.markets and output.projections, and the columns it is read
# from: the first set of columns a stage gives all of.
BASE_STATS: dict[str, tuple[tuple[str, ...], ...]] = {
    "points": (("points",),),
    "rebounds": (("rebounds",), ("oreb", "dreb")),
    "assists": (("assists",), ("ast",)),
    "threes_made": (("threes",), ("fg3m",)),
    "steals": (("steals",), ("stl",)),
    "blocks": (("blocks",), ("blk",)),
    "turnovers": (("turnovers",), ("tov",)),
    "field_goals_made": (("fgm",),),
    "field_goals_attempted": (("fga",),),
    "threes_attempted": (("fg3a",),),
    "free_throws_made": (("ftm",),),
    "free_throws_attempted": (("fta",),),
    "offensive_rebounds": (("oreb",),),
    "defensive_rebounds": (("dreb",),),
    "fouls": (("pf",),),
}
# The sums the books post props on, counted from the same simulated game.
COMBINATIONS: dict[str, tuple[str, ...]] = {
    "points_rebounds_assists": ("points", "rebounds", "assists"),
    "points_rebounds": ("points", "rebounds"),
    "points_assists": ("points", "assists"),
    "rebounds_assists": ("rebounds", "assists"),
    "blocks_steals": ("blocks", "steals"),
}
# Every statistic a player's projection is made of, in the order its rows are written.
PLAYER_STATS = (MINUTES, *BASE_STATS, *COMBINATIONS)


@dataclass(frozen=True)
class Counted:
    """One statistic of every player, by game, team and place, and where it was drawn: false where
    a column it is made of holds ``NOTHING_DRAWN``."""

    values: np.ndarray
    known: np.ndarray


def entered(sims: Simulations) -> np.ndarray:
    """By game, team and place: whether the player took the floor."""
    played: np.ndarray = sims.stat("seconds") > 0
    return played


def _columns(sims: Simulations, name: str) -> tuple[str, ...] | None:
    for columns in BASE_STATS[name]:
        if all(column in sims.stats for column in columns):
            return columns
    return None


def gives(sims: Simulations, name: str) -> bool:
    """Whether these simulated games have a statistic."""
    if name == MINUTES:
        return True
    if name in COMBINATIONS:
        return all(gives(sims, part) for part in COMBINATIONS[name])
    return name in BASE_STATS and _columns(sims, name) is not None


def counted(sims: Simulations, name: str) -> Counted | None:
    """A statistic of every player by game, team and place, or None where these simulated games
    don't have it. Minutes are seconds over 60, and every other statistic a whole number."""
    if name == MINUTES:
        seconds = sims.stat("seconds").astype(float)
        return Counted(seconds / 60, np.ones(seconds.shape, dtype=bool))
    parts = COMBINATIONS.get(name, (name,))
    columns: list[str] = []
    for part in parts:
        if part not in BASE_STATS:
            return None
        found = _columns(sims, part)
        if found is None:
            return None
        columns.extend(found)
    values = np.zeros(sims.stat("seconds").shape, dtype=np.int64)
    known = np.ones(values.shape, dtype=bool)
    for column in columns:
        line = sims.stat(column).astype(np.int64)
        known &= line != NOTHING_DRAWN
        values += line
    return Counted(values, known)
