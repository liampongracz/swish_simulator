"""The daily health summary: each item, the file it is kept in and its rows in the database."""

import errno
import json
import os
import shutil
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from swish.archive import Archive
from swish.backtest import drift
from swish.cli import app
from swish.collectors import gaps, plans
from swish.collectors import watch as game_watch
from swish.collectors.fetcher import Fetcher
from swish.collectors.gaps import Gaps
from swish.collectors.plans import Attempt, PlannedPull
from swish.collectors.sources import games, schedule
from swish.common import LANES, Environment, GapSettings, Paths, Runtime, files
from swish.db import migrate, read_snapshot, visit, visit_log
from swish.features import read_registry
from swish.parsers import cli as parsers_cli
from swish.parsers import standing as parsers_standing
from swish.scheduler import health, lanes, queries, queue, refit, run_log
from swish.scheduler.health import Item
from tests.collectors.helpers import SETTINGS, SavedResponses, a_gap
from tests.collectors.test_audit import MONDAY, listing, monday_games, stats_file
from tests.collectors.test_audit import _ids as monday_ids
from tests.helpers import FakeClock, repo_paths
from tests.parsers.helpers import (
    CELTICS_KNICKS,
    LIVE,
    PLAY_BY_PLAY,
    REPORT_SPURS,
    SECOND_PLAY_BY_PLAY,
    SPURS_ROCKETS,
    WIZARDS_WOLVES,
    database,
    injury_report,
    raw,
    save,
    save_game,
    save_game_file,
    schedule_game,
)
from tests.scheduler import run_helpers
from tests.scheduler.helpers import CHAIN, DAY, Commands, daily, eastern, jobs_of, runtime_with
from tests.scheduler.run_helpers import EARLY, LATE, at, game_day

YESTERDAY = DAY - timedelta(days=1)
SEVEN = eastern(7, 0)
MINUTE = timedelta(minutes=1)


@pytest.fixture
def runtime(home: Path) -> Runtime:
    return runtime_with(home, CHAIN)


def beat(runtime: Runtime, at: datetime) -> None:
    runtime.paths.lanes.mkdir(parents=True, exist_ok=True)
    for lane in LANES:
        lanes._beat(runtime, lane, at, "worked")


def morning(runtime: Runtime, commands: Commands, until: datetime) -> None:
    """Start the bulk lane each minute from 6:00 AM."""
    at = eastern(6, 0, 2)
    while at <= until:
        commands.clock.time = at
        lanes.run_lane(runtime, commands.clock, "bulk", runner=commands)
        at += MINUTE


def test_a_home_where_nothing_has_run_yet(runtime: Runtime) -> None:
    items = health.summarize(runtime, DAY, SEVEN)

    assert [(item.item, item.status, item.message) for item in items] == [
        ("pulls", "warn", f"{YESTERDAY} has no plan."),
        ("games", "warn", "The database hasn't been made yet, so no game is loaded."),
        ("names", "ok", None),
        ("coaches", "ok", None),
        ("credits", "ok", None),
        ("lanes", "fail", "Cron is not starting: fetch, react, run, bulk."),
        ("morning_chain", "ok", None),
        ("game_files", "ok", None),
        ("runs", "ok", None),
        ("model", "ok", None),
        ("drift", "ok", "Not worked out yet. `swish backtest live` does it each morning."),
        ("backups", "warn", "No backup target is set, so the archive has only the copy on this laptop."),
        ("disk", "ok", None),
    ]
    assert [health.line(item) for item in items[:6]] == [
        f"  warn pulls          {YESTERDAY} has no plan.",
        "  warn games          The database hasn't been made yet, so no game is loaded.",
        "  ok   names",
        "  ok   coaches",
        "  ok   credits",
        "  fail lanes          Cron is not starting: fetch, react, run, bulk.",
    ]


def test_the_lanes_item_names_a_silent_lane_a_job_that_timed_out_and_a_long_wait(runtime: Runtime) -> None:
    beat(runtime, SEVEN)
    assert health.lane_health(runtime, DAY, SEVEN).status == "ok"

    lanes._beat(runtime, "run", SEVEN - 6 * MINUTE, "worked")
    silent = health.lane_health(runtime, DAY, SEVEN)
    assert (silent.status, silent.message) == ("fail", "Cron is not starting: run.")
    assert silent.value["last_start"]["run"] == (SEVEN - 6 * MINUTE).isoformat()

    beat(runtime, SEVEN)
    started = eastern(6, 0, day=YESTERDAY)
    run = run_log.start(
        runtime.paths,
        job_name="morning_chain.parse",
        lane="bulk",
        target=YESTERDAY,
        due_at=started,
        attempt=1,
        trigger="schedule",
        started_at=started,
        code_commit="0123abc",
    )
    run_log.finish(run, finished_at=started + 30 * MINUTE, status="timed_out")
    slow = health.lane_health(runtime, DAY, SEVEN)
    assert (slow.status, slow.message) == ("warn", "Since yesterday morning 1 job ran into the time limit.")
    assert slow.value["timed_out"] == ["morning_chain.parse"]


TRACKING, MATCHUPS, BOX_SCORE = "boxscoreplayertrackv3", "boxscorematchupsv3", "boxscoretraditionalv3"


