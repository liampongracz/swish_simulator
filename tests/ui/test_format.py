"""How times, chances, lines and prices are written."""

from datetime import UTC, date, datetime, timedelta

import pytest

from swish.ui import format


def test_times_are_eastern() -> None:
    at = datetime(2025, 11, 20, 0, 30, 5, tzinfo=UTC)
    assert format.clock(at) == "7:30 PM" and format.clock(at, seconds=True) == "7:30:05 PM"
    assert format.day_and_clock(at) == "Wed Nov 19, 7:30 PM" and format.day_and_clock(None) == ""
    assert format.long_day(date(2025, 11, 9)) == "Sunday, November 9"


def test_an_eastern_day_is_an_hour_longer_when_the_clocks_go_back() -> None:
    start, end = format.eastern_day(date(2025, 11, 2))
    assert end.astimezone(UTC) - start.astimezone(UTC) == timedelta(hours=25)
    start, end = format.eastern_day(date(2025, 11, 19))
    assert (start.astimezone(UTC).hour, end - start) == (5, timedelta(days=1))


@pytest.mark.parametrize(
    ("seconds", "words"),
    [(0, "0 s"), (-3, "0 s"), (119, "119 s"), (150, "2 min"), (7199, "120 min"), (9000, "2.5 h"),
     (3 * 86400, "3 days")],
)  # fmt: skip
def test_a_length_of_time_is_in_the_unit_that_reads_best(seconds: float, words: str) -> None:
    assert format.span(timedelta(seconds=seconds)) == words


def test_chances_lines_and_prices() -> None:
    assert (format.percent(0.54321), format.percent(None)) == ("54.3%", "")
    assert [format.line(value) for value in (27.5, 27.7, 28, None)] == ["27.5", "27.5", "28.0", ""]
    assert [format.line(value, signed=True) for value in (-3.5, 3.4, 0.1, -0.2)] == [
        "-3.5",
        "+3.5",
        "PK",
        "PK",
    ]
    assert [format.american(value) for value in (1.909, 2.05, 2.0, None)] == ["-110", "+105", "+100", ""]


def test_counts_and_keys_as_words() -> None:
    assert (format.count(1, "game"), format.count(1200, "game")) == ("1 game", "1,200 games")
    assert format.count(2, "game has", "games have") == "2 games have"
    assert (format.words("run_projections"), format.words(None)) == ("run projections", "")


def test_only_a_word_that_says_how_something_stands_has_a_color() -> None:
    ok, failed, other = format.status_style(["ok", "failed", "replaced"])
    assert format.GREEN in ok and format.RED in failed and other == ""
    alive, paused, silent = format.status_style(["alive", "paused", "not being started"])
    assert format.GREEN in alive and format.AMBER in paused and format.RED in silent
