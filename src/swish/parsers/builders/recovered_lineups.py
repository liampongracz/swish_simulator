"""The recovered lineups builder: a team's confirmed five and active list, from the game's box score.

The lineups file has been collected since 19 November 2026, and on some days since the collector
missed a team's confirmed five. For every other team in a game, what the team posted before the tip
is gone. The box score says nearly the same thing: the players who started are the five, and the
players who dressed are the active list. Of the first 102 confirmed fives the collector caught, 100
were the five that started, and of 1,965 players on an active list one was wrong.

So for each team in a loaded game whose confirmed five the file doesn't have from before the tip, the
builder writes one from the box score, as the type ``confirmed`` and marked as a backfill. It is
dated 20 minutes before the tip, which is about when a team confirms its five and the time a
backfilled copy of the file is given. A pre-tip run of a past game then knows who started and who
was inactive, as a live one does.

A team's rows are written again when its box score is loaded again, when the schedule moves the tip, and
when the parser's version is raised. They are taken out when the box score is, or when the file's own
confirmed five for the team turns up. The rows carry the box score's source, which is how they are told
from the file's.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from swish.common import Paths
from swish.db import transaction, visit
from swish.parsers import queries
from swish.parsers.builders.actual_lineups import DRESSED
from swish.parsers.sources.lineups import CONFIRMED, CONFIRMED_BEFORE_TIP, SOURCE


@dataclass(frozen=True)
class Recovered:
    """What the builder did: the teams it wrote a lineup for, each in one game, and their rows."""

    teams: int
    rows: int


def build(paths: Paths, version: int, now: datetime) -> Recovered:
    """Write the recovered lineup of every team that has one due, and take out those that no longer
    stand."""
    with visit(paths) as db, transaction(db):
        due = {
            (game_id, team_id)
            for game_id, team_id in db.execute(
                queries.RECOVERED_LINEUPS_DUE, [SOURCE, version, CONFIRMED_BEFORE_TIP]
            ).fetchall()
        }
        games, teams = [game_id for game_id, _ in sorted(due)], [team_id for _, team_id in sorted(due)]
        db.execute(queries.DELETE_RECOVERED_LINEUPS, [SOURCE, games, teams])
        rows: list[tuple[Any, ...]] = [
            (
                game_id,
                team_id,
                player_id,
                CONFIRMED,
                bool(is_starter),
                status in DRESSED,
                tip_at - CONFIRMED_BEFORE_TIP,
                True,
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
                _game_date,
                source,
                source_file_id,
            ) in db.execute(queries.BOX_SCORE_LINEUPS, [sorted(set(games))]).fetchall()
            if (game_id, team_id) in due
        ]
        if rows:
            db.execute(queries.INSERT_LINEUPS, [list(column) for column in zip(*rows, strict=True)])
    return Recovered(len(due), len(rows))
