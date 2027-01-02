"""The injury report loader: writes each report's rows into pregame.injury_reports.

A report is loaded whole or not at all. The reader has already refused a file whose table isn't the
seven columns or has a status it doesn't know. Here every row is tied to a game and a team:

- **The game** is found by the Eastern date and the two teams the report prints. A game that isn't in
  core.games has its rows left out, and the file's note in the manifest says which game and how many
  rows. That is a game the NBA postponed after the report came out, or the All-Star game.
- **A game that may still come.** If the game left out may still be put on the schedule
  (``worklist.may_come``) the file waits, and is read again once a schedule has been loaded. After two
  days, or once the game's day has passed, the file is marked like any other.
- **The team** must be one of the game's two. A team the seed file doesn't know, or one that isn't in
  the game it is printed under, fails the file.
- **The player** is kept by his printed name. The player names builder gives the row its ``player_id``
  afterwards.
- **The reason** gets its category from the keywords in ref.reason_keywords.

A report is known by the time printed on it. Where two files hold the same report, the one fetched
last is loaded and the other is skipped.

Reading a PDF takes about a fifth of a second, far longer than writing its rows, so a long work list
is read by several processes at once. The files are written a batch at a time, each batch in one
transaction with the marks on its files. The morning's run and the react lane's can read at once, so the
transaction first leaves out what the other has read in the meantime.
"""

import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime
from itertools import batched
from typing import Any

import duckdb

from swish.archive import ArchiveError
from swish.common import Paths
from swish.db import transaction, visit
from swish.parsers import queries, seeds, worklist
from swish.parsers.errors import ParserError
from swish.parsers.names import TeamNames
from swish.parsers.reasons import Reasons
from swish.parsers.sources import injury_reports
from swish.parsers.sources.injury_reports import FILES, PARSER, SOURCE, Entry, Report
from swish.parsers.worklist import ListedFile, Mark, Record

# Files written between two openings of the database, so that another command gets a turn.
FILES_PER_VISIT = 40
# A work list shorter than this is read in this process. Starting others takes longer than it saves.
POOL_FROM = 8
# The code the report prints for a side that isn't an NBA team, as in the All-Star game.
NOT_A_TEAM = "UNK"


@dataclass(frozen=True)
class Read:
    """What reading one file gave: the report, or what went wrong, and how long it took."""

    report: Report | None
    error: str | None
    seconds: float


def read_file(content: bytes) -> Read:
    """Read one report. Nothing is raised, so that one bad file can't stop the others."""
    started = time.perf_counter()
    try:
        report = injury_reports.read_report(content)
    except ParserError as error:
        return Read(None, str(error), time.perf_counter() - started)
    except Exception as error:
        problem = f"The report couldn't be read: {type(error).__name__}: {error}"
        return Read(None, problem, time.perf_counter() - started)
    return Read(report, None, time.perf_counter() - started)


@dataclass
class InjuriesReport:
    """What a run of the loader did."""

    # Reports loaded, and the rows they gave.
    loaded: int = 0
    rows: int = 0
    # The games those rows list a player for.
    games: set[str] = field(default_factory=set)
    not_submitted: int = 0
    # Files skipped because a newer copy of the same report is loaded.
    older_copies: int = 0
    # Rows left out because their game isn't on the schedule, by "date AWAY@HOME".
    left_out: Counter[str] = field(default_factory=Counter)
    # Files left waiting because a game they list may still be put on the schedule.
    waiting: list[str] = field(default_factory=list)
    # Reasons that no keyword fits, with how many rows have each.
    uncategorized: Counter[str] = field(default_factory=Counter)
    # Rows the reader put back together across a page break.
    rows_joined: int = 0
    # Files that couldn't be read or loaded, as "path: what went wrong".
    failures: list[str] = field(default_factory=list)
    # Files still on the work list because of ``limit``.
    left: int = 0
    # Seconds spent reading PDFs, added up over every process, and the slowest single report.
    read_seconds: float = 0.0
    slowest_seconds: float = 0.0
    # Seconds the whole run took.
    seconds: float = 0.0
    files: int = 0


@dataclass(frozen=True)
class Known:
    """What the database knows that a report's rows are tied to."""

    names: TeamNames
    # The game on each date between two teams, by (date, away team, home team).
    games: dict[tuple[date, int, int], str]
    reasons: Reasons


@dataclass
class Resolved:
    """One report's rows, ready to write."""

    rows: list[tuple[Any, ...]]
    # The games the rows list a player for.
    games: set[str]
    left_out: Counter[str]
    # Whether a game left out may still be put on the schedule.
    may_come: bool
    uncategorized: Counter[str]
    not_submitted: int


def _team(known: Known, name: str) -> int | None:
    return known.names.team_id(SOURCE, name)


