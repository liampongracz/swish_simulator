"""Walking forward: a stretch of past dates projected one at a time, each from what was known then.

``walk`` goes through the calendar in order. For each date it opens the feature builder's reader at
the run's cutoff and hands the day's games to a **projector**: anything that takes the reader and the
games and gives projections. A naive reference is one, and so is each model to come. Only once a
date's projections are in does the walk read what happened and set the two side by side.

The projector is handed the reader and never the connection, so it reads only what was known at the
cutoff. The design is in the Backtest and scoring tab, under "Walking forward" and "Cutoff times".
"""

from collections import Counter, defaultdict
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import duckdb

from swish.backtest import queries
from swish.backtest.errors import BacktestError
from swish.backtest.scoring import Scored
from swish.common import runs
from swish.features import Game
from swish.features.known import Known

# The three runs of a game day, as the design names them. Their cutoffs are in swish.common.runs.
MORNING, AFTERNOON, PRE_TIP = runs.MORNING, runs.AFTERNOON, runs.PRE_TIP
RUNS = runs.RUNS

# What is projected of a player who plays: his minutes and his box score counts.
MINUTES, POINTS, REBOUNDS, ASSISTS = "minutes", "points", "rebounds", "assists"
THREES, STEALS, BLOCKS, TURNOVERS = "threes", "steals", "blocks", "turnovers"
PLAYER_TARGETS = (MINUTES, POINTS, REBOUNDS, ASSISTS, THREES, STEALS, BLOCKS, TURNOVERS)
# What is projected of a player on the team, whether or not he then plays: the probability that he
# is available, which is that he plays or sits by the coach's decision, and the probability that he
# starts. And of a player who is available: the probability that he enters the game.
AVAILABLE, STARTED, ENTERED = "available", "started", "entered"
ROSTER_TARGETS = (AVAILABLE, STARTED, ENTERED)
# What is projected of a game: the home team's margin and both teams' points, overtime included.
MARGIN, TOTAL = "margin", "total"
GAME_TARGETS = (MARGIN, TOTAL)
TARGETS = PLAYER_TARGETS + ROSTER_TARGETS + GAME_TARGETS

REGULAR_SEASON = ("regular",)
# The season held back, by the year it starts in. It confirms a finished stage and is never used to
# tune or to choose, so a walk refuses its games unless it is told the stage is finished. When 2026-27
# is complete it becomes the holdout, and this one joins development.
HOLDOUT_SEASON = 2025


@dataclass(frozen=True)
class Projection:
    """One number a projector gives for one game: a target, and the player it is of if it is a
    player's. ``group`` is a word the projector may put on it, such as the player's injury status,
    for its scores to be shown by.

    ``team_id`` is the team a player's projection is made for, where the projector says. It is then
    set only against a result of his for that team: a player named in one team's five who starts
    for the other, having been traded, is no starter of the team that named him.
    """

    game_id: str
    target: str
    projected: float
    player_id: int | None = None
    group: str | None = None
    team_id: int | None = None


@dataclass(frozen=True)
class Unscored:
    """A projection made for a team that no result could be set against: the player was on no list
    of that team's in the box score, or the result has no place for him, as whether a player entered
    has none for one who wasn't available."""

    game_date: date
    game_id: str
    target: str
    team_id: int
    player_id: int | None
    projected: float
    group: str | None = None


Projector = Callable[[Known, Sequence[Game]], Iterable[Projection]]
# A projection's game, target, player and the team it names, if it names one.
_Key = tuple[str, str, int | None, int | None]


@dataclass
class Walked:
    """What a walk gives: each projection that could be set against a result, and what couldn't.

    ``missing`` counts, by target, the results the projector gave nothing for: a player who played
    and wasn't projected, or a game. ``not_played`` counts the projections of a player who then
    didn't play, which are left out, as a bet on him would be void.

    Whether a player was available, and whether he started, have a result for everyone on his team's
    list in the box score, played or not. For them, ``missing`` counts the players on a list with no
    projection, and ``not_played`` the projections of a player on neither list: one who had left the
    team. Whether a player entered has a result only for one who was available, so there
    ``not_played`` counts the projections of the players who weren't as well.

    ``unscored`` has the projections left out that named a team, each with the team it was made
    for. A team whose every projection was left out has no row, and is found only there.
    """

    run: str
    rows: list[Scored] = field(default_factory=list)
    unscored: list[Unscored] = field(default_factory=list)
    games: int = 0
    dates: int = 0
    missing: Counter[str] = field(default_factory=Counter)
    not_played: Counter[str] = field(default_factory=Counter)

    def of(self, target: str) -> list[Scored]:
        """The rows of one target."""
        return [row for row in self.rows if row.target == target]


