"""The react lane's request_runs job: the scored runs asked for at their cutoffs, and a news run
asked for when something a game depends on changes."""

import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from swish.collectors import plans
from swish.collectors.plans import Attempt, PlannedPull
from swish.common import Runtime
from swish.db import DatabaseBusyError, transaction, visit
from swish.parsers import worklist
from swish.parsers.sources import injury_reports
from swish.scheduler import queue, request_runs, run_log
from tests.features.helpers import add_game, add_injury_row, add_lineup_row, add_referee
from tests.scheduler.run_helpers import DAY, EARLY, EARLY_TEAMS, LATE, LATE_TEAMS, at, game_day, requests

KNICKS, CELTICS = EARLY_TEAMS
LAKERS, NUGGETS = LATE_TEAMS


@pytest.fixture
def runtime(home: Path) -> Runtime:
    return game_day(home)


def look(runtime: Runtime, hour: int, minute: int = 0) -> request_runs.Requested:
    return request_runs.request(runtime.paths, runtime.settings, at(hour, minute))


def waiting(runtime: Runtime) -> list[tuple[str, str, str | None]]:
    """The waiting requests: each one's game, kind and reason."""
    with visit(runtime.paths) as db:
        found = db.execute(
            "SELECT game_id, kind, reason FROM ops.run_requests WHERE status = 'waiting' ORDER BY request_id"
        ).fetchall()
    return [(str(game), str(kind), reason) for game, kind, reason in found]


def test_each_scored_run_is_asked_for_at_its_cutoff_and_once(runtime: Runtime) -> None:
    assert look(runtime, 9, 59).count == 0
    morning = look(runtime, 10)
    assert [(one.game_id, one.kind, one.cutoff_at) for one in morning.scored] == [
        (EARLY, "morning", at(10)),
        (LATE, "morning", at(10)),
    ]
    assert morning.message == "2 scored runs asked for"
    assert look(runtime, 10, 1).count == 0

    assert [(one.game_id, one.kind) for one in look(runtime, 17).scored] == [
        (EARLY, "afternoon"),
        (LATE, "afternoon"),
    ]
    # 15 minutes before each tip.
    assert look(runtime, 19, 14).count == 0
    assert [(one.game_id, one.kind, one.cutoff_at) for one in look(runtime, 19, 15).scored] == [
        (EARLY, "pre_tip", at(19, 15))
    ]
    assert [(one.game_id, one.kind) for one in look(runtime, 22, 15).scored] == [(LATE, "pre_tip")]


def test_a_new_setup_doesnt_ask_for_the_runs_of_before_it_started(runtime: Runtime) -> None:
    first = look(runtime, 14)
    assert first.count == 0 and first.missed == ()
    assert [(one.game_id, one.kind) for one in look(runtime, 17).scored] == [
        (EARLY, "afternoon"),
        (LATE, "afternoon"),
    ]


def test_a_scored_run_asked_for_after_a_sleep_is_missed_and_a_news_run_takes_its_place(
    runtime: Runtime,
) -> None:
    look(runtime, 9, 58)
    # The laptop sleeps from 9:59 to 10:20.
    late = look(runtime, 10, 20)
    assert late.scored == () and [(one.game_id, one.kind) for one in late.missed] == [
        (EARLY, "morning"),
        (LATE, "morning"),
    ]
    assert requests(runtime.paths) == [
        (EARLY, "morning", "missed"),
        (LATE, "morning", "missed"),
        (EARLY, "news", "waiting"),
        (LATE, "news", "waiting"),
    ]
    assert late.message == "2 scored runs missed"
    assert look(runtime, 10, 21).message is None


def planned(runtime: Runtime, **how: object) -> PlannedPull:
    """Put a timed pull made for 10:00 in the day's plan."""
    pull = PlannedPull(
        collector="injuries",
        source="nba_injury",
        endpoint="injury_report",
        game_date=DAY,
        slot_at=at(10),
        reason="scheduled",
        due_at=at(10, 2),
        timed=True,
        **how,
    )
    plan = plans.write_plan(runtime.paths, DAY, [pull], True, at(6))
    return plan.pulls[0]


