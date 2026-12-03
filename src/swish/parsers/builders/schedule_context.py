"""The schedule context builder: how rested a team is, and how far it has come.

For each team in each game it works out four things from the team's game before, in the same season:

- **rest_days:** the days between the two Eastern dates, so 1 on the second night of a back-to-back.
- **is_back_to_back:** whether that is 1.
- **travel_miles:** the distance between the two arenas, as the crow flies.
- **tz_shift_hours:** the hours between the two arenas' clocks at this game's tip. East is positive:
  a team that played in Denver and now plays in New York has 2.

The game before is the team's last one of any kind, preseason included, that wasn't postponed. A team's
first game of a season has none, and all four are empty. So are the miles and the hours when either
arena isn't in ref.venues.

It reads core.games and ref.venues and never a file. Every row is worked out again on each run, which
takes a moment, and only the rows that changed are written.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from itertools import batched
from typing import Any
from zoneinfo import ZoneInfo

from swish.common import EASTERN, Paths
from swish.db import transaction, visit
from swish.parsers import queries
from swish.parsers.seeds import Venue, Venues, venues
from swish.parsers.worklist import BATCH_ROWS

_EARTH_MILES = 3958.8
_POSTPONED = "postponed"


@dataclass(frozen=True)
class Played:
    """One game, as far as the context needs it."""

    game_id: str
    season: int
    day: date
    tip_at: datetime | None
    home_team_id: int
    away_team_id: int
    venue_id: int | None
    status: str

    @property
    def moment(self) -> datetime:
        """The tip, or noon Eastern on the game's date while the NBA hasn't set a time."""
        return self.tip_at or datetime.combine(self.day, time(12), tzinfo=EASTERN).astimezone(UTC)


@dataclass(frozen=True)
class Context:
    rest_days: int | None = None
    is_back_to_back: bool | None = None
    travel_miles: float | None = None
    tz_shift_hours: int | None = None


def miles_between(here: Venue, there: Venue) -> float:
    """The great-circle distance between two arenas, to a tenth of a mile."""
    lat1, lat2 = math.radians(here.latitude), math.radians(there.latitude)
    half_lat = (lat2 - lat1) / 2
    half_lon = math.radians(there.longitude - here.longitude) / 2
    a = math.sin(half_lat) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(half_lon) ** 2
    return round(2 * _EARTH_MILES * math.asin(min(1.0, math.sqrt(a))), 1)


def hours_between(before: Venue, now: Venue, moment: datetime) -> int:
    """How many hours ahead the clock at ``now`` is of the clock at ``before``, at one moment."""

    def offset(venue: Venue) -> float:
        shift = moment.astimezone(ZoneInfo(venue.timezone)).utcoffset()
        return shift.total_seconds() / 3600 if shift is not None else 0.0

    return round(offset(now) - offset(before))


def contexts(games: Sequence[Played], known: Venues) -> dict[tuple[str, int], Context]:
    """The context of each team in each game, keyed by the game and the team."""
    found: dict[tuple[str, int], Context] = {}
    last: dict[tuple[int, int], Played] = {}
    for game in sorted(games, key=lambda game: (game.season, game.day, game.moment, game.game_id)):
        for team_id in (game.home_team_id, game.away_team_id):
            before = last.get((game.season, team_id))
            if before is None:
                found[game.game_id, team_id] = Context()
            else:
                rest = (game.day - before.day).days
                here, there = known.get(game.venue_id), known.get(before.venue_id)
                miles = hours = None
                if here is not None and there is not None:
                    miles, hours = miles_between(there, here), hours_between(there, here, game.moment)
                found[game.game_id, team_id] = Context(rest, rest == 1, miles, hours)
            if game.status != _POSTPONED:
                last[game.season, team_id] = game
    return found


def build(paths: Paths) -> int:
    """Bring the schedule context of every team's row up to date. Returns how many rows changed."""
    with visit(paths) as db:
        known = venues(db)
        games = [Played(*row) for row in db.execute(queries.GAMES_IN_ORDER).fetchall()]
        now = {
            (game_id, team_id): Context(*rest)
            for game_id, team_id, *rest in db.execute(queries.TEAM_GAME_CONTEXT).fetchall()
        }
    wanted = contexts(games, known)
    changed: list[tuple[Any, ...]] = [
        (game_id, team_id, new.rest_days, new.is_back_to_back, new.travel_miles, new.tz_shift_hours)
        for (game_id, team_id), new in wanted.items()
        if (game_id, team_id) in now and now[game_id, team_id] != new
    ]
    if changed:
        with visit(paths) as db, transaction(db):
            for rows in batched(changed, BATCH_ROWS):
                db.execute(queries.set_context(len(rows)), [value for row in rows for value in row])
    return len(changed)
