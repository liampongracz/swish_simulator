"""The odds parser's reader: the games and prices in one saved response from The Odds API."""

import json
from collections import Counter
from datetime import UTC, datetime
from typing import Any

import pytest

from swish.parsers.errors import ParserError
from swish.parsers.sources import odds
from swish.parsers.sources.odds import Game, OddsFile
from tests.parsers.helpers import (
    LINES_0137,
    LINES_2023,
    LINES_EVENING,
    LINES_EVENING_AT,
    PROPS_FIRST,
    PROPS_IN_PLAY,
    PROPS_LIVE,
    PROPS_LIVE_AT,
    PROPS_PRE_TIP,
    odds_catalog,
    raw,
)

CATALOG = odds_catalog()
# When the bought responses were fetched, months after their prices were known.
BOUGHT = datetime(2026, 12, 2, 4, 4, 58, tzinfo=UTC)


def read(name: str, fetched_at: datetime = BOUGHT) -> OddsFile:
    return odds.read_odds(raw(name), fetched_at, CATALOG)


def prices(game: Game) -> list[tuple[Any, ...]]:
    """A game's prices, one a row: book, market, player, outcome, line and American odds."""
    return list(
        zip(game.books, game.markets, game.players, game.outcomes, game.lines, game.american, strict=True)
    )


def test_a_live_game_line_response_has_the_prices_of_every_game_still_to_start() -> None:
    found = read(LINES_EVENING, LINES_EVENING_AT)

    assert (found.taken_at, found.is_historical) == (LINES_EVENING_AT, False)
    assert [game.position for game in found.games] == list(range(12))
    # The two games being played are listed with their in-play prices, which are not read.
    assert [(game.in_play, game.prices) for game in found.games[:2]] == [(True, 0), (True, 0)]
    assert [game.prices for game in found.games[2:]] == [60, 60, 60, 60, 60, 48, 60, 60, 60, 60]
    assert not (found.unknown_books or found.unknown_markets or found.unknown_outcomes)
    assert not found.listed_twice and found.games_listed_twice == 0

    grizzlies = found.games[2]
    assert (grizzlies.away_team, grizzlies.home_team) == ("Memphis Grizzlies", "Cleveland Cavaliers")
    assert grizzlies.event_id.startswith("b7e3f453")
    assert grizzlies.starts_at == datetime(2026, 11, 19, 0, 10, tzinfo=UTC)
    assert len(set(grizzlies.books)) == 10
    # A team's name becomes home or away, and a moneyline has no line.
    assert prices(grizzlies)[:6] == [
        ("fanduel", "h2h", None, "home", None, -194),
        ("fanduel", "h2h", None, "away", None, 162),
        ("fanduel", "spreads", None, "home", -5.5, -105),
        ("fanduel", "spreads", None, "away", 5.5, -115),
        ("fanduel", "totals", None, "over", 235.5, -105),
        ("fanduel", "totals", None, "under", 235.5, -115),
    ]
    assert grizzlies.updated[0] == datetime(2026, 11, 18, 4, 19, 59, tzinfo=UTC)


def test_a_bought_snapshot_is_as_old_as_the_odds_api_says_and_not_as_its_fetch() -> None:
    found = read(LINES_2023)

    assert (found.taken_at, found.is_historical) == (datetime(2023, 12, 13, 22, 55, 39, tzinfo=UTC), True)
    assert len(found.games) == 19 and not any(game.in_play for game in found.games)
    assert sum(game.prices for game in found.games) == 564


def test_a_game_is_in_play_by_the_start_its_own_response_gives_it() -> None:
    found = read(LINES_0137)

    # Taken at 8:35:38 PM. The books had San Antonio at Houston starting at 8:35.
    spurs = found.games[2]
    assert (spurs.away_team, spurs.starts_at) == (
        "San Antonio Spurs",
        datetime(2026, 1, 21, 1, 35, tzinfo=UTC),
    )
    assert [game.in_play for game in found.games] == [True, True, True] + [False] * 10
    assert [game.prices for game in found.games[:4]] == [0, 0, 0, 56]


