"""The closing line: a game's prices count only from before it started, and its close is the last
snapshot before the books' start, not the last one before the NBA's listed tip."""

import gzip
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from swish.parsers import LATE_CLOSE, closing, is_book_pre_game, is_pre_game, read_snapshot, real_tip
from tests.helpers import REPO_ROOT

RAW = REPO_ROOT / "tests" / "fixtures" / "raw"


def saved(name: str) -> Any:
    return json.loads(gzip.decompress((RAW / f"{name}.json.gz").read_bytes()))


def utc(day: int, hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, second, tzinfo=UTC)


@dataclass(frozen=True)
class Taken:
    """One snapshot's view of one game, as the odds parser will hand it over."""

    name: str
    taken_at: datetime
    starts_at: datetime


# A game the NBA lists for 7:00 PM Eastern, which the books have start at 7:10.
LISTED_TIP = utc(24, 0, 0)
BOOKS_START = utc(24, 0, 10)
A_DAY = [
    Taken("5:00 PM", utc(23, 22, 0), BOOKS_START),
    Taken("pre-tip, 15 minutes before the listed tip", utc(23, 23, 45), BOOKS_START),
    Taken("on the grid at the listed tip", LISTED_TIP, BOOKS_START),
    Taken("5 minutes before the books' start", utc(24, 0, 5), BOOKS_START),
    Taken("1 minute before the books' start", utc(24, 0, 9), BOOKS_START),
    # Once the game has started, The Odds API lists it at its real start, with in-play prices.
    Taken("in play", utc(24, 0, 20), utc(24, 0, 12)),
]


def test_the_close_is_the_snapshot_a_minute_before_the_books_start_after_the_listed_tip() -> None:
    close = closing(A_DAY)

    assert close is not None
    assert close.snapshot.name == "1 minute before the books' start"
    assert close.snapshot.taken_at > LISTED_TIP
    assert close.before_start == timedelta(minutes=1)
    assert not close.is_late


def test_a_snapshot_after_the_real_tip_never_counts() -> None:
    # The game really started at 7:12, after every pre-game snapshot: nothing changes.
    close = closing(A_DAY, tipped_at=utc(24, 0, 12))
    assert close is not None and close.snapshot.name == "1 minute before the books' start"

    # It started early, at 7:08, so the snapshot at 7:09 holds prices from after the tip.
    early = closing(A_DAY, tipped_at=utc(24, 0, 8))
    assert early is not None
    assert early.snapshot.name == "5 minutes before the books' start"
    assert early.before_start == timedelta(minutes=3)


def test_each_snapshot_is_judged_by_the_start_it_gave_the_game() -> None:
    # The books had the game at 6:40 PM Eastern, then moved it to 8:40 PM. A snapshot taken at 6:45 that
    # still said 6:40 is in play by its own account, and the close is a minute before 8:40.
    moved = [
        Taken("6:30, start 6:40", utc(24, 23, 30), utc(24, 23, 40)),
        Taken("6:45, start 6:40", utc(24, 23, 45), utc(24, 23, 40)),
        Taken("7:00, start 8:40", utc(25, 0, 0), utc(25, 1, 40)),
        Taken("8:39, start 8:40", utc(25, 1, 39), utc(25, 1, 40)),
    ]

    close = closing(moved)

    assert close is not None and close.snapshot.name == "8:39, start 8:40"
    assert not is_pre_game(moved[1].taken_at, moved[1].starts_at)


def test_a_close_from_long_before_the_start_is_late() -> None:
    # The closing calls were missed, and the newest price is the pre-tip snapshot, 25 minutes out.
    close = closing(A_DAY[:2])

    assert close is not None and close.snapshot.name == "pre-tip, 15 minutes before the listed tip"
    assert close.before_start == timedelta(minutes=25) > LATE_CLOSE
    assert close.is_late


def test_a_game_with_no_pre_game_snapshot_has_no_close() -> None:
    assert closing(A_DAY[-1:]) is None
    assert closing([]) is None
    assert closing(A_DAY, tipped_at=utc(23, 21, 0)) is None


