"""A made-up evening for the pages' tests.

What the pages read from files is put there by the scheduler's and the collectors' own code, so that a
change in how a file is written breaks a test here and not a page.
"""

import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from streamlit.testing.v1 import AppTest

import swish.ui
from swish.collectors.sources import odds
from swish.common import EASTERN, LANES, Lane, Paths, Runtime, start
from swish.db import run_queue, visit
from swish.parsers.checks import Check
from swish.scheduler import alerts, health, job_runs, lanes, run_log
from swish.scheduler.alerts import Problem
from swish.scheduler.health import Item
from tests.features.helpers import add_game, batch, eastern
from tests.helpers import seeded_database

APP = Path(swish.ui.__file__).parent / "app.py"

CELTICS, KNICKS, NUGGETS, ROCKETS = 1610612738, 1610612752, 1610612743, 1610612745
NOW = eastern(datetime(2025, 11, 19).date(), 18, 40, 12)
DAY = NOW.astimezone(EASTERN).date()
TONIGHT, LATER_TONIGHT, LAST_NIGHT = "0022500201", "0022500202", "0022500190"
MINUTE = timedelta(minutes=1)


def ago(minutes: float) -> datetime:
    return NOW - minutes * MINUTE


def runtime_of(paths: Paths) -> Runtime:
    """The runtime the app itself starts with, with the paths of a test's home."""
    return replace(start(announces=False), paths=paths)


def beat(paths: Paths, at: datetime, *only: Lane) -> None:
    """Have cron start each lane at a time, or only some of them."""
    paths.lanes.mkdir(parents=True, exist_ok=True)
    for lane in only or LANES:
        lanes._beat(runtime_of(paths), lane, at, "working")


def summary(paths: Paths, *items: Item, at: datetime = NOW) -> None:
    """The morning chain's health summary, in its file and in the database."""
    day = at.astimezone(EASTERN).date()
    health.write(paths, day, list(items), at)
    health.load(paths, day, list(items), at)


def open_problem(paths: Paths, key: str, level: alerts.Level, message: str, at: datetime = NOW) -> None:
    """Have the watch job find something, and the database's copy brought up to date."""
    with alerts.changing(paths) as book:
        alerts.record(book, [Problem(key, level, message)], [], at)
    alerts.load(paths)


def note_wait(paths: Paths, at: datetime, waited: float, held: float, command: str, holder: str) -> None:
    """A line of the day's waits for the database. ``visit_log.record`` has no clock to give it."""
    file = paths.database_visits_file(at.astimezone(EASTERN).date())
    file.parent.mkdir(parents=True, exist_ok=True)
    note = {
        "at": at.isoformat(), "pid": 1, "command": command, "waited_seconds": waited, "held_seconds": held,
        "waited_for": holder,
    }  # fmt: skip
    with file.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(note) + "\n")


def quiet_evening(home: Path) -> Paths:
    """A home whose lanes run and whose morning went well, with nothing else in it."""
    paths = seeded_database(home)
    beat(paths, ago(0.5))
    summary(paths, Item("lanes", "ok", {}), Item("pulls", "ok", {"planned": 40}), at=eastern(DAY, 7, 5))
    return paths


def busy_evening(home: Path) -> Paths:
    """The same with something in every block of the Health page."""
    paths = seeded_database(home)
    beat(paths, ago(0.5))
    lanes.pause(paths, "bulk", ago(60))
    summary(
        paths,
        Item("lanes", "ok", {}),
        Item("names", "warn", {"waiting": 3}, "3 names wait for a match."),
        Item("pulls", "ok", {"planned": 40}),
        at=eastern(DAY, 7, 5),
    )
    open_problem(paths, "backup/old", "morning", "The backup is 3 days old. Plug in the drive.", ago(700))
    _jobs(paths)
    with batch(paths):
        add_game(paths, LAST_NIGHT, DAY - timedelta(days=1), NUGGETS, ROCKETS)
        for game_id, hour in ((TONIGHT, 19), (LATER_TONIGHT, 22)):
            add_game(paths, game_id, DAY, CELTICS, KNICKS, status="scheduled", score=None, tip_hour=hour)
    _queue(paths)
    _loads_names_and_pulls(paths)
    headers = {odds.REMAINING: "81234", odds.USED: "18766"}
    odds.note_credits(paths, headers, ago(9))
    note_wait(paths, ago(300), 2.4, 0.1, "swish pricer update", "swish parse games (process 12)")
    note_wait(paths, ago(200), 0.0, 7.9, "swish parse games", "")
    return paths


def _jobs(paths: Paths) -> None:
    """A job that ran twice, one that failed and one still at work."""

    def ran(
        name: str,
        lane: Lane,
        began: float,
        took: float | None,
        status: run_log.Status,
        said: str | None = None,
    ) -> None:
        run = run_log.start(
            paths, job_name=name, lane=lane, target=None, due_at=ago(began), attempt=1, trigger="schedule",
            started_at=ago(began), code_commit="abc1234def",
        )  # fmt: skip
        if took is not None:
            run_log.finish(run, finished_at=ago(began - took), status=status, rows_written=12, message=said)

    ran("price_odds", LANES[0], 40, 0.2, "success")
    ran("price_odds", LANES[0], 20, 1.5, "success", "6 runs priced")
    ran("archive_audit", LANES[1], 90, 3, "failed", "The archive has 2 files with no companion.")
    ran("run_projections", LANES[2], 1, None, "success")
    # Yesterday's, which today's page leaves out.
    ran("price_odds", LANES[0], 60 * 24, 1, "failed", "Yesterday's trouble.")
    job_runs.load(paths)


def _queue(paths: Paths) -> None:
    """A run made, one replaced, one waiting and one that failed."""
    with visit(paths) as db:
        run_queue.enqueue_news(db, TONIGHT, run_queue.LINEUPS, ago(30))
        run_queue.enqueue_news(db, TONIGHT, run_queue.INJURY_REPORT, ago(2))
        run_queue.enqueue_news(db, LATER_TONIGHT, run_queue.MANUAL, ago(50), run_queue.UI)
        db.execute(
            "UPDATE ops.run_requests SET status = 'failed', finished_at = ?, message = ? WHERE game_id = ?",
            [ago(48), "Its features couldn't be built.", LATER_TONIGHT],
        )
        run_queue.add(db, LATER_TONIGHT, "afternoon", None, ago(90), ago(90), ago(90), run_queue.SCHEDULER)
        db.execute(
            "UPDATE ops.run_requests SET status = 'done', finished_at = ? WHERE kind = 'afternoon'",
            [ago(88)],
        )


def _loads_names_and_pulls(paths: Paths) -> None:
    held = [
        Check("box_score", True),
        Check("team_points", False, {"HOU": {"events": 108, "box": 110}}),
    ]
    with visit(paths) as db:
        for load_id, step in ((1, "events"), (2, "box_score_test")):
            db.execute(
                """
                INSERT INTO ops.game_loads (
                    load_id, game_id, started_at, status, held_at_step, parser_versions, file_ids, checks,
                    gaps, message
                ) VALUES (?, ?, ?, 'held', ?, '{}', [], ?, '[]', 'The team points differ.')
                """,
                [load_id, LAST_NIGHT, ago(700 - load_id), step, json.dumps([one.as_json() for one in held])],
            )
        db.execute(
            """
            INSERT INTO ref.players (player_id, full_name, source, source_file_id, parser_version, loaded_at)
            VALUES (1629651, 'Nic Claxton', 'nba_stats', 1, 1, ?)
            """,
            [NOW],
        )
        for source, printed, nba_id, nearest, method in (
            ("nba_injury", "Claxton, Nicolas", None, "1629651", None),
            ("odds_api", "Nicolas Claxton", None, "1629651", None),
            ("odds_api", "Somebody, Jr.", None, None, None),
            ("odds_api", "Jaylin Williams", None, None, "shared"),
            ("odds_api", "Jayson Tatum", "1628369", None, "exact"),
        ):
            db.execute(
                "INSERT INTO ref.id_map VALUES ('player', ?, ?, ?, ?, ?, FALSE)",
                [source, printed, nba_id, nearest, method],
            )
        for number, (source, status, used, wrong) in enumerate(
            (
                ("odds_api", "done", 6, None),
                ("odds_api", "done", 6, None),
                ("odds_api", "failed", 0, "The host answered 503."),
                ("nba_injury", "unchanged", None, None),
            )
        ):
            db.execute(
                """
                INSERT INTO ops.pulls (
                    pull_id, source, endpoint, reason, due_at, status, attempts, last_error, finished_at,
                    credits_used
                ) VALUES (?, ?, 'x', 'baseline', ?, ?, 1, ?, ?, ?)
                """,
                [number, source, ago(60 - number), status, wrong, ago(59 - number), used],
            )


def open_app(page: str | None = None, **address: str) -> AppTest:
    """The app as the browser would load it: at the page it opens on, or at another by the name of its
    file, with some values in the address."""
    app = AppTest.from_file(str(APP), default_timeout=30)
    if page is not None:
        app.switch_page(f"views/{page}.py")
    app.query_params.update(address)
    return app


def shown(app: AppTest) -> AppTest:
    """The app once it has run, with nothing gone wrong."""
    app.run()
    assert [one.value for one in app.exception] == []
    return app


def words(found: Any) -> list[str]:
    """What some elements of a page say."""
    return [str(one.value) for one in found]


def rows(found: Any, column: str) -> list[dict[str, Any]]:
    """The rows of the first table that has a column, among a page's tables or its data frames."""
    frames = [one.value for one in found if column in one.value.columns]
    return [dict(row) for row in frames[0].to_dict("records")]
