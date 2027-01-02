"""The transaction log loader: fills ref.transactions from the saved copies of the NBA's log.

The log is one file that the NBA rewrites as moves are made. The collectors save a copy each morning
and another on the afternoon of a game day, so the copies together say when each move first showed.

The copies are read in the order they were fetched, and each row of ref.transactions is one move:

- **A move a copy shows for the first time** gets a row, with the time it could first be known. That is
  when the copy was fetched, or 6:00 AM Eastern on the day after the move's date if that is earlier.
  The log gives a move a day and no time of day, and 6:00 AM is the hour of the morning pull. So every
  move made before the log was collected is known from the morning after it, and a move made since is
  known from the first pull that shows it.
- **A move a later copy words differently** keeps its row and the time it was known, and takes the
  newer copy's wording.
- **A move a later copy no longer shows** is marked withdrawn from that copy's fetch time. It loses the
  mark if a still later copy shows it again.

A run reads only the copies still on its work list, when they are all newer than the copies read
before. Otherwise it starts again from the first copy: on the first load, after a rebuild, when the
parser's version is raised, and when an older copy turns up late. The same copies always give the same
rows.

A run that starts again needs every copy it has read before: without one, the moves it showed first would
be known from a later copy. So when one of them can't be read now, the rows stay as they are, and the
next run tries again.

Everything is written in one transaction, with the marks on the files. The morning's run and the react
lane's can read the copies at once. The one that writes last sees in that transaction that the other has
read some, and works its rows out again.
"""

from collections import Counter
from dataclasses import astuple, dataclass, field, replace
from datetime import date, datetime, time, timedelta

from swish.archive import ArchiveError
from swish.common import EASTERN, Paths
from swish.db import transaction, visit
from swish.parsers import queries, worklist
from swish.parsers.errors import ParserError
from swish.parsers.sources.transactions import FILES, PARSER, SOURCE, Move, read_log
from swish.parsers.worklist import ListedFile, Mark, Record

# A move with a date and no time of day counts as known from this hour of the next morning, Eastern.
KNOWN_NEXT_MORNING = time(6)


@dataclass(frozen=True)
class Stored:
    """One row of ref.transactions, without the time it was loaded."""

    log_group: str
    team_id: int
    player_id: int
    move_date: date
    kind: str
    from_team_id: int | None
    contract_type: str | None
    description: str
    known_at: datetime
    is_backfill: bool
    withdrawn_at: datetime | None
    source: str
    source_file_id: int
    parser_version: int

    @property
    def key(self) -> tuple[str, int, int]:
        return (self.log_group, self.team_id, self.player_id)


@dataclass
class TransactionsReport:
    """What a run of the loader did."""

    # Copies read, and whether the run started again from the first copy.
    files: int = 0
    from_the_start: bool = False
    # Whether the run started again and couldn't read a copy it needs, so the rows stay as they were.
    kept: bool = False
    # The moves in the table, and those of them the newest copy doesn't show.
    moves: int = 0
    withdrawn: int = 0
    # Moves this run added, and moves whose row it changed.
    added: int = 0
    changed: int = 0
    # Of the moves added, those known from the pull that showed them and not from the morning after.
    added_live: int = 0
    # In the newest copy read: rows that name no player, and what the parser didn't know.
    without_player: int = 0
    unknown_kinds: Counter[str] = field(default_factory=Counter)
    unknown_contracts: Counter[str] = field(default_factory=Counter)
    # Files that couldn't be read, as "path: what went wrong".
    failures: list[str] = field(default_factory=list)


def known_at(move_date: date, fetched_at: datetime) -> tuple[datetime, bool]:
    """When a move could first be known, given when the first copy that shows it was fetched, and
    whether that is the morning after its date and not the fetch time."""
    morning = datetime.combine(move_date + timedelta(days=1), KNOWN_NEXT_MORNING, tzinfo=EASTERN)
    return (morning, True) if morning < fetched_at else (fetched_at, False)


def _row(move: Move, fetched_at: datetime, file_id: int, version: int) -> Stored:
    known, assumed = known_at(move.move_date, fetched_at)
    return Stored(
        move.log_group,
        move.team_id,
        move.player_id,
        move.move_date,
        move.kind,
        move.from_team_id,
        move.contract_type,
        move.description,
        known,
        assumed,
        None,
        SOURCE,
        file_id,
        version,
    )


