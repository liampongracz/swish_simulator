"""The odds parser's reader: the prices in one saved response from The Odds API.

Four kinds of file hold the same thing in two wrappings:

- a live game-line response is a list of games, and a live props response is one game;
- a past snapshot, bought from the historical endpoint, wraps either in an object with the time the
  snapshot was taken.

A game lists its books, a book its markets and a market its outcomes: a name, a price in American
odds, and for most markets a line. In a game market the name is a team, or Over or Under. In a player
market it is Over, Under, Yes or No, and the player is in the outcome's description.

The reader gives each game its prices as columns, one entry a price, since a season of responses holds
tens of millions of them. What it leaves out is counted, never dropped in silence:

- **A book or a market that isn't in the seed files**, as the design says.
- **An outcome the market can't have**, such as a third name in a moneyline.
- **A price a book lists twice.** A book sometimes offers one player at one line in two places, at two
  prices. One row can hold one of them, and the better price for the bettor is kept.
- **A game that had started** by the time the prices were taken, by the start time the response
  itself gives the game. Its prices are in-play prices and are never read.
- **A game a response lists twice.** A past snapshot now and then holds a game twice over, the second
  time with newer prices. The later listing is the one read.

A file is read whole or not at all. A game with no start time or a price that isn't American odds
raises an error that says what and where.

Nothing here opens a file or the database.
"""

import json
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from swish.parsers.closing import parse_time
from swish.parsers.errors import ParserError

PARSER = "odds"

SOURCE = "odds_api"
GAME_LINES_FILE = "odds"
PROPS_FILE = "event_odds"
PAST_GAME_LINES_FILE = "historical_odds"
PAST_PROPS_FILE = "historical_event_odds"
FILES = (
    (SOURCE, GAME_LINES_FILE),
    (SOURCE, PROPS_FILE),
    (SOURCE, PAST_GAME_LINES_FILE),
    (SOURCE, PAST_PROPS_FILE),
)

# The two sets of markets a snapshot can hold.
GAME_LINES = "game_lines"
PROPS = "props"
MARKET_SETS = (GAME_LINES, PROPS)
MARKET_SET_OF = {
    GAME_LINES_FILE: GAME_LINES,
    PAST_GAME_LINES_FILE: GAME_LINES,
    PROPS_FILE: PROPS,
    PAST_PROPS_FILE: PROPS,
}

HOME, AWAY, OVER, UNDER, YES, NO = "home", "away", "over", "under", "yes", "no"
# How the first basket of the game is scored, as the market for it names each way.
METHODS = {
    "Layup": "layup",
    "Dunk": "dunk",
    "Three Point Field Goal": "three_pointer",
    "Free Throw": "free_throw",
    "Other": "other_shot",
}
OUTCOMES = (HOME, AWAY, OVER, UNDER, YES, NO, *METHODS.values())

# The kinds of market, by what their outcomes are named for: the two teams, over and under, yes and
# no, or the way the first basket is scored.
SIDES, OVER_UNDER, YES_NO, METHOD = "sides", "over_under", "yes_no", "method"
# The kind of each market, by the settle rule its row in the seed file names.
KIND_OF_RULE = {
    "moneyline": SIDES,
    "spread": SIDES,
    "total": OVER_UNDER,
    "player_over_under": OVER_UNDER,
    "player_yes_no": YES_NO,
    "first_basket": YES_NO,
    "first_basket_method": METHOD,
}
_NAMED = {
    OVER_UNDER: {"Over": OVER, "Under": UNDER},
    YES_NO: {"Yes": YES, "No": NO},
    METHOD: METHODS,
}

# American odds are never between these.
_LOWEST = 100


@dataclass(frozen=True)
class Catalog:
    """The books and markets the seed files know."""

    books: frozenset[str]
    # Each market's kind, and whether its outcomes are about a player.
    markets: Mapping[str, tuple[str, bool]]


@dataclass
class Game:
    """One game in a response, with its prices as columns."""

    # Where the game is in the response's list, from 0.
    position: int
    # The Odds API's own ID for the game.
    event_id: str
    home_team: str
    away_team: str
    # When the books have the game start, as this response gives it.
    starts_at: datetime
    # True when the prices were taken at or after that start. Such a game has no prices here.
    in_play: bool = False
    books: list[str] = field(default_factory=list)
    markets: list[str] = field(default_factory=list)
    players: list[str | None] = field(default_factory=list)
    # When the book last updated the market.
    updated: list[datetime | None] = field(default_factory=list)
    outcomes: list[str] = field(default_factory=list)
    lines: list[float | None] = field(default_factory=list)
    american: list[int] = field(default_factory=list)

    @property
    def prices(self) -> int:
        return len(self.american)


