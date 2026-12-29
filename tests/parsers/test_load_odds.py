"""The odds loader: each response's snapshots and prices in market.odds_snapshots and market.odds, and
the labels the builder gives them."""

import json
from collections import Counter
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from swish.common import OddsSettings, Paths
from swish.common.settings import load_settings
from swish.parsers import queries
from swish.parsers.errors import ParserError
from swish.parsers.load_games import Versions, load_games
from swish.parsers.load_odds import ID_STEP, POOL_FROM, OddsReport, load_odds
from tests.helpers import FakeClock
from tests.parsers.helpers import (
    LINES_0130,
    LINES_0134,
    LINES_0137,
    LINES_2023,
    LINES_EVENING,
    LINES_EVENING_AT,
    LIVE,
    ODDS_API,
    PLAY_BY_PLAY,
    PROPS_FIRST,
    PROPS_IN_PLAY,
    PROPS_LIVE,
    PROPS_LIVE_AT,
    PROPS_PRE_TIP,
    SECOND_PLAY_BY_PLAY,
    SPURS_ROCKETS,
    SUNS,
    SavedGame,
    changed,
    database,
    raw,
    rows,
    save,
    save_game,
    save_game_file,
    schedule_game,
    statuses,
)

SIXERS, PISTONS, GRIZZLIES, CAVALIERS = 1610612755, 1610612765, 1610612763, 1610612739
# Phoenix at Philadelphia on the evening of the saved snapshots, Memphis at Cleveland the day after the
# saved live game lines, and Memphis at Detroit, whose live props are saved.
SUNS_SIXERS = SavedGame("0022500613", 2025, date(2026, 1, 20), SUNS, SIXERS, 0, 116, 110)
GRIZZLIES_CAVALIERS = SavedGame("0022600230", 2026, date(2026, 11, 18), GRIZZLIES, CAVALIERS, 0, 0, 0)
GRIZZLIES_PISTONS = SavedGame("0022600327", 2026, date(2026, 12, 2), GRIZZLIES, PISTONS, 0, 0, 0)
SIXERS_PISTONS = SavedGame("0022300313", 2023, date(2023, 12, 13), SIXERS, PISTONS, 0, 129, 111)

# San Antonio at Houston was listed for 8:00 PM Eastern, and its play-by-play starts at 8:35:08.
SPURS_TIP = datetime(2026, 1, 21, 1, 0, tzinfo=UTC)
SPURS_TIPPED = datetime(2026, 1, 21, 1, 35, 8, 400000, tzinfo=UTC)
# When the evening's snapshots were bought.
BOUGHT = datetime(2026, 11, 25, 3, 34, 41, tzinfo=UTC)
# A run of the loader long after.
LATER = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

LOADED_AT = "SELECT DISTINCT loaded_at FROM market.odds_snapshots"
SNAPSHOTS = (
    "SELECT snapshot_id, game_id, market_set, snapshot_label, is_late_close, prices "
    "FROM market.odds_snapshots ORDER BY snapshot_id"
)


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return database(tmp_path)


@pytest.fixture
def rules(paths: Paths) -> OddsSettings:
    return load_settings(paths).collectors.odds


def evening(hour: int, minute: int) -> datetime:
    """A time in the first hours of 21 January 2026, UTC, which is the evening of the 20th in the East."""
    return datetime(2026, 1, 21, hour, minute, tzinfo=UTC)


def save_odds(
    paths: Paths,
    name: str | bytes,
    endpoint: str,
    fetched: datetime,
    *,
    slot_at: datetime | None = None,
    credits: int | None = None,
    day: date | None = None,
) -> int:
    """Save one response as the odds collector would. Returns its file ID."""
    return save(
        paths,
        FakeClock(fetched),
        endpoint,
        raw(name) if isinstance(name, str) else name,
        source=ODDS_API,
        params={"date": str(slot_at or fetched)},
        game_date=day,
        is_backfill=endpoint.startswith("historical"),
        slot_at=slot_at,
        headers={} if credits is None else {"x-requests-last": str(credits)},
    )


