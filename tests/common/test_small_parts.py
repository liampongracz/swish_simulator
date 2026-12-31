"""The small modules of common: heartbeats, job reports, prices, names and the clock."""

import json
import math
from datetime import UTC, datetime
from pathlib import Path

import pytest

from swish.common import (
    Environment,
    SystemClock,
    american_of,
    collecting_report,
    first_name_first,
    is_paused,
    read_heartbeat,
    report_run,
)
from tests.helpers import make_paths

# Heartbeats.

WHOLE = {"at": "2026-11-19T23:05:00+00:00", "state": "worked", "pid": 4321, "commit": "0123abc"}


def test_a_lanes_heartbeat_is_read_and_none_is_made_up(home: Path) -> None:
    paths = make_paths(home, Environment.TEST)
    file = paths.lane_heartbeat_file("fetch")
    assert read_heartbeat(paths, "fetch") is None
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps(WHOLE))

    found = read_heartbeat(paths, "fetch")

    assert found is not None
    assert (found.lane, found.at) == ("fetch", datetime(2026, 11, 19, 23, 5, tzinfo=UTC))
    assert (found.state, found.pid, found.commit) == ("worked", 4321, "0123abc")


@pytest.mark.parametrize(
    "text",
    [
        "",
        '{"at": "2026-',
        "null",
        "[1, 2]",
        '"text"',
        json.dumps(WHOLE | {"at": None}),
        json.dumps(WHOLE | {"at": 12}),
        json.dumps(WHOLE | {"at": "2026-11-19T23:05:00"}),
        json.dumps({"at": WHOLE["at"]}),
    ],
)
def test_a_heartbeat_that_isnt_whole_counts_as_none(home: Path, text: str) -> None:
    paths = make_paths(home, Environment.TEST)
    file = paths.lane_heartbeat_file("run")
    file.parent.mkdir(parents=True)
    file.write_text(text)
    assert read_heartbeat(paths, "run") is None


def test_a_lane_with_a_pause_file_is_paused(home: Path) -> None:
    paths = make_paths(home, Environment.TEST)
    assert not is_paused(paths, "bulk")
    paths.lane_pause_file("bulk").parent.mkdir(parents=True, exist_ok=True)
    paths.lane_pause_file("bulk").touch()
    assert is_paused(paths, "bulk") and not is_paused(paths, "run")


# Job reports.


def test_what_a_job_says_of_itself_adds_up_and_is_heard_only_inside_a_lane() -> None:
    report_run(rows=5, message="to nobody")
    with collecting_report() as outer:
        report_run(rows=2)
        report_run(rows=3, message="done", partial=True)
        with collecting_report() as inner:
            report_run(rows=9)
        report_run()
    assert (outer.rows, outer.message, outer.partial) == (5, "done", True)
    assert (inner.rows, inner.message, inner.partial) == (9, None, False)


# Prices.


def test_a_decimal_price_is_written_as_americans_write_it() -> None:
    prices = {2.0: 100, 1.5: -200, 3.4: 240, 1.909: -110, 1.01: -10000, 1001.0: 100000}
    assert {decimal: american_of(decimal) for decimal in prices} == prices


@pytest.mark.parametrize("decimal", [1.0, 0.5, 0.0, -2.0, math.inf, -math.inf, math.nan])
def test_a_price_that_has_no_american_odds_is_refused(decimal: float) -> None:
    with pytest.raises(ValueError, match="has no American odds"):
        american_of(decimal)


# Names.


@pytest.mark.parametrize(
    ("printed", "name"),
    [
        ("Durant, Kevin", "Kevin Durant"),
        ("Kevin Durant", "Kevin Durant"),
        ("Nembhard Jr., RJ", "RJ Nembhard Jr."),
        ("Udeh, Jr., Ernest", "Ernest Udeh, Jr."),
        ("Udeh, Ernest, Jr.", "Ernest Udeh, Jr."),
        ("Smith , Jabari , III", "Jabari Smith, III"),
        ("Jabari Smith, Jr.", "Jabari Smith, Jr."),
        ("", ""),
        # What a report cut short may hold.
        ("Jr.", "Jr."),
        ("Smith,", "Smith"),
        (", John", "John"),
        ("Smith, , John", "John Smith"),
        ("Smith, , Jr.", "Smith, Jr."),
        (", Jr.", ", Jr."),
    ],
)
def test_a_name_printed_last_name_first_is_turned_around(printed: str, name: str) -> None:
    assert first_name_first(printed) == name


# The clock.


def test_the_real_clock_gives_utc_and_never_waits_for_less_than_nothing() -> None:
    clock = SystemClock()
    before = clock.now()
    clock.sleep(-5)
    clock.sleep(0)
    assert before.tzinfo is UTC and 0 <= (clock.now() - before).total_seconds() < 5