def cutoff_of(run: str, game_date: date, tip_at: datetime) -> datetime:
    """The moment a run projects a game from, as ``swish.common.runs`` has it.

    Raises BacktestError for a run there isn't.
    """
    if run not in RUNS:
        raise BacktestError(f"There is no {run} run. The runs are {', '.join(RUNS)}.")
    return runs.cutoff_of(run, game_date, tip_at)


def results(
    db: duckdb.DuckDBPyConnection, game_ids: Sequence[str], targets: Sequence[str] = TARGETS
) -> dict[tuple[str, str, int | None], tuple[int | None, float]]:
    """What happened in some games: for each game, target and player, the player's team and the
    result. A game's own targets have no player and no team. Whether a player was available,
    whether he started and whether he entered are 1 or 0, and only a player who was available has a
    result for whether he entered."""
    found: dict[tuple[str, str, int | None], tuple[int | None, float]] = {}
    if set(targets) & set(PLAYER_TARGETS):
        for game_id, team_id, player_id, seconds, *counts in db.execute(
            queries.PLAYER_RESULTS, [list(game_ids)]
        ).fetchall():
            found[game_id, MINUTES, player_id] = (team_id, seconds / 60)
            for target, count in zip(PLAYER_TARGETS[1:], counts, strict=True):
                # A count the box score lacks is missing, and nothing is scored against it.
                if count is not None:
                    found[game_id, target, player_id] = (team_id, float(count))
    if AVAILABLE in targets:
        for game_id, team_id, player_id, was_available in db.execute(
            queries.WHO_WAS_AVAILABLE, [list(game_ids)]
        ).fetchall():
            found[game_id, AVAILABLE, player_id] = (team_id, float(was_available))
    if STARTED in targets:
        for game_id, team_id, player_id, started in db.execute(
            queries.WHO_STARTED, [list(game_ids)]
        ).fetchall():
            found[game_id, STARTED, player_id] = (team_id, float(started))
    if ENTERED in targets:
        for game_id, team_id, player_id, entered in db.execute(
            queries.WHO_ENTERED, [list(game_ids)]
        ).fetchall():
            found[game_id, ENTERED, player_id] = (team_id, float(entered))
    if set(targets) & set(GAME_TARGETS):
        for game_id, home, away in db.execute(queries.GAME_RESULTS, [list(game_ids)]).fetchall():
            found[game_id, MARGIN, None] = (None, float(home - away))
            found[game_id, TOTAL, None] = (None, float(home + away))
    return {key: result for key, result in found.items() if key[1] in targets}