def pulled(runtime: Runtime, ended: dict[tuple[str | None, str], str]) -> None:
    """Yesterday's plan with a pull of each game's file here, and how its one try ended. A file of no
    game is one of the day's own."""
    planned = [
        PlannedPull(
            collector="games", source="nba_stats", endpoint=endpoint, game_id=game_id,
            game_date=YESTERDAY if game_id else None, reason="scheduled", due_at=SEVEN - timedelta(hours=1),
        )
        for game_id, endpoint in ended
    ]  # fmt: skip
    plan = plans.write_plan(runtime.paths, YESTERDAY, planned, True, SEVEN)
    for pull in plan.pulls:
        result = ended[pull.game_id, pull.endpoint]
        path = f"nba_stats/{pull.endpoint}/{pull.game_id}.json.gz" if result == "saved" else None
        if path is not None:
            file = runtime.paths.archive / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"{}")
        detail = "" if path else "the away team has no players listed"
        at = SEVEN - timedelta(minutes=30)
        plans.record_attempt(
            runtime.paths,
            YESTERDAY,
            Attempt(pull_id=pull.pull_id, at=at, result=result, detail=detail, path=path),
        )


def test_a_file_the_source_gave_part_of_is_counted_and_not_warned_of_while_it_is_asked_for_again(
    runtime: Runtime,
) -> None:
    """The NBA listed no visiting players in the tracking and matchup files of two Lakers home games in
    December 2026, and the summary warned every morning of what the daily run was already asking for."""
    pulled(
        runtime, {(EARLY, BOX_SCORE): "saved", (EARLY, TRACKING): "rejected", (EARLY, MATCHUPS): "rejected"}
    )
    item = health.pulls(runtime, DAY, SEVEN)
    assert (item.status, item.message) == ("ok", None)
    assert item.value["by_status"] == {"done": 1, "failed": 2} and item.value["asked_again"] == 2


def test_the_pulls_item_warns_of_a_failure_that_is_no_late_file(runtime: Runtime) -> None:
    pulled(
        runtime,
        {
            (EARLY, BOX_SCORE): "saved",
            (EARLY, TRACKING): "rejected",
            # The source couldn't be reached.
            (EARLY, MATCHUPS): "failed",
            # No good file of this game came at all.
            (LATE, BOX_SCORE): "rejected",
        },
    )
    item = health.pulls(runtime, DAY, SEVEN)
    assert item.status == "warn" and item.value["asked_again"] == 1
    assert item.message == "Of yesterday's 4 pulls, 0 were missed and 2 failed (nba_stats 2)."


def test_the_pulls_item_warns_of_a_file_of_no_game_that_is_turned_down_though_others_came(
    runtime: Runtime,
) -> None:
    pulled(runtime, {(None, "commonteamroster"): "saved", (None, "playerindex"): "rejected"})
    item = health.pulls(runtime, DAY, SEVEN)
    assert item.status == "warn" and item.value["asked_again"] == 0
    assert item.message == "Of yesterday's 2 pulls, 0 were missed and 1 failed (nba_stats 1)."


def test_the_pulls_item_warns_when_more_files_are_turned_down_than_the_daily_run_takes_on(
    runtime: Runtime,
) -> None:
    most = runtime.settings.collectors.gaps.recheck_at_most
    ended: dict[tuple[str | None, str], str] = {}
    for number in range(most + 1):
        game_id = f"00226{number:05d}"
        ended |= {(game_id, BOX_SCORE): "saved", (game_id, TRACKING): "rejected"}
    pulled(runtime, ended)
    item = health.pulls(runtime, DAY, SEVEN)
    assert item.status == "warn" and item.value["asked_again"] == 0


