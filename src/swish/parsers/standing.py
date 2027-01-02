"""Where the parsers stand: the files that wait, the files that couldn't be read, the games that are
held and the names that wait for a match.

The scheduler's health summary is built from ``standing``, which reads the database and changes
nothing. Its watch job reads files only, so that it works when the database doesn't. For it the
parsers' commands keep the files they couldn't read lately in a small file, with ``keep_failures``.
"""

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta

import duckdb

from swish.common import EASTERN, ParserVersions, Paths, write_whole
from swish.parsers import queries, worklist
from swish.parsers.sources import (
    box_scores,
    events,
    injury_reports,
    lineups,
    odds,
    referees,
    reference,
    rotation,
    schedule,
    stats_events,
    transactions,
)

# Every kind of file a parser reads, with the parser's name.
PARSERS = {
    **dict.fromkeys(schedule.FILES, schedule.PARSER),
    **dict.fromkeys(reference.FILES, reference.PARSER),
    **dict.fromkeys(transactions.FILES, transactions.PARSER),
    **dict.fromkeys(box_scores.FILES, box_scores.PARSER),
    **dict.fromkeys(rotation.FILES, rotation.PARSER),
    **dict.fromkeys(events.FILES, events.PARSER),
    **dict.fromkeys(stats_events.FILES, events.PARSER),
    **dict.fromkeys(injury_reports.FILES, injury_reports.PARSER),
    **dict.fromkeys(referees.FILES, referees.PARSER),
    **dict.fromkeys(lineups.FILES, lineups.PARSER),
    **dict.fromkeys(odds.FILES, odds.PARSER),
}

# The parsers whose files are wanted the same day, and are read within a minute or two of their pull: the
# pre-game files, and the transaction log, whose afternoon copy has the day's moves for the evening.
PREGAME = (transactions.PARSER, injury_reports.PARSER, referees.PARSER, lineups.PARSER, odds.PARSER)

# A file that has waited this long was passed over by the run that should have read it.
WAITING = timedelta(hours=1)
# What happened in this long counts as new.
LATELY = timedelta(days=1)


@dataclass(frozen=True)
class FailedFiles:
    """The files of one parser that it couldn't read, among those fetched lately."""

    parser: str
    files: int
    # The newest of them, below the data folder, and what went wrong with it.
    newest: str
    error: str | None


@dataclass(frozen=True)
class HeldGame:
    """A game whose newest load stopped at a step."""

    game_id: str
    game_date: date
    step: str
    message: str | None
    # True when the game wasn't held yet ``LATELY`` ago: it had no load then, or a full one.
    is_new: bool


@dataclass(frozen=True)
class Standing:
    """Where the parsers stand at one moment."""

    # By parser: the files still to read that were fetched more than ``WAITING`` ago. One that was read
    # and waits for the schedule isn't among them.
    waiting: dict[str, int]
    # By parser: every file the parser's current version couldn't read.
    failed: dict[str, int]
    held: list[HeldGame]
    # Games loaded in full lately.
    loaded: int
    # Final games from before yesterday that no load has tried, leaving the preseason out.
    not_tried: int
    # By source: the names in ref.id_map with no player.
    names_waiting: dict[str, int]


def standing(db: duckdb.DuckDBPyConnection, versions: ParserVersions, now: datetime) -> Standing:
    """Read where the parsers stand from the manifest, the log of game loads and the list of names. It
    goes through every file of the manifest, so hand it a copy of the database."""
    since = now - LATELY
    files = db.execute(queries.FILE_STANDING, [worklist.waits_since(now), now - WAITING]).fetchall()
    held = db.execute(queries.HELD_SINCE, [since]).fetchall()
    [(loaded,)] = db.execute(queries.LOADED_SINCE, [since]).fetchall()
    # A game's day is the Eastern one.
    [(not_tried,)] = db.execute(queries.NOT_TRIED_BEFORE, [since.astimezone(EASTERN).date()]).fetchall()
    names = db.execute(queries.ID_MAP_COUNTS).fetchall()

    waiting: dict[str, int] = {}
    failed: dict[str, int] = {}
    for source, endpoint, status, parser, version, waits, count, older in files:
        name = PARSERS.get((source, endpoint))
        if name is None:
            continue
        if worklist.is_due(status, waits, parser, version, name, getattr(versions, name)):
            waiting[name] = waiting.get(name, 0) + older
        elif status == worklist.FAILED:
            failed[name] = failed.get(name, 0) + count
    return Standing(
        waiting={name: count for name, count in waiting.items() if count},
        failed=failed,
        held=[HeldGame(*row) for row in held],
        loaded=int(loaded),
        not_tried=int(not_tried),
        names_waiting={source: waits for source, _, _, waits in names if waits},
    )


def failed_lately(db: duckdb.DuckDBPyConnection, now: datetime) -> list[FailedFiles]:
    """By parser, the files fetched lately that couldn't be read."""
    return [FailedFiles(*row) for row in db.execute(queries.FAILED_LATELY, [now - LATELY]).fetchall()]


def keep_failures(paths: Paths, failed: list[FailedFiles], now: datetime) -> None:
    """Write the files that couldn't be read lately where the scheduler's watch job reads them.

    The morning's load and the load of each minute both write it, and can do so at once. Each puts its own
    in whole, so the job never reads half of one, which it would take for no failures at all.
    """
    record = {"at": now.isoformat(), "failed": [asdict(each) for each in failed]}
    write_whole(paths.writable(paths.parse_failures_file), json.dumps(record, indent=1) + "\n")


def read_failures(paths: Paths) -> list[FailedFiles]:
    """The files that couldn't be read lately, as the parsers last wrote them down. Empty when they
    haven't yet."""
    try:
        record = json.loads(paths.parse_failures_file.read_text(encoding="utf-8"))
        return [FailedFiles(**each) for each in record["failed"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []
