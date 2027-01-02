"""The commands behind the alerts: `swish watch`, `morning-message`, `health`, `pulse`, `signal` and
`alerts`."""

import errno
import json
import os
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from typer.testing import CliRunner, Result

from swish.cli import app
from swish.common import EASTERN, Runtime, files
from swish.common.checkout import Checkout
from swish.common.settings import HealthchecksSettings, load_settings
from swish.db import migrate, visit
from swish.scheduler import alerts, awake, health, lanes, pulse, queries
from swish.scheduler import cli as scheduler_cli
from tests.helpers import REPO_ROOT, FakeClock, repo_paths
from tests.scheduler.helpers import (
    API_KEY,
    DAY,
    MORNING_URL,
    PULSE_URL,
    FakeWeb,
    eastern,
    jobs_of,
    minute,
    with_keys,
)

NOON = eastern(12, 0, 2)
LOW = "The Odds API says 1,200 credits remain, under the reserve of 2,000."


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    clock = FakeClock(NOON)
    monkeypatch.setattr(scheduler_cli, "new_clock", lambda: clock)
    return clock


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> FakeWeb:
    web = FakeWeb()
    monkeypatch.setattr(scheduler_cli, "web", lambda: web)
    return web


@pytest.fixture
def plain(home: Path, clock: FakeClock, web: FakeWeb) -> Runtime:
    """The real jobs file, a database, and no keys for Pushover or healthchecks.io."""
    paths = repo_paths(home)
    migrate(paths)
    checkout = Checkout(root=REPO_ROOT, kind="other checkout", commit="0123abc", changes=())
    return Runtime(paths=paths, checkout=checkout, settings=load_settings(paths))


@pytest.fixture
def runtime(plain: Runtime) -> Runtime:
    return with_keys(plain)


def swish(runtime: Runtime, *command: str) -> Result:
    return CliRunner().invoke(app, list(command), obj=runtime)


def credits(runtime: Runtime, remaining: int) -> None:
    counts = {"remaining": remaining, "used": 20_000 - remaining, "at": NOON.isoformat()}
    runtime.paths.odds_credits_file.write_text(json.dumps(counts))


def alert_rows(runtime: Runtime) -> list[tuple[object, ...]]:
    with visit(runtime.paths) as db:
        # alert_key, level, closed or not, send_count
        return [
            (row[1], row[2], row[8] is not None, row[10]) for row in db.execute(queries.ALERTS).fetchall()
        ]


def test_watch_opens_an_alert_sends_it_once_and_closes_it(
    runtime: Runtime, clock: FakeClock, web: FakeWeb
) -> None:
    assert swish(runtime, "watch").output == "0 opened, 0 closed, 0 sent to the phone, 0 open.\n"
    credits(runtime, 1200)
    clock.advance(60)

    found = swish(runtime, "watch")

    assert (found.exit_code, found.output) == (
        0,
        "Sent: swish: credits low\n1 opened, 0 closed, 1 sent to the phone, 1 open.\n",
    )
    ((title, text),) = web.messages
    assert title == "swish: credits low" and text.startswith(LOW)
    assert alert_rows(runtime) == [("credits_low", "now", False, 1)]

    # It is still low a minute later, and an hour later. Nothing more goes to the phone.
    for seconds in (60, 3600):
        clock.advance(seconds)
        assert swish(runtime, "watch").output == "0 opened, 0 closed, 0 sent to the phone, 1 open.\n"
    assert len(web.messages) == 1

    credits(runtime, 9000)
    clock.advance(60)
    assert swish(runtime, "watch").output == "0 opened, 1 closed, 0 sent to the phone, 0 open.\n"
    assert alert_rows(runtime) == [("credits_low", "now", True, 1)]