def save_evening(paths: Paths) -> dict[str, int]:
    """Save the six bought snapshots of 20 January 2026, a second apart. Returns each one's file ID."""
    files = (
        (LINES_0130, "historical_odds", evening(1, 30), 30),
        (LINES_0134, "historical_odds", evening(1, 34), 30),
        (LINES_0137, "historical_odds", evening(1, 37), 30),
        (PROPS_PRE_TIP, "historical_event_odds", evening(0, 45), 140),
        (PROPS_IN_PLAY, "historical_event_odds", evening(1, 37), 60),
        (PROPS_FIRST, "historical_event_odds", evening(0, 9), 60),
    )
    return {
        name: save_odds(
            paths,
            name,
            endpoint,
            BOUGHT + timedelta(seconds=number),
            slot_at=slot_at,
            credits=charged,
            day=SPURS_ROCKETS.day,
        )
        for number, (name, endpoint, slot_at, charged) in enumerate(files)
    }


def schedule_evening(paths: Paths) -> None:
    schedule_game(paths, SPURS_ROCKETS, tip_at=SPURS_TIP)
    schedule_game(paths, SUNS_SIXERS, venue_id=None, tip_at=evening(0, 0))


def load(
    paths: Paths,
    rules: OddsSettings,
    now: datetime = LATER,
    version: int = 1,
    limit: int | None = None,
    workers: int = 1,
) -> OddsReport:
    return load_odds(paths, version, rules, now, limit, workers)


def load_play_by_play(paths: Paths, game: SavedGame) -> None:
    """Load a game the fixtures have every file of, so that its real tip is known."""
    clock = FakeClock(datetime(2026, 1, 21, 9, tzinfo=UTC))
    for endpoint, source in ((PLAY_BY_PLAY, LIVE), (SECOND_PLAY_BY_PLAY, "nba_stats")):
        clock.advance(1)
        save_game_file(paths, clock, game, endpoint, source=source)
    report = load_games(paths, Versions(box_scores=1, rotation=1, events=1), LATER)
    assert report.full == 1


def test_an_evenings_snapshots_are_loaded_with_their_prices(paths: Paths, rules: OddsSettings) -> None:
    schedule_evening(paths)
    saved = save_evening(paths)

    report = load(paths, rules)

    assert (report.files, report.snapshots, report.prices) == (6, 4, 56 + 56 + 1938 + 237)
    # Two games had started in each of the three game-line snapshots. In the third, and in the props
    # bought for its close, so had San Antonio at Houston.
    assert (report.in_play, report.no_prices, report.waiting, report.left) == (8, 0, 0, 0)
    assert report.listed_twice == 20
    assert report.failures == []
    assert not (report.unknown_books or report.unknown_markets or report.unknown_outcomes)
    # The evening's other games aren't on this schedule, nor are the next day's.
    assert len(report.left_out) == 10 and set(report.left_out.values()) == {3}
    assert report.left_out["2026-01-20 Minnesota Timberwolves at Utah Jazz"] == 3
    assert report.left_out["2026-01-21 Cleveland Cavaliers at Charlotte Hornets"] == 3

    # A snapshot's ID is its file's ID and the game's place in the response.
    lines_0130, lines_0134 = saved[LINES_0130] * ID_STEP + 2, saved[LINES_0134] * ID_STEP + 2
    props, first = saved[PROPS_PRE_TIP] * ID_STEP, saved[PROPS_FIRST] * ID_STEP
    late, on_time = True, False
    assert rows(paths, SNAPSHOTS) == [
        (lines_0130, SPURS_ROCKETS.game_id, "game_lines", "interval", on_time, 56),
        # The last one before the start is the close: 8:30:37 PM, for a start the books had at 8:38.
        (lines_0134, SPURS_ROCKETS.game_id, "game_lines", "closing", on_time, 56),
        # The props for 15 minutes before the listed tip are the last pre-game ones, half an hour early.
        (props, SPURS_ROCKETS.game_id, "props", "closing", late, 1938),
        (first, SUNS_SIXERS.game_id, "props", "closing", on_time, 237),
    ]
    assert rows(
        paths,
        "SELECT event_id, requested_at, snapshot_at, slot_at, starts_at, is_historical, credits_used, "
        "source, source_file_id, parser_version, loaded_at FROM market.odds_snapshots WHERE snapshot_id = ?",
        lines_0134,
    ) == [
        (
            "fb399b86d88c46a22fa7c2e3d981fdda",
            BOUGHT + timedelta(seconds=1),
            datetime(2026, 1, 21, 1, 30, 37, tzinfo=UTC),
            evening(1, 34),
            evening(1, 38),
            True,
            30,
            "odds_api",
            saved[LINES_0134],
            1,
            LATER,
        )
    ]
    assert rows(paths, "SELECT snapshot_id, count(*) FROM market.odds GROUP BY ALL ORDER BY 1") == [
        (lines_0130, 56),
        (lines_0134, 56),
        (props, 1938),
        (first, 237),
    ]
    # Every file is read, the ones with no snapshot too, and says what it left out.
    left = statuses(paths)
    assert {status[:3] for status in left.values()} == {("parsed", "odds", 1)}
    assert left[saved[PROPS_IN_PLAY]][3] is None
    assert left[saved[LINES_0137]][3].startswith(
        "Left out, not on the schedule: 2026-01-20 Minnesota Timberwolves at Utah Jazz, 2026-01-20 Los "
    )
    assert load(paths, rules).files == 0


