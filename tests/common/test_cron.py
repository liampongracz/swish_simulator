"""The crontab lines that start the lanes, the wake time, and the doctor's checks of both."""

import re
from pathlib import Path

import pytest

from swish.common import LANES, Environment, SwishError, cron
from swish.common.doctor import Status, check_cron, check_wake, run_doctor
from tests.helpers import make_paths

# What `pmset -g sched` prints on a Mac with the wake set, and with a one-off wake besides.
WAKE_SET = """Repeating power events:
  wakepoweron at 5:55AM every day
Scheduled power events:
 [0]  wake at 11/20/2026 13:00:00 by 'com.apple.alarm.user-visible-Weekly Usage Report'
"""
OTHER_WAKES = """Repeating power events:
  wakepoweron at 5:55AM weekdays only
  sleep at 11:00PM every day
Scheduled power events:
 [0]  wake at 11/20/2026 05:55:00 by 'com.apple.alarm.user-visible-Weekly Usage Report'
"""


def test_each_lane_has_a_line_that_starts_it_from_the_live_copy_every_minute(home: Path) -> None:
    paths = make_paths(home, Environment.DEV)

    line = cron.lane_line(paths, "fetch")

    assert line == (
        f"* * * * * [ -e {home}/swish_sim_live.hold ] || "
        f"PATH={cron.CRON_PATH} SWISH_ENV=live SWISH_HOME={home} "
        f"{home}/swish_sim_live/.venv/bin/swish lane fetch >> {home}/data/live/logs/cron.log 2>&1"
    )
    block = cron.block(paths).splitlines()
    assert block[0] == cron.BEGIN and block[-1] == cron.END
    assert block[1:-1] == [cron.lane_line(paths, lane) for lane in LANES]
    assert [line.split(" lane ")[1].split()[0] for line in block[1:-1]] == ["fetch", "react", "run", "bulk"]


def test_a_home_folder_with_a_space_in_its_name_is_quoted(tmp_path: Path) -> None:
    paths = make_paths(tmp_path / "NBA SIM", Environment.DEV)

    line = cron.lane_line(paths, "bulk")

    assert f"SWISH_HOME='{tmp_path}/NBA SIM' " in line
    assert f"'{tmp_path}/NBA SIM/swish_sim_live/.venv/bin/swish' lane bulk" in line


def test_the_lines_go_in_after_whatever_else_the_crontab_holds(home: Path) -> None:
    paths = make_paths(home, Environment.DEV)
    mine = "MAILTO=me\n# The backup\n0 3 * * * /usr/local/bin/backup\n"

    crontab = cron.with_block(mine, paths)

    assert crontab == mine + "\n" + cron.block(paths) + "\n"
    assert cron.missing_lanes(crontab, paths) == []
    # Putting them in again changes nothing, and taking them out leaves what was there.
    assert cron.with_block(crontab, paths) == crontab
    assert cron.without_block(crontab) == mine.rstrip("\n")
    assert cron.with_block("", paths) == cron.block(paths) + "\n"
    assert cron.without_block(cron.block(paths)) == ""


def test_a_crontab_whose_end_mark_is_gone_is_left_alone(home: Path) -> None:
    paths = make_paths(home, Environment.DEV)
    whole = cron.with_block("MAILTO=me\n", paths) + "0 3 * * * /usr/local/bin/backup\n"
    broken = whole.replace(cron.END + "\n", "")

    for change in (cron.without_block, lambda crontab: cron.with_block(crontab, paths)):
        with pytest.raises(SwishError, match=re.escape(f"after the last of swish's lines: {cron.END}")):
            change(broken)
    assert cron.without_block(whole) == "MAILTO=me\n\n0 3 * * * /usr/local/bin/backup"


def test_lines_written_for_another_home_folder_are_replaced(home: Path, tmp_path: Path) -> None:
    paths, moved = make_paths(home, Environment.DEV), make_paths(tmp_path / "moved", Environment.DEV)
    old = cron.with_block("0 3 * * * /usr/local/bin/backup\n", paths)
    assert cron.missing_lanes(old, moved) == list(LANES)

    crontab = cron.with_block(old, moved)

    assert crontab.count(cron.BEGIN) == 1 and str(home) not in crontab
    assert cron.missing_lanes(crontab, moved) == []
    assert crontab.startswith("0 3 * * * /usr/local/bin/backup\n")


def test_the_doctor_says_which_lanes_the_crontab_does_not_start(home: Path) -> None:
    paths = make_paths(home, Environment.DEV)
    # A computer without the crontab tool isn't the Mac the lanes run on, so nothing is said.
    assert check_cron(paths, None) is None

    none = check_cron(paths, "0 3 * * * /usr/local/bin/backup\n")
    assert none is not None and none.status is Status.WARN
    assert "the crontab doesn't start the lanes, so nothing runs by itself" in none.detail
    assert "`uv run swish cron install`" in none.detail

    whole = cron.with_block("", paths)
    found = check_cron(paths, whole)
    assert found is not None and found.status is Status.OK
    assert found.detail == "the crontab starts all four lanes from the live copy"

    # A line someone commented out, or one from before the lines changed form, counts as missing.
    edited = whole.replace(cron.lane_line(paths, "run"), "# " + cron.lane_line(paths, "run"))
    edited = edited.replace(" lane bulk >> ", " lane bulk > ")
    some = check_cron(paths, edited)
    assert some is not None and some.status is Status.WARN
    assert "the crontab lacks the line for: run, bulk, or has an older form of it" in some.detail


