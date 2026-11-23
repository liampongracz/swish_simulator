"""The J1 probe, with the Mac's tools stood in for. No test here sleeps a computer or edits a crontab."""

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scripts.probe_j1 import analysis, mac, report, ticks
from scripts.probe_j1.__main__ import app
from scripts.probe_j1.ticks import Expected, Tick

T0 = datetime(2026, 11, 20, 19, 0, tzinfo=UTC)


def minute(number: float) -> datetime:
    return T0 + timedelta(minutes=number)


def starts(
    minutes: list[int], lanes: tuple[str, ...] = ticks.LANES, **fields: str | int | None
) -> list[Tick]:
    """A start of each lane two seconds into each of these minutes."""
    return [
        Tick(
            at=minute(number) + timedelta(seconds=2),
            lane=lane,
            late_seconds=2.0,
            start_seconds=0.3,
            **(fields if lane == "fetch" else {}),  # type: ignore[arg-type]
        )
        for number in minutes
        for lane in lanes
    ]


def armed(wake: int = 5, end: int = 10, **fields: str | int) -> Expected:
    """A test armed half a minute in, with its wake and its end at these minutes."""
    return Expected(
        name="sleep-1", armed_at=minute(0.5), wake_at=minute(wake), end_at=minute(end), **fields  # type: ignore[arg-type]
    )  # fmt: skip


# The crontab.


def test_the_probes_lines_join_a_crontab_and_leave_it_as_it_was() -> None:
    mine = "MAILTO=me\n0 9 * * * /usr/local/bin/backup"
    lines = mac.cron_lines("/Users/me/projects/NBA_SIM/swish_sim", "/Users/me/cron.log", ticks.LANES)
    assert len(lines) == 6
    assert lines[1] == (
        '* * * * * cd "/Users/me/projects/NBA_SIM/swish_sim" && .venv/bin/python -m scripts.probe_j1 '
        'tick fetch >> "/Users/me/cron.log" 2>&1'
    )
    with_probe = "\n".join([mine, *lines])
    assert mac.without_block(with_probe) == mine
    assert mac.without_block(mine) == mine
    assert mac.without_block("\n".join(lines)) == ""