def test_a_scored_run_waits_for_its_cutoffs_files_and_five_minutes_at_most(runtime: Runtime) -> None:
    pull = planned(runtime)
    look(runtime, 9, 59)
    # The report for 10:00 hasn't been fetched.
    assert look(runtime, 10).count == 0
    # It is saved, and not yet read.
    path = "nba_injury/injury_report/2026-12-18/report.pdf"
    (runtime.paths.archive / path).parent.mkdir(parents=True, exist_ok=True)
    (runtime.paths.archive / path).write_bytes(b"report")
    plans.record_attempt(
        runtime.paths, DAY, Attempt(pull_id=pull.pull_id, at=at(10, 2), result="saved", path=path)
    )
    assert look(runtime, 10, 2).count == 0
    # The manifest keeps the file below the data folder, as the manifest loader writes it, and the
    # record of tries below the archive.
    with visit(runtime.paths) as db:
        db.execute(
            "INSERT INTO ops.source_files (file_id, source, endpoint, fetched_at, path, content_hash)"
            " VALUES (1, 'nba_injury', 'injury_report', ?, ?, 'x')",
            [at(10, 2), f"archive/{path}"],
        )
    assert look(runtime, 10, 3).count == 0
    with visit(runtime.paths) as db:
        db.execute("UPDATE ops.source_files SET parse_status = 'parsed'")
    asked = look(runtime, 10, 4)
    assert [(one.kind, one.cutoff_at, one.due_at) for one in asked.scored] == [
        ("morning", at(10), at(10, 4)),
        ("morning", at(10), at(10, 4)),
    ]


def test_a_scored_run_doesnt_wait_for_a_file_that_was_read_and_waits_for_the_schedule(
    runtime: Runtime,
) -> None:
    pull = planned(runtime)
    look(runtime, 9, 59)
    path = "nba_injury/injury_report/2026-12-18/report.pdf"
    (runtime.paths.archive / path).parent.mkdir(parents=True, exist_ok=True)
    (runtime.paths.archive / path).write_bytes(b"report")
    plans.record_attempt(
        runtime.paths, DAY, Attempt(pull_id=pull.pull_id, at=at(10), result="saved", path=path)
    )
    with visit(runtime.paths) as db:
        db.execute(
            "INSERT INTO ops.source_files (file_id, source, endpoint, fetched_at, path, content_hash)"
            " VALUES (1, 'nba_injury', 'injury_report', ?, ?, 'x')",
            [at(10), f"archive/{path}"],
        )
    assert look(runtime, 10, 1).count == 0
    with visit(runtime.paths) as db, transaction(db):
        (file,) = worklist.listed(db, injury_reports.FILES)
        mark = worklist.waiting(file, "Left out, not on the schedule: 2026-12-30 DAL@SAC (3 rows).")
        worklist.mark(db, [mark], injury_reports.PARSER, 1, at(10, 1))
    assert len(look(runtime, 10, 2).scored) == 2


def test_a_scored_run_starts_five_minutes_after_its_cutoff_whatever_is_still_to_come(
    runtime: Runtime,
) -> None:
    planned(runtime)
    look(runtime, 9, 59)
    assert look(runtime, 10, 4).count == 0
    assert len(look(runtime, 10, 5).scored) == 2


def test_a_change_in_the_injury_listings_asks_for_a_news_run_of_that_game(runtime: Runtime) -> None:
    add_injury_row(runtime.paths, at(11), EARLY, KNICKS, "Brunson, Jalen", "questionable")
    # The first look takes what it sees as the start.
    assert look(runtime, 11, 1).news == ()
    # A report that repeats the last one is not news.
    add_injury_row(runtime.paths, at(11, 15), EARLY, KNICKS, "Brunson, Jalen", "questionable")
    assert look(runtime, 11, 16).news == ()
    add_injury_row(runtime.paths, at(11, 30), EARLY, KNICKS, "Brunson, Jalen", "out")
    news = look(runtime, 11, 31).news
    assert [(one.game_id, one.kind, one.reason) for one in news] == [(EARLY, "news", "injury_report")]
    assert look(runtime, 11, 32).news == ()


def test_a_report_that_clears_a_games_last_listed_player_is_news_of_that_game(runtime: Runtime) -> None:
    add_injury_row(runtime.paths, at(11), EARLY, KNICKS, "Brunson, Jalen", "questionable")
    add_injury_row(runtime.paths, at(11), LATE, LAKERS, "Doncic, Luka", "out")
    look(runtime, 11, 1)
    # A report on another day's game says nothing about today's.
    tomorrow = "0022600409"
    add_game(
        runtime.paths, tomorrow, DAY + timedelta(days=1), KNICKS, NUGGETS, status="scheduled", score=None
    )
    look(runtime, 11, 2)
    add_injury_row(runtime.paths, at(11, 15), tomorrow, KNICKS, "Hart, Josh", "out")
    assert [one.game_id for one in look(runtime, 11, 16).news] == [tomorrow]

    # The next report of the day has nobody of the early game on it any more. The late game's row is the same.
    add_injury_row(runtime.paths, at(11, 30), LATE, LAKERS, "Doncic, Luka", "out")
    news = look(runtime, 11, 31).news
    assert [(one.game_id, one.reason) for one in news] == [(EARLY, "injury_report")]
    assert look(runtime, 11, 32).news == ()


