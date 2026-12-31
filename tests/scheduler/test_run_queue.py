"""The run queue: one request for each scored run, one waiting news request a game, and the order
the run lane takes them in."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from swish.common import EASTERN, Paths
from swish.db import visit
from swish.scheduler import queue
from tests.features.helpers import CELTICS, KNICKS, LAKERS, NUGGETS, add_game, database, eastern

DAY = date(2026, 12, 18)
# The early game tips at 7:30 in the evening and the late one at 10:30.
EARLY, LATE = "0022600401", "0022600402"
LATE_AFTER = timedelta(minutes=15)


def at(hour: int, minute: int = 0) -> datetime:
    return eastern(DAY, hour, minute)


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    add_game(paths, EARLY, DAY, KNICKS, CELTICS, status="scheduled", score=None, season=2026)
    add_game(paths, LATE, DAY, LAKERS, NUGGETS, status="scheduled", score=None, season=2026, tip_hour=22)
    return paths


def statuses(paths: Paths) -> list[tuple[str, str, str]]:
    with visit(paths) as db:
        found = db.execute(
            "SELECT game_id, kind, status FROM ops.run_requests ORDER BY request_id"
        ).fetchall()
    return [(str(game), str(kind), str(status)) for game, kind, status in found]


def test_a_scored_run_is_asked_for_once(paths: Paths) -> None:
    with visit(paths) as db:
        first = queue.enqueue_scored(db, EARLY, "morning", at(10), at(10, 1), at(10, 1))
        again = queue.enqueue_scored(db, EARLY, "morning", at(10), at(10, 2), at(10, 2))
        other_game = queue.enqueue_scored(db, LATE, "morning", at(10), at(10, 2), at(10, 2))
        other_run = queue.enqueue_scored(db, EARLY, "afternoon", at(17), at(17), at(17))

    assert first is not None and first.status == queue.WAITING and first.requested_by == "scheduler"
    assert first.cutoff_at == at(10) and first.due_at == at(10, 1)
    assert again is None
    assert other_game is not None and other_run is not None
    assert [one.request_id for one in (first, other_game, other_run)] == [1, 2, 3]


def test_a_scored_run_that_ended_is_not_asked_for_again(paths: Paths) -> None:
    with visit(paths) as db:
        first = queue.enqueue_scored(db, EARLY, "morning", at(10), at(10), at(10))
        assert first is not None
        queue.finish(db, first.request_id, queue.MISSED, at(10, 20), message="Too late.")
        assert queue.enqueue_scored(db, EARLY, "morning", at(10), at(10, 21), at(10, 21)) is None


def test_only_the_three_scored_runs_can_be_asked_for_as_scored(paths: Paths) -> None:
    with visit(paths) as db, pytest.raises(ValueError, match="isn't a scored run"):
        queue.enqueue_scored(db, EARLY, "news", at(10), at(10), at(10))


def test_five_news_events_in_a_minute_make_one_run(paths: Paths) -> None:
    with visit(paths) as db:
        for second, reason in enumerate(
            (queue.INJURY_REPORT, queue.LINEUPS, queue.REFEREES, queue.LINEUPS, queue.INJURY_REPORT)
        ):
            queue.enqueue_news(db, EARLY, reason, at(13) + timedelta(seconds=second))
        queue.enqueue_news(db, LATE, queue.LINEUPS, at(13))

        early = [row for row in statuses_of(db) if row[0] == EARLY]
        assert [status for _, _, status in early] == ["replaced"] * 4 + ["waiting"]
        taken = queue.claim_next(db, at(13, 1))
        assert taken is not None and taken.game_id == EARLY and taken.reason == queue.INJURY_REPORT
        replaced = queue.read(db, 1)
        assert replaced is not None and replaced.message == "A newer request, for lineups, took its place."


def statuses_of(db: duckdb.DuckDBPyConnection) -> list[tuple[str, str, str]]:
    found = db.execute("SELECT game_id, kind, status FROM ops.run_requests ORDER BY request_id").fetchall()
    return [(str(game), str(kind), str(status)) for game, kind, status in found]


def test_news_for_a_game_being_run_waits_for_its_own_run(paths: Paths) -> None:
    with visit(paths) as db:
        queue.enqueue_news(db, EARLY, queue.LINEUPS, at(13))
        running = queue.claim_next(db, at(13, 1))
        queue.enqueue_news(db, EARLY, queue.REFEREES, at(13, 1))

    assert running is not None and running.status == queue.RUNNING
    assert statuses(paths) == [(EARLY, "news", "running"), (EARLY, "news", "waiting")]


def test_what_if_first_then_scored_by_due_time_then_news_by_tip(paths: Paths) -> None:
    with visit(paths) as db:
        # News that came after the cutoff, which the scored runs won't read.
        queue.enqueue_news(db, LATE, queue.LINEUPS, at(10, 1))
        queue.enqueue_news(db, EARLY, queue.REFEREES, at(10, 2))
        queue.enqueue_scored(db, LATE, "morning", at(10), at(10, 3), at(10, 3))
        queue.enqueue_scored(db, EARLY, "morning", at(10), at(10, 2), at(10, 3))
        db.execute(
            "INSERT INTO ops.run_requests VALUES (9, ?, 'what_if', NULL, ?, ?, ?, 'ui', [7], NULL, 'waiting',"
            " NULL, NULL, NULL)",
            [EARLY, at(10, 4), at(10, 4), at(10, 4)],
        )

        order = []
        while (taken := queue.claim_next(db, at(10, 5))) is not None:
            order.append((taken.kind, taken.game_id))
            queue.finish(db, taken.request_id, queue.DONE, at(10, 5), run_id=f"run_{taken.request_id}")

    assert order == [
        ("what_if", EARLY),
        ("morning", EARLY),
        ("morning", LATE),
        ("news", EARLY),
        ("news", LATE),
    ]


def test_a_scored_request_replaces_the_news_it_will_read(paths: Paths) -> None:
    with visit(paths) as db:
        queue.enqueue_news(db, EARLY, queue.LINEUPS, at(9, 59))
        queue.enqueue_news(db, LATE, queue.LINEUPS, at(9, 59))
        queue.enqueue_scored(db, EARLY, "morning", at(10), at(10, 2), at(10, 2))
        # Asked for after the cutoff: the morning run of LATE won't see it.
        queue.enqueue_news(db, LATE, queue.REFEREES, at(10, 1))
        queue.enqueue_scored(db, LATE, "morning", at(10), at(10, 2), at(10, 2))
        replaced = queue.read(db, 1)

    assert statuses(paths) == [
        (EARLY, "news", "replaced"),
        (LATE, "news", "replaced"),
        (EARLY, "morning", "waiting"),
        (LATE, "news", "waiting"),
        (LATE, "morning", "waiting"),
    ]
    assert replaced is not None and replaced.message == "The morning run took its place."
    assert replaced.finished_at == at(10, 2)


def test_a_request_is_not_taken_before_it_is_due(paths: Paths) -> None:
    with visit(paths) as db:
        queue.enqueue_scored(db, EARLY, "pre_tip", at(19, 15), at(19, 16), at(19, 15))
        assert queue.claim_next(db, at(19, 15)) is None
        taken = queue.claim_next(db, at(19, 16))

    assert taken is not None and taken.kind == "pre_tip" and taken.cutoff_at == at(19, 15)


def test_a_news_request_is_cut_off_when_it_is_taken(paths: Paths) -> None:
    with visit(paths) as db:
        asked = queue.enqueue_news(db, EARLY, queue.INJURY_REPORT, at(13))
        taken = queue.claim_next(db, at(13, 7))

    assert asked.cutoff_at == at(13)
    assert taken is not None and taken.cutoff_at == at(13, 7) and taken.requested_at == at(13)


def test_a_finished_request_keeps_its_run_and_message(paths: Paths) -> None:
    with visit(paths) as db:
        queue.enqueue_news(db, EARLY, queue.LINEUPS, at(13))
        taken = queue.claim_next(db, at(13, 1))
        assert taken is not None
        queue.finish(db, taken.request_id, queue.DONE, at(13, 2), run_id="run_1")
        done = queue.read(db, taken.request_id)

    assert done is not None
    assert (done.status, done.run_id, done.finished_at, done.message) == ("done", "run_1", at(13, 2), None)


def test_a_scored_run_more_than_15_minutes_late_is_missed_and_news_takes_its_place(paths: Paths) -> None:
    with visit(paths) as db:
        queue.enqueue_scored(db, EARLY, "morning", at(10), at(10), at(10))
        queue.enqueue_scored(db, LATE, "morning", at(10), at(10), at(10))
        assert queue.expire_late_scored(db, at(10, 15), LATE_AFTER) == []
        missed = queue.expire_late_scored(db, at(10, 20), LATE_AFTER)
        news = queue.claim_next(db, at(10, 20))

    assert [(one.game_id, one.kind) for one in missed] == [(EARLY, "morning"), (LATE, "morning")]
    assert statuses(paths) == [
        (EARLY, "morning", "missed"),
        (LATE, "morning", "missed"),
        (EARLY, "news", "running"),
        (LATE, "news", "waiting"),
    ]
    assert news is not None and news.reason == queue.LATE
    with visit(paths) as db:
        first = queue.read(db, 1)
    assert first is not None and first.message is not None and "20 minutes after its cutoff" in first.message


def test_two_missed_runs_of_a_game_make_one_news_run(paths: Paths) -> None:
    with visit(paths) as db:
        queue.enqueue_scored(db, EARLY, "morning", at(10), at(10), at(10))
        queue.enqueue_scored(db, EARLY, "afternoon", at(17), at(17), at(17))
        queue.expire_late_scored(db, at(17, 30), LATE_AFTER)

    assert statuses(paths) == [
        (EARLY, "morning", "missed"),
        (EARLY, "afternoon", "missed"),
        (EARLY, "news", "waiting"),
    ]


def test_a_missed_run_of_a_game_that_has_tipped_gets_no_news_run(paths: Paths) -> None:
    with visit(paths) as db:
        queue.enqueue_scored(db, EARLY, "pre_tip", at(19, 15), at(19, 15), at(19, 15))
        queue.expire_late_scored(db, at(19, 31), LATE_AFTER)

    assert statuses(paths) == [(EARLY, "pre_tip", "missed")]


def test_a_postponed_game_loses_its_waiting_requests(paths: Paths) -> None:
    with visit(paths) as db:
        queue.enqueue_scored(db, EARLY, "morning", at(10), at(10), at(10))
        queue.enqueue_news(db, EARLY, queue.LINEUPS, at(10))
        queue.enqueue_news(db, LATE, queue.LINEUPS, at(10))
        assert queue.drop_for_game(db, EARLY, "The game was postponed.", at(10, 1)) == 2
        assert queue.drop_for_game(db, EARLY, "The game was postponed.", at(10, 2)) == 0

    assert statuses(paths) == [
        (EARLY, "morning", "skipped"),
        (EARLY, "news", "skipped"),
        (LATE, "news", "waiting"),
    ]


def test_games_that_tipped_or_came_off_the_schedule_lose_their_requests(paths: Paths) -> None:
    with visit(paths) as db:
        queue.enqueue_scored(db, EARLY, "pre_tip", at(19, 15), at(19, 15), at(19, 15))
        queue.enqueue_news(db, EARLY, queue.LINEUPS, at(19, 20))
        queue.enqueue_scored(db, LATE, "afternoon", at(17), at(19, 20), at(19, 20))
        assert queue.drop_for_games_gone(db, at(19, 29)) == []
        set_game_in(db, LATE, "postponed")
        gone = queue.drop_for_games_gone(db, at(19, 30))
        messages = [queue.read(db, one.request_id) for one in gone]

    assert statuses(paths) == [
        (EARLY, "pre_tip", "missed"),
        (EARLY, "news", "skipped"),
        (LATE, "afternoon", "skipped"),
    ]
    assert [one.message for one in messages if one] == [
        "The game tipped before the run started.",
        "The game has tipped.",
        "The game was postponed.",
    ]


def set_game_in(db: duckdb.DuckDBPyConnection, game_id: str, status: str) -> None:
    db.execute("UPDATE core.games SET status = ? WHERE game_id = ?", [status, game_id])


def test_a_request_left_running_is_taken_up_again_once(paths: Paths) -> None:
    with visit(paths) as db:
        queue.enqueue_scored(db, EARLY, "morning", at(10), at(10), at(10))
        assert queue.claim_next(db, at(10)) is not None
        # The run lane is stopped here. The next one finds the request still running.
        left = queue.recover(db, at(10, 2))
        assert [one.request_id for one in left.again] == [1] and left.closed == ()
        taken = queue.claim_next(db, at(10, 2))
        assert taken is not None and taken.request_id == 1 and taken.message == queue.TAKEN_UP_AGAIN
        # Stopped a second time: the request is what stops the lane.
        left = queue.recover(db, at(10, 4))
        failed = queue.read(db, 1)

    assert failed is not None and failed.status == queue.FAILED
    assert failed.message == "The run lane stopped twice while it ran."
    assert left == queue.Recovered(closed=(failed,))


def test_news_left_running_gives_way_to_newer_news_of_its_game(paths: Paths) -> None:
    with visit(paths) as db:
        for game_id in (EARLY, LATE):
            queue.enqueue_news(db, game_id, queue.LINEUPS, at(12))
            assert queue.claim_next(db, at(12)) is not None
        # The run lane is stopped, and one of the two games changes again before the next start.
        queue.enqueue_news(db, EARLY, queue.INJURY_REPORT, at(12, 1))
        left = queue.recover(db, at(12, 2))

    assert [one.game_id for one in left.again] == [LATE]
    [closed] = left.closed
    assert (closed.game_id, closed.status) == (EARLY, queue.REPLACED)
    assert closed.message == "A newer request, for injury report, took its place."
    assert sorted(statuses(paths)) == [
        (EARLY, "news", "replaced"), (EARLY, "news", "waiting"), (LATE, "news", "waiting"),
    ]  # fmt: skip


def test_the_summary_tells_what_waits_and_what_went_wrong(paths: Paths, home: Path) -> None:
    with visit(paths) as db:
        queue.enqueue_scored(db, EARLY, "morning", at(10), at(10), at(10))
        queue.enqueue_scored(db, LATE, "morning", at(10), at(10), at(10))
        taken = queue.claim_next(db, at(10))
        assert taken is not None
        queue.finish(db, taken.request_id, queue.FAILED, at(10, 1), message="The run's checks failed.")
        found = queue.summary(db, at(10, 2))

    assert found["today"] == {"failed": 1, "waiting": 1}
    assert [(one["game_id"], one["kind"], one["status"]) for one in found["open"]] == [
        (LATE, "morning", "waiting")
    ]
    assert [(one["game_id"], one["message"]) for one in found["gone_wrong"]] == [
        (EARLY, "The run's checks failed.")
    ]

    assert queue.read_summary(paths) is None
    queue.write_summary(paths, found)
    assert queue.read_summary(paths) == found
    # The same queue a minute later is not written again.
    queue.write_summary(paths, {**found, "written_at": at(10, 3).isoformat()})
    assert queue.read_summary(paths) == found


def test_a_failure_is_told_of_until_the_next_morning_message_has_gone(paths: Paths) -> None:
    with visit(paths) as db:
        queue.enqueue_news(db, EARLY, queue.LINEUPS, at(1))
        taken = queue.claim_next(db, at(1))
        assert taken is not None
        # Just after one morning's message has gone, so the next morning's is the first to name it.
        failed = at(7, 32)
        queue.finish(db, taken.request_id, queue.FAILED, failed, message="No.")
        assert len(queue.summary(db, failed + timedelta(hours=24))["gone_wrong"]) == 1
        assert queue.summary(db, failed + timedelta(hours=25, minutes=1))["gone_wrong"] == []


@pytest.mark.parametrize(
    ("day", "hours"),
    [(date(2027, 3, 14), 23), (date(2027, 11, 7), 25)],
    ids=["clocks_go_forward", "clocks_go_back"],
)
def test_a_scored_run_is_asked_for_once_an_eastern_day_when_the_clocks_change(
    paths: Paths, day: date, hours: int
) -> None:
    """The day a scored run belongs to runs from one Eastern midnight to the next, which is 23 or 25
    hours on the Sundays the clocks change, both in the regular season."""
    midnight = datetime.combine(day, datetime.min.time(), tzinfo=EASTERN)
    start, end = queue.eastern_day(midnight + timedelta(hours=12))
    # Measured between instants: Python subtracts two Eastern times by their clocks.
    assert (start, end.astimezone(UTC) - start.astimezone(UTC)) == (midnight, timedelta(hours=hours))
    assert end == datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=EASTERN)
    late_that_night = end - timedelta(minutes=30)
    just_after = end + timedelta(minutes=30)
    with visit(paths) as db:
        first = queue.enqueue_scored(db, EARLY, "pre_tip", late_that_night, late_that_night, late_that_night)
        again = queue.enqueue_scored(db, EARLY, "pre_tip", late_that_night, late_that_night, late_that_night)
        next_day = queue.enqueue_scored(db, EARLY, "pre_tip", just_after, just_after, just_after)
    assert first is not None and again is None and next_day is not None