def test_a_price_is_a_row_with_its_decimal_odds(paths: Paths, rules: OddsSettings) -> None:
    schedule_evening(paths)
    saved = save_evening(paths)
    load(paths, rules)

    columns = (
        "book_key, market_key, player_id, player_name, book_updated_at, outcome, line, price_decimal, "
        "price_american"
    )
    assert rows(
        paths,
        f"SELECT {columns} FROM market.odds WHERE snapshot_id = ? AND book_key = 'fanduel' "
        "AND market_key = 'spreads' ORDER BY outcome",
        saved[LINES_0134] * ID_STEP + 2,
    ) == [
        (
            "fanduel",
            "spreads",
            None,
            None,
            evening(1, 29) + timedelta(seconds=55),
            "away",
            4.0,
            1 + 100 / 106,
            -106,
        ),
        (
            "fanduel",
            "spreads",
            None,
            None,
            evening(1, 29) + timedelta(seconds=55),
            "home",
            -4.0,
            1 + 100 / 114,
            -114,
        ),
    ]
    # A player is kept by the name The Odds API gives. Matching names to players is a later step.
    assert rows(
        paths,
        f"SELECT {columns} FROM market.odds WHERE player_name = 'Andre Drummond' AND outcome = 'dunk'",
    ) == [
        (
            "fanduel",
            "player_method_of_first_basket",
            None,
            "Andre Drummond",
            datetime(2026, 1, 21, 0, 5, 15, tzinfo=UTC),
            "dunk",
            None,
            41.0,
            4000,
        )
    ]
    assert rows(paths, "SELECT count(*) FROM market.odds WHERE price_decimal <= 1")[0][0] == 0


def later_copy(whole: Any) -> None:
    """The 8:34 PM snapshot as if The Odds API had taken it at 8:35:20, with the start still at 8:38."""
    whole["timestamp"] = "2026-01-21T01:35:20Z"