def test_two_snapshots_at_the_same_time_are_the_same_prices_and_the_first_is_chosen() -> None:
    # A past day's two last calls can come back with the same five-minute snapshot.
    first, second = Taken("first", utc(24, 0, 5), BOOKS_START), Taken("second", utc(24, 0, 5), BOOKS_START)

    close = closing([first, second])

    assert close is not None and close.snapshot is first


def test_a_book_updated_after_the_real_tip_is_not_pre_game() -> None:
    tip = utc(24, 0, 12)

    assert is_book_pre_game(utc(24, 0, 9), tip)
    assert not is_book_pre_game(tip, tip)
    assert not is_book_pre_game(utc(24, 0, 15), tip)
    assert is_book_pre_game(None, tip)
    assert is_book_pre_game(utc(24, 0, 15), None)


def test_a_live_response_drops_the_games_being_played() -> None:
    # Read at 11:20 PM Eastern on 17 November 2026, while two late games were being played.
    snapshot = read_snapshot(saved("odds_api/odds_20261117"), utc(18, 4, 20, 30))

    assert snapshot is not None and not snapshot.is_historical
    assert snapshot.taken_at == utc(18, 4, 20, 30)
    assert len(snapshot.listings) == 12
    in_play = [each for each in snapshot.listings if not is_pre_game(snapshot.taken_at, each.starts_at)]
    assert {(each.away_team, each.home_team) for each in in_play} == {
        ("Utah Jazz", "Los Angeles Clippers"),
        ("Charlotte Hornets", "Los Angeles Lakers"),
    }
    clippers = in_play[0] if in_play[0].home_team == "Los Angeles Clippers" else in_play[1]
    assert clippers.starts_at == utc(18, 3, 41)
    # Their books kept updating after the start: these are in-play prices.
    assert all(each is not None and each > clippers.starts_at for each in clippers.book_updates.values())
    assert len(clippers.book_updates) == 10


def test_a_past_snapshot_is_known_at_its_own_time_and_not_when_it_was_bought() -> None:
    bought_at = datetime(2026, 11, 24, 3, 0, tzinfo=UTC)

    snapshot = read_snapshot(saved("odds_api/historical_odds_20231213"), bought_at)

    assert snapshot is not None and snapshot.is_historical
    assert snapshot.taken_at == datetime(2023, 12, 13, 22, 55, 39, tzinfo=UTC)
    assert len(snapshot.listings) == 19
    assert all(is_pre_game(snapshot.taken_at, each.starts_at) for each in snapshot.listings)


def test_a_props_response_is_one_game_live_or_past() -> None:
    event = saved("odds_api/odds_20261117")[2]
    fetched_at = utc(18, 4, 20, 30)

    live = read_snapshot(event, fetched_at)
    past = read_snapshot({"timestamp": "2026-11-18T04:15:00Z", "data": event}, fetched_at)

    assert live is not None and [each.event_id for each in live.listings] == [event["id"]]
    assert past is not None and past.taken_at == utc(18, 4, 15) and len(past.listings) == 1


def test_a_response_that_isnt_odds_reads_as_none() -> None:
    fetched_at = utc(18, 4, 20)

    assert read_snapshot("not odds", fetched_at) is None
    assert read_snapshot({"timestamp": "never", "data": []}, fetched_at) is None
    empty = read_snapshot([], fetched_at)
    assert empty is not None and empty.listings == ()
    # A game without its ID, teams or start is left out, and the rest are kept.
    odd = read_snapshot([{"id": "x"}, saved("odds_api/odds_20261117")[2]], fetched_at)
    assert odd is not None and len(odd.listings) == 1


def test_the_real_tip_is_the_first_periods_start_in_the_play_by_play() -> None:
    playbyplay = saved("nba_live/playbyplay_0022500100")

    assert real_tip(playbyplay) == datetime(2025, 10, 25, 23, 11, 5, tzinfo=UTC)

    # Without the start action, the first period's earliest action stands in.
    actions = playbyplay["game"]["actions"]
    without = {"game": {"actions": [each for each in actions if each["actionType"] != "period"]}}
    assert real_tip(without) == datetime(2025, 10, 25, 23, 11, 7, 300000, tzinfo=UTC)

    assert real_tip({"game": {"actions": []}}) is None
    assert real_tip("not a game") is None
