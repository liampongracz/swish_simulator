"""The schedule context builder: rest days, back-to-backs, travel and time zone change."""

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from swish.db import transaction, visit
from swish.parsers.builders import schedule_context
from swish.parsers.builders.schedule_context import Context, Played, contexts, hours_between, miles_between
from swish.parsers.load_schedule import load_schedules
from swish.parsers.seeds import Venue
from tests.helpers import FakeClock
from tests.parsers.helpers import NOW, SCHEDULE_2023, database, raw, rows, save, venues

LAKERS, NUGGETS, KNICKS, SUNS, CELTICS = 1610612747, 1610612743, 1610612752, 1610612756, 1610612738
# Buildings, by their IDs in ref.venues.
CRYPTO, BALL, GARDEN, T_MOBILE = 1000069, 1000046, 30, 606

DENVER = Venue(1, 39.7487, -105.0077, "America/Denver")
NEW_YORK = Venue(2, 40.7505, -73.9934, "America/New_York")
PHOENIX = Venue(3, 33.4457, -112.0712, "America/Phoenix")
LONDON = Venue(4, 51.503, 0.0032, "Europe/London")


def played(game_id: str, day: date, home: int, away: int, venue_id: int | None, **change: Any) -> Played:
    fields: dict[str, Any] = {
        "game_id": game_id,
        "season": 2025,
        "day": day,
        "tip_at": None,
        "home_team_id": home,
        "away_team_id": away,
        "venue_id": venue_id,
        "status": "final",
    }
    return Played(**(fields | change))


def test_distance_is_as_the_crow_flies() -> None:
    assert miles_between(DENVER, NEW_YORK) == 1628.5
    assert miles_between(NEW_YORK, DENVER) == miles_between(DENVER, NEW_YORK)
    assert miles_between(NEW_YORK, LONDON) == pytest.approx(3465, abs=10)
    assert miles_between(DENVER, DENVER) == 0.0


def test_the_time_zone_change_is_between_the_two_clocks_at_one_moment() -> None:
    winter, summer = datetime(2026, 1, 15, 0, 30, tzinfo=UTC), datetime(2025, 10, 25, 0, 30, tzinfo=UTC)
    assert hours_between(DENVER, NEW_YORK, winter) == 2
    assert hours_between(NEW_YORK, DENVER, winter) == -2
    assert hours_between(NEW_YORK, LONDON, winter) == 5
    # Arizona keeps one time all year, so it is level with Denver in winter and an hour behind in summer.
    assert hours_between(DENVER, PHOENIX, winter) == 0
    assert hours_between(DENVER, PHOENIX, summer) == -1
    # A team that stays put has no change, on either side of the clocks going back.
    assert hours_between(DENVER, DENVER, summer) == hours_between(DENVER, DENVER, winter) == 0


def test_each_teams_context_comes_from_its_game_before_in_the_same_season(home: Path) -> None:
    known = venues(database(home))
    games = [
        played("0012500001", date(2025, 10, 10), LAKERS, SUNS, None, status="final"),
        played("0022500001", date(2025, 10, 21), LAKERS, NUGGETS, CRYPTO),
        played("0022500002", date(2025, 10, 22), NUGGETS, LAKERS, BALL),
        # Postponed: neither team played, so it is no one's game before.
        played("0022500003", date(2025, 10, 24), KNICKS, LAKERS, GARDEN, status="postponed"),
        played("0022500004", date(2025, 10, 26), KNICKS, LAKERS, GARDEN),
        played("0022500005", date(2025, 10, 26), NUGGETS, CELTICS, BALL),
        # The next season starts afresh.
        played("0022600001", date(2026, 10, 20), LAKERS, NUGGETS, CRYPTO, season=2026),
    ]

    found = contexts(games, known)

    # A first game has nothing before it. The Suns' only game is their first.
    assert found["0012500001", LAKERS] == found["0012500001", SUNS] == Context()
    assert found["0022500001", NUGGETS] == found["0022600001", LAKERS] == Context()
    # The Lakers' game before was at a site ref.venues doesn't have: the days are known, the miles aren't.
    assert found["0022500001", LAKERS] == Context(11, False, None, None)
    # The second night of a back-to-back, Los Angeles to Denver.
    assert found["0022500002", LAKERS] == Context(1, True, 830.8, 1)
    assert found["0022500002", NUGGETS] == Context(1, True, 830.8, 1)
    # The postponed game has a context of its own and gives none to the game after it.
    assert found["0022500003", LAKERS] == Context(2, False, 1628.5, 2)
    assert found["0022500004", LAKERS] == Context(4, False, 1628.5, 2)
    assert found["0022500003", KNICKS] == Context()
    assert found["0022500004", KNICKS] == Context()
    assert found["0022500005", NUGGETS] == Context(4, False, 0.0, 0)
    assert len(found) == 2 * len(games)


def test_two_games_on_one_date_are_taken_in_the_order_they_tip(home: Path) -> None:
    known = venues(database(home))
    noon, evening = datetime(2025, 12, 13, 17, tzinfo=UTC), datetime(2025, 12, 14, 1, tzinfo=UTC)
    games = [
        played("0022500900", date(2025, 12, 13), LAKERS, SUNS, T_MOBILE, tip_at=evening),
        played("0022500800", date(2025, 12, 13), NUGGETS, LAKERS, BALL, tip_at=noon),
    ]
    found = contexts(games, known)
    assert found["0022500800", LAKERS] == Context()
    assert found["0022500900", LAKERS].rest_days == 0


def test_the_builder_fills_the_team_rows_and_writes_only_what_changed(home: Path) -> None:
    paths, clock = database(home), FakeClock()
    save(paths, clock, "scheduleleaguev2", raw(SCHEDULE_2023), season="2023-24")
    report = load_schedules(paths, 1, NOW)
    # Every team's row but its first of the season has a game before it.
    assert report.context_rows == 110 - 30

    line = (
        "SELECT g.game_date, t.is_home, t.rest_days, t.is_back_to_back, t.travel_miles, t.tz_shift_hours "
        "FROM core.team_games AS t JOIN core.games AS g USING (game_id) WHERE t.team_id = ? ORDER BY g.tip_at"
    )
    # The Lakers in this cut of 2023-24: at Houston, at Phoenix, the Cup in Las Vegas, the play-in at
    # New Orleans and the playoffs at Denver.
    assert rows(paths, line, LAKERS) == [
        (date(2023, 11, 8), False, None, None, None, None),
        (date(2023, 11, 10), False, 2, False, 1014.7, -1),
        (date(2023, 12, 7), True, 27, False, 254.5, -1),
        (date(2023, 12, 9), True, 2, False, 0.0, 0),
        (date(2024, 4, 16), False, 129, False, 1509.8, 2),
        (date(2024, 4, 20), False, 4, False, 1081.3, -1),
    ]

    assert schedule_context.build(paths) == 0
    with visit(paths) as db, transaction(db):
        db.execute(f"UPDATE core.team_games SET rest_days = 999 WHERE rest_days = 27 AND team_id = {LAKERS}")
    assert schedule_context.build(paths) == 1
    assert rows(paths, "SELECT count(*) FROM core.team_games WHERE rest_days = 999") == [(0,)]
