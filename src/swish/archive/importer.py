"""Importing another environment's archive files into this one, such as dev's game backfill into live.

Each environment's archive hands out its own file IDs, so a file copied from dev to live gets a new live
ID, and its companion is written again with that ID. Everything else in the companion stays as it was,
apart from the pull ID, which pointed at dev's plans: it moves into ``imported_from`` with the dev file ID.

- **Copy, never move.** The other archive is only read, through paths that refuse every write.
- **Checked twice.** A file is compared with its hash before it is copied, and its copy is read back
  before it is given its name. So a file with its name here is a good copy, and a run that comes after
  one that was stopped needn't read it again.
- **A record of every file.** ``_imports/from_<environment>.jsonl`` gets a line for each file, which
  pairs its ID there with its ID here. The line is written before the file is copied, so a run that is
  stopped is finished by the next one, with the same ID, and never makes a second copy.
- **No duplicates.** A file this archive already holds with the same content, for the same request, is
  not copied again. Its line in the record points at the copy that is here.
"""

import fcntl
import gzip
import os
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from swish.archive import layout
from swish.archive.companion import Companion, ImportedFrom, UtcTime, read_companion
from swish.archive.errors import ArchiveError
from swish.archive.writer import Archive, companion_files, content_hash
from swish.common import Clock, Environment, Paths, files

# Room the disk must keep free once the copies are made, in gigabytes.
SPARE_GB = 5.0
# How often the run reports how far it has got, in files.
REPORT_EVERY = 2000


class Line(BaseModel):
    """One file in the record of an import."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # The file's ID in the archive it came from, and its ID here.
    from_id: int
    to_id: int
    # copied: this run copied it. same_as: this archive already held the same file, which is to_id.
    how: Literal["copied", "same_as"]
    path: str
    content_hash: str
    at: UtcTime


class ArchiveImportError(ArchiveError):
    """An import can't go on. Nothing it has copied is undone, and running it again carries on."""


@dataclass(frozen=True)
class Group:
    """The files of one source and endpoint, good or rejected, for the dry run's table."""

    source: str
    endpoint: str
    rejected: bool

    @property
    def name(self) -> str:
        what = f"{self.source}/{self.endpoint}"
        return f"{what} (rejected)" if self.rejected else what


@dataclass
class Tally:
    files: int = 0
    stored_bytes: int = 0
    seasons: set[str] = field(default_factory=set)


@dataclass
class Survey:
    """What an import would do. Nothing is written to find it out."""

    to_copy: list[tuple[Companion, Path]] = field(default_factory=list)
    # Copied by an earlier run, and still here.
    imported: int = 0
    # Copied in part by an earlier run that was stopped. This run finishes them with the IDs it gave.
    unfinished: list[tuple[Companion, Path, Line]] = field(default_factory=list)
    # Files this archive already holds with the same content, with the ID each has here.
    same: list[tuple[Companion, int]] = field(default_factory=list)
    groups: dict[Group, Tally] = field(default_factory=dict)
    # Files in the other archive that have no companion. They were never in its manifest.
    no_companion: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def stored_bytes(self) -> int:
        return sum(tally.stored_bytes for tally in self.groups.values())


@dataclass
class Report:
    survey: Survey
    copied: int = 0
    finished: int = 0
    recorded_same: int = 0
    first_id: int | None = None
    last_id: int | None = None
    # Files that were not copied because they no longer match their hash in the other archive.
    damaged: list[str] = field(default_factory=list)


def read_record(record: Path) -> dict[int, Line]:
    """Every line of an import's record, by the file's ID in the archive it came from."""
    if not record.is_file():
        return {}
    lines: dict[int, Line] = {}
    for number, text in enumerate(record.read_text(encoding="utf-8").splitlines(), start=1):
        if not text.strip():
            continue
        try:
            line = Line.model_validate_json(text)
        except ValidationError as error:
            raise ArchiveImportError(f"Line {number} of {record} can't be read: {error}") from error
        lines[line.from_id] = line
    return lines


