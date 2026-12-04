"""The officials builder: ref.officials from the officials of every loaded game.

An official's name and number are the ones his newest game gives. His first season is the first one
he has a game in here, so it is 2021 at the earliest: no file in the archive says when an official's
career began.

The table is small, and is made again whole each time.
"""

from swish.common import Paths
from swish.db import transaction, visit
from swish.parsers import queries


def build(paths: Paths) -> int:
    """Make ref.officials again from core.game_officials. Returns how many officials it holds."""
    with visit(paths) as db, transaction(db):
        db.execute(queries.DELETE_OFFICIALS)
        db.execute(queries.INSERT_OFFICIALS)
        [(count,)] = db.execute(queries.OFFICIAL_COUNT).fetchall()
    return int(count)