def test_a_snapshot_taken_after_the_real_tip_is_removed_once_the_tip_is_known(
    paths: Paths, rules: OddsSettings
) -> None:
    save_game(paths, FakeClock(datetime(2026, 1, 21, 9, tzinfo=UTC)), SPURS_ROCKETS)
    first = save_odds(paths, LINES_0130, "historical_odds", BOUGHT, slot_at=evening(1, 30))
    after = changed(raw(LINES_0134), later_copy)
    second = save_odds(paths, after, "historical_odds", BOUGHT + timedelta(seconds=1), slot_at=evening(1, 37))

    report = load(paths, rules)

    # Until the play-by-play is loaded, the start the books gave is all there is to go by.
    assert report.snapshots == 2 and report.built is not None and report.built.in_play == 0
    assert [row[3:5] for row in rows(paths, SNAPSHOTS)] == [("interval", False), ("closing", False)]

    load_play_by_play(paths, SPURS_ROCKETS)
    assert rows(paths, queries.REAL_TIPS) == [(SPURS_ROCKETS.game_id, SPURS_TIPPED)]
    again = load(paths, rules)

    assert again.files == 0 and again.built is not None
    assert (again.built.in_play, again.built.relabeled) == (1, 1)
    # The snapshot before it is now the close, nine and a half minutes before the real tip.
    assert rows(paths, SNAPSHOTS) == [
        (first * ID_STEP + 2, SPURS_ROCKETS.game_id, "game_lines", "closing", False, 56)
    ]
    assert rows(paths, "SELECT DISTINCT snapshot_id FROM market.odds") == [(first * ID_STEP + 2,)]
    assert statuses(paths)[second][0] == "parsed"
    final = load(paths, rules)
    assert final.built is not None and (final.built.in_play, final.built.relabeled) == (0, 0)


def test_a_snapshot_taken_after_a_known_real_tip_is_never_written(paths: Paths, rules: OddsSettings) -> None:
    save_game(paths, FakeClock(datetime(2026, 1, 21, 9, tzinfo=UTC)), SPURS_ROCKETS)
    load_play_by_play(paths, SPURS_ROCKETS)
    after = changed(raw(LINES_0134), later_copy)
    save_odds(paths, after, "historical_odds", BOUGHT, slot_at=evening(1, 37))

    report = load(paths, rules)

    # Two games in play by the books' start, and this one by its real tip.
    assert (report.files, report.snapshots, report.in_play) == (1, 0, 3)
    assert rows(paths, SNAPSHOTS) == []


def test_a_real_tip_long_before_the_listed_one_is_not_believed(paths: Paths, rules: OddsSettings) -> None:
    save_game(paths, FakeClock(datetime(2026, 1, 21, 9, tzinfo=UTC)), SPURS_ROCKETS)
    load_play_by_play(paths, SPURS_ROCKETS)
    assert rows(paths, queries.REAL_TIPS) == [(SPURS_ROCKETS.game_id, SPURS_TIPPED)]

    for minutes, believed in ((30, True), (31, False)):
        listed = SPURS_TIPPED + timedelta(minutes=minutes)
        rows(paths, "UPDATE core.games SET tip_at = ? WHERE game_id = ?", listed, SPURS_ROCKETS.game_id)
        assert bool(rows(paths, queries.REAL_TIPS)) is believed