def test_a_visit_that_waited_long_for_the_database_is_a_warning(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    beat(runtime, SEVEN)
    note = visit_log.VisitNote(SEVEN, 1, "swish lane bulk", 95.4, 1.0, "swish lane react")
    monkeypatch.setattr(visit_log, "read", lambda paths, day: [note] if day == DAY else [])

    waited = health.lane_health(runtime, DAY, SEVEN)

    assert (waited.status, waited.value["longest_wait_seconds"]) == ("warn", 95.4)
    assert waited.message == "Since yesterday morning one visit waited 95 seconds for the database."


def test_the_morning_chain_item_tells_a_retry_from_a_step_that_failed(runtime: Runtime) -> None:
    commands = Commands(FakeClock(eastern(6, 0, 2)))
    commands.takes["collect"] = 20.0
    tries = iter([1, 0])
    commands.ends["collect"] = lambda log: next(tries)
    morning(runtime, commands, eastern(6, 10))

    retried = health.morning_chain(runtime, DAY, eastern(6, 10))
    assert (retried.status, retried.message) == ("warn", "This morning collect needed more than one try.")
    assert datetime.fromisoformat(retried.value["started_at"]) == eastern(6, 0, 2)
    assert retried.value["steps"]["collect"] == {"status": "success", "tries": 2, "seconds": 20}
    assert set(retried.value["steps"]) == {"collect", "buy_back", "parse", "score", "audit", "back_up"}
    assert health.chain_finished_at(runtime, DAY) is not None


def test_a_chain_with_a_failed_step_fails_and_names_what_was_skipped(runtime: Runtime) -> None:
    commands = Commands(FakeClock(eastern(6, 0, 2)))
    commands.ends["parse"] = 1
    morning(runtime, commands, eastern(7, 25))

    failed = health.morning_chain(runtime, DAY, eastern(7, 25))

    assert failed.status == "fail"
    assert failed.message == "In this morning's chain parse failed and score, audit was skipped."
    assert failed.value["steps"]["parse"]["tries"] == 4
    assert health.chain_finished_at(runtime, DAY) is None


def test_credits_under_the_reserve_and_a_full_disk_fail(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    reserve = runtime.settings.collectors.odds.reserve_credits
    counts = {"remaining": reserve - 500, "used": 17_500, "at": SEVEN.isoformat()}
    runtime.paths.odds_credits_file.write_text(json.dumps(counts))
    low = health.odds_credits(runtime, DAY, SEVEN)
    assert (low.item, low.status) == ("credits", "fail")
    assert low.message == f"{reserve - 500:,} Odds API credits remain, under the reserve of {reserve:,}."
    assert low.value == {
        "day": str(YESTERDAY),
        "reserve": reserve,
        "remaining": reserve - 500,
        "as_of": SEVEN.isoformat(),
    }

    monkeypatch.setattr(files, "free_gb", lambda folder: 12.4)
    (runtime.paths.archive / "a.json.gz").write_bytes(b"x" * 2048)
    full = health.disk(runtime, DAY, SEVEN)
    assert (full.status, full.message) == ("fail", "12 GB of disk is free, under the 20 GB needed.")
    assert full.value == {"free_gb": 12.4, "archive_gb": 0.0, "database_gb": 0.0}


def test_an_item_that_cannot_be_worked_out_is_a_failed_item(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(runtime: Runtime, day: date, now: datetime) -> Item:
        raise ValueError("a file is damaged")

    broken.__name__ = "odds_credits"
    monkeypatch.setattr(health, "ITEMS", (broken, health.disk))

    items = health.summarize(runtime, DAY, SEVEN)

    assert items[0] == Item("credits", "fail", {}, "The credits check broke: ValueError: a file is damaged")
    assert items[1].item == "disk"


def test_a_summary_that_cannot_be_saved_leaves_the_last_one_and_nothing_beside_it(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file left beside it had one name for every program that wrote the summary, so the check step and
    ``swish health`` typed by a person could write into each other's."""
    kept = [Item("disk", "ok", {"free_gb": 212.5})]
    health.write(runtime.paths, DAY, kept, SEVEN)

    def stopped(*_: object) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    with monkeypatch.context() as patched:
        patched.setattr(Path, "replace", stopped)
        with pytest.raises(OSError, match="No space left"):
            health.write(runtime.paths, DAY, [Item("disk", "fail", {})], SEVEN + MINUTE)

    assert health.read(runtime.paths, DAY) == kept
    file = runtime.paths.health_file(DAY)
    assert list(file.parent.iterdir()) == [file]


def test_the_summary_is_kept_in_a_file_and_in_the_database(runtime: Runtime) -> None:
    migrate(runtime.paths)
    assert health.read(runtime.paths, DAY) is None
    items = [
        Item("pulls", "warn", {"planned": 120, "by_status": {"done": 118, "missed": 2}}, "2 were missed."),
        Item("disk", "ok", {"free_gb": 212.5}),
    ]

    health.write(runtime.paths, DAY, items, SEVEN)
    health.load(runtime.paths, DAY, items, SEVEN)

    assert health.read(runtime.paths, DAY) == items
    with visit(runtime.paths) as db:
        rows = db.execute(queries.HEALTH_CHECKS).fetchall()
    assert [(row[0], row[1], row[2], json.loads(row[3]), row[4], row[5]) for row in rows] == [
        (DAY, "disk", "ok", {"free_gb": 212.5}, None, SEVEN),
        (
            DAY,
            "pulls",
            "warn",
            {"planned": 120, "by_status": {"done": 118, "missed": 2}},
            "2 were missed.",
            SEVEN,
        ),
    ]

    # Working a day out again replaces its rows.
    again = [Item("pulls", "ok", {"planned": 120}), items[1]]
    health.write(runtime.paths, DAY, again, SEVEN + MINUTE)
    health.load(runtime.paths, DAY, again, SEVEN + MINUTE)
    with visit(runtime.paths) as db:
        rows = db.execute(queries.HEALTH_CHECKS).fetchall()
    assert [(row[1], row[2], row[4], row[5]) for row in rows] == [
        ("disk", "ok", None, SEVEN + MINUTE),
        ("pulls", "ok", None, SEVEN + MINUTE),
    ]
    assert health.read(runtime.paths, DAY) == again


def _all_zero(whole: Any) -> None:
    for side in ("awayTeam", "homeTeam"):
        for name in ("distance", "touches", "passes"):
            whole["boxScorePlayerTrack"][side]["statistics"][name] = 0


def test_the_game_files_item_audits_the_seasons_games_so_far(
    runtime: Runtime, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing(monkeypatch)
    monday_games(home, SavedResponses())
    tuesday = MONDAY + timedelta(days=1)

    item = health.game_files(runtime, tuesday, SEVEN)
    assert (item.status, item.message) == ("ok", None)
    # The season's first game in the saved schedule is Monday's, and the audit reads up to yesterday.
    assert (item.value["from"], item.value["to"]) == (str(MONDAY), str(MONDAY))
    # Monday's eight games have files, and the audit reads all eight of each.
    assert (item.value["files_read"], item.value["new"], item.value["missing"]) == (8 * 8, [], 0)

    # Three weeks on Monday is still read. The audit of a week would have left it out by now.
    later = health.game_files(runtime, MONDAY + timedelta(days=21), SEVEN)
    assert (later.value["from"], later.value["files_read"]) == (str(MONDAY), 8 * 8)


def test_in_dev_the_game_files_item_is_about_lives_archive(
    runtime: Runtime, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing(monkeypatch)
    monday_games(home, SavedResponses())
    live, dev = (repo_paths(home, each) for each in (Environment.LIVE, Environment.DEV))
    shutil.copytree(runtime.paths.archive, live.archive, dirs_exist_ok=True)
    item = health.game_files(replace(runtime, paths=dev), MONDAY + timedelta(days=1), SEVEN)
    # Dev has no files of its own. The list of known gaps and the audit command are about live's too.
    assert (item.status, item.value["files_read"], item.value["missing"]) == ("ok", 8 * 8, 0)


def test_the_game_files_item_names_the_games_that_were_never_collected(
    runtime: Runtime, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing(monkeypatch)
    monday_games(home, SavedResponses())
    # Nothing was fetched after Monday. On Wednesday, Tuesday's games are last night's, which the daily
    # run fetches and the pulls item speaks for.
    wednesday = MONDAY + timedelta(days=2)
    assert health.game_files(runtime, wednesday, SEVEN).status == "ok"

    # A day later they are a day overdue, and the item says how to fetch them.
    item = health.game_files(runtime, wednesday + timedelta(days=1), SEVEN)
    tuesday = MONDAY + timedelta(days=1)
    never = item.value["never_collected"]
    assert item.status == "warn" and {each["day"] for each in never} == {str(tuesday)}
    assert item.message == (
        f"{len(never)} finished games from {tuesday} to {tuesday} have no files at all. "
        f"`uv run swish live collect games --from {tuesday} --to {tuesday}` fetches them."
    )


def test_the_game_files_item_is_quiet_while_a_file_is_being_asked_for_again(
    runtime: Runtime, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing(monkeypatch)
    transport = SavedResponses()
    first, second, *_ = monday_ids(transport)
    for game_id in (first, second):
        transport.for_game["boxscoreplayertrackv3", game_id] = stats_file(
            "boxscoreplayertrackv3", game_id, _all_zero
        )
    monday_games(home, transport)
    tuesday = MONDAY + timedelta(days=1)

    # The daily run asks for both again each day for a week, so there is nothing for a person to do.
    item = health.game_files(runtime, tuesday, SEVEN)
    assert (item.status, item.message, item.value["asked_again"]) == ("ok", None, 2)
    assert {each["game_id"] for each in item.value["new"]} == {first, second}
    assert item.value["left"] == []

    # A row in the list makes them known.
    listing(
        monkeypatch,
        a_gap(first, "boxscoreplayertrackv3", "hollow"),
        a_gap(second, "boxscoreplayertrackv3", "hollow"),
    )
    item = health.game_files(runtime, tuesday, SEVEN)
    assert (item.status, item.value["known"], item.value["new"]) == ("ok", 2, [])
    assert item.value["asked_again"] == 0


def test_the_game_files_item_warns_when_more_files_are_open_than_the_daily_run_takes_on(
    runtime: Runtime, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing(monkeypatch)
    transport = SavedResponses()
    first, second, *_ = monday_ids(transport)
    for game_id in (first, second):
        transport.for_game["boxscoreplayertrackv3", game_id] = stats_file(
            "boxscoreplayertrackv3", game_id, _all_zero
        )
    monday_games(home, transport)
    one = runtime.settings.collectors.gaps.model_copy(update={"recheck_at_most": 1})
    collectors = runtime.settings.collectors.model_copy(update={"gaps": one})
    strict = replace(runtime, settings=runtime.settings.model_copy(update={"collectors": collectors}))

    item = health.game_files(strict, MONDAY + timedelta(days=1), SEVEN)
    assert item.status == "warn" and len(item.value["left"]) == 2 and item.value["asked_again"] == 0
    assert item.message == (
        f"2 game files from {MONDAY} to {MONDAY} are missing or incomplete (such as {MONDAY} "
        f"{item.value['left'][0]['game']}, tracking box score: every tracking statistic is zero). "
        "That is more than the daily run takes on by itself, which is 1, so it has listed none of "
        "them: this many at once is usually a change at the NBA or a mistake in a check. "
        f"`uv run swish live collect audit --from {MONDAY} --to {MONDAY}` lists them."
    )
    # The morning message carries the line.
    assert health.line(item).startswith("  warn game_files     2 game files from")


def test_the_game_files_item_says_once_that_a_file_was_listed_as_a_gap(
    runtime: Runtime, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gaps, "load_seed", lambda paths: Gaps())
    transport = SavedResponses()
    first, *_ = monday_ids(transport)
    transport.for_game["boxscoreplayertrackv3", first] = stats_file("boxscoreplayertrackv3", first, _all_zero)
    monday_games(home, transport)
    paths = runtime.paths
    tuesday, wednesday = MONDAY + timedelta(days=1), MONDAY + timedelta(days=2)
    at_seven = [eastern(7, day=day) for day in (tuesday, wednesday, wednesday + timedelta(days=1))]
    health.write(paths, tuesday, [health.game_files(runtime, tuesday, at_seven[0])], at_seven[0])

    # The file is asked for again on Wednesday morning and comes back the same. That is its second day
    # of asking, which is enough here, so the daily run lists it before the check step.
    time = FakeClock(at_seven[1] - timedelta(minutes=40))
    [played] = [game for game in schedule.load_all(paths)[0].games if game.game_id == first]
    [tracking] = [file for file in games.FILES if file.endpoint == "boxscoreplayertrackv3"]
    Fetcher(paths, SETTINGS, Archive(paths, time), transport, time).run([games.job_for(played, tracking)])
    quick = GapSettings(list_after_days=2, recheck_at_most=40, reask_after_days=90, reask_at_most=5)
    settled = game_watch.settle(
        paths, schedule.load_all(paths), wednesday, quick, at_seven[1] - timedelta(minutes=30)
    )
    assert [gap.game_id for gap in settled.listed] == [first]

    item = health.game_files(runtime, wednesday, at_seven[1])
    assert item.status == "warn" and [each["game_id"] for each in item.value["listed"]] == [first]
    assert item.message == (
        "1 game file was added to the list of known gaps, after 7 days of asking the NBA for a whole one "
        f"({MONDAY} {settled.listed[0].game}, tracking box score: hollow). Nothing needs doing. "
        "`uv run swish live collect gaps` shows them."
    )
    assert (item.value["new"], item.value["known"], item.value["asked_again"]) == ([], 1, 0)
    health.write(paths, wednesday, [item], at_seven[1])

    # The next morning it is a known gap like any other, and the item doesn't say it again. What it
    # says then is about Tuesday's games, which this test never fetched.
    item = health.game_files(runtime, wednesday + timedelta(days=1), at_seven[2])
    assert item.value["listed"] == [] and item.message is not None
    assert "added to the list" not in item.message and " have no files at all." in item.message


def test_the_game_files_item_warns_of_a_row_of_the_list_that_no_longer_holds(
    runtime: Runtime, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing(monkeypatch)
    (first, *_) = monday_games(home, SavedResponses())
    listing(monkeypatch, a_gap(first, "boxscoreplayertrackv3", "hollow"))

    item = health.game_files(runtime, MONDAY + timedelta(days=1), SEVEN)
    assert item.status == "warn" and item.message is not None
    assert item.message == (
        f"1 row of the list of known gaps no longer holds ({MONDAY} AWY at HOM, tracking box score: it is "
        "listed as hollow, and the audit finds nothing wrong with it). Take each out of "
        "database/seeds/ops.source_gaps.csv, or change its kind if the copy "
        "still has something wrong."
    )
    assert item.value["stale"] == [
        {
            "game_id": first,
            "game": "AWY at HOM",
            "day": str(MONDAY),
            "file": "tracking box score",
            "kind": "hollow",
            "by_swish": False,
            "why": "it is listed as hollow, and the audit finds nothing wrong with it",
        }
    ]

    # A file listed as unavailable that the archive now holds is named too, whatever its season.
    listing(monkeypatch, a_gap(first, "boxscorematchupsv3"))
    item = health.game_files(runtime, MONDAY + timedelta(days=1), SEVEN)
    assert [each["why"] for each in item.value["stale"]] == [
        "it is listed as unavailable, and the archive now holds a good copy"
    ]


def parsed(runtime: Runtime, monkeypatch: pytest.MonkeyPatch, at: datetime) -> None:
    """Run every parser over what the archive has, at a time on the test's clock."""
    monkeypatch.setattr(parsers_cli, "new_now", lambda: at)
    CliRunner().invoke(app, ["parse", "daily"])


def test_the_games_item_tells_of_a_newly_held_game_and_of_the_files_that_wait_or_failed(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = database(runtime.paths.home)
    assert health.game_loads(runtime, DAY, SEVEN) == Item(
        "games",
        "ok",
        {"loaded": 0, "held": 0, "newly_held": [], "not_tried": 0, "files_waiting": {}, "files_failed": {}},
    )

    # One game with every file, one with box scores and no play-by-play, and one with no file at all.
    clock = FakeClock(SEVEN - timedelta(hours=3))
    save_game(paths, clock, SPURS_ROCKETS)
    save_game_file(paths, clock, SPURS_ROCKETS, PLAY_BY_PLAY, source=LIVE)
    save_game_file(paths, clock, SPURS_ROCKETS, SECOND_PLAY_BY_PLAY)
    save_game(paths, clock, CELTICS_KNICKS)
    schedule_game(paths, WIZARDS_WOLVES)
    parsed(runtime, monkeypatch, SEVEN - timedelta(hours=2))
    # Then an injury report that isn't a PDF, read and failed, and one that nothing has read for two hours.
    for content in (b"not a PDF", injury_report(REPORT_SPURS)):
        clock.advance(60)
        save(paths, clock, "injury_report", content, source="nba_injury", season="2025-26", extension="pdf")
        if content == b"not a PDF":
            parsed(runtime, monkeypatch, SEVEN - timedelta(hours=2))

    item = health.game_loads(runtime, DAY, SEVEN)

    assert (item.item, item.status) == ("games", "warn")
    assert item.value == {
        "loaded": 1,
        "held": 1,
        "newly_held": [
            {
                "game": CELTICS_KNICKS.game_id,
                "day": "2021-10-20",
                "step": "events",
                "why": "The archive has no good copy of the live play-by-play.",
            }
        ],
        "not_tried": 1,
        "files_waiting": {"injury_reports": 1},
        "files_failed": {"injury_reports": 1},
    }
    assert item.message == (
        "1 game newly held: 0022100005 at events. `swish parse held` gives each reason. "
        "1 final game from before yesterday has never been loaded. `swish parse daily` loads a game once "
        "its box score is in the archive. "
        "Files waiting over an hour to be read: injury_reports 1. `swish parse daily` reads them. "
        "Files that couldn't be read: injury_reports 1. `swish parse status` counts them, and "
        "ops.source_files.parse_error has each reason."
    )

    # The next morning the game is still on the held list, and the item no longer speaks of it.
    tomorrow = health.game_loads(runtime, DAY + timedelta(days=1), SEVEN + timedelta(days=1))
    assert (tomorrow.value["held"], tomorrow.value["newly_held"], tomorrow.value["loaded"]) == (1, [], 0)
    assert tomorrow.message is not None and "newly held" not in tomorrow.message


def test_the_names_item_speaks_when_more_names_wait_than_the_last_summary_had(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = database(runtime.paths.home)
    assert health.waiting_names(runtime, DAY, SEVEN) == Item("names", "ok", {"waiting": 0, "by_source": {}})

    # The injury report of a game, with none of its players in ref.players.
    clock = FakeClock(SEVEN - timedelta(hours=3))
    save_game(paths, clock, SPURS_ROCKETS)
    save(paths, clock, "playerindex", raw("nba_stats/playerindex_some_players"), season="2026-27")
    save(
        paths,
        clock,
        "injury_report",
        injury_report(REPORT_SPURS),
        source="nba_injury",
        season="2025-26",
        extension="pdf",
    )
    parsed(runtime, monkeypatch, SEVEN - timedelta(hours=2))

    item = health.waiting_names(runtime, DAY, SEVEN)
    assert item == Item(
        "names",
        "warn",
        {"waiting": 9, "by_source": {"nba_injury": 9}},
        "9 names wait for a match to a player (nba_injury 9). `swish parse names` lists them, and a line "
        "in database/seeds/ref.player_names.csv matches one.",
    )

    # The next morning the same nine wait, which the last summary has said.
    health.write(paths, DAY, [item], SEVEN)
    tomorrow = DAY + timedelta(days=1)
    assert health.waiting_names(runtime, tomorrow, SEVEN + timedelta(days=1)) == Item(
        "names", "ok", {"waiting": 9, "by_source": {"nba_injury": 9}}
    )


def test_the_coaches_item_speaks_of_a_team_the_nba_names_another_head_coach_for(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = database(runtime.paths.home)
    clock = FakeClock(SEVEN - timedelta(hours=3))
    roster = raw("nba_stats/commonteamroster_1610612747_2024-25")
    save(paths, clock, "commonteamroster", roster, season="2026-27", label="LAL")
    parsed(runtime, monkeypatch, SEVEN - timedelta(hours=2))

    assert health.head_coaches(runtime, DAY, SEVEN) == Item("coaches", "ok", {"teams": 1, "differ": []})

    with visit(paths) as db:
        db.execute("UPDATE ref.coach_spells SET coach = 'Darvin Ham' WHERE team = 'LAL' AND to_date IS NULL")
    item = health.head_coaches(runtime, DAY, SEVEN)
    assert item.value == {
        "teams": 1,
        "differ": [{"team": "LAL", "listed": "Darvin Ham", "named": "JJ Redick"}],
    }
    assert (item.status, item.message) == (
        "warn",
        "The NBA's rosters name another head coach than the list: LAL has JJ Redick and the list Darvin "
        "Ham. database/seeds/ref.coach_spells.csv needs the day the old one's time ended and a row for "
        "the new one.",
    )


def test_the_runs_item_counts_yesterdays_queue(home: Path) -> None:
    runtime = game_day(home)
    morning_after = at(6) + timedelta(days=1)
    day = run_helpers.DAY + timedelta(days=1)
    quiet = health.run_queue(runtime, day, morning_after)
    assert (quiet.item, quiet.status, quiet.value["scored"]) == ("runs", "ok", {})

    with visit(runtime.paths) as db:
        for game in (EARLY, LATE):
            queue.enqueue_scored(db, game, "morning", at(10), at(10), at(10))
        made = queue.claim_next(db, at(10))
        assert made is not None
        queue.finish(db, made.request_id, queue.DONE, at(10, 1), run_id="run_1")
        news = queue.enqueue_news(db, EARLY, queue.LINEUPS, at(12))
        queue.finish(db, news.request_id, queue.FAILED, at(12, 1), message="No.")
        # A what-if run that failed is counted apart and warns nobody.
        db.execute(
            "INSERT INTO ops.run_requests VALUES (9, ?, 'what_if', NULL, ?, ?, ?, 'ui', [7], NULL, 'failed',"
            " NULL, ?, 'No.')",
            [EARLY, at(14), at(14), at(14), at(14, 1)],
        )
    # The late game's morning run is still waiting in the morning after: the react lane, which would
    # have marked it missed, stopped.
    warned = health.run_queue(runtime, day, morning_after)
    assert (warned.status, warned.message) == (
        "warn",
        "Yesterday 1 news run failed and 1 run is still waiting or running.",
    )
    assert warned.value["what_if"] == {"failed": 1}

    with visit(runtime.paths) as db:
        queue.enqueue_news(db, EARLY, queue.REFEREES, at(18))
    stuck = health.run_queue(runtime, day, morning_after)
    assert stuck.message == "Yesterday 1 news run failed and 2 runs are still waiting or running."

    with visit(runtime.paths) as db:
        queue.expire_late_scored(db, at(10, 20), timedelta(minutes=15))
    failed = health.run_queue(runtime, day, morning_after)
    assert (failed.status, failed.message) == ("fail", "Yesterday 1 scored run was missed.")
    assert failed.value["scored"] == {"done": 1, "missed": 1}
    assert failed.value["news"] == {"failed": 1, "waiting": 2}
    assert failed.value["longest_wait_seconds"] == 0


def test_the_runs_item_says_how_long_a_run_waited_to_start(home: Path) -> None:
    """From when it was due until its run began. Each kind has a limit of its own in the jobs file."""
    runtime = game_day(home)
    alerts = runtime.settings.jobs.alerts
    morning_after, day = at(6) + timedelta(days=1), run_helpers.DAY + timedelta(days=1)

    def made(kind: str, due: datetime, minutes: float) -> None:
        with visit(runtime.paths) as db:
            if kind == queue.NEWS:
                queue.enqueue_news(db, EARLY, queue.LINEUPS, due)
            else:
                queue.enqueue_scored(db, EARLY, kind, due, due, due)
            request = queue.claim_next(db, due)
            assert request is not None
            started = due + timedelta(minutes=minutes)
            run_id = f"run_{request.request_id}"
            db.execute(
                "INSERT INTO output.projection_runs"
                " (run_id, game_id, run_type, cutoff_at, run_at, feature_set_id, n_sims, seed, stage,"
                " context_hash, runtime_seconds, checks_passed, checks)"
                " VALUES (?, ?, 'live', ?, ?, 'fs_test', 1, 1, 'stint', 'hash', 1, true, '{}')",
                [run_id, EARLY, due, started],
            )
            queue.finish(db, request.request_id, queue.DONE, started + MINUTE, run_id=run_id)

    made("morning", at(10), alerts.scored_wait_minutes)
    made(queue.NEWS, at(12), alerts.queue_wait_minutes)
    in_time = health.run_queue(runtime, day, morning_after)
    assert (in_time.status, in_time.message) == ("ok", None)
    assert in_time.value["longest_scored_wait_seconds"] == alerts.scored_wait_minutes * 60

    made("afternoon", at(17), alerts.scored_wait_minutes + 1)
    made(queue.NEWS, at(18), alerts.queue_wait_minutes + 2)
    late = health.run_queue(runtime, day, morning_after)
    assert (late.status, late.message) == (
        "warn",
        f"Yesterday a scored run waited {alerts.scored_wait_minutes + 1:.0f} minutes to start and a news "
        f"run waited {alerts.queue_wait_minutes + 2:.0f} minutes to start.",
    )


def test_the_model_item_says_whether_the_weeks_fits_passed_their_check(home: Path) -> None:
    plain = game_day(home)
    # Without the refit job on the list there is nothing to have passed.
    assert health.fitted_model(plain, date(2026, 12, 18), at(7)).status == "ok"
    jobs = jobs_of({"monday_chain.refit": {**daily("bulk", "06:00", "refit", "{date}"), "on": "monday"}})
    runtime = runtime_with(home, jobs)
    feature_set = read_registry(runtime.settings.features).feature_set_id

    none = health.fitted_model(runtime, date(2026, 12, 18), at(7))
    assert none.status == "warn" and none.message is not None and "None has yet." in none.message

    def activate(monday: date) -> None:
        with visit(runtime.paths) as db:
            db.execute(
                "UPDATE model.model_versions SET status = 'retired' WHERE component = 'fitted_features'"
            )
            db.execute(
                "INSERT INTO model.model_versions (model_version_id, component, status, fitted_at)"
                " VALUES (?, 'fitted_features', 'active', ?)",
                [refit.version_of(feature_set, monday), at(7)],
            )

    activate(date(2026, 12, 7))
    last_weeks = health.fitted_model(runtime, date(2026, 12, 18), at(7))
    assert last_weeks.status == "warn" and last_weeks.value["wanted"] == refit.version_of(
        feature_set, date(2026, 12, 14)
    )
    # On the Monday itself the check comes after the summary, so last week's fits still count.
    monday_morning = at(7) - timedelta(days=4)
    assert health.fitted_model(runtime, date(2026, 12, 14), monday_morning).status == "ok"
    activate(date(2026, 12, 14))
    assert health.fitted_model(runtime, date(2026, 12, 18), at(7)).status == "ok"
    # Sunday's summary, made up on the Monday after, is held to Sunday's week and not to the new one, whose
    # check is still to come.
    monday_after = at(7) + timedelta(days=3)
    assert health.fitted_model(runtime, date(2026, 12, 20), monday_after).status == "ok"
    assert health.fitted_model(runtime, date(2026, 12, 22), monday_after + timedelta(days=1)).status == "warn"
    # Made up later still, when the new week's have passed, it has nothing to warn of either.
    activate(date(2026, 12, 21))
    assert health.fitted_model(runtime, date(2026, 12, 20), monday_after + timedelta(days=1)).status == "ok"


def test_a_summary_takes_one_turn_at_the_database_and_reads_a_copy(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The items take a while over every file of the manifest, and the react lane waits for the database."""
    runtime = game_day(home)
    alone = [health.game_loads(runtime, DAY, SEVEN), health.waiting_names(runtime, DAY, SEVEN)]
    turns, looks = [], []
    standing = parsers_standing.standing

    def one_copy(paths: Paths) -> Any:
        turns.append(paths)
        return read_snapshot(paths)

    def free(db: Any, *given: Any) -> Any:
        with visit(runtime.paths, timeout=0):
            looks.append(given)
        return standing(db, *given)

    monkeypatch.setattr(health, "read_snapshot", one_copy)
    monkeypatch.setattr(parsers_standing, "standing", free)
    monkeypatch.setattr(health, "visit", lambda *_: pytest.fail("The summary held the live database."))
    items = {item.item: item for item in health.summarize(runtime, DAY, SEVEN)}
    assert (len(turns), len(looks)) == (1, 1)
    assert [items["games"], items["names"]] == alone
    assert not [item for item in items.values() if "check broke" in (item.message or "")]


def _drift_file(runtime: Runtime, day: date, *checks: dict[str, Any]) -> None:
    """What the scoring leaves each morning, written by its own code with some of its checks changed."""
    drift.update(runtime.paths, day, SEVEN)
    record = json.loads(runtime.paths.drift_file.read_text(encoding="utf-8"))
    for changed in checks:
        for one in record["checks"]:
            if (one["check"], one["stat"]) == (changed["check"], changed.get("stat")):
                one.update(changed)
    runtime.paths.drift_file.write_text(json.dumps(record), encoding="utf-8")


def test_the_drift_item_says_what_has_drifted_and_how_much_there_is_to_go_by(runtime: Runtime) -> None:
    _drift_file(runtime, DAY)
    item = health.drift(runtime, DAY, SEVEN)
    assert (item.status, item.message) == (
        "ok",
        "Gathering sample (0/30 bets, 0/200 player-games, 0/30 games).",
    )
    assert item.value["day"] == str(DAY) and len(item.value["checks"]) == 12

    # Enough bets and player-games, and games still to come: the fewest there are is what is said.
    enough = {"gathering": False, "n": 400, "status": "ok"}
    ranges = [
        {"check": check, "stat": stat, **enough}
        for check in ("coverage_50", "coverage_80")
        for stat in ("minutes", "points", "rebounds", "assists")
    ]
    _drift_file(
        runtime, DAY, {"check": "clv", **enough}, *ranges, {"check": "bias", "stat": "minutes", "n": 12},
        {"check": "bias", "stat": "margin", "n": 14}, {"check": "bias", "stat": "total", "n": 14},
    )  # fmt: skip
    assert health.drift(runtime, DAY, SEVEN).message == "Gathering sample (12/30 games)."

    # Both ranges are of player-games, and the one with the fewest is said, whichever it is.
    for fewest in ("coverage_50", "coverage_80"):
        of_fewest = {"check": fewest, "stat": "assists", "gathering": True, "n": 90}
        _drift_file(runtime, DAY, {"check": "clv", **enough}, *ranges, of_fewest)
        said = health.drift(runtime, DAY, SEVEN).message
        assert said == "Gathering sample (90/200 player-games, 0/30 games)."

    warned = {
        "check": "bias",
        "stat": "total",
        "status": "warn",
        "gathering": False,
        "says": "The total ran high.",
    }
    _drift_file(runtime, DAY, warned)
    assert health.drift(runtime, DAY, SEVEN) == replace(
        health.drift(runtime, DAY, SEVEN), status="warn", message="The total ran high."
    )
    failed = {"check": "clv", "status": "fail", "gathering": False, "says": "Below zero with 95% confidence."}
    _drift_file(runtime, DAY, warned, failed)
    item = health.drift(runtime, DAY, SEVEN)
    assert (item.status, item.message) == ("fail", "Below zero with 95% confidence. The total ran high.")


def test_the_drift_item_warns_of_a_file_nobody_has_written_for_days(runtime: Runtime) -> None:
    _drift_file(runtime, DAY - timedelta(days=2))
    assert health.drift(runtime, DAY, SEVEN).status == "ok"
    _drift_file(runtime, DAY - timedelta(days=3))
    item = health.drift(runtime, DAY, SEVEN)
    assert (item.status, item.message) == ("warn", "The drift alarm was last worked out 3 days ago.")
    # One that can't be read is a failed item, as any that can't be worked out is.
    runtime.paths.drift_file.write_text("{", encoding="utf-8")
    [broken] = [item for item in health.summarize(runtime, DAY, SEVEN) if item.item == "drift"]
    assert broken.status == "fail"


def reports_pulled(runtime: Runtime, came: int, not_there: int) -> None:
    """Yesterday's plan with injury reports only, and how many of them the host had."""
    planned = [
        PlannedPull(
            collector="injuries", source="nba_injury", endpoint="injury_report", season="2026-27",
            params={"report": str(number)}, slot_at=eastern(9, 0, day=YESTERDAY) + number * MINUTE,
            due_at=eastern(9, 0, day=YESTERDAY), timed=True, retry_at=(eastern(9, 10, day=YESTERDAY),),
            reason="scheduled",
        )
        for number in range(came + not_there)
    ]  # fmt: skip
    plan = plans.write_plan(runtime.paths, YESTERDAY, planned, True, SEVEN)
    for number, pull in enumerate(plan.pulls):
        path = f"nba_injury/{number}.pdf" if number < came else None
        if path is not None:
            file = runtime.paths.archive / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"%PDF")
        tried = Attempt(
            pull_id=pull.pull_id, at=eastern(9, 11, day=YESTERDAY), path=path, absent=path is None,
            result="saved" if path else "failed", detail="" if path else "no such file (403)",
        )  # fmt: skip
        plans.record_attempt(runtime.paths, YESTERDAY, tried)


def test_the_pulls_item_warns_when_the_host_says_it_has_few_of_a_game_days_injury_reports(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    game = schedule.Game(EARLY, "2026-27", YESTERDAY, "BOS", "PHI", schedule.FINISHED)
    games_on = [schedule.Schedule("2026-27", (game,), 1)]
    monkeypatch.setattr(schedule, "load_all", lambda paths: games_on)
    reports_pulled(runtime, came=0, not_there=57)
    item = health.pulls(runtime, DAY, SEVEN)
    assert (item.status, item.message) == (
        "warn",
        "The NBA's host said it doesn't have 57 of yesterday's 57 injury reports, which is also how it turns "
        "a computer away. Once it answers again, `uv run swish live collect backfill injuries --from "
        f"{YESTERDAY} --to {YESTERDAY}` fetches them.",
    )
    # On a day without games, as in the All-Star break, the NBA issues none.
    monkeypatch.setattr(schedule, "load_all", lambda paths: [])
    assert health.pulls(runtime, DAY, SEVEN).status == "ok"


def test_one_injury_report_the_nba_never_issued_is_no_warning(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    game = schedule.Game(EARLY, "2026-27", YESTERDAY, "BOS", "PHI", schedule.FINISHED)
    monkeypatch.setattr(schedule, "load_all", lambda paths: [schedule.Schedule("2026-27", (game,), 1)])
    reports_pulled(runtime, came=56, not_there=1)
    item = health.pulls(runtime, DAY, SEVEN)
    assert (item.status, item.value["by_status"]) == ("ok", {"done": 56, "unavailable": 1})