def test_lineups_referees_and_a_moved_tip_are_news(runtime: Runtime) -> None:
    look(runtime, 11)
    add_lineup_row(runtime.paths, at(11, 5), EARLY, KNICKS, 1628973)
    assert [(one.game_id, one.reason) for one in look(runtime, 11, 6).news] == [(EARLY, "lineups")]
    add_referee(runtime.paths, at(11, 10), LATE, 2001)
    assert [(one.game_id, one.reason) for one in look(runtime, 11, 11).news] == [(LATE, "referees")]
    with visit(runtime.paths) as db:
        db.execute("UPDATE core.games SET tip_at = tip_at + INTERVAL 30 MINUTE WHERE game_id = ?", [LATE])
    assert [(one.game_id, one.reason) for one in look(runtime, 11, 12).news] == [(LATE, "schedule")]


def test_five_changes_in_a_minute_make_one_waiting_request(runtime: Runtime) -> None:
    look(runtime, 11)
    for step in range(5):
        add_lineup_row(runtime.paths, at(11) + timedelta(seconds=10 * step), EARLY, KNICKS, 1000 + step)
        request_runs.request(runtime.paths, runtime.settings, at(11) + timedelta(seconds=10 * step + 1))
    assert waiting(runtime) == [(EARLY, "news", "lineups")]
    assert [status for _, _, status in requests(runtime.paths)] == ["replaced"] * 4 + ["waiting"]


def test_new_odds_are_never_news(runtime: Runtime) -> None:
    from tests.features.helpers import add_odds_snapshot

    look(runtime, 11)
    add_odds_snapshot(runtime.paths, 1, EARLY, at(11, 5))
    assert look(runtime, 11, 6).count == 0


def test_a_postponed_game_loses_its_requests_and_gets_no_more(runtime: Runtime) -> None:
    look(runtime, 10)
    with visit(runtime.paths) as db:
        db.execute("UPDATE core.games SET status = 'postponed' WHERE game_id = ?", [EARLY])
    gone = look(runtime, 10, 1)
    assert [(one.game_id, one.kind) for one in gone.dropped] == [(EARLY, "morning")]
    assert requests(runtime.paths) == [(EARLY, "morning", "skipped"), (LATE, "morning", "waiting")]
    assert [one.game_id for one in look(runtime, 17).scored] == [LATE]


def test_a_game_played_the_day_after_it_was_postponed_has_its_scored_runs_that_day(runtime: Runtime) -> None:
    for hour, minute in ((10, 0), (17, 0), (19, 15)):
        look(runtime, hour, minute)
    # Fifteen minutes before the tip it is put off to one o'clock the next afternoon.
    tip = at(13) + timedelta(days=1)
    with visit(runtime.paths) as db:
        db.execute(
            "UPDATE core.games SET game_date = ?, tip_at = ? WHERE game_id = ?",
            [DAY + timedelta(days=1), tip, EARLY],
        )

    def asked(moment: datetime) -> list[tuple[str, str]]:
        done = request_runs.request(runtime.paths, runtime.settings, moment)
        return [(one.game_id, one.kind) for one in done.scored]

    assert asked(tip - timedelta(hours=3)) == [(EARLY, "morning")]
    # The run lane is told that a cutoff's runs are still to come, and then that they have been asked for.
    within = timedelta(minutes=runtime.settings.jobs.runs.start_within_minutes)
    with visit(runtime.paths) as db:
        assert queue.scored_to_come(db, tip - timedelta(minutes=60), within)
    assert asked(tip - timedelta(minutes=60)) == [(EARLY, "afternoon")]
    with visit(runtime.paths) as db:
        assert not queue.scored_to_come(db, tip - timedelta(minutes=59), within)
    assert asked(tip - timedelta(minutes=15)) == [(EARLY, "pre_tip")]
    assert asked(tip - timedelta(minutes=14)) == []


def test_nothing_is_asked_of_a_game_that_has_tipped(runtime: Runtime) -> None:
    look(runtime, 19)
    add_lineup_row(runtime.paths, at(19, 40), EARLY, KNICKS, 1628973)
    assert look(runtime, 19, 41).news == ()


