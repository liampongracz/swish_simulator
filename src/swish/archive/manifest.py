"""The manifest loader: fills ops.source_files from the companion files.

The archive writer never touches the database. It leaves a link to each new companion file in the
pending folder, and ``load_pending`` turns those into manifest rows in short batches. ``sync`` reads
every companion file in the archive instead, and adds whatever the manifest lacks. Run against an empty
table, that rebuilds the whole manifest: each file gets the ID, path and facts it had before, because
all of them come from its companion file.
"""

import json
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from itertools import batched
from pathlib import Path
from typing import Any

from swish.archive import layout, queries
from swish.archive.companion import Companion, read_companion
from swish.archive.errors import ArchiveError, CompanionMissingError, PendingError
from swish.archive.writer import Archive, companion_files, pending_file_id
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

    @property
    def wrong(self) -> list[str]:
        """Everything a person should look at, a line for each."""
        return [*self.problems, *(f"in the manifest, not in the archive: {path}" for path in self.missing)]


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


def _add(paths: Paths, companions: Sequence[Companion], record: Paths | None = None) -> dict[int, str]:
    """Add rows to the database of ``paths``, for files in the archive of ``record``.

    A file that already has its row is left as it is. One whose ID or path belongs to another file's
    row can't have one of its own, and nor can one whose row was written for other content. Returns what
    is wrong with each of those, by its place in ``companions``, and adds the others.
    """
    record = record or paths
    problems: dict[int, str] = {}
    values: list[Any] = []
    count = 0
    with visit(paths) as db, transaction(db):
        places = [manifest_path(record, companion) for companion in companions]
        rows = db.execute(queries.ROWS_LIKE, [[each.file_id for each in companions], places]).fetchall()
        row_with = {file_id: (path, digest) for file_id, path, digest in rows}
        id_of = {path: file_id for file_id, path, _ in rows}
        for index, (companion, path) in enumerate(zip(companions, places, strict=True)):
            file_id = companion.file_id
            row = row_with.get(file_id)
            if row == (path, companion.content_hash):
                continue
            if row is not None and row[0] == path:
                problems[index] = (
                    f"{companion.path}: the manifest has file ID {file_id} at that path, with a different "
                    "hash."
                )
            elif row is not None:
                problems[index] = (
                    f"{companion.path}: has file ID {file_id}, which the manifest gives to {row[0]}."
                )
            elif path in id_of:
                problems[index] = (
                    f"{companion.path}: has file ID {file_id}, and the manifest has that path under file "
                    f"ID {id_of[path]}."
                )
            else:
                row_with[file_id], id_of[path] = (path, companion.content_hash), file_id
                values.extend(row_of(record, companion))
                count += 1
        if count:
            db.execute(queries.insert_source_files(count), values)
    return problems


def pending_entries(paths: Paths) -> list[Path]:
    """The links to the companions of files that wait for their row, in the order of their IDs."""
    if not paths.archive_pending.is_dir():
        return []
    return sorted(paths.archive_pending.glob(f"*{layout.COMPANION_SUFFIX}"))


def load_pending(paths: Paths, batch_rows: int = BATCH_ROWS) -> int:
    """Add a manifest row for each file saved since the last load. Returns how many were handled.

    Safe to run at any time and as often as you like, and beside another load or a sync: a file that
    already has its row is left as it is. In dev it does nothing: dev's own archive is a scratch space,
    and its manifest comes from the live archive through ``sync``.

    An entry that can't be read, or that disagrees with a row the manifest has, never keeps the others
    waiting.
    It stays where it is, every other file gets its row, and then PendingError names it. So the job that
    loads them fails until a person has looked, and nothing else waits for that.
    """
    if not paths.keeps_the_record:
        return 0
    handled = 0
    problems: list[str] = []
    for entries in batched(pending_entries(paths), batch_rows):
        found: list[tuple[Path, Companion]] = []
        for entry in entries:
            try:
                found.append((entry, read_companion(entry)))
            except CompanionMissingError:
                continue  # Another load or a sync gave the file its row since the entries were listed.
            except ArchiveError as error:
                problems.append(f"{error} `swish archive check` looks at the file it belongs to.")
        if not found:
            continue
        refused = _add(paths, [companion for _, companion in found])
        problems.extend(refused.values())
        for index, (entry, _) in enumerate(found):
            if index in refused:
                continue
            # The row is in the database, so the entry has done its work.
            with suppress(FileNotFoundError):
                entry.unlink()
            handled += 1
    if problems:
        raise PendingError(handled, problems)
    return handled


