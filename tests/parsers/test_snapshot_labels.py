"""The snapshot labels: which of a game's odds snapshots is its morning, afternoon, pre-tip or closing one."""

from datetime import UTC, date, datetime, timedelta

import pytest

from swish.common import EASTERN, OddsSettings
from swish.common.settings import load_settings
from swish.parsers.builders.snapshot_labels import (
    AFTERNOON,
    CLOSING,
    INTERVAL,
    MORNING,
    PRE_TIP,
    Taken,
    labels,
)
from swish.parsers.sources.odds import GAME_LINES, PROPS
from tests.helpers import repo_paths

DAY = date(2026, 12, 2)


def clock(hour: int, minute: int = 0, second: int = 0) -> datetime:
    """A time on the game's day, Eastern."""
    return datetime(2026, 12, 2, hour, minute, second, tzinfo=EASTERN).astimezone(UTC)


# The game is listed for 7:00 PM, and the books have it start at 7:10.
TIP = clock(19)
START = clock(19, 10)
# The morning after.
LATER = datetime(2026, 12, 3, 12, tzinfo=UTC)
LATE, ON_TIME = True, False


@pytest.fixture(scope="module")
def rules(tmp_path_factory: pytest.TempPathFactory) -> OddsSettings:
    return load_settings(repo_paths(tmp_path_factory.mktemp("home"))).collectors.odds


def live(number: int, slot: datetime, after: int = 3, start: datetime = START) -> Taken:
    """A live snapshot, fetched a few seconds after the time it was made for."""
    return Taken(number, slot, slot + timedelta(seconds=after), start)


def bought(number: int, slot: datetime, start: datetime = START) -> Taken:
    """A bought snapshot, which The Odds API stamps a few minutes before the time asked for."""
    return Taken(number, slot, slot - timedelta(minutes=4, seconds=22), start, is_historical=True)


def test_a_days_game_lines_are_labeled_by_the_time_each_was_made_for(rules: OddsSettings) -> None:
    taken = [
        live(1, clock(9, 45)),
        live(2, clock(10)),
        live(3, clock(10, 15)),
        live(4, clock(17)),
        live(5, clock(17, 15)),
        live(6, clock(18, 45)),
        live(7, clock(19, 5)),
        live(8, clock(19, 9)),
    ]

    assert labels(taken, GAME_LINES, DAY, TIP, None, rules, LATER) == {
        1: (INTERVAL, ON_TIME),
        2: (MORNING, ON_TIME),
        3: (INTERVAL, ON_TIME),
        4: (AFTERNOON, ON_TIME),
        5: (INTERVAL, ON_TIME),
        6: (PRE_TIP, ON_TIME),
        7: (INTERVAL, ON_TIME),
        8: (CLOSING, ON_TIME),
    }


def test_the_last_snapshot_is_the_close_only_once_the_game_has_started(rules: OddsSettings) -> None:
    taken = [live(6, clock(18, 45)), live(7, clock(19, 5))]

    assert labels(taken, GAME_LINES, DAY, TIP, None, rules, clock(19, 9, 59))[7] == (INTERVAL, ON_TIME)
    assert labels(taken, GAME_LINES, DAY, TIP, None, rules, START)[7] == (CLOSING, ON_TIME)


def test_props_are_labeled_by_the_time_their_run_is_priced(rules: OddsSettings) -> None:
    taken = [
        bought(1, clock(10, 15)),
        live(2, clock(17, 15)),
        live(3, clock(18, 45)),
        live(4, clock(19, 9)),
    ]

    assert labels(taken, PROPS, DAY, TIP, None, rules, LATER) == {
        1: (MORNING, ON_TIME),
        2: (AFTERNOON, ON_TIME),
        3: (PRE_TIP, ON_TIME),
        4: (CLOSING, ON_TIME),
    }
    # Until 30 November 2026 the live props were pulled at the cutoff itself.
    assert labels([live(1, clock(17))], PROPS, DAY, TIP, None, rules, clock(18))[1] == (AFTERNOON, ON_TIME)