def test_a_new_active_model_runs_again_every_game_run_with_the_one_before(runtime: Runtime) -> None:
    look(runtime, 10)
    with visit(runtime.paths) as db:
        # The early game's morning run is made. The late game's still waits.
        early = queue.claim_next(db, at(10, 1))
        assert early is not None and early.game_id == EARLY
        queue.finish(db, early.request_id, queue.DONE, at(10, 2), run_id="run_1")
        db.execute(
            "INSERT INTO model.model_versions (model_version_id, component, status, fitted_at)"
            " VALUES ('ff_fs_test_20261214', 'fitted_features', 'active', ?)",
            [at(11, 5)],
        )
    news = look(runtime, 11, 6).news
    assert [(one.game_id, one.reason) for one in news] == [(EARLY, "model_version")]
    assert look(runtime, 11, 7).news == ()


def test_a_new_active_model_before_the_first_cutoff_asks_for_no_run(runtime: Runtime) -> None:
    """The Monday check makes the week's fits active at about 6 AM. No game has been run yet that
    day, and the morning runs will read the new fits."""
    look(runtime, 6)
    with visit(runtime.paths) as db:
        db.execute(
            "INSERT INTO model.model_versions (model_version_id, component, status, fitted_at)"
            " VALUES ('ff_fs_test_20261214', 'fitted_features', 'active', ?)",
            [at(6, 5)],
        )
    assert look(runtime, 6, 6).news == ()


def update_ran(runtime: Runtime, started: tuple[int, int], finished: tuple[int, int]) -> None:
    """Write the morning update's run in the run log."""
    run = run_log.start(
        runtime.paths,
        job_name=request_runs.UPDATE_JOB,
        lane="bulk",
        target=DAY,
        due_at=at(6),
        attempt=1,
        trigger="schedule",
        started_at=at(*started),
        code_commit=None,
        with_log=False,
    )
    run_log.finish(run, finished_at=at(*finished), status="success")


def test_a_morning_update_that_finishes_late_runs_again_the_games_run_before_it(runtime: Runtime) -> None:
    look(runtime, 10)
    with visit(runtime.paths) as db:
        early = queue.claim_next(db, at(10, 1))
        assert early is not None and early.game_id == EARLY
        queue.finish(db, early.request_id, queue.DONE, at(10, 2), run_id="run_1")
    assert look(runtime, 10, 3).news == ()
    update_ran(runtime, (10, 3), (10, 30))
    news = look(runtime, 10, 31).news
    # Only the game that was run before the update finished. The other is still waiting for its run.
    assert [(one.game_id, one.reason) for one in news] == [(EARLY, "features")]
    assert look(runtime, 10, 32).news == ()


def test_an_update_run_again_by_hand_runs_again_the_games_run_before_it(runtime: Runtime) -> None:
    """As after a box score of last night that was corrected, or one that came late."""
    update_ran(runtime, (6, 5), (6, 20))
    look(runtime, 10)
    with visit(runtime.paths) as db:
        early = queue.claim_next(db, at(10, 1))
        assert early is not None
        queue.finish(db, early.request_id, queue.DONE, at(10, 2), run_id="run_1")
    assert look(runtime, 10, 3).news == ()
    update_ran(runtime, (11, 0), (11, 10))
    assert [(one.game_id, one.reason) for one in look(runtime, 11, 11).news] == [(EARLY, "features")]
    assert look(runtime, 11, 12).news == ()


def test_a_morning_update_on_time_asks_for_nothing(runtime: Runtime) -> None:
    update_ran(runtime, (6, 5), (6, 20))
    assert look(runtime, 6, 21).count == 0
    assert len(look(runtime, 10).scored) == 2
    assert look(runtime, 10, 1).count == 0


def test_the_queue_is_written_down_for_the_watch_job(runtime: Runtime) -> None:
    look(runtime, 10)
    found = queue.read_summary(runtime.paths)
    assert found is not None and found["today"] == {"waiting": 2}
    assert [(one["game_id"], one["kind"]) for one in found["open"]] == [(EARLY, "morning"), (LATE, "morning")]


def test_the_queue_is_written_down_before_the_run_lane_can_change_it(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Written after the visit, it could take the place of what the run lane wrote since."""
    write_summary = queue.write_summary
    turned_away: list[bool] = []

    def run_lane() -> None:
        try:
            with visit(runtime.paths, timeout=0):
                turned_away.append(False)
        except DatabaseBusyError:
            turned_away.append(True)

    def write(*what: Any) -> None:
        other = threading.Thread(target=run_lane)
        other.start()
        other.join()
        write_summary(*what)

    monkeypatch.setattr(queue, "write_summary", write)
    look(runtime, 10)
    assert turned_away == [True]
