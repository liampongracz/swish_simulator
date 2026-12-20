"""The snapshot labels: which of a game's odds snapshots is its morning, afternoon, pre-tip or closing one."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from swish.common import EASTERN, OddsSettings, Paths
from swish.common.settings import load_settings
from swish.db import visit
from swish.parsers.builders.snapshot_labels import (
    AFTERNOON,
    CLOSING,
    INTERVAL,
    MORNING,
    PRE_TIP,
    Built,
    Taken,
    build,
    labels,
)
from swish.parsers.sources.odds import GAME_LINES, PROPS
from tests.helpers import repo_paths, seeded_database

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


GAME_ID = "0022600300"
LOADED = datetime(2026, 12, 2, 12, tzinfo=UTC)


def _game_with_snapshots(paths: Paths, taken: list[tuple[int, datetime]]) -> None:
    """The game on the schedule, and a game-line snapshot of it at each time, each as the collectors'
    pull for that time. Whatever labels them hasn't run."""
    with visit(paths) as db:
        db.execute(
            """
            INSERT INTO core.games (
                game_id, season, season_type, is_cup, game_date, tip_at, home_team_id, away_team_id,
                is_neutral_site, status, schedule_known_at, load_status, source, source_file_id,
                parser_version, loaded_at
            ) VALUES (?, 2026, 'regular', FALSE, ?, ?, 1610612743, 1610612747, FALSE, 'final', ?, 'none',
                      'nba_stats', 1, 1, ?)
            """,
            [GAME_ID, DAY, TIP, LOADED, LOADED],
        )
        for snapshot_id, slot_at in taken:
            db.execute(
                """
                INSERT INTO market.odds_snapshots VALUES (
                    ?, ?, 'game_lines', 'event', ?, ?, ?, ?, 'interval', false, false, 1, 0,
                    'odds_api', 1, 1, ?
                )
                """,
                [snapshot_id, GAME_ID, slot_at, slot_at, slot_at, START, LOADED],
            )


def _tipped(paths: Paths, at: datetime) -> None:
    """The game's play-by-play arrives, with the start of its first period at this time."""
    with visit(paths) as db:
        db.execute(
            """
            INSERT INTO core.events (
                game_id, action_number, order_number, period, clock_seconds, elapsed_seconds,
                action_type, sub_type, qualifiers, home_score, away_score, wall_clock_at, source,
                source_file_id, parser_version, loaded_at
            ) VALUES (?, 1, 10, 1, 720, 0, 'period', 'start', [], 0, 0, ?, 'nba_live', 1, 1, ?)
            """,
            [GAME_ID, at, LOADED],
        )


def _labels(paths: Paths) -> dict[int, tuple[str, bool]]:
    with visit(paths) as db:
        return {
            snapshot_id: (label, is_late)
            for snapshot_id, label, is_late in db.execute(
                "SELECT snapshot_id, snapshot_label, is_late_close FROM market.odds_snapshots"
            ).fetchall()
        }


def test_a_close_marked_late_is_looked_at_again_the_morning_its_real_tip_is_known(
    tmp_path: Path, rules: OddsSettings
) -> None:
    paths = seeded_database(tmp_path)
    # The closing calls were missed, and the last snapshot is 12 minutes before the books' start.
    _game_with_snapshots(paths, [(1, clock(18, 45)), (2, clock(18, 58))])
    that_evening = clock(19, 30)
    assert build(paths, rules, [GAME_ID], that_evening) == Built(in_play=0, relabeled=2)
    assert _labels(paths) == {1: (PRE_TIP, ON_TIME), 2: (CLOSING, LATE)}

    # The next morning the play-by-play has the real tip, 7 minutes after the close. No snapshot of
    # the game is new and it has its close, so nothing but the mark brings its labels up again.
    _tipped(paths, clock(19, 5))
    assert build(paths, rules, (), LATER) == Built(in_play=0, relabeled=1)
    assert _labels(paths) == {1: (PRE_TIP, ON_TIME), 2: (CLOSING, ON_TIME)}
    # Once it is right it is left alone.
    assert build(paths, rules, (), LATER) == Built(in_play=0, relabeled=0)


def test_a_close_that_is_late_by_the_real_tip_too_stays_marked_and_isnt_read_again(
    tmp_path: Path, rules: OddsSettings
) -> None:
    paths = seeded_database(tmp_path)
    _game_with_snapshots(paths, [(1, clock(18, 45)), (2, clock(18, 50))])
    assert build(paths, rules, [GAME_ID], clock(19, 30)) == Built(in_play=0, relabeled=2)
    assert _labels(paths)[2] == (CLOSING, LATE)

    # The real tip is 18 minutes after the close, so the calls were missed whichever start is used.
    _tipped(paths, clock(19, 8))
    assert build(paths, rules, (), LATER) == Built(in_play=0, relabeled=0)
    assert _labels(paths)[2] == (CLOSING, LATE)
