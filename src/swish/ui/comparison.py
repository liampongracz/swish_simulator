"""A what-if run beside the run it is compared with: how far each figure moved, the largest first.

Both runs played the same games with the same draws, so what differs is what the change does. Each figure is
the one its own run stored, and all that is worked out here is the difference between two of them.
"""

from dataclasses import dataclass

from swish.ui import format
from swish.ui.queries import PlayerLine, RunFigures

# The statistics of a player that are compared, in the order they are shown.
STATS = ("minutes", "points", "rebounds", "assists")
# A smaller move than these doesn't show, in an average and in a chance, each given to one decimal.
_SEEN, SEEN_IN_A_CHANCE = 0.05, 0.0005


@dataclass(frozen=True)
class Figure:
    """One figure in both runs. A run has none of a player who took the floor in no simulated game."""

    was: float | None
    now: float | None

    @property
    def moved(self) -> float | None:
        """How far it moved. None where one of the runs has none."""
        return None if self.was is None or self.now is None else self.now - self.was

    def shows(self, least: float = _SEEN) -> bool:
        """Whether it moved far enough to show, or is in one run and not in the other."""
        if self.moved is None:
            return self.was is not None or self.now is not None
        return abs(self.moved) >= least


@dataclass(frozen=True)
class PlayerMoves:
    """One player in both runs: his chance of playing, and his averages in the games he plays in."""

    player_id: int
    player: str
    team_id: int | None
    plays: Figure
    stats: dict[str, Figure]
    # How far his minutes moved over all the games, those he sits out counting as none.
    minutes_moved: float


@dataclass(frozen=True)
class GameMoves:
    """The game's figures in both runs: the average margin and total and the home team's chance to win, with
    the fair lines, which go by half points and can stand still while the averages move."""

    margin: Figure
    total: Figure
    win: Figure
    fair_spread: Figure
    fair_total: Figure


def game_moves(base: RunFigures, tried: RunFigures, home_team_id: int) -> GameMoves:
    def of(stat: str) -> Figure:
        was, now = (one.markets.projected.get(stat) for one in (base, tried))
        return Figure(None if was is None else was.mean, None if now is None else now.mean)

    win = Figure(base.markets.win.get(home_team_id), tried.markets.win.get(home_team_id))
    return GameMoves(of("margin"), of("total"), win, of("fair_spread"), of("fair_total"))


def _over_all_games(line: PlayerLine | None) -> float:
    """A player's minutes over every simulated game, those he sits out too."""
    if line is None or "minutes" not in line.stats:
        return 0.0
    return line.stats["minutes"].mean * (1.0 if line.p_plays is None else line.p_plays)


def _mean(line: PlayerLine | None, stat: str) -> float | None:
    return None if line is None or stat not in line.stats else line.stats[stat].mean


def player_moves(base: RunFigures, tried: RunFigures) -> list[PlayerMoves]:
    """The players a change moved, by how far it moved their minutes, the furthest first."""
    before = {line.player_id: line for line in base.box_score}
    after = {line.player_id: line for line in tried.box_score}
    found = []
    for player_id in {**before, **after}:
        was, now = before.get(player_id), after.get(player_id)
        known = now or was
        assert known is not None
        found.append(
            PlayerMoves(
                player_id=player_id,
                player=known.player,
                team_id=known.team_id,
                plays=Figure(0.0 if was is None else was.p_plays, 0.0 if now is None else now.p_plays),
                stats={stat: Figure(_mean(was, stat), _mean(now, stat)) for stat in STATS},
                minutes_moved=_over_all_games(now) - _over_all_games(was),
            )
        )
    moved = [
        one
        for one in found
        if one.plays.shows(SEEN_IN_A_CHANCE) or any(figure.shows() for figure in one.stats.values())
    ]
    return sorted(moved, key=lambda one: (-abs(one.minutes_moved), one.player))


def cell(figure: Figure) -> str:
    """A figure of the what-if run with how far it moved, such as ``34.0 (+2.8)``. ``was 34.0`` where the
    what-if run has none."""
    if figure.now is None:
        return "" if figure.was is None else f"was {format.average(figure.was)}"
    if figure.moved is None or not figure.shows():
        return format.average(figure.now)
    return f"{format.average(figure.now)} ({format.margin(figure.moved)})"


def chance_cell(figure: Figure) -> str:
    """The same for a chance, such as ``0.0% (-92.1%)``."""
    if figure.moved is None or not figure.shows(SEEN_IN_A_CHANCE):
        return format.percent(figure.now)
    return f"{format.percent(figure.now)} ({format.gain(figure.moved)})"