def walk_each(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    projectors: Sequence[Projector],
    targets: Sequence[str],
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> list[Walked]:
    """Project every finished game from ``first`` to ``last``, date by date, with each of several
    projectors, and set each one's projections against what happened. It gives one ``Walked`` for
    each projector, in their order.

    The projectors of a date share one reader for each cutoff. What a reader remembers, such as a
    fit over the league's games, is then worked out once for all of them, which is what makes trying
    many settings of one feature affordable.

    ``db`` is a connection from ``swish.db.read_copy``, or from ``swish.db.visit`` for a short
    stretch. ``targets`` are the targets the projectors are scored on. A result of one of them with
    no projection is counted as missing. A projection of any other target is passed over.

    The holdout season is walked only with ``holdout``, which is for the one run that confirms a
    finished stage.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``, and if a
    projector gives a target there isn't, a game it wasn't handed or the same projection twice.
    """
    unknown = sorted(set(targets) - set(TARGETS))
    if unknown:
        raise BacktestError(f"There is no target {', '.join(unknown)}. The targets are {', '.join(TARGETS)}.")
    by_date: defaultdict[date, defaultdict[datetime, list[str]]] = defaultdict(lambda: defaultdict(list))
    for game_date, game_id, tip_at, season in db.execute(
        queries.GAMES_TO_WALK, [first, last, list(season_types)]
    ).fetchall():
        if season == HOLDOUT_SEASON and not holdout:
            raise BacktestError(
                f"{first} to {last} reaches into {season}-{(season + 1) % 100:02d}, the season held back. "
                "It is scored once, when a stage is finished, and never to tune or to choose."
            )
        if tip_at is not None:
            by_date[game_date][cutoff_of(run, game_date, tip_at)].append(game_id)

    walked = [Walked(run) for _ in projectors]
    # The database is only read from here on, so a fit of one Monday serves every reader of its week.
    fits: dict[Hashable, Any] = {}
    for game_date in sorted(by_date):
        projected: list[dict[_Key, tuple[float, str | None]]] = [{} for _ in projectors]
        for cutoff, game_ids in sorted(by_date[game_date].items()):
            with Known(db, cutoff, fits) as known:
                games = [known.game(game_id) for game_id in game_ids]
                for project, kept in zip(projectors, projected, strict=True):
                    for projection in project(known, games):
                        _keep(projection, kept, game_ids, targets)
        # Only now is the date's truth read.
        game_ids = [game_id for ids in by_date[game_date].values() for game_id in ids]
        happened = results(db, game_ids, targets)
        for one, kept in zip(walked, projected, strict=True):
            scored: set[_Key] = set()
            for (game_id, target, player_id), (team_id, actual) in happened.items():
                # A projection made for a team is set against the player's result for that team,
                # and one that names no team against his result for whichever team he was on.
                for key in ((game_id, target, player_id, team_id), (game_id, target, player_id, None)):
                    if key in kept:
                        number, group = kept[key]
                        one.rows.append(
                            Scored(game_date, game_id, target, team_id, player_id, number, actual, group)
                        )
                        scored.add(key)
                        break
                else:
                    one.missing[target] += 1
            for key, (number, group) in kept.items():
                if key in scored:
                    continue
                game_id, target, player_id, named = key
                one.not_played[target] += 1
                if named is not None:
                    one.unscored.append(Unscored(game_date, game_id, target, named, player_id, number, group))
            one.games += len(game_ids)
            one.dates += 1
    return walked


def walk(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    project: Projector,
    targets: Sequence[str],
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Walked:
    """``walk_each`` with one projector: what it projected of every finished game from ``first`` to
    ``last``, set against what happened."""
    [walked] = walk_each(db, first, last, run, [project], targets, season_types=season_types, holdout=holdout)
    return walked


def _keep(
    projection: Projection,
    projected: dict[_Key, tuple[float, str | None]],
    game_ids: Sequence[str],
    targets: Sequence[str],
) -> None:
    key = (projection.game_id, projection.target, projection.player_id, projection.team_id)
    is_players = projection.target in PLAYER_TARGETS + ROSTER_TARGETS
    if projection.target not in TARGETS:
        raise BacktestError(
            f"The projector gave {projection.target}, which isn't a target. The targets are "
            f"{', '.join(TARGETS)}."
        )
    if projection.target not in targets:
        # A projector gives all it has. The walk scores what it was asked to.
        return
    if projection.game_id not in game_ids:
        raise BacktestError(
            f"The projector gave a projection for game {projection.game_id}, which it wasn't handed."
        )
    if is_players != (projection.player_id is not None):
        raise BacktestError(
            f"A projection of {projection.target} for game {projection.game_id} "
            + ("names no player." if is_players else "names a player, and is of the whole game.")
        )
    if not is_players and projection.team_id is not None:
        raise BacktestError(
            f"A projection of {projection.target} for game {projection.game_id} names a team, and is "
            "of the whole game."
        )
    # A player may be given once for each team that names him.
    if key in projected:
        raise BacktestError(
            f"The projector gave {projection.target} twice for game {projection.game_id}, "
            f"player {projection.player_id}."
        )
    projected[key] = (float(projection.projected), projection.group)