@dataclass
class OddsFile:
    """What one saved response holds."""

    # When its prices were known: the fetch time of a live response, and the time The Odds API gives a
    # past snapshot.
    taken_at: datetime
    is_historical: bool
    games: list[Game] = field(default_factory=list)
    # What was left out, with how many prices: books and markets the seed files don't have, outcomes
    # as "market: name", and prices listed twice by market.
    unknown_books: Counter[str] = field(default_factory=Counter)
    unknown_markets: Counter[str] = field(default_factory=Counter)
    unknown_outcomes: Counter[str] = field(default_factory=Counter)
    listed_twice: Counter[str] = field(default_factory=Counter)
    # Games the response listed a second time. The later listing is the one in ``games``.
    games_listed_twice: int = 0


def decimal(american: int) -> float:
    """American odds as decimal odds: what a stake of 1 returns, the stake included."""
    return 1 + american / 100 if american > 0 else 1 + 100 / -american


def _fail(what: str) -> ParserError:
    return ParserError(what)


def _prices(event: dict[str, Any], game: Game, catalog: Catalog, found: OddsFile) -> None:
    """Read one game's prices into its columns."""
    sides = {game.home_team: HOME, game.away_team: AWAY}
    where = f"{game.away_team} at {game.home_team}"
    # Where each price sits in the columns, by what it is a price of.
    seen: dict[tuple[str, str, str | None, str, float | None], int] = {}
    for book in event.get("bookmakers") or ():
        book_key = book.get("key")
        book_updated = parse_time(book.get("last_update"))
        known_book = book_key in catalog.books
        for market in book.get("markets") or ():
            market_key = market.get("key")
            outcomes = market.get("outcomes") or ()
            if not known_book:
                found.unknown_books[str(book_key)] += len(outcomes)
                continue
            kind = catalog.markets.get(market_key)
            if kind is None:
                found.unknown_markets[str(market_key)] += len(outcomes)
                continue
            names = sides if kind[0] == SIDES else _NAMED[kind[0]]
            of_player = kind[1]
            updated = parse_time(market.get("last_update")) or book_updated
            for outcome in outcomes:
                name = names.get(outcome.get("name"))
                player = outcome.get("description") or None
                if name is None or (of_player and player is None):
                    found.unknown_outcomes[f"{market_key}: {outcome.get('name')}"] += 1
                    continue
                price = outcome.get("price")
                if type(price) is not int or -_LOWEST < price < _LOWEST:
                    raise _fail(
                        f"In {where}, {book_key} has the price {price!r} for {market_key}, which isn't "
                        "American odds."
                    )
                point = outcome.get("point")
                if point is not None and type(point) not in (int, float):
                    raise _fail(f"In {where}, {book_key} has the line {point!r} for {market_key}.")
                line = None if point is None else float(point)
                key = (book_key, market_key, player, name, line)
                place = seen.get(key)
                if place is not None:
                    found.listed_twice[market_key] += 1
                    if decimal(price) > decimal(game.american[place]):
                        game.american[place] = price
                        game.updated[place] = updated
                    continue
                seen[key] = len(game.american)
                game.books.append(book_key)
                game.markets.append(market_key)
                game.players.append(player)
                game.updated.append(updated)
                game.outcomes.append(name)
                game.lines.append(line)
                game.american.append(price)


def read_odds(content: bytes, fetched_at: datetime, catalog: Catalog) -> OddsFile:
    """The games and prices of one saved response. ``fetched_at`` is when it was fetched, which is when
    a live response's prices were known."""
    try:
        whole = json.loads(content)
    except ValueError as error:
        raise _fail(f"The file isn't JSON: {error}.") from None
    is_historical = isinstance(whole, dict) and "timestamp" in whole
    if is_historical:
        taken_at = parse_time(whole.get("timestamp"))
        if taken_at is None:
            raise _fail(f"The snapshot gives its time as {whole.get('timestamp')!r}.")
        whole = whole.get("data")
    else:
        taken_at = fetched_at.astimezone(UTC)
    events = whole if isinstance(whole, list) else [whole] if isinstance(whole, dict) else None
    if events is None:
        raise _fail("The file is neither a game nor a list of games.")
    found = OddsFile(taken_at, is_historical)
    # Where each game is in ``found.games``, by its ID.
    places: dict[str, int] = {}
    for position, event in enumerate(events):
        if not isinstance(event, dict):
            raise _fail(f"Game {position + 1} of the file isn't an object.")
        event_id, home, away = event.get("id"), event.get("home_team"), event.get("away_team")
        starts_at = parse_time(event.get("commence_time"))
        if not (isinstance(event_id, str) and event_id and isinstance(home, str) and isinstance(away, str)):
            raise _fail(f"Game {position + 1} of the file has no ID or lacks a team: {str(event)[:120]}.")
        if starts_at is None:
            raise _fail(f"{away} at {home} gives its start as {event.get('commence_time')!r}.")
        game = Game(position, event_id, home, away, starts_at, in_play=taken_at >= starts_at)
        if not game.in_play:
            try:
                _prices(event, game, catalog, found)
            except (AttributeError, TypeError) as error:
                raise _fail(f"{away} at {home} has books or markets of the wrong shape: {error}.") from None
        place = places.get(event_id)
        if place is None:
            places[event_id] = len(found.games)
            found.games.append(game)
        else:
            found.games_listed_twice += 1
            found.games[place] = game
    return found