def test_the_wake_time_is_read_from_what_pmset_prints() -> None:
    assert cron.wakes_at(WAKE_SET, "05:55")
    assert not cron.wakes_at(WAKE_SET, "05:45")
    # A wake on weekdays only, a one-off wake at the same time and a repeating sleep are not it.
    assert not cron.wakes_at(OTHER_WAKES, "05:55")
    assert not cron.wakes_at(OTHER_WAKES, "23:00")
    assert not cron.wakes_at("", "05:55")
    assert cron.wakes_at("Repeating power events:\n  wakepoweron at 12:05PM every day\n", "12:05")
    assert cron.wakes_at("Repeating power events:\n  wake at 12:30AM every day\n", "00:30")
    assert cron.wake_command("05:55") == "sudo pmset repeat wakeorpoweron MTWRFSU 05:55:00"


def test_a_wake_time_is_read_on_the_24_hour_clock_too() -> None:
    for shown in ("5:55", "05:55", "05:55:00", "5:55 AM"):
        schedule = f"Repeating power events:\n  wakepoweron at {shown} every day\n"
        assert cron.wakes_at(schedule, "05:55"), shown
        assert not cron.wakes_at(schedule, "17:55") and not cron.wakes_at(schedule, "05:05"), shown
    evening = "Repeating power events:\n  wakepoweron at 17:55 every day\n"
    assert cron.wakes_at(evening, "17:55") and not cron.wakes_at(evening, "07:55")
    assert not cron.wakes_at("Repeating power events:\n  wakepoweron at 5:55PM every day\n", "05:55")


def test_only_the_repeating_wakes_count() -> None:
    line = "  wakepoweron at 5:55AM every day\n"
    assert not cron.wakes_at(f"Repeating power events:\nScheduled power events:\n{line}", "05:55")
    assert not cron.wakes_at(line, "05:55")
    assert cron.wakes_at(
        f"Scheduled power events:\n [0]  wake at 1\nRepeating power events:\n{line}", "05:55"
    )


def test_the_doctor_gives_the_command_that_sets_the_wake_time() -> None:
    assert check_wake("05:55", None) is None

    found = check_wake("05:55", WAKE_SET)
    assert found is not None and (found.status, found.detail) == (
        Status.OK,
        "the laptop wakes at 05:55 every day",
    )

    missing = check_wake("05:55", OTHER_WAKES)
    assert missing is not None and missing.status is Status.WARN
    assert "no daily wake at 05:55 is set, so a sleeping laptop misses the morning" in missing.detail
    assert "Run `sudo pmset repeat wakeorpoweron MTWRFSU 05:55:00`" in missing.detail


# The Mac's own tools. The names are looked up before `tests/conftest.py` puts its stand-ins over them.
READ_CRONTAB, WRITE_CRONTAB, READ_WAKE_SCHEDULE = (
    cron.read_crontab,
    cron.write_crontab,
    cron.read_wake_schedule,
)


def a_tool(folder: Path, monkeypatch: pytest.MonkeyPatch, name: str, script: str) -> None:
    """Put a stand-in for one of the system's tools first on the PATH."""
    tool = folder / name
    tool.write_text(f"#!/bin/sh\n{script}\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")


def test_only_a_crontab_that_is_not_there_counts_as_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a_tool(tmp_path, monkeypatch, "crontab", 'echo "0 3 * * * backup"')
    assert READ_CRONTAB() == "0 3 * * * backup\n"

    for said in ("crontab: no crontab for someone", "No crontab for someone"):
        a_tool(tmp_path, monkeypatch, "crontab", f'echo "{said}" >&2; exit 1')
        assert READ_CRONTAB() == ""

    a_tool(tmp_path, monkeypatch, "crontab", 'echo "crontab: Operation not permitted" >&2; exit 1')
    with pytest.raises(SwishError, match="could not be read: crontab: Operation not permitted"):
        READ_CRONTAB()

    a_tool(tmp_path, monkeypatch, "crontab", "exit 2")
    with pytest.raises(SwishError, match="could not be read: it ended with code 2 and said nothing"):
        READ_CRONTAB()


def test_a_crontab_that_can_not_be_changed_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a_tool(tmp_path, monkeypatch, "crontab", f'cat > "{tmp_path}/written"')
    WRITE_CRONTAB("0 3 * * * backup\n")
    assert (tmp_path / "written").read_text() == "0 3 * * * backup\n"

    a_tool(tmp_path, monkeypatch, "crontab", 'echo "crontab: Operation not permitted" >&2; exit 1')
    with pytest.raises(SwishError, match="could not be changed: crontab: Operation not permitted"):
        WRITE_CRONTAB("")


def test_a_tool_that_does_not_end_is_given_up_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cron, "_READ_SECONDS", 0.2)
    for name, read in (("crontab", READ_CRONTAB), ("pmset", READ_WAKE_SCHEDULE)):
        a_tool(tmp_path, monkeypatch, name, "exec sleep 30")
        with pytest.raises(SwishError, match="had not ended after"):
            read()


def test_the_doctor_goes_on_when_the_crontab_can_not_be_read(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused() -> str:
        raise SwishError("The crontab could not be read: Operation not permitted")

    monkeypatch.setattr(cron, "read_crontab", refused)
    monkeypatch.setattr(cron, "read_wake_schedule", lambda: WAKE_SET)

    found = {check.name: check for check in run_doctor()}

    assert found["cron"].status is Status.WARN
    assert "could not be read: Operation not permitted" in found["cron"].detail
    assert found["wake"].status is Status.OK