def sync(
    paths: Paths,
    *,
    dry_run: bool = False,
    batch_rows: int = BATCH_ROWS,
    read: Callable[[Path], Companion] = read_companion,
) -> SyncReport:
    """Read every companion file of the archive of record and add the files the manifest lacks. No row
    is ever removed. A companion that can't be read is one of the problems, and the others still get
    their rows. The pending entry of a file that has its row is cleared. One of a file that can't be
    given its row stays, so ``load_pending`` goes on naming it until a person has looked.

    With an empty ops.source_files this rebuilds the manifest. ``dry_run`` reports what would be added
    and changes nothing. In dev the files are read from the live archive, which is never written to,
    and the rows go into dev's database.

    ``read`` reads one companion file. A caller that has just read them all, as ``check_files`` does, can
    give both the same ``functools.cache(read_companion)``, so that each is read once.
    """
    record = paths.of_record()
    with visit(paths) as db:
        known = {
            file_id: (path, digest) for file_id, path, digest in db.execute(queries.KNOWN_FILES).fetchall()
        }

    paths_known = {path: file_id for file_id, (path, _) in known.items()}
    problems: list[str] = []
    unreadable: dict[str, str] = {}
    seen: dict[int, str] = {}
    # The IDs of files that disagree with each other or with the manifest.
    refused: set[int] = set()
    to_add: list[Companion] = []
    for file in companion_files(record):
        here = file.relative_to(record.archive).as_posix()
        try:
            companion = read(file)
        except ArchiveError as error:
            unreadable[path_in_manifest(record, here.removesuffix(layout.COMPANION_SUFFIX))] = str(error)
            continue
        if here != layout.companion_name(companion.path):
            problems.append(f"{here}: its companion says the file is at {companion.path}. Was it moved?")
            continue
        if companion.file_id in seen:
            problems.append(
                f"{companion.path}: has file ID {companion.file_id}, which {seen[companion.file_id]} has too."
            )
            refused.add(companion.file_id)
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
                refused.add(companion.file_id)
                continue
            to_add.append(companion)
        elif row != (manifest_path(record, companion), companion.content_hash):
            problems.append(
                f"{companion.path}: the manifest has file ID {companion.file_id} as {row[0]}, "
                "with a different path or hash."
            )
            refused.add(companion.file_id)

    # A file whose companion can't be read is still there, so it isn't called missing as well.
    missing = sorted(
        path for file_id, (path, _) in known.items() if file_id not in seen and path not in unreadable
    )
    if not paths.keeps_the_record and (problems or missing):
        problems.append(
            "This database's list of files doesn't match the live archive. It may still hold the files "
            "of dev's own archive, from before dev read the live one: `swish archive sync --rebuild` "
            "loads it again from the live archive."
        )
    counter_raised = False
    added = len(to_add)
    if not dry_run:
        to_add.sort(key=lambda companion: companion.file_id)
        for companions in batched(to_add, batch_rows):
            # Rows another program added since the manifest was read above are compared too.
            found = _add(paths, companions, record)
            problems.extend(found.values())
            refused.update(companions[index].file_id for index in found)
            added -= len(found)
        # Every other file that was read now has its row, so its pending entry has no work left. An entry
        # for a file saved while this ran is left for the next load. The archive of record read from dev
        # is live's to look after, and is left as it is.
        if record is paths:
            done = seen.keys() - refused
            for entry in pending_entries(paths):
                if pending_file_id(entry.name) in done:
                    with suppress(FileNotFoundError):
                        entry.unlink()
            # The manifest may know the ID of a file whose companion can't be read.
            if used := seen.keys() | known.keys():
                counter_raised = Archive(paths).raise_next_file_id(max(used))
    return SyncReport(
        on_disk=len(seen),
        in_manifest=len(known),
        added=added,
        missing=missing,
        problems=[*unreadable.values(), *problems],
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
