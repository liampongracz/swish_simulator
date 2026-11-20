"""Scheduler step J3: a load of 1,000 games runs beside the minute lanes.

It passes when no program fails to open the database, none waits over 5 seconds for its turn, and the
working copy can be read throughout.
"""

import os
import subprocess
import sys
import textwrap
import time
from datetime import date
from pathlib import Path

import pytest

from swish.db import migrate, read_copy, refresh_working_copy, visit, visit_log
from swish.scheduler import run_log
from tests.helpers import REPO_ROOT
from tests.scheduler.helpers import jobs_of, minute, runtime_with

GAMES = 1000
ROWS_A_GAME = 60
COUNT_ROWS = "SELECT count(*) FROM ops.pulls"

# The three lanes that visit the database, each with a job that visits it at every start.
JOBS = jobs_of(
    {
        "load_run_log": minute("react", "load-run-log"),
        "react_visit": minute("react", "db", "status"),
        "run_visit": minute("run", "db", "status"),
        "bulk_visit": minute("bulk", "db", "status"),
    }
)

_COMMON = """
    import sys, time
    from pathlib import Path
    from swish.common import SystemClock
    from swish.db import transaction, visit
    from swish.scheduler import lanes
    from tests.integration.test_database_beside_lanes import GAMES, JOBS, ROWS_A_GAME
    from tests.scheduler.helpers import runtime_with

    home = Path(sys.argv[1])
    runtime = runtime_with(home, JOBS)
"""

# One visit for each game, as the parsers will make: open, write the game's rows as one piece, close.
_LOAD = (
    _COMMON
    + """
    row = "(?, 'nba_stats', 'boxscore', 'scheduled', '2026-11-19 12:00:00+00')"
    insert = "INSERT INTO ops.pulls (pull_id, source, endpoint, reason, due_at) VALUES "
    insert += ", ".join([row] * ROWS_A_GAME)
    for game in range(GAMES):
        first = game * ROWS_A_GAME
        with visit(runtime.paths) as db, transaction(db):
            db.execute(insert, list(range(first, first + ROWS_A_GAME)))
"""
)

# A lane started again and again, far more often than once a minute, until the load has finished.
_LANE = (
    _COMMON
    + """
    lane, starts = sys.argv[2], 0
    while not (home / "loaded").exists():
        lanes.run_lane(runtime, SystemClock(), lane)
        starts += 1
        time.sleep(0.25)
    (home / f"{lane}.starts").write_text(str(starts))
"""
)


def program(script: str, home: Path, *arguments: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(script), str(home), *arguments],
        cwd=REPO_ROOT,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
    )


@pytest.mark.slow
def test_a_load_of_1000_games_runs_beside_the_minute_lanes(home: Path) -> None:
    runtime = runtime_with(home, JOBS)
    paths = runtime.paths
    migrate(paths)
    refresh_working_copy(paths)

    lanes = {lane: program(_LANE, home, lane) for lane in ("react", "run", "bulk")}
    load = program(_LOAD, home)
    seen: list[int] = []
    with read_copy(paths) as long_reader:
        # One reader keeps the first copy open from start to finish, as a backtest would.
        while load.poll() is None:
            for program_ in lanes.values():
                assert program_.poll() is None, "a lane stopped while the load ran"
            # A new reader opens the newest copy, in a program of its own as the UI or a notebook is.
            if len(seen) % 4 == 0:
                refresh_working_copy(paths)
            with visit(paths) as db:
                [(count,)] = db.execute(COUNT_ROWS).fetchall()
            seen.append(count)
            assert long_reader.execute(COUNT_ROWS).fetchall() == [(0,)]
            time.sleep(0.25)
        (home / "loaded").write_text("x")
        assert load.returncode == 0
        for lane, program_ in lanes.items():
            assert program_.wait(timeout=60) == 0, f"the {lane} lane failed"
        assert long_reader.execute(COUNT_ROWS).fetchall() == [(0,)]

    # Every game's rows arrived, and the copy made after the load has them all.
    refresh_working_copy(paths)
    with read_copy(paths) as copy:
        assert copy.execute(COUNT_ROWS).fetchall() == [(GAMES * ROWS_A_GAME,)]
    assert seen == sorted(seen)
    assert len(seen) > 5
    # The lanes really did run beside the load, and none of their visits failed: a job due every
    # minute leaves a line in the run log only when it fails.
    starts = {lane: int((home / f"{lane}.starts").read_text()) for lane in lanes}
    assert all(count >= 20 for count in starts.values()), starts
    assert run_log.read(paths) == []
    # Nobody waited over 5 seconds for a turn. Every wait of a second or more is written down.
    days = [date.fromisoformat(file.parent.name) for file in paths.logs.glob("*/database.jsonl")]
    waits = [note.waited_seconds for day in days for note in visit_log.read(paths, day)]
    assert max(waits, default=0.0) < 5.0, sorted(waits)[-5:]