def test_a_game_that_tips_early_has_an_earlier_afternoon(rules: OddsSettings) -> None:
    tip, start = clock(15, 30), clock(15, 40)
    lines = [live(1, clock(14, 30), start=start), live(2, clock(17), start=start)]
    props = [live(1, clock(14, 45), start=start), live(2, clock(15, 15), start=start)]

    assert labels(lines, GAME_LINES, DAY, tip, None, rules, clock(15))[1] == (AFTERNOON, ON_TIME)
    assert labels(props, PROPS, DAY, tip, None, rules, clock(15, 20)) == {
        1: (AFTERNOON, ON_TIME),
        2: (PRE_TIP, ON_TIME),
    }


def test_a_live_snapshot_fetched_long_after_its_time_doesnt_count_for_it(rules: OddsSettings) -> None:
    in_time, too_late = live(1, clock(17), after=300), live(2, clock(17), after=301)
    # A bought one is what The Odds API held at that time, however old.
    old = Taken(3, clock(17), clock(13), START, is_historical=True)

    found = labels([in_time, too_late, old], GAME_LINES, DAY, TIP, None, rules, clock(18))
    assert found == {1: (AFTERNOON, ON_TIME), 2: (INTERVAL, ON_TIME), 3: (AFTERNOON, ON_TIME)}


def test_a_snapshot_made_for_no_time_is_an_interval_one(rules: OddsSettings) -> None:
    taken = [Taken(1, None, clock(17, 0, 2), START)]
    assert labels(taken, GAME_LINES, DAY, TIP, None, rules, clock(18)) == {1: (INTERVAL, ON_TIME)}


def test_a_game_with_no_listed_tip_has_no_pre_tip_snapshot(rules: OddsSettings) -> None:
    taken = [live(1, clock(17)), live(2, clock(18, 45))]
    assert labels(taken, GAME_LINES, DAY, None, None, rules, clock(18, 50)) == {
        1: (AFTERNOON, ON_TIME),
        2: (INTERVAL, ON_TIME),
    }


def test_a_close_taken_long_before_the_start_is_late_and_loses_its_other_label(rules: OddsSettings) -> None:
    taken = [live(1, clock(17)), live(2, clock(18, 45))]

    assert labels(taken, GAME_LINES, DAY, TIP, None, rules, LATER) == {
        1: (AFTERNOON, ON_TIME),
        2: (CLOSING, LATE),
    }
    # Ten minutes before the start is not late, and a second more is.
    for seconds, late in ((0, ON_TIME), (-1, LATE)):
        just = [Taken(1, clock(19), clock(19, 0, 0) + timedelta(seconds=seconds), START)]
        assert labels(just, GAME_LINES, DAY, TIP, None, rules, LATER)[1] == (CLOSING, late)


def test_a_close_bought_in_several_calls_is_several_closing_snapshots(rules: OddsSettings) -> None:
    taken = [
        bought(1, clock(18, 45)),
        bought(2, clock(19, 9)),
        bought(3, clock(19, 9)),
        bought(4, clock(19, 9)),
    ]

    assert labels(taken, PROPS, DAY, TIP, None, rules, LATER) == {
        1: (PRE_TIP, ON_TIME),
        2: (CLOSING, ON_TIME),
        3: (CLOSING, ON_TIME),
        4: (CLOSING, ON_TIME),
    }


def test_the_real_tip_ends_the_pre_game_prices_when_it_comes_before_the_books_start(
    rules: OddsSettings,
) -> None:
    taken = [live(1, clock(19, 5)), live(2, clock(19, 9))]
    tipped_at = clock(19, 8, 30)

    assert labels(taken, GAME_LINES, DAY, TIP, tipped_at, rules, LATER) == {
        1: (CLOSING, ON_TIME),
        2: (INTERVAL, ON_TIME),
    }
    # The close is timed against the real tip: fifteen minutes before it is late.
    early = [live(1, clock(18, 53))]
    assert labels(early, GAME_LINES, DAY, TIP, tipped_at, rules, LATER)[1] == (CLOSING, LATE)


def test_a_game_with_no_pre_game_snapshot_has_no_close(rules: OddsSettings) -> None:
    after_the_start = [Taken(1, clock(19, 15), clock(19, 15, 2), START)]
    assert labels(after_the_start, GAME_LINES, DAY, TIP, None, rules, LATER) == {1: (INTERVAL, ON_TIME)}
    assert labels([], GAME_LINES, DAY, TIP, None, rules, LATER) == {}