def resolve(report: Report, known: Known, file: ListedFile, version: int, now: datetime) -> Resolved:
    """Tie each row of a report to its game and team. Raises ParserError when the report names a team
    the seed file doesn't know, puts a team under a game it isn't in, or lists a player twice."""
    found = Resolved([], set(), Counter(), False, Counter(), 0)
    seen: set[tuple[str, int, str]] = set()
    for entry in report.entries:
        game_id = _game(entry, known)
        if game_id is None:
            found.left_out[f"{entry.game_date} {entry.away_code}@{entry.home_code}"] += 1
            if NOT_A_TEAM not in (entry.away_code, entry.home_code):
                found.may_come = found.may_come or worklist.may_come(file, entry.game_date, now)
            continue
        team_id = _team(known, entry.team_name)
        if team_id is None or team_id not in (_team(known, entry.away_code), _team(known, entry.home_code)):
            raise ParserError(
                f'The report lists the team "{entry.team_name}" under {entry.away_code}@'
                f"{entry.home_code} on {entry.game_date}, and it isn't one of the two."
            )
        key = (game_id, team_id, entry.player_name)
        if key in seen:
            raise ParserError(
                f'The report lists "{entry.player_name or entry.team_name}" twice for '
                f"{entry.away_code}@{entry.home_code} on {entry.game_date}."
            )
        seen.add(key)
        category = known.reasons.category(entry.reason)
        if category is None and entry.reason is not None and not known.reasons.says_nothing(entry.reason):
            found.uncategorized[entry.reason] += 1
        found.not_submitted += entry.status == injury_reports.NOT_SUBMITTED
        if entry.player_name:
            found.games.add(game_id)
        found.rows.append(
            (
                report.report_at,
                game_id,
                team_id,
                None,
                entry.player_name,
                entry.status,
                entry.reason,
                category,
                file.source,
                file.file_id,
                version,
                now,
            )
        )
    return found


def _game(entry: Entry, known: Known) -> str | None:
    """The game a row is of, or None when it isn't on the schedule. Raises ParserError for a team
    code the seed file doesn't know."""
    teams: list[int] = []
    for code in (entry.away_code, entry.home_code):
        team_id = None if code == NOT_A_TEAM else _team(known, code)
        if team_id is None and code != NOT_A_TEAM:
            raise ParserError(
                f"The report has a game {entry.away_code}@{entry.home_code} on {entry.game_date}, and "
                f'"{code}" has no line in database/seeds/ref.team_names.csv.'
            )
        if team_id is not None:
            teams.append(team_id)
    if len(teams) < 2:
        return None
    return known.games.get((entry.game_date, teams[0], teams[1]))


def _left_out_note(left_out: Counter[str]) -> str | None:
    if not left_out:
        return None
    games = ", ".join(f"{game} ({count:,} rows)" for game, count in sorted(left_out.items()))
    return f"Left out, not on the schedule: {games}."


@dataclass
class _Batch:
    """What one batch of files will write."""

    # The file whose rows are written for each report time, with what it gave and the rows the
    # reader joined across a page break.
    winners: dict[datetime, tuple[ListedFile, Resolved, int]] = field(default_factory=dict)
    marks: dict[int, Mark] = field(default_factory=dict)
    # The copies that gave way to one of this batch, by file ID, each with its report's time. An earlier
    # run or batch may have loaded them.
    replaced: dict[int, datetime] = field(default_factory=dict)


def _take(
    file: ListedFile,
    read: Read,
    known: Known,
    holders: dict[datetime, ListedFile],
    batch: _Batch,
    version: int,
    now: datetime,
    report: InjuriesReport,
) -> None:
    """Put one file's report into the batch, or mark the file failed or skipped."""
    report.read_seconds += read.seconds
    report.slowest_seconds = max(report.slowest_seconds, read.seconds)
    if read.report is None:
        batch.marks[file.file_id] = worklist.failed(file, read.error or "The report couldn't be read.")
        report.failures.append(f"{file.path}: {read.error}")
        return
    holder = holders.get(read.report.report_at)
    if holder is not None and holder.order > file.order:
        why = f"A newer copy of this report is loaded: file {holder.file_id}."
        batch.marks[file.file_id] = worklist.skipped(file, why)
        report.older_copies += 1
        return
    try:
        found = resolve(read.report, known, file, version, now)
    except ParserError as error:
        batch.marks[file.file_id] = worklist.failed(file, error)
        report.failures.append(f"{file.path}: {error}")
        return
    if holder is not None and holder.file_id != file.file_id:
        why = f"A newer copy of this report is loaded: file {file.file_id}."
        batch.marks[holder.file_id] = worklist.skipped(holder, why)
        batch.replaced[holder.file_id] = read.report.report_at
        report.older_copies += 1
    holders[read.report.report_at] = file
    batch.winners[read.report.report_at] = (file, found, read.report.rows_joined)


