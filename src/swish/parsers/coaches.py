"""The check on who coaches each team: the NBA's rosters of today against the list kept by hand.

``ref.coach_spells`` says who coached each team when, from ``database/seeds/ref.coach_spells.csv``. The
features that depend on the coach read it, and nothing but a person changes it. The roster call names a
team's coaches as they are on the day it is asked, so each morning's pull says whether the list still
holds. The scheduler's health summary asks this and speaks of each team whose head coach differs, until
the list has a row for him.

The note docs/decisions/2026-11-27-who-coached-when.md says why the list is kept by hand.
"""

from dataclasses import dataclass

import duckdb

from swish.archive import ArchiveError, companion_of, read_content
from swish.common import Paths
from swish.parsers import names, queries
from swish.parsers.errors import ParserError
from swish.parsers.sources.reference import read_head_coaches


@dataclass(frozen=True)
class OtherCoach:
    """A team whose newest roster names another head coach than the list's open row."""

    team: str
    # The list's, and the roster's. None where one of them has nobody.
    listed: str | None
    named: str | None


@dataclass(frozen=True)
class CoachCheck:
    # The teams with a live roster that could be read.
    teams: int
    differ: list[OtherCoach]


def check(db: duckdb.DuckDBPyConnection, paths: Paths) -> CoachCheck:
    """Set the head coach on each team's newest live roster against the list's open row. A roster the
    archive can't give is passed over: the reference parser says so when it reads it."""
    teams = 0
    differ: list[OtherCoach] = []
    for team, path, listed in db.execute(queries.HEAD_COACHES_TO_CHECK).fetchall():
        try:
            archive = paths.of_record()
            found = read_head_coaches(read_content(archive, companion_of(archive, path)))
        except (ArchiveError, ParserError):
            continue
        teams += 1
        # The NBA writes the names without their accents.
        if {names.clean(name) for name in found} != {names.clean(name) for name in [listed] if name}:
            differ.append(OtherCoach(team, listed, " and ".join(found) or None))
    return CoachCheck(teams, differ)
