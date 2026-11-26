"""Which odds prices were taken before a game started, and which snapshot is a game's closing line.

The NBA lists a game on the hour or the half hour, and the game doesn't start then. The books give it
their own start time, usually about 10 minutes later, and take pre-game bets until then. The real tip
comes a minute or a few after that. The collectors take the closing snapshot one minute before the
books' start, so it lands after the NBA's listed time and before the real tip. In the 15 games of
22 to 24 November 2026 the real tip came 10 to 13 minutes after the listed time and the closing
snapshot 9 to 10 minutes after it, so 1 to 4 minutes before the real tip in every game.

The rules here use the books' start and the real tip, and never the NBA's listed time:

- **Pre-game:** a game's prices in a snapshot are pre-game when the snapshot was taken before the start
  time that same snapshot gives the game, and before the real tip once it is known. A game that had
  started is in a response with its in-play prices, and those are never kept.
- **The close:** a game's closing snapshot is its last pre-game snapshot. Each snapshot is judged by its
  own start time, so when the books move a game's start during the day the close is the last snapshot
  before the start they settled on.
- **The real tip** is the time of the first period's start in the live play-by-play. It is known the
  morning after a game. Until then the books' start alone decides, and the guard only ever moves the
  close earlier, never later.
- **A late close:** a close taken long before its start means the closing calls were missed. It is
  still the last price known, and it is marked, so scoring can leave it out.

A snapshot's time is the one its prices were known at: the fetch time of a live response, and the time
The Odds API gives a past snapshot, which is the latest one at or before the time asked for.

Nothing here reads a file or a clock. The odds parser passes in what it has read.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

# A close taken longer than this before its start is late. A live close is taken a minute before the
# start, and a past one is The Odds API's last five-minute snapshot before a minute before the start,
# so a close that was made as planned is at most six minutes early.
LATE_CLOSE = timedelta(minutes=10)


def parse_time(text: Any) -> datetime | None:
    """A time as The Odds API or the NBA writes it, such as 2026-11-24T00:10:00Z, in UTC."""
    if not isinstance(text, str) or not text:
        return None
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when.astimezone(UTC) if when.tzinfo is not None else None


@dataclass(frozen=True)
class Listing:
    """One game as one odds response lists it."""

    event_id: str
    home_team: str
    away_team: str
    # When the books have the game start, as this response gives it.
    starts_at: datetime
    # Each book's newest update of any of its markets for the game, by book key. None when the book
    # gives no time.
    book_updates: Mapping[str, datetime | None] = field(default_factory=dict)


@dataclass(frozen=True)
class Snapshot:
    """One odds response: the time its prices were known, and the games it lists."""

    taken_at: datetime
    is_historical: bool
    listings: tuple[Listing, ...]


def _listing(event: Any) -> Listing | None:
    if not isinstance(event, dict):
        return None
    starts_at = parse_time(event.get("commence_time"))
    event_id, home, away = event.get("id"), event.get("home_team"), event.get("away_team")
    if starts_at is None or not (
        isinstance(event_id, str) and isinstance(home, str) and isinstance(away, str)
    ):
        return None
    updates: dict[str, datetime | None] = {}
    for book in event.get("bookmakers") or []:
        if not isinstance(book, dict) or not isinstance(book.get("key"), str):
            continue
        times = [parse_time(book.get("last_update"))]
        times += [
            parse_time(market.get("last_update"))
            for market in book.get("markets") or []
            if isinstance(market, dict)
        ]
        known = [each for each in times if each is not None]
        updates[book["key"]] = max(known, default=None)
    return Listing(
        event_id=event_id, home_team=home, away_team=away, starts_at=starts_at, book_updates=updates
    )


def read_snapshot(content: Any, fetched_at: datetime) -> Snapshot | None:
    """The time and games of one saved odds response, already read from JSON.

    A live game-line response is a list of games and a live props response is one game. A past
    snapshot wraps either in an object with its own ``timestamp``. None if the content is none of these,
    or a past snapshot doesn't say its time.
    """
    is_historical = isinstance(content, dict) and "timestamp" in content
    if is_historical:
        taken_at = parse_time(content.get("timestamp"))
        if taken_at is None:
            return None
        content = content.get("data")
    else:
        taken_at = fetched_at.astimezone(UTC)
    events = content if isinstance(content, list) else [content] if isinstance(content, dict) else None
    if events is None:
        return None
    listings = tuple(each for each in map(_listing, events) if each is not None)
    return Snapshot(taken_at=taken_at, is_historical=is_historical, listings=listings)


def real_tip(playbyplay: Any) -> datetime | None:
    """When a game really started, from its live play-by-play, already read from JSON.

    That is the time of the first period's start action. A file without one gives the time of its
    earliest action in the first period. None if neither is there.
    """
    game = playbyplay.get("game") if isinstance(playbyplay, dict) else None
    actions = game.get("actions") if isinstance(game, dict) else None
    if not isinstance(actions, list):
        return None
    first_period = [each for each in actions if isinstance(each, dict) and each.get("period") == 1]
    for action in first_period:
        if action.get("actionType") == "period" and action.get("subType") == "start":
            started = parse_time(action.get("timeActual"))
            if started is not None:
                return started
    times = [parse_time(each.get("timeActual")) for each in first_period]
    return min((each for each in times if each is not None), default=None)


def is_pre_game(taken_at: datetime, starts_at: datetime, tipped_at: datetime | None = None) -> bool:
    """Whether a game's prices in a snapshot were taken before it started.

    ``starts_at`` is the books' start as that same snapshot gives it, and ``tipped_at`` the real tip,
    once the play-by-play has it.
    """
    return taken_at < starts_at and (tipped_at is None or taken_at < tipped_at)


def is_book_pre_game(updated_at: datetime | None, tipped_at: datetime | None) -> bool:
    """Whether a book's prices were last updated before the real tip. A book that gives no time, or a
    game whose real tip isn't known yet, passes."""
    return updated_at is None or tipped_at is None or updated_at < tipped_at


class Timed(Protocol):
    """Anything with a snapshot's time and the start that snapshot gave the game."""

    @property
    def taken_at(self) -> datetime: ...

    @property
    def starts_at(self) -> datetime: ...


@dataclass(frozen=True)
class Close[S]:
    """A game's closing snapshot, and how long before its start it was taken."""

    snapshot: S
    # From the snapshot to the start it ends at: the books' start that snapshot gave, or the real tip
    # if that came first.
    before_start: timedelta

    @property
    def is_late(self) -> bool:
        """The close was taken long before its start, so the closing calls were missed."""
        return self.before_start > LATE_CLOSE


def closing[T: Timed](snapshots: Iterable[T], tipped_at: datetime | None = None) -> Close[T] | None:
    """A game's closing snapshot: the last one of its snapshots that is pre-game.

    ``snapshots`` are one game's snapshots of one kind, game lines or props, each with the start it
    gave the game. Two taken at the same time are the same prices, and the first given is chosen. None
    if no snapshot is pre-game.
    """
    best: T | None = None
    for each in snapshots:
        if is_pre_game(each.taken_at, each.starts_at, tipped_at) and (
            best is None or each.taken_at > best.taken_at
        ):
            best = each
    if best is None:
        return None
    ends_at = best.starts_at if tipped_at is None else min(best.starts_at, tipped_at)
    return Close(snapshot=best, before_start=ends_at - best.taken_at)
