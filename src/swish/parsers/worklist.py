"""The work list: which archive files a parser still has to read.

The manifest, ops.source_files, has a row for every archive file. A file is due for its parser while
it waits there as pending, and again once the parser's version in config/parsers.toml is higher than
the version that last read it. Catching up after a gap, a reparse and the first load are all the same
list.

A parser ends each file in one of three ways: parsed, skipped with the reason, or failed with the
error. A file a collector's check turned down is skipped before any parser sees it, and stays so.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from itertools import batched
from typing import Any

import duckdb

from swish.archive import Companion, companion_of, read_content
from swish.common import Paths
from swish.parsers import queries

PENDING = "pending"
PARSED = "parsed"
SKIPPED = "skipped"
FAILED = "failed"

# Rows changed by one statement. One statement for many rows is many times faster in DuckDB.
BATCH_ROWS = 200


@dataclass(frozen=True)
class ListedFile:
    """One archive file, as the manifest lists it."""

    file_id: int
    source: str
    endpoint: str
    # Below the data folder.
    path: str
    fetched_at: datetime
    status: str
    parser: str | None
    parser_version: int | None
    # The game the file is of, for a game's file.
    game_id: str | None = None
    # The day the file is about, for a file that is about one.
    game_date: date | None = None
    # True for a file fetched long after the fact, whose fetch time says nothing of when it was known.
    is_backfill: bool = False

    @property
    def order(self) -> tuple[datetime, int]:
        """Sorts files oldest first."""
        return (self.fetched_at, self.file_id)

    def is_due(self, parser: str, version: int) -> bool:
        """Whether the parser still has to read the file."""
        if self.status == PENDING:
            return True
        return self.parser == parser and (self.parser_version or 0) < version

    def is_good(self, parser: str, version: int) -> bool:
        """Whether the file can be read: a collector kept it, and this version of the parser hasn't
        failed on it."""
        if self.is_due(parser, version):
            return True
        return self.status == PARSED or (self.status == SKIPPED and self.parser == parser)


@dataclass(frozen=True)
class Mark:
    """How a parser left one file."""

    file_id: int
    status: str
    # Why it was skipped, or what went wrong.
    note: str | None = None


def parsed(file: ListedFile) -> Mark:
    return Mark(file.file_id, PARSED)


def skipped(file: ListedFile, why: str) -> Mark:
    return Mark(file.file_id, SKIPPED, why)


def failed(file: ListedFile, error: Exception | str) -> Mark:
    return Mark(file.file_id, FAILED, str(error))


def listed(db: duckdb.DuckDBPyConnection, files: Sequence[tuple[str, str]]) -> list[ListedFile]:
    """Every file the manifest has of the given ``(source, endpoint)`` kinds, oldest first."""
    values = [value for kind in files for value in kind]
    rows = db.execute(queries.listed_files(len(files)), values).fetchall()
    return sorted((ListedFile(*row) for row in rows), key=lambda file: file.order)


def due(db: duckdb.DuckDBPyConnection, files: Sequence[tuple[str, str]], parser: str, version: int) -> int:
    """How many files of the given ``(source, endpoint)`` kinds the parser still has to read."""
    values = [value for kind in files for value in kind]
    [(count,)] = db.execute(queries.due_files(len(files)), [*values, parser, version]).fetchall()
    return int(count)


def mark(
    db: duckdb.DuckDBPyConnection, marks: Iterable[Mark], parser: str, version: int, now: datetime
) -> None:
    """Write down how the parser left each file. Call it in the transaction that writes the file's rows."""
    for some in batched(marks, BATCH_ROWS):
        values: list[Any] = [value for one in some for value in (one.file_id, one.status, one.note)]
        db.execute(queries.mark_files(len(some)), [*values, parser, version, now])


class Record:
    """Reads the files the manifest lists, from the archive of record. In dev that is the live archive,
    which is read and never written."""

    def __init__(self, paths: Paths) -> None:
        self._paths = paths.of_record()

    def companion(self, file: ListedFile) -> Companion:
        """What the archive knows about the file: its season, its request and when it was fetched."""
        return companion_of(self._paths, file.path)

    def content(self, file: ListedFile) -> bytes:
        """The file's content exactly as it arrived."""
        return read_content(self._paths, self.companion(file))

    def read(self, file: ListedFile) -> tuple[Companion, bytes]:
        """What the archive knows about the file, and its content exactly as it arrived."""
        companion = self.companion(file)
        return companion, read_content(self._paths, companion)