def test_a_props_response_is_one_game_with_a_player_on_every_price() -> None:
    found = read(PROPS_PRE_TIP)

    assert (found.taken_at, found.is_historical) == (datetime(2026, 1, 21, 0, 40, 38, tzinfo=UTC), True)
    [game] = found.games
    assert (game.away_team, game.home_team, game.position) == ("San Antonio Spurs", "Houston Rockets", 0)
    assert game.prices == 1938 and len(set(game.books)) == 10 and len(set(game.markets)) == 14
    assert all(game.players) and len(set(game.players)) == 17
    assert prices(game)[:2] == [
        ("fanduel", "player_assists", "Amen Thompson", "over", 4.5, -156),
        ("fanduel", "player_assists", "Amen Thompson", "under", 4.5, 122),
    ]
    # A double-double is yes or no, with no line.
    by_market = Counter(zip(game.markets, game.outcomes, strict=True))
    assert (by_market["player_double_double", "yes"], by_market["player_double_double", "no"]) == (86, 17)
    assert {line for market, line in zip(game.markets, game.lines, strict=True) if "double" in market} == {
        None
    }
    # BetRivers lists ten players' threes twice over, at the same prices. Each is read once.
    assert found.listed_twice == {"player_threes": 20}
    assert len(set(prices(game))) == 1938


def test_a_live_props_response_is_as_old_as_its_fetch() -> None:
    found = read(PROPS_LIVE, PROPS_LIVE_AT)

    assert (found.taken_at, found.is_historical) == (PROPS_LIVE_AT, False)
    [game] = found.games
    assert (game.away_team, game.home_team) == ("Memphis Grizzlies", "Detroit Pistons")
    assert (game.prices, len(set(game.books)), len(set(game.markets))) == (999, 9, 13)


def test_the_first_basket_markets_name_a_player_and_one_names_a_way_of_scoring() -> None:
    [game] = read(PROPS_FIRST).games

    assert game.prices == 237
    by_market = Counter(zip(game.markets, game.outcomes, strict=True))
    assert by_market["player_first_basket", "yes"] == 82
    assert {outcome: count for (market, outcome), count in by_market.items() if "method" in market} == {
        "dunk": 9,
        "free_throw": 9,
        "layup": 9,
        "other_shot": 9,
        "three_pointer": 9,
    }
    # The way of scoring is the outcome, and the player is kept beside it.
    assert ("fanduel", "player_method_of_first_basket", "Andre Drummond", "dunk", None, 4000) in prices(game)


def test_a_props_response_of_a_game_that_had_started_has_no_prices() -> None:
    [game] = read(PROPS_IN_PLAY).games
    assert game.in_play and game.prices == 0


@pytest.mark.parametrize(
    ("american", "decimal"), [(100, 2.0), (-100, 2.0), (150, 2.5), (-200, 1.5), (-110, 1 + 100 / 110)]
)
def test_american_odds_as_decimal_odds(american: int, decimal: float) -> None:
    assert odds.decimal(american) == pytest.approx(decimal)


START = "2026-12-03T00:10:00Z"
BEFORE = datetime(2026, 12, 2, 22, tzinfo=UTC)


def outcome(name: str, price: Any = -110, point: Any = None, player: str | None = None) -> dict[str, Any]:
    made: dict[str, Any] = {"name": name, "price": price}
    if point is not None:
        made["point"] = point
    if player is not None:
        made["description"] = player
    return made


def market(
    key: str, *outcomes: dict[str, Any], updated: str | None = "2026-12-02T21:59:00Z"
) -> dict[str, Any]:
    return {"key": key, "last_update": updated, "outcomes": list(outcomes)}


def book(key: str, *markets: dict[str, Any]) -> dict[str, Any]:
    return {"key": key, "title": key, "last_update": "2026-12-02T21:58:00Z", "markets": list(markets)}


def event(*books: dict[str, Any], **change: Any) -> dict[str, Any]:
    return {
        "id": "abc123",
        "commence_time": START,
        "home_team": "Detroit Pistons",
        "away_team": "Memphis Grizzlies",
        "bookmakers": list(books),
    } | change


def read_made(whole: Any, fetched_at: datetime = BEFORE) -> OddsFile:
    return odds.read_odds(json.dumps(whole).encode(), fetched_at, CATALOG)


def test_a_book_or_a_market_the_seed_files_dont_have_is_counted_and_left_out() -> None:
    moneyline = market("h2h", outcome("Detroit Pistons", -150), outcome("Memphis Grizzlies", 130))
    found = read_made(
        event(
            book("draftkings", moneyline, market("player_fantasy_points", outcome("Over", player="A B"))),
            book("newbook", moneyline, market("totals", outcome("Over", point=220.5))),
        )
    )

    [game] = found.games
    assert prices(game) == [
        ("draftkings", "h2h", None, "home", None, -150),
        ("draftkings", "h2h", None, "away", None, 130),
    ]
    assert found.unknown_books == {"newbook": 3}
    assert found.unknown_markets == {"player_fantasy_points": 1}