def test_a_game_of_today_that_isnt_on_the_schedule_keeps_its_response_on_the_work_list(
    paths: Paths, rules: OddsSettings
) -> None:
    # The live game lines of 11:20 PM on 17 November 2026: two games being played, ten of the 18th.
    schedule_game(
        paths,
        GRIZZLIES_CAVALIERS,
        venue_id=None,
        status="scheduled",
        tip_at=datetime(2026, 11, 19, 0, 0, tzinfo=UTC),
    )
    file_id = save_odds(
        paths, LINES_EVENING, "odds", LINES_EVENING_AT, slot_at=LINES_EVENING_AT.replace(minute=15)
    )
    that_night = LINES_EVENING_AT + timedelta(minutes=1)

    report = load(paths, rules, now=that_night)

    assert (report.files, report.snapshots, report.prices, report.in_play) == (1, 1, 60, 2)
    assert (report.waiting, len(report.left_out)) == (1, 9)
    assert statuses(paths)[file_id][0] == "pending"
    # The game hasn't started, so its last snapshot so far isn't its close.
    assert rows(paths, SNAPSHOTS) == [
        (file_id * ID_STEP + 2, GRIZZLIES_CAVALIERS.game_id, "game_lines", "interval", False, 60)
    ]

    # The next run after a schedule has been loaded reads it again, and writes its rows once.
    load_schedule_at(paths, that_night + timedelta(minutes=5))
    assert load(paths, rules, now=that_night + timedelta(minutes=10)).waiting == 1
    assert rows(paths, "SELECT count(*), count(DISTINCT snapshot_id) FROM market.odds") == [(60, 1)]

    # Two days after it was fetched, the games still missing are left out for good.
    days_later = load(paths, rules, now=LINES_EVENING_AT + timedelta(days=2, minutes=1))
    assert (days_later.files, days_later.waiting, len(days_later.left_out)) == (1, 0, 9)
    status, parser, version, note = statuses(paths)[file_id]
    assert (status, parser, version) == ("parsed", "odds", 1)
    assert note.startswith("Left out, not on the schedule: 2026-11-18 Houston Rockets at Indiana Pacers, ")
    # The game has started by now, so its one snapshot is its close, taken the night before.
    assert rows(paths, SNAPSHOTS) == [
        (file_id * ID_STEP + 2, GRIZZLIES_CAVALIERS.game_id, "game_lines", "closing", True, 60)
    ]
    assert load(paths, rules, now=LATER).files == 0


def load_schedule_at(paths: Paths, now: datetime) -> None:
    """Leave the schedule as it is, and say that it was loaded again at ``now``."""
    rows(paths, "UPDATE core.games SET loaded_at = ? RETURNING game_id", now)


def test_a_waiting_response_is_left_alone_until_a_schedule_is_loaded(
    paths: Paths, rules: OddsSettings
) -> None:
    listed = datetime(2026, 12, 2, 22, 0, 3, tzinfo=UTC)
    schedule_game(paths, GRIZZLIES_PISTONS, venue_id=None, loaded_at=listed - timedelta(hours=1))
    # A second game, a week on, that the schedule doesn't have.
    file_id = save_odds(paths, made(listing(), listing("2026-12-10T00:10:00Z", id="def456")), "odds", listed)
    first = listed + timedelta(minutes=1)
    assert (load(paths, rules, now=first).waiting, rows(paths, LOADED_AT)) == (1, [(first,)])
    status, parser, version, note = statuses(paths)[file_id]
    assert (status, parser, version) == ("pending", "odds", 1)
    assert note == "Left out, not on the schedule: 2026-12-09 Memphis Grizzlies at Detroit Pistons."

    # Every minute after it, nothing is read and nothing is written.
    for minutes in (2, 3, 60):
        again = load(paths, rules, now=listed + timedelta(minutes=minutes))
        assert (again.files, again.waiting) == (0, 0)
    assert rows(paths, LOADED_AT) == [(first,)]
    # A higher version of the parser reads it all the same.
    assert load(paths, rules, now=first, version=2).files == 1

    # A schedule is loaded, and the response is read again. It has the game, so nothing waits.
    later = listed + timedelta(hours=12)
    schedule_game(
        paths,
        replace(GRIZZLIES_PISTONS, game_id="0022600999", day=date(2026, 12, 9)),
        venue_id=None,
        loaded_at=later,
    )
    found = load(paths, rules, now=later + timedelta(minutes=1), version=2)
    assert (found.files, found.snapshots, found.waiting) == (1, 2, 0)
    assert statuses(paths)[file_id] == ("parsed", "odds", 2, None)


