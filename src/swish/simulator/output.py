"""What a run hands over: every simulated game's box score, as arrays.

The design is in the Simulator tab, under "Outputs" and "The three stages". What was chosen here is
in docs/decisions/2026-12-11-the-simulators-shell.md.

The three stages give the same thing, so the pricer and the backtest read a run without asking which
stage played it. ``Simulations`` holds one block of simulated games or a whole run of them:

- **Player lines.** ``lines`` is a whole number for every simulated game, team, place and statistic,
  and ``stats`` names the statistics in its order. A stage gives the statistics it has. The loop of
  stages 2 and 3 gives ``LOOP_STATS``, the box score's own columns. Stage 1 plays nothing and gives
  the seven it has a rate for, among them rebounds as one number. Anything worked out from a line,
  such as points plus rebounds plus assists, is left to the pricer.
- **Team lines.** ``points`` is each team's final score. Where a game was played, ``periods`` has
  its points and ``possessions`` its possessions in each quarter and overtime, and ``team_lines``
  what is counted for a team and for none of its players, named by ``TEAM_STATS``.
- **Game facts.** ``overtimes`` is how many overtimes each simulated game went to.
- **Rotation summary.** ``on_floor`` is each player's share of the simulated games in which he was
  on the floor at each half-minute step, and ``emptied_at`` the step each team emptied its bench
  at in each game, where the rotation was drawn.

The home team is team 0 and the visitor team 1, and a player's place is his in the roster.
"""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from swish.simulator.errors import SimulatorError
from swish.simulator.rotation import Roster

SECONDS, POINTS = "seconds", "points"
FGM, FGA, FG3M, FG3A, FTM, FTA = "fgm", "fga", "fg3m", "fg3a", "ftm", "fta"
OREB, DREB, AST, STL, BLK, TOV, PF = "oreb", "dreb", "ast", "stl", "blk", "tov", "pf"
# What the loop counts for every player: the columns of a box score, by their names in
# core.player_games.
LOOP_STATS = (SECONDS, POINTS, FGM, FGA, FG3M, FG3A, FTM, FTA, OREB, DREB, AST, STL, BLK, TOV, PF)

# What the loop counts for a team and for none of its players: rebounds and turnovers the scorer
# gives the team, and its misses that stayed in play, which is how many rebounds they must come to.
TEAM_OREB, TEAM_DREB, TEAM_TOV, MISSES_IN_PLAY = "team_oreb", "team_dreb", "team_tov", "misses_in_play"
TEAM_STATS = (TEAM_OREB, TEAM_DREB, TEAM_TOV, MISSES_IN_PLAY)

COUNT = np.int16


@dataclass(frozen=True)
class Simulations:
    """Simulated games of one matchup: a block of them, or a run's blocks joined."""

    game_id: str
    stage: int
    roster: Roster
    stats: tuple[str, ...]
    # By game, team, place and statistic.
    lines: np.ndarray
    # By game, team and place: whether he was in uniform, and whether he started.
    active: np.ndarray
    started: np.ndarray
    # By game and team.
    points: np.ndarray
    # By game: how many overtimes it went to.
    overtimes: np.ndarray
    # By game, team and period, with a period no game of the block reached left out. None at
    # stage 1, which plays no game.
    periods: np.ndarray | None = None
    possessions: np.ndarray | None = None
    # By game, team and each of ``TEAM_STATS``.
    team_lines: np.ndarray | None = None
    # By team, place and step: the share of the games in which he was on the floor.
    on_floor: np.ndarray | None = None
    # By game, team and place: the seconds he had played when he fouled out, or -1. By game and team:
    # whether it was left without a sixth man to send on for one who had.
    fouled_out_at: np.ndarray | None = None
    short_handed: np.ndarray | None = None
    # By team and place: the most seconds he may play, from a minutes cap entered by hand (B12), and
    # infinite for one with none. None where nobody has one. For the checks, and not kept with a run.
    caps: np.ndarray | None = field(default=None, compare=False)
    # By game and team: the step of regulation it first emptied its bench at, or -1. None where
    # the rotation was a plan, which empties no bench.
    emptied_at: np.ndarray | None = None
    # By game, team and place: the seconds of regulation the template drawn for the game gave him,
    # before its events changed them, where the rotation was drawn. For the stage match's account of
    # where minutes go, and not kept with a run.
    planned: np.ndarray | None = field(default=None, compare=False)
    # The timeline of the games traced, where the run asked for one.
    trace: object | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        games, places = self.games, self.roster.places
        if self.lines.shape != (games, 2, places, len(self.stats)):
            raise SimulatorError("The lines aren't by game, team, place and statistic.")
        if self.active.shape != (games, 2, places) or self.started.shape != (games, 2, places):
            raise SimulatorError("Who was active and who started aren't by game, team and place.")
        if self.overtimes.shape != (games,):
            raise SimulatorError("The overtimes aren't one number for each game.")

    @property
    def games(self) -> int:
        """How many simulated games these are."""
        return int(self.points.shape[0])

    def stat(self, name: str) -> np.ndarray:
        """One statistic of every player, by game, team and place.

        Raises SimulatorError for a statistic this stage doesn't give.
        """
        if name not in self.stats:
            raise SimulatorError(f"Stage {self.stage} gives no {name}. It gives {', '.join(self.stats)}.")
        return self.lines[:, :, :, self.stats.index(name)]

    def team_stat(self, name: str) -> np.ndarray:
        """One of ``TEAM_STATS``, by game and team."""
        if self.team_lines is None:
            raise SimulatorError(f"Stage {self.stage} plays no game, so it counts no {name}.")
        return self.team_lines[:, :, TEAM_STATS.index(name)]

    @property
    def margin(self) -> np.ndarray:
        """The home team's points less the visitor's, by game."""
        return self.points[:, 0].astype(np.int64) - self.points[:, 1]

    @property
    def total(self) -> np.ndarray:
        """Both teams' points, by game."""
        return self.points.astype(np.int64).sum(axis=1)

    def digest(self) -> str:
        """A name for exactly these simulated games: two runs have the same one only if every
        number in them is the same. The tests of repeating a run compare it, and a reference run
        is stored as it."""
        whole = hashlib.sha256()
        whole.update(f"{self.game_id}|{self.stage}|{','.join(self.stats)}".encode())
        whole.update(np.ascontiguousarray(self.roster.player_ids, dtype="<i8").tobytes())
        kept = (self.lines, self.active, self.started, self.points, self.overtimes)
        for part in (*kept, self.periods, self.possessions, self.team_lines):
            if part is None:
                whole.update(b"-")
            else:
                whole.update(str(part.shape).encode())
                whole.update(np.ascontiguousarray(part, dtype="<i4").tobytes())
        return whole.hexdigest()