def test_a_message_that_cant_be_written_down_is_sent_once_and_not_every_minute(
    runtime: Runtime, clock: FakeClock, web: FakeWeb
) -> None:
    credits(runtime, 1200)
    runtime.paths.messages_file(clock.now().astimezone(EASTERN).date()).mkdir(parents=True)
    for _ in range(3):
        assert swish(runtime, "watch").exit_code == 0
        clock.advance(60)
    assert len(web.messages) == 1


def test_nothing_is_sent_while_nothing_could_remember_that_it_was(
    runtime: Runtime, clock: FakeClock, web: FakeWeb, monkeypatch: pytest.MonkeyPatch
) -> None:
    credits(runtime, 1200)

    def full(*_: object, **__: object) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    with monkeypatch.context() as patched:
        patched.setattr(alerts, "write_whole", full)
        assert swish(runtime, "watch").exit_code != 0
        assert swish(runtime, "morning-message", str(DAY)).exit_code != 0
    assert web.messages == []
    # Once there is room again it goes.
    clock.advance(60)
    assert swish(runtime, "watch").exit_code == 0
    assert len(web.messages) == 1


def test_a_watch_that_breaks_over_one_message_still_knows_that_the_one_before_it_went(
    runtime: Runtime, clock: FakeClock, web: FakeWeb, monkeypatch: pytest.MonkeyPatch
) -> None:
    credits(runtime, 1200)
    monkeypatch.setattr(files, "free_gb", lambda folder: 5.0)
    post = web.post

    def breaks_at_the_second(*what: Any, **more: Any) -> int:
        if web.messages:
            raise RuntimeError("The program was stopped.")
        return post(*what, **more)

    with monkeypatch.context() as patched:
        patched.setattr(web, "post", breaks_at_the_second)
        assert swish(runtime, "watch").exit_code != 0
    clock.advance(60)
    assert swish(runtime, "watch").exit_code == 0
    assert [title for title, _ in web.messages] == ["swish: credits low", "swish: disk low"]


def test_an_alert_in_the_night_waits_and_goes_with_the_morning_message(
    runtime: Runtime, clock: FakeClock, web: FakeWeb
) -> None:
    clock.time = eastern(23, 30, 2) - timedelta(days=1)
    credits(runtime, 1200)
    assert swish(runtime, "watch").output == "1 opened, 0 closed, 0 sent to the phone, 1 open.\n"
    clock.time = eastern(7, 30, 2)
    assert swish(runtime, "watch").output == "0 opened, 0 closed, 0 sent to the phone, 1 open.\n"
    assert web.messages == []

    sent = swish(runtime, "morning-message", str(DAY))

    assert sent.exit_code == 0, sent.output
    ((title, text),) = web.messages
    assert title == "swish: Thu Nov 19"
    assert text.splitlines() == [
        "2 things to look at.",
        f"- {LOW} Until there are more, only the labeled snapshots and the props are bought.",
        "- The morning chain's check step hasn't run today, so there is no health summary.",
    ]
    assert sent.output == text + "\n"
    book = alerts.read(runtime.paths)
    assert (book.morning_message_for, book.alerts[0].send_count, book.sent) == (DAY, 1, [])
    # The alert went with the message, so it doesn't follow it on its own.
    clock.advance(60)
    assert swish(runtime, "watch").output == "0 opened, 0 closed, 0 sent to the phone, 1 open.\n"
    assert len(web.messages) == 1


def test_the_morning_message_on_a_good_day_and_for_a_day_that_has_passed(
    runtime: Runtime, clock: FakeClock, web: FakeWeb
) -> None:
    clock.time = eastern(7, 30, 2)
    assert swish(runtime, "health", str(DAY)).exit_code == 0
    items = [health.Item(item.item, "ok", item.value) for item in health.read(runtime.paths, DAY) or []]
    health.write(runtime.paths, DAY, items, clock.now())

    assert swish(runtime, "morning-message", str(DAY)).output == "All good.\n"
    assert web.messages == [("swish: Thu Nov 19", "All good.")]

    # A laptop that was asleep for two days doesn't send the mornings it missed.
    late = swish(runtime, "morning-message", str(DAY - timedelta(days=1)))
    assert (late.exit_code, late.output) == (0, "The morning message for 2026-11-18 is not sent late.\n")
    assert len(web.messages) == 1