@pytest.mark.parametrize(
    ("start", "fetched_ago"),
    [
        # Dallas at Sacramento on 2027-12-23 kept its response on the work list for a year.
        ("2027-12-03T00:10:00Z", timedelta(minutes=1)),
        # The first day too far ahead: 15 days after the run's.
        ("2026-12-18T00:10:00Z", timedelta(minutes=1)),
        # A game of next week in a response that has waited two days.
        ("2026-12-10T00:10:00Z", timedelta(hours=48, seconds=1)),
    ],
)
def test_a_game_a_book_dated_wrong_is_left_out_for_good_on_the_first_run(
    paths: Paths, rules: OddsSettings, start: str, fetched_ago: timedelta
) -> None:
    now = datetime(2026, 12, 2, 22, 0, tzinfo=UTC)
    schedule_game(paths, GRIZZLIES_PISTONS, venue_id=None)
    file_id = save_odds(paths, made(listing(), listing(start, id="def456")), "odds", now - fetched_ago)

    report = load(paths, rules, now=now)

    assert (report.files, report.snapshots, report.waiting) == (1, 1, 0)
    status, _, _, note = statuses(paths)[file_id]
    assert status == "parsed" and note.startswith("Left out, not on the schedule: 202")
    # The second run writes nothing.
    assert load(paths, rules, now=now + timedelta(minutes=1)).files == 0
    assert rows(paths, LOADED_AT) == [(now,)]


def test_live_props_are_labeled_for_the_afternoon_and_later_as_the_close(
    paths: Paths, rules: OddsSettings
) -> None:
    tip_at = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
    schedule_game(paths, GRIZZLIES_PISTONS, venue_id=None, status="scheduled", tip_at=tip_at)
    slot = PROPS_LIVE_AT.replace(second=0)
    file_id = save_odds(
        paths, PROPS_LIVE, "event_odds", PROPS_LIVE_AT, slot_at=slot, credits=13, day=GRIZZLIES_PISTONS.day
    )

    report = load(paths, rules, now=PROPS_LIVE_AT + timedelta(minutes=1))

    assert (report.files, report.snapshots, report.prices) == (1, 1, 999)
    # Pulled at 5:15 PM, when the afternoon run is priced.
    assert rows(paths, SNAPSHOTS) == [
        (file_id * ID_STEP, GRIZZLIES_PISTONS.game_id, "props", "afternoon", False, 999)
    ]
    assert rows(
        paths,
        "SELECT requested_at, snapshot_at, slot_at, is_historical, credits_used FROM market.odds_snapshots",
    ) == [(PROPS_LIVE_AT, PROPS_LIVE_AT, slot, False, 13)]

    # No later props came. A run after the game has started finds the game without a close and marks it.
    after = load(paths, rules, now=tip_at + timedelta(minutes=10))
    assert after.files == 0 and after.built is not None and after.built.relabeled == 1
    assert rows(paths, SNAPSHOTS) == [
        (file_id * ID_STEP, GRIZZLIES_PISTONS.game_id, "props", "closing", True, 999)
    ]


def made(*events: dict[str, Any]) -> bytes:
    return json.dumps(list(events)).encode()


def listing(
    start: str = "2026-12-03T00:10:00Z", books: list[dict[str, Any]] | None = None, **change: Any
) -> dict[str, Any]:
    """Memphis at Detroit as a response lists it, with one moneyline from one book."""
    moneyline = {
        "key": "h2h",
        "last_update": "2026-12-02T21:59:00Z",
        "outcomes": [{"name": "Detroit Pistons", "price": -150}, {"name": "Memphis Grizzlies", "price": 130}],
    }
    one_book = {"key": "fanduel", "last_update": "2026-12-02T21:59:00Z", "markets": [moneyline]}
    return {
        "id": "abc123",
        "commence_time": start,
        "home_team": "Detroit Pistons",
        "away_team": "Memphis Grizzlies",
        "bookmakers": [one_book] if books is None else books,
    } | change


