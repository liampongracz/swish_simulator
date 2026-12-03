"""The referee assignments builder: what the page's rows need from the games.

Two things are made again each time, and both are small:

- **Officials are matched.** A page names an official before he has worked a game here, as with a
  first-year official on opening night. His rows wait with the name, and take his ID once a loaded
  game has an official of that name.
- **Games no saved page lists get their crew from the box score.** That is every game before the
  page was collected, and any game day the collector missed. The rows are marked as backfill, have no
  role, since the box score gives none, and are known from 9:00 AM Eastern on the day of the game,
  which is about when the page posts a day's crews.
"""

from dataclasses import dataclass
from datetime import datetime, time
from typing import Any

from swish.common import EASTERN, Paths
from swish.db import transaction, visit
from swish.parsers import queries
from swish.parsers.names import OfficialNames

# When a day's crews are taken to have been known, where no saved page says.
POSTED_AT = time(9, 0)


@dataclass(frozen=True)
class Built:
    """What the builder did."""

    # Officials the pages named who now have an ID.
    matched: int
    # Officials the pages named who still have none, as "name (#number)".
    unmatched: tuple[str, ...]
    backfilled_games: int
    backfilled_rows: int


def build(paths: Paths, version: int, now: datetime) -> Built:
    """Match the officials the pages named, and copy the crews of the games no page lists."""
    with visit(paths) as db, transaction(db):
        officials = OfficialNames.of(db.execute(queries.OFFICIALS).fetchall())
        matched = 0
        unmatched: list[str] = []
        for name, number in sorted(db.execute(queries.UNMATCHED_REFEREES).fetchall(), key=str):
            official_id = officials.official_id(name, number)
            if official_id is None:
                unmatched.append(name if number is None else f"{name} (#{number})")
            else:
                db.execute(queries.SET_REFEREE, [official_id, name, number])
                matched += 1
        db.execute(queries.DELETE_REFEREE_BACKFILL)
        rows: list[tuple[Any, ...]] = [
            (
                game_id,
                official_id,
                name,
                number,
                None,
                datetime.combine(game_date, POSTED_AT, EASTERN),
                True,
                source,
                source_file_id,
                version,
                now,
            )
            for game_id, official_id, name, number, game_date, source, source_file_id in db.execute(
                queries.GAMES_WITH_NO_REFEREE_PAGE
            ).fetchall()
        ]
        if rows:
            db.execute(
                queries.INSERT_REFEREE_ASSIGNMENTS, [list(column) for column in zip(*rows, strict=True)]
            )
    return Built(matched, tuple(unmatched), len({row[0] for row in rows}), len(rows))