def _leave_out_what_was_read(
    db: duckdb.DuckDBPyConnection, batch: _Batch, version: int, now: datetime, report: InjuriesReport
) -> None:
    """Take out of a batch what another run has read since this one listed its files: a file that run
    has marked, and a report it has loaded from a copy fetched later than this batch's."""
    files = {*batch.marks, *(file.file_id for file, _, _ in batch.winners.values())}
    due = worklist.still_due(db, files, PARSER, version, now)
    held = {
        report_at: (fetched_at, file_id)
        for report_at, file_id, fetched_at in db.execute(
            queries.INJURY_REPORTS_HELD, [list(batch.winners)]
        ).fetchall()
    }
    for report_at, (file, _, _) in list(batch.winners.items()):
        if file.file_id not in due:
            del batch.winners[report_at]
        elif report_at in held and held[report_at] > file.order:
            del batch.winners[report_at]
            why = f"A newer copy of this report is loaded: file {held[report_at][1]}."
            batch.marks[file.file_id] = worklist.skipped(file, why)
            report.older_copies += 1
    batch.marks = {
        file_id: mark
        for file_id, mark in batch.marks.items()
        # A copy loaded before this run isn't due, and is marked when one of this batch replaces it.
        if file_id in due or batch.replaced.get(file_id) in batch.winners
    }


def _write(paths: Paths, batch: _Batch, version: int, now: datetime, report: InjuriesReport) -> None:
    with visit(paths) as db, transaction(db):
        _leave_out_what_was_read(db, batch, version, now, report)
        rows = _rows_and_marks(batch, report)
        if batch.winners:
            db.execute(queries.DELETE_INJURY_REPORTS, [list(batch.winners)])
        if rows:
            columns = [list(column) for column in zip(*rows, strict=True)]
            db.execute(queries.INSERT_INJURY_REPORTS, columns)
        worklist.mark(db, batch.marks.values(), PARSER, version, now)


def _rows_and_marks(batch: _Batch, report: InjuriesReport) -> list[tuple[Any, ...]]:
    """The rows of a batch's reports, with a mark put on the file of each and its counts added up."""
    rows: list[tuple[Any, ...]] = []
    for file, found, rows_joined in batch.winners.values():
        note = _left_out_note(found.left_out)
        if found.may_come:
            report.waiting.append(file.path)
            batch.marks[file.file_id] = worklist.waiting(file, note)
        else:
            batch.marks[file.file_id] = Mark(file.file_id, worklist.PARSED, note)
        rows.extend(found.rows)
        report.loaded += 1
        report.rows += len(found.rows)
        report.games |= found.games
        report.not_submitted += found.not_submitted
        report.rows_joined += rows_joined
        report.left_out.update(found.left_out)
        report.uncategorized.update(found.uncategorized)
    return rows


def known_from(db: duckdb.DuckDBPyConnection) -> Known:
    games = {
        (game_date, away, home): game_id
        for game_date, away, home, game_id in db.execute(queries.GAMES_BY_DAY).fetchall()
    }
    if not games:
        raise ParserError("core.games is empty. Run `swish parse schedule` first.")
    keywords = db.execute(queries.REASON_KEYWORDS).fetchall()
    if not keywords:
        raise ParserError("ref.reason_keywords is empty. Run `swish db seed` first.")
    return Known(seeds.team_names(db), games, Reasons.of(keywords))


def _readings(
    record: Record, files: Iterable[ListedFile], read_many: Callable[[list[bytes]], Iterable[Read]]
) -> Iterator[tuple[ListedFile, Read]]:
    """Each file with what reading it gave. A file the archive can't give is a failed read."""
    contents: list[bytes] = []
    readable: list[ListedFile] = []
    for file in files:
        try:
            contents.append(record.content(file))
        except ArchiveError as error:
            yield file, Read(None, str(error), 0.0)
        else:
            readable.append(file)
    yield from zip(readable, read_many(contents), strict=True)


def load_injury_reports(
    paths: Paths, version: int, now: datetime, limit: int | None = None, workers: int = 1
) -> InjuriesReport:
    """Load every injury report still to read, oldest first, and at most ``limit`` of them. ``now`` is
    written on the rows as the time they were loaded, and decides which games may still be put on the
    schedule. ``workers`` is how many processes read a long work list."""
    started = time.perf_counter()
    record = Record(paths)
    with visit(paths) as db:
        files = worklist.listed(db, FILES, now)
        due = [file for file in files if file.is_due(PARSER, version)]
        report = InjuriesReport()
        if not due:
            return report
        known = known_from(db)
        by_id = {file.file_id: file for file in files}
        holders = {
            report_at: by_id[file_id]
            for report_at, file_id in db.execute(queries.INJURY_REPORT_FILES).fetchall()
            if file_id in by_id
        }
    if limit is not None:
        report.left = max(len(due) - limit, 0)
        due = due[:limit]
    report.files = len(due)

    def run(read_many: Callable[[list[bytes]], Iterable[Read]]) -> None:
        for some in batched(due, FILES_PER_VISIT):
            batch = _Batch()
            for file, read in _readings(record, some, read_many):
                _take(file, read, known, holders, batch, version, now, report)
            _write(paths, batch, version, now, report)

    if workers > 1 and len(due) >= POOL_FROM:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            run(lambda contents: pool.map(read_file, contents))
    else:
        run(lambda contents: map(read_file, contents))
    report.seconds = time.perf_counter() - started
    return report