def load_made(paths: Paths, rules: OddsSettings, content: bytes) -> tuple[OddsReport, int]:
    schedule_game(paths, GRIZZLIES_PISTONS, venue_id=None)
    file_id = save_odds(paths, content, "odds", datetime(2026, 12, 2, 22, 0, 3, tzinfo=UTC))
    return load(paths, rules), file_id


def test_a_game_listed_with_no_prices_has_no_snapshot(paths: Paths, rules: OddsSettings) -> None:
    report, file_id = load_made(paths, rules, made(listing(books=[])))

    assert (report.files, report.snapshots, report.no_prices) == (1, 0, 1)
    assert rows(paths, SNAPSHOTS) == []
    assert statuses(paths)[file_id] == ("parsed", "odds", 1, None)


def test_a_game_the_books_list_under_the_day_before_is_still_found(paths: Paths, rules: OddsSettings) -> None:
    # The books have it at 11:30 PM Eastern on 1 December, and the schedule on the 2nd.
    schedule_game(paths, GRIZZLIES_PISTONS, venue_id=None)
    content = made(listing(start="2026-12-02T04:30:00Z"))
    file_id = save_odds(paths, content, "odds", datetime(2026, 12, 1, 22, tzinfo=UTC))

    report = load(paths, rules)

    assert (report.snapshots, report.left_out) == (1, Counter())
    assert rows(paths, SNAPSHOTS)[0][:2] == (file_id * ID_STEP, GRIZZLIES_PISTONS.game_id)


def test_a_book_the_seed_file_doesnt_have_is_reported_and_noted_on_the_file(
    paths: Paths, rules: OddsSettings
) -> None:
    new_book = {
        "key": "newbook",
        "markets": [{"key": "h2h", "outcomes": [{"name": "Detroit Pistons", "price": -150}]}],
    }
    known_book = listing()["bookmakers"][0]
    known_book["markets"].append({"key": "player_fantasy", "outcomes": [{"name": "Over", "price": 100}]})

    report, file_id = load_made(paths, rules, made(listing(books=[known_book, new_book])))

    assert (report.snapshots, report.prices) == (1, 2)
    assert (report.unknown_books, report.unknown_markets) == ({"newbook": 1}, {"player_fantasy": 1})
    assert statuses(paths)[file_id] == (
        "parsed",
        "odds",
        1,
        "Not in the seed files: newbook, player_fantasy.",
    )


def test_a_response_that_cant_be_read_fails_alone(paths: Paths, rules: OddsSettings) -> None:
    schedule_game(paths, GRIZZLIES_PISTONS, venue_id=None)
    at = datetime(2026, 12, 2, 22, 0, 3, tzinfo=UTC)
    not_json = save_odds(paths, b"<html>Bad gateway</html>", "odds", at)
    unknown_team = save_odds(
        paths,
        # A game that had started is listed first, and is not counted when the file fails.
        made(listing(start="2026-12-02T21:00:00Z", id="early"), listing(home_team="Seattle SuperSonics")),
        "odds",
        at + timedelta(seconds=1),
    )
    bad_price = save_odds(
        paths,
        made(
            listing(
                books=[
                    {
                        "key": "fanduel",
                        "markets": [{"key": "h2h", "outcomes": [{"name": "Detroit Pistons", "price": 1.5}]}],
                    }
                ]
            )
        ),
        "odds",
        at + timedelta(seconds=2),
    )
    good = save_odds(paths, made(listing()), "odds", at + timedelta(seconds=3))

    report = load(paths, rules)

    assert (report.files, report.snapshots, report.in_play) == (1, 1, 0)
    assert [failure.split(": ", 1)[1][:60] for failure in report.failures] == [
        "The file isn't JSON: Expecting value: line 1 column 1 (char ",
        'The response lists Memphis Grizzlies at Seattle SuperSonics, and "Seat'[:60],
        "In Memphis Grizzlies at Detroit Pistons, fanduel has the price 1.5 f"[:60],
    ]
    left = statuses(paths)
    assert [left[file_id][0] for file_id in (not_json, unknown_team, bad_price, good)] == [
        "failed",
        "failed",
        "failed",
        "parsed",
    ]
    assert "database/seeds/ref.team_names.csv" in left[unknown_team][3]
    # A failed file is not tried again until the parser's version goes up.
    assert load(paths, rules).files == 0
    assert len(load(paths, rules, version=2).failures) == 3