def test_install_and_remove_only_run_on_a_mac(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The same answer on every computer the tests run on, so that on the Mac no command reaches its tools.
    monkeypatch.setattr(sys, "platform", "linux")
    runner = CliRunner()
    for command in (["install", "--yes"], ["remove"], ["sleep-test"], ["lid-test"], ["set-wake"]):
        result = runner.invoke(app, command)
        assert result.exit_code == 1
        assert "runs only on the Mac" in result.output


# What the Mac's tools print.


def test_the_power_and_the_lid_are_read_from_the_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = {
        mac.PMSET: "Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t100%; charged; 0:00 remaining\n",
        mac.IOREG: '+-o IOPMrootDomain\n    | "AppleClamshellState" = No\n',
    }
    monkeypatch.setattr(mac, "run", lambda arguments, **_: (0, answers[arguments[0]]))
    assert (mac.power(), mac.lid()) == ("power", "open")
    answers[mac.PMSET] = "Now drawing from 'Battery Power'\n"
    answers[mac.IOREG] = '"AppleClamshellState" = Yes'
    assert (mac.power(), mac.lid()) == ("battery", "closed")
    monkeypatch.setattr(mac, "run", lambda arguments, **_: (1, "no such tool"))
    assert (mac.power(), mac.lid()) == (None, None)


def test_the_sleep_log_keeps_sleeps_and_wakes_in_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    stamp = "2026-11-20 {} -0500 {:<20}\t{}"
    log = "\n".join(
        [
            stamp.format("13:58:00", "Wake", "Wake from Normal Sleep [CDNVA] : due to UserActivity"),
            stamp.format("14:01:10", "Sleep", "Entering Sleep state due to 'Clamshell Sleep': Using AC"),
            stamp.format("14:01:12", "Assertions", "PID 371(powerd) Released InternalPreventSleep"),
            stamp.format("14:05:00", "DarkWake", "DarkWake from Normal Sleep [CDN] : due to RTC/Alarm"),
            "Time stamp                Domain              \tMessage",
        ]
    )
    monkeypatch.setattr(mac, "run", lambda arguments, **_: (0, log))
    monkeypatch.setenv("TZ", "UTC")
    lines = mac.sleep_log(minute(0), minute(10))
    assert len(lines) == 2
    assert lines[0].startswith("19:01:10  Sleep") and "Clamshell Sleep" in lines[0]
    assert lines[1].startswith("19:05:00  DarkWake") and "RTC/Alarm" in lines[1]


# Ticks.


def test_ticks_are_kept_for_each_lane_and_read_back_in_order(tmp_path: Path) -> None:
    kept = starts([1, 0], power="power", lid="open")
    for tick in kept:
        ticks.record(tmp_path, tick)
    # A line cut short when the Mac fell asleep is left out.
    with (tmp_path / "ticks" / "fetch.jsonl").open("a") as handle:
        handle.write('{"at": "2026-11-20T19:02')
    assert ticks.read(tmp_path) == sorted(kept, key=lambda tick: tick.at)
    assert ticks.last_at(tmp_path, "fetch") == minute(0) + timedelta(seconds=2)
    assert ticks.last_at(tmp_path / "nowhere", "fetch") is None
    assert [tick.power for tick in ticks.read(tmp_path, "fetch")] == ["power", "power"]
    assert [tick.power for tick in ticks.read(tmp_path, "bulk")] == [None, None]


def test_a_hold_is_due_only_just_after_a_wake_that_asked_for_one(tmp_path: Path) -> None:
    ticks.save_test(tmp_path, armed(hold_minutes=5))
    assert ticks.hold_due(tmp_path, minute(5) + timedelta(seconds=3)) == 5
    assert ticks.hold_due(tmp_path, minute(4.5)) == 5
    assert ticks.hold_due(tmp_path, minute(9)) == 0
    ticks.save_test(tmp_path, armed())
    assert ticks.hold_due(tmp_path, minute(5)) == 0


def test_the_repeating_wake_is_expected_every_morning_since_it_was_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticks.save_repeat(tmp_path, "05:55", 30, datetime(2026, 11, 20, 3, 0, tzinfo=UTC))
    now = datetime(2026, 11, 22, 5, 0, tzinfo=UTC)
    mornings = ticks.expected_wakes(tmp_path, now)
    assert [morning.name for morning in mornings] == ["morning-2026-11-20", "morning-2026-11-21"]
    assert mornings[0].wake_at == datetime(2026, 11, 20, 5, 55, tzinfo=UTC)
    assert mornings[0].armed_at == datetime(2026, 11, 20, 3, 0, tzinfo=UTC)
    assert mornings[1].armed_at == datetime(2026, 11, 20, 19, 55, tzinfo=UTC)
    assert mornings[1].end_at == datetime(2026, 11, 21, 6, 25, tzinfo=UTC)
    assert ticks.hold_due(tmp_path, datetime(2026, 11, 22, 5, 55, 4, tzinfo=UTC)) == 30
    ticks.save_repeat(tmp_path, None, 0, now)
    assert ticks.expected_wakes(tmp_path, now) == []


# Reading a wake from the ticks.


def test_a_mac_that_woke_and_stayed_awake() -> None:
    found = analysis.outcome(
        armed(hold_minutes=5), starts([0, 1, 5, 6, 7, 8, 9, 10, 11], power="power", lid="open"), minute(12)
    )
    assert found.started == [True, False, False, False, True, True, True, True, True, True]
    assert found.slept_at == minute(2)
    assert found.starts_while_asleep == 0
    assert found.woke_at == minute(5)
    assert (found.awake_minutes, found.awake_to_the_end) == (6, True)
    assert found.lanes_at_wake == 4
    assert (found.power, found.lid) == ("power", "open")
    assert found.finished


def test_a_mac_that_woke_for_a_minute_and_slept_again() -> None:
    kept = starts([0, 1, 2], power="power", lid="open") + starts([5], ("fetch",), power="power", lid="closed")
    found = analysis.outcome(armed(), kept, minute(12))
    assert found.slept_at == minute(3)
    assert found.woke_at == minute(5)
    assert (found.awake_minutes, found.awake_to_the_end) == (1, False)
    assert found.lanes_at_wake == 0
    assert found.lid == "closed"


def test_a_mac_that_did_not_wake() -> None:
    found = analysis.outcome(armed(), starts([0, 1, 12]), minute(13))
    assert found.slept_at == minute(2)
    assert found.woke_at is None
    assert (found.awake_minutes, found.awake_to_the_end) == (0, False)


def test_a_mac_that_woke_by_itself_before_the_wake_time() -> None:
    found = analysis.outcome(armed(), starts([0, 1, 3, 5, 6, 7, 8, 9, 10]), minute(12))
    assert found.slept_at == minute(2)
    assert found.starts_while_asleep == 1


def test_a_mac_that_never_fell_asleep() -> None:
    found = analysis.outcome(armed(), starts(list(range(12))), minute(12))
    assert found.slept_at is None
    assert found.woke_at == minute(5)


def test_a_test_that_is_still_under_way() -> None:
    found = analysis.outcome(armed(), starts([0, 1]), minute(3))
    assert not found.finished
    assert found.started == [True, False, False]


def test_a_held_mac_with_its_lid_closed() -> None:
    stay = armed(wake=6, end=6, hold_minutes=5, kind="stay", lid="closed", power="power")
    awake = analysis.outcome(stay, starts(list(range(8))), minute(8))
    assert awake.slept_at is None
    asleep = analysis.outcome(stay, starts([0, 1, 7]), minute(8))
    assert asleep.slept_at == minute(2)


def test_how_crons_starts_went() -> None:
    kept = starts([0, 1, 2]) + starts([3], ("fetch", "run"))
    found = analysis.cron(kept)
    assert found is not None
    assert (found.minutes, found.minutes_with_every_lane) == (4, 3)
    assert (found.late_median, found.late_worst) == (2.0, 2.0)
    assert analysis.cron([]) is None


# The page.


def test_the_summary_says_what_each_test_found(monkeypatch: pytest.MonkeyPatch) -> None:
    kept = starts([0, 1, 5], power="battery", lid="closed", held_minutes=5)
    held = analysis.outcome(armed(hold_minutes=5, lid="closed", power="power"), kept, minute(12))
    never = analysis.outcome(armed(lid="open", power="power"), starts([0, 1]), minute(12))
    stay = analysis.outcome(
        armed(wake=6, end=6, hold_minutes=5, kind="stay", lid="closed", power="power"),
        starts(list(range(8))),
        minute(8),
    )
    text = report.build(
        analysis.cron(kept),
        [(held, ["19:05:00  DarkWake  due to RTC/Alarm"]), (never, []), (stay, [])],
        "/Users/me/projects/NBA_SIM",
        "sleep 1",
        "",
        minute(12),
    )
    assert "lid closed, on power; wake at 7:05 PM, then held awake for 5 minutes" in text
    assert "It woke: a lane started at 7:05 PM, the first minute." in text
    assert "It stayed awake for 1 minute, then slept again." in text
    assert "The first start after the wake ran caffeinate." in text
    assert "It was on battery at the wake, not on power as arranged." in text
    assert "7:01 PM  #...#....." in text
    assert "19:05:00  DarkWake  due to RTC/Alarm" in text
    assert "It did not wake: no lane started from 7:05 PM to the end." in text
    assert "It stayed awake throughout: a lane started in every minute." in text
    assert "All 4 lanes started in 3 of those minutes." in text


def test_the_summary_before_anything_has_run() -> None:
    text = report.build(None, [], "/Users/me/projects/NBA_SIM", "", "", minute(0))
    assert "No lane has started yet." in text
    assert "No sleep test has been run yet." in text


# The commands that run anywhere.


def test_a_tick_from_cron_is_kept_and_reported(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mac, "run", lambda arguments, **_: (1, ""))
    # A tick is timed from when its program began, which for a test is when the tests were gathered.
    monkeypatch.setattr("scripts.probe_j1.__main__._BEGAN", datetime.now(UTC))
    runner = CliRunner()
    for lane in ticks.LANES:
        assert runner.invoke(app, ["tick", lane]).exit_code == 0
    folder = home / "data" / "test" / "probes" / "j1"
    kept = ticks.read(folder)
    assert sorted(tick.lane for tick in kept) == sorted(ticks.LANES)
    assert all(tick.start_seconds > 0 for tick in kept)

    status = runner.invoke(app, ["status"])
    assert status.exit_code == 0, status.output
    assert "Every lane is starting each minute." in status.output

    shown = runner.invoke(app, ["report"])
    assert shown.exit_code == 0, shown.output
    assert "Cron started a lane in 1 minute," in shown.output
    assert (folder / "summary.md").is_file()


def test_the_first_start_after_a_wake_holds_the_mac_awake(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = home / "data" / "test" / "probes" / "j1"
    now = datetime.now(UTC)
    ticks.record(
        folder, Tick(at=now - timedelta(minutes=4), lane="fetch", late_seconds=1.0, start_seconds=0.2)
    )
    ticks.save_test(
        folder,
        Expected("sleep-1", now - timedelta(minutes=5), now, now + timedelta(minutes=5), hold_minutes=5),
    )
    held: list[int] = []

    def keep_awake(seconds: int) -> bool:
        held.append(seconds)
        return True

    monkeypatch.setattr(mac, "run", lambda arguments, **_: (1, ""))
    monkeypatch.setattr(mac, "keep_awake", keep_awake)
    monkeypatch.setattr("scripts.probe_j1.__main__._BEGAN", now)
    runner = CliRunner()
    assert runner.invoke(app, ["tick", "fetch"]).exit_code == 0
    assert held == [300]
    assert ticks.read(folder, "fetch")[-1].held_minutes == 5
    # The next start, a minute later, is not just after a wake.
    monkeypatch.setattr("scripts.probe_j1.__main__._BEGAN", now + timedelta(minutes=1))
    assert runner.invoke(app, ["tick", "fetch"]).exit_code == 0
    assert held == [300]


def test_status_says_which_lanes_are_quiet(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # On the Mac, status also asks pmset and ioreg about the power, the lid and the wakes.
    monkeypatch.setattr(mac, "run", lambda arguments, **_: (1, ""))
    result = CliRunner().invoke(app, ["status"])
    assert result.exit_code == 0
    assert "fetch  has never started" in result.output
    assert "Not started in the last two minutes: fetch, react, run, bulk" in result.output