def test_a_morning_message_that_could_not_go_is_tried_again(
    runtime: Runtime, clock: FakeClock, web: FakeWeb
) -> None:
    clock.time = eastern(7, 30, 2)
    web.down = True

    failed = swish(runtime, "morning-message", str(DAY))

    assert failed.exit_code == 1
    assert "Not sent: Pushover gave no answer (ConnectionError)." in failed.output
    assert alerts.read(runtime.paths).morning_message_for is None

    web.down = False
    assert swish(runtime, "morning-message", str(DAY)).exit_code == 0
    assert alerts.read(runtime.paths).morning_message_for == DAY


def test_without_pushover_alerts_stay_unsent_and_status_says_so(
    plain: Runtime, clock: FakeClock, web: FakeWeb
) -> None:
    credits(plain, 1200)
    assert swish(plain, "watch").output == "1 opened, 0 closed, 0 sent to the phone, 1 open.\n"
    clock.advance(60)
    assert swish(plain, "watch").output == "0 opened, 0 closed, 0 sent to the phone, 1 open.\n"
    assert web.posts == []

    listed = swish(plain, "alerts")
    assert listed.output.splitlines() == [
        f"since Nov 19 12:00, not sent: {LOW} Until there are more, only the labeled snapshots and the "
        "props are bought.",
        "Pushover is not set up, so nothing reaches the phone.",
    ]

    morning = swish(plain, "morning-message")
    assert morning.exit_code == 0 and morning.output.endswith("Not sent: Pushover is not set up.\n")
    # The message is written down all the same, so there is a record of what it would have said.
    lines = plain.paths.messages_file(DAY).read_text().splitlines()
    assert [json.loads(line)["title"] for line in lines] == ["swish: Thu Nov 19"]

    # With the keys in place, the alert that was waiting goes.
    clock.advance(60)
    assert swish(with_keys(plain), "watch").output.startswith("Sent: swish: credits low\n")


def test_when_pushover_gives_no_answer_the_alert_waits_five_minutes_and_goes_then(
    runtime: Runtime, clock: FakeClock, web: FakeWeb
) -> None:
    credits(runtime, 1200)
    web.down = True

    failed = swish(runtime, "watch")

    assert failed.output == (
        "Not sent: swish: credits low\n"
        "  Pushover gave no answer (ConnectionError)\n"
        "1 opened, 0 closed, 0 sent to the phone, 1 open.\n"
    )
    for _ in range(4):
        clock.advance(60)
        assert swish(runtime, "watch").output == "0 opened, 0 closed, 0 sent to the phone, 1 open.\n"
    assert len(web.posts) == 1

    web.down = False
    clock.advance(60)
    assert swish(runtime, "watch").output.startswith("Sent: swish: credits low\n")
    assert alerts.read(runtime.paths).alerts[0].send_count == 1


def test_when_pushover_refuses_the_keys_the_alert_is_tried_once_an_hour(
    runtime: Runtime, clock: FakeClock, web: FakeWeb
) -> None:
    credits(runtime, 1200)
    web.answers["pushover"] = 400
    assert "Pushover answered 400" in swish(runtime, "watch").output
    for _ in range(59):
        clock.advance(60)
        swish(runtime, "watch")
    assert len(web.posts) == 1
    clock.advance(60)
    assert "Not sent: swish: credits low" in swish(runtime, "watch").output
    assert len(web.posts) == 2 and alerts.read(runtime.paths).alerts[0].sent_at is None


