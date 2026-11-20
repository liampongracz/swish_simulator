"""The crontab lines that start the lanes, the wake time, and the doctor's checks of both."""

from pathlib import Path

from swish.common import LANES, Environment, cron
from swish.common.doctor import Status, check_cron, check_wake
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