def _reworded(row: Stored, move: Move) -> Stored:
    """A stored move as a newer copy has it. What the first copy gave it stays: when it was known and
    the file that showed it."""
    return replace(
        row,
        move_date=move.move_date,
        kind=move.kind,
        from_team_id=move.from_team_id,
        contract_type=move.contract_type,
        description=move.description,
        withdrawn_at=None,
    )


def load_transactions(paths: Paths, version: int, now: datetime) -> TransactionsReport:
    """Read every copy of the log still to read. ``now`` is written on the rows as the time they were
    loaded."""
    # Each time round, another run has read copies in the meantime. So it comes to an end.
    while (report := _load(paths, version, now)) is None:
        pass
    return report


def _read_state(files: list[ListedFile]) -> set[tuple[int, str, str | None, int | None]]:
    """What has become of the copies a parser has been at, which the rows follow from."""
    return {
        (file.file_id, file.status, file.parser, file.parser_version)
        for file in files
        if file.status != worklist.PENDING
    }


def _load(paths: Paths, version: int, now: datetime) -> TransactionsReport | None:
    """One try at a run. None, with nothing written, if another run has read copies since it began."""
    report = TransactionsReport()
    with visit(paths) as db:
        files = worklist.listed(db, FILES)
        stored = {
            row.key: row for row in (Stored(*each) for each in db.execute(queries.TRANSACTIONS).fetchall())
        }
    due = [file for file in files if file.is_due(PARSER, version)]
    if not due:
        return _with_counts(report, stored)

    good = [file for file in files if file.is_good(PARSER, version)]
    read_before = [file for file in good if not file.is_due(PARSER, version)]
    report.from_the_start = (
        not read_before
        or min(file.order for file in due) < max(file.order for file in read_before)
        or any(row.parser_version != version for row in stored.values())
    )
    moves = {} if report.from_the_start else dict(stored)
    record = Record(paths)
    marks: list[Mark] = []
    for file in good if report.from_the_start else due:
        try:
            log = read_log(record.content(file))
        except (ParserError, ArchiveError) as error:
            report.failures.append(f"{file.path}: {error}")
            if file.was_read:
                report.kept = True
            else:
                marks.append(worklist.failed(file, error))
            continue
        if file.is_due(PARSER, version):
            marks.append(worklist.parsed(file))
        report.files += 1
        shown = set()
        for move in log.moves:
            shown.add(move.key)
            before = moves.get(move.key)
            moves[move.key] = (
                _row(move, file.fetched_at, file.file_id, version)
                if before is None
                else _reworded(before, move)
            )
        for key, row in moves.items():
            if key not in shown and row.withdrawn_at is None:
                moves[key] = replace(row, withdrawn_at=file.fetched_at)
        report.without_player = log.without_player
        report.unknown_kinds, report.unknown_contracts = log.unknown_kinds, log.unknown_contracts

    report.kept = report.kept or (report.from_the_start and not report.files and bool(stored))
    if report.kept:
        # The copies this run could read stay due. One that was never read and can't be is marked.
        moves = stored
        marks = [mark for mark in marks if mark.status == worklist.FAILED]
        report.files = 0
    new = [row for key, row in moves.items() if key not in stored]
    changed = [row for key, row in moves.items() if key in stored and stored[key] != row]
    replaces = report.from_the_start and not report.kept
    to_write = list(moves.values()) if replaces else new + changed
    with visit(paths) as db, transaction(db):
        if _read_state(worklist.listed(db, FILES)) != _read_state(files):
            return None
        if replaces:
            db.execute(queries.DELETE_TRANSACTIONS)
        if to_write:
            columns = [list(column) for column in zip(*(astuple(row) for row in to_write), strict=True)]
            db.execute(queries.UPSERT_TRANSACTIONS, [*columns, [now] * len(to_write)])
        worklist.mark(db, marks, PARSER, version, now)

    report.added, report.changed = len(new), len(changed)
    report.added_live = sum(not row.is_backfill for row in new)
    return _with_counts(report, moves)


def _with_counts(report: TransactionsReport, moves: dict[tuple[str, int, int], Stored]) -> TransactionsReport:
    report.moves = len(moves)
    report.withdrawn = sum(row.withdrawn_at is not None for row in moves.values())
    return report