def test_health_prints_the_summary_and_keeps_it(runtime: Runtime) -> None:
    result = swish(runtime, "health")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "Health summary for 2026-11-19",
        "  warn pulls          2026-11-18 has no plan.",
        "  ok   games",
        "  ok   names",
        "  ok   coaches",
        "  ok   credits",
        "  fail lanes          Cron is not starting: fetch, react, run, bulk.",
        "  ok   morning_chain",
        "  ok   game_files",
        "  ok   runs",
        "  warn model          The fits of the week of 2026-11-16 haven't passed the Monday check, and "
        "each run says so in its record. None has yet. `uv run swish live run monday_chain.refit` checks "
        "them now.",
        "  ok   drift          Not worked out yet. `swish backtest live` does it each morning.",
        "  warn backups        No backup target is set, so the archive has only the copy on this laptop.",
        "  ok   disk",
    ]
    assert [item.item for item in health.read(runtime.paths, DAY) or []] == [
        "pulls",
        "games",
        "names",
        "coaches",
        "credits",
        "lanes",
        "morning_chain",
        "game_files",
        "runs",
        "model",
        "drift",
        "backups",
        "disk",
    ]
    with visit(runtime.paths) as db:
        rows = db.execute(queries.HEALTH_CHECKS).fetchall()
    assert [(row[0], row[1], row[2]) for row in rows] == [
        (DAY, "backups", "warn"),
        (DAY, "coaches", "ok"),
        (DAY, "credits", "ok"),
        (DAY, "disk", "ok"),
        (DAY, "drift", "ok"),
        (DAY, "game_files", "ok"),
        (DAY, "games", "ok"),
        (DAY, "lanes", "fail"),
        (DAY, "model", "warn"),
        (DAY, "morning_chain", "ok"),
        (DAY, "names", "ok"),
        (DAY, "pulls", "warn"),
        (DAY, "runs", "ok"),
    ]


def test_the_signal_commands(runtime: Runtime, plain: Runtime, web: FakeWeb) -> None:
    # A day with no plan has no games, so the pulse has nothing to send.
    assert swish(runtime, "pulse").output == "No signal is due.\n"

    sent = swish(runtime, "signal", "morning-chain")
    assert (sent.exit_code, sent.output) == (0, "Sent the morning chain's signal.\n")
    assert web.gets == [MORNING_URL]
    assert pulse.read(runtime.paths).morning_chain_at == NOON

    not_set_up = swish(plain, "signal", "morning-chain")
    assert (not_set_up.exit_code, not_set_up.output) == (0, "Not sent: healthchecks.io is not set up.\n")

    web.answers["hc-ping"] = 500
    failed = swish(runtime, "signal", "morning-chain")
    assert failed.exit_code == 1 and "Not sent: healthchecks.io answered 500." in failed.output
    assert MORNING_URL not in failed.output

    unknown = swish(runtime, "signal", "evening")
    assert unknown.exit_code == 2
    assert "There is no signal called evening. The one there is: morning-chain." in unknown.output


def test_alerts_test_tries_pushover_and_both_checks(runtime: Runtime, plain: Runtime, web: FakeWeb) -> None:
    assert swish(runtime, "alerts").output == "none\n"

    tried = swish(runtime, "alerts", "--test")

    assert tried.output.splitlines() == [
        "Pushover: sent.",
        "healthchecks.io, morning chain: sent.",
        "healthchecks.io, game day: sent.",
        "No signal is due now, so the game-day check is paused again until the next game day.",
    ]
    assert [url for url, _, _ in web.posts if "healthchecks" in url] == [
        "https://healthchecks.io/api/v3/checks/22222222-fake-fake-fake-222222222222/pause"
    ]
    assert web.messages == [("swish: test", "This is a test message from swish. Alerts will look like this.")]
    assert web.gets == [MORNING_URL, PULSE_URL]

    web.answers["pushover"] = 400
    web.answers["22222222"] = 404
    refused = swish(runtime, "alerts", "--test")
    assert refused.output.splitlines() == [
        "Pushover: not sent. Pushover answered 400.",
        "healthchecks.io, morning chain: sent.",
        "healthchecks.io, game day: not sent. healthchecks.io answered 404.",
    ]
    web.answers.clear()
    no_key = swish(with_keys(plain, api_key=False), "alerts", "--test").output.splitlines()
    assert no_key[-1] == (
        "No signal is due now, and without an API key swish can't pause the game-day check, so it will "
        "email in about 20 minutes. Pause it on its page at healthchecks.io."
    )

    assert swish(plain, "alerts", "--test").output.splitlines() == [
        "Pushover: not set up.",
        "healthchecks.io, morning chain: not sent. healthchecks.io is not set up.",
        "healthchecks.io, game day: not sent. healthchecks.io is not set up.",
    ]


