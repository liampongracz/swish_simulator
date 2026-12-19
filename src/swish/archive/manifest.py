"""The manifest loader: fills ops.source_files from the companion files.

The archive writer never touches the database. It leaves a link to each new companion file in the
pending folder, and ``load_pending`` turns those into manifest rows in short batches. ``sync`` reads
every companion file in the archive instead, and adds whatever the manifest lacks. Run against an empty
table, that rebuilds the whole manifest: each file gets the ID, path and facts it had before, because
all of them come from its companion file.
"""

import json
from collections.abc import Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from itertools import batched
from pathlib import Path
from typing import Any

from swish.archive import layout, queries
from swish.archive.companion import Companion, read_companion
from swish.archive.errors import ArchiveError
from swish.archive.writer import Archive, companion_files
from swish.common import Paths
from swish.db import transaction, visit

# Rows added in one visit to the database. A visit stays short, so other jobs are never kept waiting.
BATCH_ROWS = 500


@dataclass(frozen=True)
class SyncReport:
    """What ``sync`` found and did."""

    on_disk: int = 0
    in_manifest: int = 0
    # Files added to the manifest, or with ``dry_run`` the files that would be.
    added: int = 0
    # Manifest rows whose file is no longer in the archive.
    missing: list[str] = field(default_factory=list)
    # Companion files that disagree with their place, with each other or with the manifest.
    problems: list[str] = field(default_factory=list)
    counter_raised: bool = False


def manifest_path(paths: Paths, companion: Companion) -> str:
    """The file's path below the data folder, which is what the manifest stores."""
    return path_in_manifest(paths, companion.path)


def path_in_manifest(paths: Paths, archive_path: str) -> str:
    """A path below the archive, as a companion file or the collectors' record of tries gives it,
    the way ops.source_files stores it: below the data folder, so it starts with ``archive/``."""
    return (paths.archive / archive_path).relative_to(paths.data).as_posix()


def row_of(paths: Paths, companion: Companion) -> tuple[Any, ...]:
    """One manifest row, in the order ``queries.insert_source_files`` expects."""
    return (
        companion.file_id,
        companion.source,
        companion.endpoint,
        json.dumps(companion.params, sort_keys=True),
        companion.game_id,
        companion.game_date,
        companion.fetched_at,
        manifest_path(paths, companion),
        companion.http_status,
        companion.content_hash,
        # A file a collector's check turned down is kept for inspection and never parsed.
        "skipped" if companion.rejected else "pending",
        companion.rejected,
        companion.is_backfill,
        companion.pull_id,
    )


def _add(paths: Paths, companions: Sequence[Companion], record: Paths | None = None) -> None:
    """Add rows to the database of ``paths``, for files in the archive of ``record``."""
    values = [value for companion in companions for value in row_of(record or paths, companion)]
    with visit(paths) as db, transaction(db):
        db.execute(queries.insert_source_files(len(companions)), values)


def _pending(paths: Paths) -> list[Path]:
    if not paths.archive_pending.is_dir():
        return []
    return sorted(paths.archive_pending.glob(f"*{layout.COMPANION_SUFFIX}"))


def _pending_file_id(entry: Path) -> int | None:
    digits = entry.name.removesuffix(layout.COMPANION_SUFFIX)
    return int(digits) if digits.isdigit() else None


def load_pending(paths: Paths, batch_rows: int = BATCH_ROWS) -> int:
    """Add a manifest row for each file saved since the last load. Returns how many were handled.

    Safe to run at any time and as often as you like: a file that already has its row is left as it is.
    In dev it does nothing: dev's own archive is a scratch space, and its manifest comes from the live
    archive through ``sync``.
    """
    if not paths.keeps_the_record:
        return 0
    handled = 0
    for entries in batched(_pending(paths), batch_rows):
        _add(paths, [read_companion(entry) for entry in entries])
        # The rows are in the database, so the entries have done their work.
        for entry in entries:
            with suppress(FileNotFoundError):
                entry.unlink()
        handled += len(entries)
    return handled


