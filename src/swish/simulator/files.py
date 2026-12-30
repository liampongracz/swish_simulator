"""A run's files: its simulated games and its record, kept in a folder of their own.

The design is in the Simulator tab, under "Outputs": full simulation results are written to Parquet
files, and only their summaries are stored in the database. This is the module the pricer and the UI
may import. What was chosen here is in docs/decisions/2026-12-11-the-simulators-shell.md.

A run's folder is ``data/<env>/runs/<game>/<run>/`` and holds:

- ``players.parquet``: a row for each simulated game and player, with whether he was active and
  started and each statistic of his line.
- ``teams.parquet``: a row for each simulated game and team, with its points, the game's
  overtimes and, where the game was played, its points and possessions by period and what is
  counted for the team.
- ``on_floor.parquet``, where the game was played: each player's share of the simulated games on
  the floor at each step.
- ``adjustments.json``, where the run was drawn from a game's context: what moved each projection, and
  by how much (``swish.simulator.adjustments``).
- ``run.json``: the run's record.

The folder appears whole or not at all, and reading it back gives the same simulated games, number
for number. The traced games are not kept.
"""

import json
import os
import shutil
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import duckdb
import numpy as np

from swish.common import Paths
from swish.simulator import queries
from swish.simulator.errors import SimulatorError
from swish.simulator.output import COUNT, TEAM_STATS, Simulations
from swish.simulator.record import STAGE_NAMES, RunRecord
from swish.simulator.rotation import QUARTERS, Roster

PLAYERS_FILE, TEAMS_FILE, ON_FLOOR_FILE, ADJUSTMENTS_FILE, RECORD_FILE = (
    "players.parquet", "teams.parquet", "on_floor.parquet", "adjustments.json", "run.json",
)  # fmt: skip
_STAGES = {name: stage for stage, name in STAGE_NAMES.items()}


def period_name(period: int) -> str:
    """A period's name in a column: q1 to q4, then ot1 and on. ``period`` counts from zero."""
    return f"q{period + 1}" if period < QUARTERS else f"ot{period - QUARTERS + 1}"


def _write(rows: dict[str, np.ndarray], file: Path) -> None:
    with duckdb.connect() as scratch:
        scratch.execute(queries.write_rows(str(file)))


def _player_rows(sims: Simulations) -> dict[str, np.ndarray]:
    held = sims.roster.held
    game, team, place = np.nonzero(np.broadcast_to(held, sims.active.shape))
    rows: dict[str, np.ndarray] = {
        "sim": game.astype(np.int32),
        "team": team.astype(np.int8),
        "place": place.astype(np.int16),
        "team_id": np.asarray(sims.roster.team_ids, dtype=np.int64)[team],
        "player_id": sims.roster.player_ids[team, place],
        "active": sims.active[game, team, place],
        "started": sims.started[game, team, place],
    }
    for column, stat in enumerate(sims.stats):
        rows[stat] = sims.lines[game, team, place, column]
    if sims.fouled_out_at is not None:
        rows["fouled_out_at"] = sims.fouled_out_at[game, team, place]
    return rows


def _team_rows(sims: Simulations) -> dict[str, np.ndarray]:
    games = sims.games
    game, team = np.divmod(np.arange(2 * games), 2)
    rows: dict[str, np.ndarray] = {
        "sim": game.astype(np.int32),
        "team": team.astype(np.int8),
        "team_id": np.asarray(sims.roster.team_ids, dtype=np.int64)[team],
        "points": sims.points[game, team],
        "overtimes": sims.overtimes[game],
    }
    if sims.periods is not None and sims.possessions is not None and sims.team_lines is not None:
        for period in range(sims.periods.shape[2]):
            rows[f"points_{period_name(period)}"] = sims.periods[game, team, period]
        for period in range(sims.possessions.shape[2]):
            rows[f"possessions_{period_name(period)}"] = sims.possessions[game, team, period]
        for column, stat in enumerate(TEAM_STATS):
            rows[stat] = sims.team_lines[game, team, column]
    if sims.short_handed is not None:
        rows["short_handed"] = sims.short_handed[game, team]
    if sims.emptied_at is not None:
        rows["emptied_at"] = sims.emptied_at[game, team]
    return rows