def test_an_outcome_its_market_cant_have_is_counted_and_left_out() -> None:
    found = read_made(
        event(
            book(
                "fanduel",
                market("h2h", outcome("Detroit Pistons"), outcome("Draw", 900)),
                market("totals", outcome("Over", point=220.5), outcome("Yes")),
                # A player's market with no player.
                market(
                    "player_points", outcome("Over", point=20.5), outcome("Under", point=20.5, player="A B")
                ),
            )
        )
    )

    [game] = found.games
    assert prices(game) == [
        ("fanduel", "h2h", None, "home", None, -110),
        ("fanduel", "totals", None, "over", 220.5, -110),
        ("fanduel", "player_points", "A B", "under", 20.5, -110),
    ]
    assert found.unknown_outcomes == {"h2h: Draw": 1, "totals: Yes": 1, "player_points: Over": 1}


def test_of_a_price_a_book_lists_twice_the_better_one_for_the_bettor_is_kept() -> None:
    later = "2026-12-02T21:59:30Z"
    found = read_made(
        event(
            book(
                "fanduel",
                market(
                    "player_points", outcome("Over", -120, 20.5, "A B"), outcome("Under", 105, 20.5, "A B")
                ),
                market(
                    "player_points",
                    outcome("Over", -105, 20.5, "A B"),
                    outcome("Under", -125, 20.5, "A B"),
                    # Another line is another price.
                    outcome("Over", 150, 24.5, "A B"),
                    updated=later,
                ),
            )
        )
    )

    [game] = found.games
    assert prices(game) == [
        ("fanduel", "player_points", "A B", "over", 20.5, -105),
        ("fanduel", "player_points", "A B", "under", 20.5, 105),
        ("fanduel", "player_points", "A B", "over", 24.5, 150),
    ]
    # The price that was kept has the time of the listing it came from.
    assert [when is not None and when.second for when in game.updated] == [30, 0, 30]
    assert found.listed_twice == {"player_points": 2}


def test_a_market_with_no_time_of_its_own_has_its_books() -> None:
    made = event(book("fanduel", market("h2h", outcome("Detroit Pistons"), updated=None)))
    [game] = read_made(made).games
    assert game.updated == [datetime(2026, 12, 2, 21, 58, tzinfo=UTC)]


def test_of_a_game_a_response_lists_twice_the_later_listing_is_read() -> None:
    first = event(book("fanduel", market("h2h", outcome("Detroit Pistons", -150))))
    again = event(book("fanduel", market("h2h", outcome("Detroit Pistons", -170))))
    other = event(book("fanduel", market("h2h", outcome("Detroit Pistons", -120))), id="other")
    found = read_made({"timestamp": "2026-12-02T22:00:00Z", "data": [first, other, again]})

    assert found.games_listed_twice == 1
    assert [(game.event_id, game.position, game.american) for game in found.games] == [
        ("abc123", 2, [-170]),
        ("other", 1, [-120]),
    ]


def test_a_game_with_no_books_is_read_with_no_prices() -> None:
    [game] = read_made([event()]).games
    assert not game.in_play and game.prices == 0


@pytest.mark.parametrize(
    ("whole", "message"),
    [
        ("text", "neither a game nor a list of games"),
        ({"timestamp": "yesterday", "data": []}, "The snapshot gives its time as 'yesterday'"),
        ([7], "Game 1 of the file isn't an object"),
        ([event(id="")], "Game 1 of the file has no ID or lacks a team"),
        ([event(home_team=None)], "Game 1 of the file has no ID or lacks a team"),
        ([event(commence_time="soon")], "Memphis Grizzlies at Detroit Pistons gives its start as 'soon'"),
        (
            [event(book("fanduel", market("h2h", outcome("Detroit Pistons", 1.91))))],
            r"fanduel has the price 1\.91 for h2h, which isn't American odds",
        ),
        (
            [event(book("fanduel", market("h2h", outcome("Detroit Pistons", 50))))],
            "fanduel has the price 50 for h2h",
        ),
        (
            [event(book("fanduel", market("totals", outcome("Over", point="220.5"))))],
            "fanduel has the line '220.5' for totals",
        ),
        ([event(bookmakers=[7])], "has books or markets of the wrong shape"),
    ],
)
def test_a_response_the_reader_cant_trust_is_not_read(whole: Any, message: str) -> None:
    with pytest.raises(ParserError, match=message):
        read_made(whole)


def test_a_response_that_isnt_json_is_not_read() -> None:
    with pytest.raises(ParserError, match="The file isn't JSON"):
        odds.read_odds(b"<html>", BEFORE, CATALOG)