def _read_all(paths: Paths) -> Iterator[tuple[Path, Companion]]:
    for file in companion_files(paths):
        yield file, read_companion(file)


def sync(paths: Paths, *, dry_run: bool = False, batch_rows: int = BATCH_ROWS) -> SyncReport:
    """Read every companion file of the archive of record and add the files the manifest lacks. Nothing
    is ever removed.

    With an empty ops.source_files this rebuilds the manifest. ``dry_run`` reports what would be added
    and changes nothing. In dev the files are read from the live archive, which is never written to,
    and the rows go into dev's database.
    """
    record = paths.of_record()
    with visit(paths) as db:
        known = {
            file_id: (path, digest) for file_id, path, digest in db.execute(queries.KNOWN_FILES).fetchall()
        }

    paths_known = {path: file_id for file_id, (path, _) in known.items()}
    problems: list[str] = []
    seen: dict[int, str] = {}
    to_add: list[Companion] = []
    for file, companion in _read_all(record):
        here = file.relative_to(record.archive).as_posix()
        if here != layout.companion_name(companion.path):
            problems.append(f"{here}: its companion says the file is at {companion.path}. Was it moved?")
            continue
        if companion.file_id in seen:
            problems.append(
                f"{companion.path}: has file ID {companion.file_id}, which {seen[companion.file_id]} has too."
            )
            continue
        seen[companion.file_id] = companion.path
        row = known.get(companion.file_id)
        if row is None:
            other = paths_known.get(manifest_path(record, companion))
            if other is not None:
                problems.append(
                    f"{companion.path}: has file ID {companion.file_id}, and the manifest has that path "
                    f"under file ID {other}."
                )
                continue
            to_add.append(companion)
        elif row != (manifest_path(record, companion), companion.content_hash):
            problems.append(
                f"{companion.path}: the manifest has file ID {companion.file_id} as {row[0]}, "
                "with a different path or hash."
            )

    missing = sorted(path for file_id, (path, _) in known.items() if file_id not in seen)
    if not paths.keeps_the_record and (problems or missing):
        problems.append(
            "This database's list of files doesn't match the live archive. It may still hold the files "
            "of dev's own archive, from before dev read the live one: `swish archive sync --rebuild` "
            "loads it again from the live archive."
        )
    counter_raised = False
    if not dry_run:
        to_add.sort(key=lambda companion: companion.file_id)
        for companions in batched(to_add, batch_rows):
            _add(paths, companions, record)
        # Every file that was read now has its row, so its pending entry has no work left. An entry for
        # a file saved while this ran is left for the next load. The archive of record read from dev is
        # live's to look after, and is left as it is.
        if record is paths:
            for entry in _pending(paths):
                if _pending_file_id(entry) in seen:
                    with suppress(FileNotFoundError):
                        entry.unlink()
            if seen:
                counter_raised = Archive(paths).raise_next_file_id(max(seen))
    return SyncReport(
        on_disk=len(seen),
        in_manifest=len(known),
        added=len(to_add),
        missing=missing,
        problems=problems,
        counter_raised=counter_raised,
    )


def forget_all(paths: Paths) -> int:
    """Empty the manifest of a database whose archive of record is another environment's, so that
    ``sync`` can load it again. Returns how many rows there were.

    Only for dev, whose manifest may still list the files of its own archive under their dev IDs. The
    files themselves are never touched. Live's manifest holds the parse status of every file, so this
    refuses there.
    """
    if paths.keeps_the_record:
        raise ArchiveError(
            f"The {paths.environment.value} database's list of files is built from its own archive, and "
            "is never emptied by a command. `swish archive sync` adds what it lacks."
        )
    with visit(paths) as db, transaction(db):
        [(count,)] = db.execute(queries.COUNT_FILES).fetchall()
        db.execute(queries.FORGET_FILES)
    return int(count)