def _append(record: Path, line: Line) -> None:
    """Add one line to the record and flush it to disk, before the file it names is copied."""
    record.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(record, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(handle, (line.model_dump_json() + "\n").encode("utf-8"))
        os.fsync(handle)
    finally:
        os.close(handle)


def _same_here(target: Paths, companion: Companion) -> int | None:
    """The ID of a file this archive holds for the same request, in the same folder, with the same
    content, or None. The oldest, if there are several. Raises ArchiveError if there seems to be none and
    a companion that may be its can't be read."""
    folder = (target.archive / companion.path).parent
    if not folder.is_dir():
        return None
    named = f"{companion.label or companion.endpoint}_*{layout.COMPANION_SUFFIX}"
    unreadable: ArchiveError | None = None
    for file in sorted(folder.glob(named)):
        try:
            here = read_companion(file)
        except ArchiveError as error:
            unreadable = unreadable or error
            continue
        if (
            here.content_hash == companion.content_hash
            and here.params == companion.params
            and here.game_id == companion.game_id
            and here.label == companion.label
            and (here.rejected is None) == (companion.rejected is None)
            and (target.archive / here.path).is_file()
        ):
            return here.file_id
    if unreadable is not None:
        raise unreadable
    return None


def _chosen(companion: Companion, source: str | None, endpoint: str | None, season: str | None) -> bool:
    return (
        (source is None or companion.source == source)
        and (endpoint is None or companion.endpoint == endpoint)
        and (season is None or layout.check_season(companion.season) == season)
    )


def _companions(paths: Paths) -> Iterator[tuple[Path, Companion | None, str | None]]:
    for file in companion_files(paths):
        try:
            yield file, read_companion(file), None
        except ArchiveError as error:
            yield file, None, str(error)


def _without_companion(paths: Paths) -> int:
    """Files in an archive that have no companion beside them."""
    count = 0
    own = {paths.archive_staging.name, paths.archive_pending.name, paths.archive_imports.name}
    for folder, folders, names in os.walk(paths.archive):
        if Path(folder) == paths.archive:
            folders[:] = [name for name in folders if name not in own]
            continue
        present = set(names)
        count += sum(
            1
            for name in names
            if not name.endswith(layout.COMPANION_SUFFIX)
            and name != ".DS_Store"
            and layout.companion_name(name) not in present
        )
    return count


def survey(
    source: Paths,
    target: Paths,
    *,
    only_source: str | None = None,
    only_endpoint: str | None = None,
    only_season: str | None = None,
) -> Survey:
    """Find what an import from ``source`` into ``target`` would copy. Nothing is written."""
    record = read_record(target.archive_import_record(source.environment))
    found = Survey(no_companion=_without_companion(source))
    there = source.environment.value
    seen: dict[int, str] = {}
    for file, companion, error in _companions(source):
        if companion is None:
            found.problems.append(f"Not copied: {error}")
            continue
        here = file.relative_to(source.archive).as_posix()
        moved = here != layout.companion_name(companion.path)
        first = companion.path if moved else seen.setdefault(companion.file_id, companion.path)
        if not _chosen(companion, only_source, only_endpoint, only_season):
            continue
        if moved:
            found.problems.append(f"Not copied: {here} says its file is at {companion.path}. Was it moved?")
            continue
        data_file = source.archive / companion.path
        if not data_file.is_file():
            found.problems.append(f"Not copied: {companion.path} is missing, though its companion is there.")
            continue
        line = record.get(companion.file_id)
        recorded = line is not None and (line.path, line.content_hash) == (
            companion.path,
            companion.content_hash,
        )
        if first != companion.path and not recorded:
            # The record pairs files by their IDs there, so it can hold only one of the two.
            found.problems.append(
                f"Not copied: {companion.path} has {there} file ID {companion.file_id}, which "
                f"{first} has too."
            )
            continue
        try:
            if line is not None:
                if not recorded:
                    found.problems.append(
                        f"Not copied: the record pairs {there} file ID {companion.file_id} with {line.path}, "
                        f"but that ID is now {companion.path}."
                    )
                elif line.how == "same_as" or _whole(target, line):
                    found.imported += 1
                else:
                    found.unfinished.append((companion, data_file, line))
                continue
            same = _same_here(target, companion)
        except ArchiveError as error:
            found.problems.append(f"Not copied: {companion.path}. {error}")
            continue
        if same is not None:
            found.same.append((companion, same))
            continue
        if (target.archive / companion.path).exists():
            found.problems.append(
                f"Not copied: {companion.path} is already here and is a different file. Both are left as "
                "they are."
            )
            continue
        if (target.archive / layout.companion_name(companion.path)).exists():
            found.problems.append(
                f"Not copied: {companion.path} has a companion here already, for a file that is missing. "
                "Both are left as they are."
            )
            continue
        found.to_copy.append((companion, data_file))
        tally = found.groups.setdefault(
            Group(companion.source, companion.endpoint, companion.rejected is not None), Tally()
        )
        tally.files += 1
        tally.stored_bytes += data_file.stat().st_size
        tally.seasons.add(layout.check_season(companion.season))
    # Copied in the order they were first saved, so the new IDs keep their order.
    found.to_copy.sort(key=lambda pair: pair[0].file_id)
    found.unfinished.sort(key=lambda each: each[0].file_id)
    return found


def _whole(target: Paths, line: Line) -> bool:
    """Whether the file a record line names is here with its companion, under the ID the line gives.
    Raises ArchiveError if the companion is another file's or can't be read, so that this file can't be
    finished."""
    companion_file = target.archive / layout.companion_name(line.path)
    if not companion_file.is_file():
        return False
    file_id = read_companion(companion_file).file_id
    if file_id != line.to_id:
        raise ArchiveImportError(
            f"The record gives it file ID {line.to_id} here, and its companion here has file ID {file_id}."
        )
    return (target.archive / line.path).is_file()


def _as_here(companion: Companion, line: Line, source: Environment, commit: str | None) -> Companion:
    """The companion as this archive keeps it: the new ID, and where the file came from."""
    return companion.model_copy(
        update={
            "file_id": line.to_id,
            "pull_id": None,
            "imported_from": ImportedFrom(
                environment=source.value,
                file_id=companion.file_id,
                pull_id=companion.pull_id,
                imported_at=line.at,
                imported_by=commit,
            ),
        }
    )


@contextmanager
def _one_at_a_time(paths: Paths) -> Iterator[None]:
    lock = paths.writable(paths.archive_import_lock_file)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ArchiveImportError(
                "Another import into this archive is running. Let it finish first."
            ) from None
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def run(
    source: Paths,
    target: Paths,
    clock: Clock,
    *,
    commit: str | None = None,
    only_source: str | None = None,
    only_endpoint: str | None = None,
    only_season: str | None = None,
    dry_run: bool = False,
    on_survey: Callable[[Survey], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> Report:
    """Copy the files of ``source``'s archive that ``target``'s lacks into it, with new file IDs.

    ``source`` must be another environment's paths for reading. With ``dry_run`` nothing is written.
    """
    if not source.read_only or source.environment is target.environment:
        raise ArchiveImportError(
            "An import reads another environment's archive, through paths that can't write."
        )
    target.writable(target.archive)
    with _one_at_a_time(target) if not dry_run else _nothing():
        found = survey(
            source, target, only_source=only_source, only_endpoint=only_endpoint, only_season=only_season
        )
        if on_survey is not None:
            on_survey(found)
        report = Report(survey=found)
        if dry_run or not (found.to_copy or found.unfinished or found.same):
            return report
        needed_gb = found.stored_bytes / 1e9 + SPARE_GB
        free = files.free_gb(target.data)
        if free < needed_gb:
            raise ArchiveImportError(
                f"The disk has {free:.1f} GB free. The copies take {found.stored_bytes / 1e9:.1f} GB and "
                f"{SPARE_GB:.0f} GB should stay free, so nothing was copied."
            )

        archive = Archive(target, clock, written_by=None)
        record = target.writable(target.archive_import_record(source.environment))
        total = len(found.to_copy) + len(found.unfinished)
        done = 0

        def track(file_id: int) -> None:
            nonlocal done
            done += 1
            report.first_id = file_id if report.first_id is None else min(report.first_id, file_id)
            report.last_id = file_id if report.last_id is None else max(report.last_id, file_id)
            if on_progress is not None and (done % REPORT_EVERY == 0 or done == total):
                on_progress(done, total)

        for companion, data_file, line in found.unfinished:
            stored = data_file.read_bytes()
            problem = _problem(companion, stored)
            if problem is not None:
                raise ArchiveImportError(
                    f"{problem} An earlier run gave it file ID {line.to_id} and was stopped before it was "
                    "copied. Nothing was copied this time."
                )
            archive.copy_in(_as_here(companion, line, source.environment, commit), stored)
            report.finished += 1
            track(line.to_id)

        for companion, same in found.same:
            _append(
                record,
                Line(
                    from_id=companion.file_id,
                    to_id=same,
                    how="same_as",
                    path=companion.path,
                    content_hash=companion.content_hash,
                    at=clock.now(),
                ),
            )
            report.recorded_same += 1

        for companion, data_file in found.to_copy:
            stored = data_file.read_bytes()
            problem = _problem(companion, stored)
            if problem is not None:
                report.damaged.append(problem)
                continue
            line = Line(
                from_id=companion.file_id,
                to_id=archive.take_file_id(),
                how="copied",
                path=companion.path,
                content_hash=companion.content_hash,
                at=clock.now(),
            )
            _append(record, line)
            archive.copy_in(_as_here(companion, line, source.environment, commit), stored)
            report.copied += 1
            track(line.to_id)
        return report


def _problem(companion: Companion, stored: bytes) -> str | None:
    """What is wrong with a file as it is kept in the other archive, or None if it matches its hash."""
    try:
        content = gzip.decompress(stored) if companion.compression == "gzip" else stored
    except (OSError, EOFError, zlib.error) as error:
        return f"{companion.path}: it is damaged and can't be unzipped: {error}"
    if len(content) != companion.content_bytes or content_hash(content) != companion.content_hash:
        return f"{companion.path}: the content no longer matches the hash in its companion."
    return None


@contextmanager
def _nothing() -> Iterator[None]:
    yield