def _padded(parts: Sequence[np.ndarray], axis: int) -> list[np.ndarray]:
    """Arrays that differ in length along one axis, each filled out with zeros to the longest."""
    longest = max(part.shape[axis] for part in parts)
    filled = []
    for part in parts:
        short = longest - part.shape[axis]
        widths = [(0, short if place == axis else 0) for place in range(part.ndim)]
        filled.append(np.pad(part, widths) if short else part)
    return filled


def _joined(parts: Sequence[np.ndarray | None], axis: int | None = None) -> np.ndarray | None:
    if any(part is None for part in parts):
        return None
    held = [part for part in parts if part is not None]
    return np.concatenate(held if axis is None else _padded(held, axis))


def join(blocks: Sequence[Simulations]) -> Simulations:
    """A run's blocks as one, in their order. A period only some blocks reached is filled with
    zeros in the others, as it is for the games of a block that didn't reach it.

    Raises SimulatorError for blocks of different games, stages or rosters.
    """
    if not blocks:
        raise SimulatorError("A run has at least one block.")
    first = blocks[0]
    for block in blocks[1:]:
        same = (block.game_id, block.stage, block.stats) == (first.game_id, first.stage, first.stats)
        if not same or not np.array_equal(block.roster.player_ids, first.roster.player_ids):
            raise SimulatorError("Blocks of different games, stages or rosters can't be joined.")
    on_floor = None
    if all(block.on_floor is not None for block in blocks):
        shares = _padded([block.on_floor for block in blocks if block.on_floor is not None], axis=2)
        games = np.array([block.games for block in blocks], dtype=float)
        on_floor = np.tensordot(games / games.sum(), np.stack(shares), axes=1)
    return Simulations(
        game_id=first.game_id,
        stage=first.stage,
        roster=first.roster,
        stats=first.stats,
        lines=np.concatenate([block.lines for block in blocks]),
        active=np.concatenate([block.active for block in blocks]),
        started=np.concatenate([block.started for block in blocks]),
        points=np.concatenate([block.points for block in blocks]),
        overtimes=np.concatenate([block.overtimes for block in blocks]),
        periods=_joined([block.periods for block in blocks], axis=2),
        possessions=_joined([block.possessions for block in blocks], axis=2),
        team_lines=_joined([block.team_lines for block in blocks]),
        on_floor=on_floor,
        fouled_out_at=_joined([block.fouled_out_at for block in blocks]),
        short_handed=_joined([block.short_handed for block in blocks]),
        caps=first.caps,
        emptied_at=_joined([block.emptied_at for block in blocks]),
        planned=_joined([block.planned for block in blocks]),
        # A trace is of the first block's first games.
        trace=first.trace,
    )
