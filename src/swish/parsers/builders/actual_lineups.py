"""The actual lineups builder: who started and who dressed, from each loaded game's box score.

The lineups file says what was expected and confirmed before a game. The box score says what
happened, and pregame.lineups holds it beside them as the type ``actual``, so that a forecast of the
five can be scored against it and a past game can be run with the lineup it was played with.

A game's rows are written when its box score is first loaded, and again when the box score is loaded
again, the schedule moves the tip or the parser's version is raised. They are known from the game's tip.
"""

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any

from swish.common import EASTERN, Paths
from swish.db import transaction, visit
from swish.parsers import queries
from swish.parsers.sources import box_scores
from swish.parsers.sources.lineups import ACTUAL

# A player with one of these statuses was in uniform.
DRESSED = frozenset({box_scores.PLAYED, box_scores.DID_NOT_PLAY})


@dataclass(frozen=True)
class Built:
    """What the builder did."""

    games: int
    rows: int


def build(paths: Paths, version: int, now: datetime) -> Built:
    """Write the actual lineup of every game that has none by the box score, the tip and the version of
    the parser as they are now."""
    with visit(paths) as db, transaction(db):
        due = [game_id for (game_id,) in db.execute(queries.ACTUAL_LINEUPS_DUE, [version]).fetchall()]
        db.execute(queries.DELETE_ACTUAL_LINEUPS, [due])
        rows: list[tuple[Any, ...]] = [
            (
                game_id,
                team_id,
                player_id,
                ACTUAL,
                is_starter,
                status in DRESSED,
                # A game with no tip time is known from the end of its day.
                tip_at or datetime.combine(game_date + timedelta(days=1), time(0), EASTERN),
                False,
                source,
                source_file_id,
                version,
                now,
            )
            for (
                game_id,
                team_id,
                player_id,
                is_starter,
                status,
                tip_at,
                game_date,
                source,
                source_file_id,
            ) in db.execute(queries.BOX_SCORE_LINEUPS, [due]).fetchall()
        ]
        if rows:
            db.execute(queries.INSERT_LINEUPS, [list(column) for column in zip(*rows, strict=True)])
    return Built(len(due), len(rows))