def _on_floor_rows(sims: Simulations) -> dict[str, np.ndarray]:
    assert sims.on_floor is not None
    steps = sims.on_floor.shape[2]
    team, place = np.nonzero(sims.roster.held)
    team, place = np.repeat(team, steps), np.repeat(place, steps)
    step = np.tile(np.arange(steps), len(team) // steps)
    return {
        "team": team.astype(np.int8),
        "place": place.astype(np.int16),
        "player_id": sims.roster.player_ids[team, place],
        "step": step.astype(np.int16),
        "share": sims.on_floor[team, place, step],
    }


def keep(
    paths: Paths, sims: Simulations, record: RunRecord, adjustments: Mapping[str, object] | None = None
) -> Path:
    """Write a run's folder and give its path. The record's file names the folder. ``adjustments`` is what
    moved the run's projections, for a run that has it.

    Raises SimulatorError where the run already has a folder.
    """
    folder = paths.writable(paths.run_folder(record.game_id, record.run_id))
    if folder.exists():
        raise SimulatorError(f"The run {record.run_id} is already kept at {folder}.")
    folder.parent.mkdir(parents=True, exist_ok=True)
    temporary = folder.with_name(f"{folder.name}.{os.getpid()}.tmp")
    try:
        temporary.mkdir()
        _write(_player_rows(sims), temporary / PLAYERS_FILE)
        _write(_team_rows(sims), temporary / TEAMS_FILE)
        if sims.on_floor is not None:
            _write(_on_floor_rows(sims), temporary / ON_FLOOR_FILE)
        if adjustments is not None:
            (temporary / ADJUSTMENTS_FILE).write_text(
                json.dumps(adjustments, indent=1, allow_nan=False) + "\n", encoding="utf-8"
            )
        kept = replace(record, sims_path=str(folder))
        (temporary / RECORD_FILE).write_text(kept.written(), encoding="utf-8")
        temporary.replace(folder)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    return folder


def read_record(folder: Path) -> RunRecord:
    """The record of the run kept in a folder."""
    file = folder / RECORD_FILE
    if not file.is_file():
        raise SimulatorError(f"There is no run kept at {folder}.")
    return RunRecord.read(file.read_text(encoding="utf-8"))


def _columns(file: Path, statement: str) -> dict[str, np.ndarray]:
    with duckdb.connect() as scratch:
        found: dict[str, np.ndarray] = scratch.execute(statement, [str(file)]).fetchnumpy()
    return found


def read_simulations(folder: Path) -> Simulations:
    """The simulated games of the run kept in a folder, as the run handed them over."""
    record = read_record(folder)
    players = _columns(folder / PLAYERS_FILE, queries.READ_PLAYER_LINES)
    teams = _columns(folder / TEAMS_FILE, queries.READ_TEAM_LINES)
    games = int(teams["sim"].max()) + 1
    places = int(players["place"].max()) + 1
    game, team, place = (players[name].astype(np.intp) for name in ("sim", "team", "place"))
    team_ids = (int(teams["team_id"][0]), int(teams["team_id"][1]))
    player_ids = np.zeros((2, places), dtype=np.int64)
    player_ids[team, place] = players["player_id"]
    fixed = {"sim", "team", "place", "team_id", "player_id", "active", "started", "fouled_out_at"}
    stats = tuple(name for name in players if name not in fixed)
    lines = np.zeros((games, 2, places, len(stats)), dtype=COUNT)
    for column, stat in enumerate(stats):
        lines[game, team, place, column] = players[stat]
    active = np.zeros((games, 2, places), dtype=bool)
    started = np.zeros((games, 2, places), dtype=bool)
    active[game, team, place] = players["active"]
    started[game, team, place] = players["started"]
    of_game, of_team = teams["sim"].astype(np.intp), teams["team"].astype(np.intp)

    def by_team(name: str) -> np.ndarray:
        filled = np.zeros((games, 2), dtype=COUNT)
        filled[of_game, of_team] = teams[name]
        return filled

    def by_period(prefix: str) -> np.ndarray | None:
        named = [name for name in teams if name.startswith(f"{prefix}_")]
        return np.stack([by_team(name) for name in named], axis=2) if named else None

    played = TEAM_STATS[0] in teams
    fouled_out_at = None
    if "fouled_out_at" in players:
        fouled_out_at = np.full((games, 2, places), -1, dtype=COUNT)
        fouled_out_at[game, team, place] = players["fouled_out_at"]
    on_floor = None
    if (folder / ON_FLOOR_FILE).is_file():
        shares = _columns(folder / ON_FLOOR_FILE, queries.READ_ON_FLOOR)
        on_floor = np.zeros((2, places, int(shares["step"].max()) + 1))
        on_floor[shares["team"].astype(np.intp), shares["place"].astype(np.intp), shares["step"]] = shares[
            "share"
        ]
    return Simulations(
        game_id=record.game_id,
        stage=_STAGES[record.stage],
        roster=Roster(team_ids, player_ids),
        stats=stats,
        lines=lines,
        active=active,
        started=started,
        points=by_team("points"),
        overtimes=by_team("overtimes")[:, 0].astype(np.int8),
        periods=by_period("points"),
        possessions=by_period("possessions"),
        team_lines=np.stack([by_team(stat) for stat in TEAM_STATS], axis=2) if played else None,
        on_floor=on_floor,
        fouled_out_at=fouled_out_at,
        short_handed=by_team("short_handed").astype(bool) if "short_handed" in teams else None,
        emptied_at=by_team("emptied_at") if "emptied_at" in teams else None,
    )