def test_a_higher_version_reads_every_response_again_and_replaces_its_rows(
    paths: Paths, rules: OddsSettings
) -> None:
    schedule_evening(paths)
    save_evening(paths)
    load(paths, rules)
    before = rows(paths, SNAPSHOTS)
    prices_before = rows(paths, "SELECT count(*), sum(price_american) FROM market.odds")

    again = load(paths, rules, now=LATER + timedelta(hours=1), version=2)

    assert (again.files, again.snapshots, again.prices) == (6, 4, 2287)
    assert rows(paths, SNAPSHOTS) == before
    assert rows(paths, "SELECT count(*), sum(price_american) FROM market.odds") == prices_before
    assert rows(paths, "SELECT DISTINCT parser_version, loaded_at FROM market.odds_snapshots") == [
        (2, LATER + timedelta(hours=1))
    ]
    assert {status[:3] for status in statuses(paths).values()} == {("parsed", "odds", 2)}


def test_a_limit_reads_the_oldest_responses_first(paths: Paths, rules: OddsSettings) -> None:
    schedule_evening(paths)
    saved = save_evening(paths)

    report = load(paths, rules, limit=2)

    assert (report.files, report.left, report.snapshots) == (2, 4, 2)
    left = statuses(paths)
    assert [left[saved[name]][0] for name in (LINES_0130, LINES_0134, LINES_0137)] == [
        "parsed",
        "parsed",
        "pending",
    ]
    assert load(paths, rules).files == 4
    assert len(rows(paths, SNAPSHOTS)) == 4


def test_a_long_work_list_is_read_by_several_processes_with_the_same_result(
    tmp_path: Path, rules: OddsSettings
) -> None:
    copies = POOL_FROM + 2
    taken = datetime(2023, 12, 13, 22, 55, 39, tzinfo=UTC)
    prices = "SELECT count(*), count(DISTINCT snapshot_id), sum(price_american), sum(line) FROM market.odds"
    loaded = {}
    for workers in (1, 2):
        paths = database(tmp_path / str(workers))
        schedule_game(paths, SIXERS_PISTONS, venue_id=None, tip_at=datetime(2023, 12, 14, 0, 0, tzinfo=UTC))
        for number in range(copies):

            def earlier(whole: Any, minutes: int = 5 * number) -> None:
                whole["timestamp"] = (taken - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

            content = changed(raw(LINES_2023), earlier)
            save_odds(paths, content, "historical_odds", BOUGHT + timedelta(seconds=number))
        bad = save_odds(paths, b"{", "historical_odds", BOUGHT + timedelta(minutes=1))

        report = load(paths, rules, workers=workers)

        assert (report.files, report.snapshots, report.prices) == (copies, copies, 48 * copies)
        assert len(report.failures) == 1 and statuses(paths)[bad][0] == "failed"
        # The file's other 18 games aren't on this schedule.
        assert set(report.left_out.values()) == {copies} and len(report.left_out) == 18
        loaded[workers] = (rows(paths, SNAPSHOTS), rows(paths, prices))

    assert loaded[1] == loaded[2]
    # The newest was taken 74 minutes before the start the books gave the game.
    assert Counter(row[3:5] for row in loaded[2][0]) == {
        ("closing", True): 1,
        ("interval", False): copies - 1,
    }


def test_the_loader_needs_the_schedule(paths: Paths, rules: OddsSettings) -> None:
    save_odds(paths, LINES_0130, "historical_odds", BOUGHT)
    with pytest.raises(ParserError, match=r"core\.games is empty"):
        load(paths, rules)