def test_alerts_test_works_with_pushover_left_unset(plain: Runtime, web: FakeWeb) -> None:
    """Pushover is optional: healthchecks.io is tried in full without it, and nothing ends badly."""
    tried = swish(with_keys(plain, pushover=False), "alerts", "--test")

    assert tried.exit_code == 0, tried.output
    assert tried.output.splitlines() == [
        "Pushover: not set up.",
        "healthchecks.io, morning chain: sent.",
        "healthchecks.io, game day: sent.",
        "No signal is due now, so the game-day check is paused again until the next game day.",
    ]
    assert web.gets == [MORNING_URL, PULSE_URL]
    assert [(url, headers) for url, _, headers in web.posts] == [
        (
            "https://healthchecks.io/api/v3/checks/22222222-fake-fake-fake-222222222222/pause",
            {"X-Api-Key": API_KEY},
        )
    ]


def test_a_signal_or_a_pause_that_fails_is_in_the_run_log(
    runtime: Runtime, web: FakeWeb, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An API key that was taken back answers 401 every evening. Nothing but the run log would say why
    healthchecks.io goes on sending its email."""
    monkeypatch.setattr(awake, "last_timed_pull", lambda runtime, now: eastern(22, 40))
    jobs = jobs_of({"pulse": minute("fetch", "pulse")})
    runtime = replace(runtime, settings=runtime.settings.model_copy(update={"jobs": jobs}))
    clock.time = eastern(22, 40)
    assert lanes.run_lane(runtime, clock, "fetch").runs == []
    web.answers["/pause"] = 401
    clock.advance(120)
    (run,) = lanes.run_lane(runtime, clock, "fetch").runs
    assert (run.status, run.message) == (
        "failed",
        "The game-day check wasn't paused: healthchecks.io answered 401.",
    )
    web.answers.clear()
    clock.advance(60)
    assert lanes.run_lane(runtime, clock, "fetch").runs == []


def test_a_day_that_cannot_be_read_is_said_so(runtime: Runtime) -> None:
    for command in ("health", "morning-message"):
        done = swish(runtime, command, "yesterday")
        assert done.exit_code == 1
        assert str(done.exception) == '"yesterday" isn\'t a day swish can read. Write it like 2026-12-08.'


def test_status_shows_a_queue_file_that_cannot_be_read_as_that(runtime: Runtime) -> None:
    file = runtime.paths.run_queue_file
    file.parent.mkdir(parents=True, exist_ok=True)
    brief = {
        "request_id": 1, "game_id": "0022600201", "kind": "news", "reason": None, "status": "waiting",
        "cutoff_at": NOON.isoformat(), "due_at": NOON.isoformat(), "finished_at": None, "message": None,
    }  # fmt: skip
    whole = {"written_at": NOON.isoformat(), "open": [brief], "today": {"waiting": 1}, "gone_wrong": []}
    file.write_text(json.dumps(whole))
    assert "the news run of game 0022600201" in swish(runtime, "status").output
    for broken in (
        json.dumps(whole)[:80],
        "[]",
        json.dumps({"open": []}),
        json.dumps({**whole, "written_at": "noon"}),
        json.dumps({**whole, "open": [{"status": "waiting"}]}),
    ):
        file.write_text(broken)
        shown = swish(runtime, "status")
        assert shown.exit_code == 0, broken
        assert "Its file can't be read. The react lane writes it again each minute." in shown.output


def test_status_calls_a_lane_stopped_when_the_settings_do(runtime: Runtime, clock: FakeClock) -> None:
    runtime.paths.lanes.mkdir(parents=True, exist_ok=True)
    lanes._beat(runtime, "fetch", clock.now() - timedelta(minutes=8), "worked")
    assert "last started 8 minutes ago, NOT BEING STARTED" in swish(runtime, "status").output
    jobs = runtime.settings.jobs
    slower = jobs.model_copy(update={"alerts": jobs.alerts.model_copy(update={"lane_stopped_minutes": 10})})
    runtime = replace(runtime, settings=runtime.settings.model_copy(update={"jobs": slower}))
    assert "NOT BEING STARTED" not in swish(runtime, "status").output


def outside_watcher(runtime: Runtime) -> list[str]:
    """What `swish status` says of healthchecks.io."""
    lines = swish(runtime, "status").output.splitlines()
    return lines[next(at for at, line in enumerate(lines) if line.startswith("Healthchecks")) :]


def test_status_shows_when_healthchecks_was_last_signaled_and_when_it_is_paused(
    runtime: Runtime, plain: Runtime, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert outside_watcher(plain) == ["Healthchecks: not set up."]
    assert outside_watcher(runtime) == [
        "Healthchecks",
        "  morning chain  never signaled",
        "  game day       never signaled",
    ]

    last_tip = eastern(22, 40)
    monkeypatch.setattr(awake, "last_timed_pull", lambda runtime, now: last_tip)
    clock.time = eastern(6, 10)
    assert swish(runtime, "signal", "morning-chain").exit_code == 0
    clock.time = eastern(22, 40)
    assert swish(runtime, "pulse").output == "Sent the game-day signal.\n"
    clock.advance(120)
    assert outside_watcher(runtime) == [
        "Healthchecks",
        "  morning chain  last signaled Nov 19 06:10, 17 hours ago",
        "  game day       last signaled Nov 19 22:40, 2 minutes ago",
    ]

    assert "is paused until tomorrow's first signal" in swish(runtime, "pulse").output
    clock.advance(3600 * 9)
    assert outside_watcher(runtime)[2] == (
        "  game day       last signaled Nov 19 22:40, 9 hours ago, paused for 2026-11-19"
    )

    # The next game day's first signal starts the check again.
    last_tip += timedelta(days=1)
    clock.time = eastern(9, 0, 2) + timedelta(days=1)
    assert swish(runtime, "pulse").output == "Sent the game-day signal.\n"
    assert outside_watcher(runtime)[2] == "  game day       last signaled Nov 20 09:00, 0 seconds ago"


def test_status_says_what_is_missing_of_healthchecks_and_never_shows_an_address_or_the_key(
    runtime: Runtime, plain: Runtime
) -> None:
    no_key = with_keys(plain, api_key=False)
    assert outside_watcher(no_key)[-1] == (
        "  No API key is set, so the game-day check can't be paused after the last tip and will email "
        "every evening."
    )

    checks = HealthchecksSettings(morning_chain_url=SecretStr(MORNING_URL))
    local = plain.settings.local.model_copy(update={"healthchecks": checks})
    only_morning = replace(plain, settings=plain.settings.model_copy(update={"local": local}))
    assert outside_watcher(only_morning)[1:] == [
        "  morning chain  never signaled",
        "  game day       not set up",
    ]

    shown = "".join(swish(each, "status").output for each in (runtime, no_key, only_morning))
    for secret in (MORNING_URL, PULSE_URL, "11111111", "22222222", API_KEY):
        assert secret not in shown
