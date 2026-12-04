"""The seed tables the parsers read: the teams with their names, and the arenas with theirs.

The tables are loaded from database/seeds by `swish db seed`, before any parser runs.
"""

from dataclasses import dataclass

import duckdb

from swish.parsers import queries
from swish.parsers.errors import ParserError
from swish.parsers.names import TeamNames, clean


@dataclass(frozen=True)
class Venue:
    """One building, wherever the schedule's name for it has changed."""

    venue_id: int
    latitude: float
    longitude: float
    timezone: str


@dataclass(frozen=True)
class Venues:
    """The arenas, and the building each name the schedule uses belongs to."""

    _by_name: dict[tuple[str, str], int]
    _venues: dict[int, Venue]
    # Each team's home arena today.
    home: dict[int, int]

    def venue_id(self, name: str, city: str) -> int | None:
        """The building the schedule means by an arena's name and city, or None when the seed file
        has no line for it."""
        return self._by_name.get((clean(name), clean(city)))

    def get(self, venue_id: int | None) -> Venue | None:
        return self._venues.get(venue_id) if venue_id is not None else None


def team_names(db: duckdb.DuckDBPyConnection) -> TeamNames:
    """The team matcher. Raises ParserError if the seed tables are empty."""
    teams = [team_id for team_id, _ in db.execute(queries.TEAMS).fetchall()]
    if not teams:
        raise ParserError("ref.teams is empty. Run `swish db seed` first.")
    return TeamNames.of(teams, db.execute(queries.TEAM_NAMES).fetchall())


def venues(db: duckdb.DuckDBPyConnection) -> Venues:
    """The arenas. Raises ParserError if a name points at a building that isn't listed."""
    found = {row[0]: Venue(*row) for row in db.execute(queries.VENUES).fetchall()}
    if not found:
        raise ParserError("ref.venues is empty. Run `swish db seed` first.")
    by_name: dict[tuple[str, str], int] = {}
    for name, city, venue_id in db.execute(queries.VENUE_NAMES).fetchall():
        if venue_id not in found:
            raise ParserError(
                f'ref.venue_names gives "{name}" to venue {venue_id}, which isn\'t in ref.venues.'
            )
        key = (clean(name), clean(city))
        if by_name.setdefault(key, venue_id) != venue_id:
            raise ParserError(f'ref.venue_names gives "{name}" in {city} to two buildings.')
    home = dict(db.execute(queries.TEAMS).fetchall())
    missing = sorted(venue_id for venue_id in home.values() if venue_id not in found)
    if missing:
        raise ParserError(f"ref.teams names home arenas that aren't in ref.venues: {missing}.")
    return Venues(by_name, found, home)
