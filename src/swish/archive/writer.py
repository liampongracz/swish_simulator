"""The archive writer: saves one response as one file, with its companion file, and never half of one.

How a file is saved:

1. The content and then the companion are written in full to the staging folder and flushed to disk.
2. Each is given its name in the archive with a hard link, which either happens or doesn't. The file
   comes first and the companion second, so a companion always has its file.
3. The companion is also linked into the pending folder, which is the manifest loader's work list.
   Killed before this step, a save leaves a file the loader isn't told of. The weekly tidy step runs
   ``manifest.sync``, which finds it.

A program killed at any point leaves no partly written file under an archive name. Killed in the
instant between the two links of step 2, it leaves a whole file with no companion: the pull was never
recorded as done, so it is fetched again, and ``swish archive check`` reports the leftover. A link
refuses to replace a file that exists, so nothing in the archive is ever overwritten. Files are saved
read-only.

Nothing here touches the database. A pull that must happen at a set minute is saved even when another
job holds the database, and the manifest catches up afterwards.
"""

import fcntl
import gzip
import hashlib
import os
import re
import sys
import time
import uuid
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import ValidationError
from pydantic_core import PydanticSerializationError

from swish.archive import layout
from swish.archive.companion import Companion, read_companion
from swish.archive.errors import ArchiveError
from swish.common import Clock, Paths, SystemClock

HASH_PREFIX = "sha256:"
# A staged file older than this was left by a program that was killed, and is cleared away.
STALE_STAGING_SECONDS = 3600.0
_MOST_COPIES = 50
# How far the file IDs jump when the counter is lost and a companion's ID can't be read either. The IDs
# needn't follow one another, and one given to a second file would be far worse than a gap.
_ID_GAP = 1000
_ID_IN_TEXT = re.compile(rb'"file_id"\s*:\s*([0-9]{1,15})\b')
_READ_ONLY = 0o444
# The request and the kept headers are saved in the companion file, so a key must never be part of them.
# "key" counts only as a word of its own, so that a name such as "keypad" is let through.
_SECRET_WORDS = r"api[-_]?key|token|secret|password|authorization|cookie|bearer"
_SECRET_NAME = re.compile(rf"{_SECRET_WORDS}|(?<![a-z0-9])key(?![a-z0-9])", re.IGNORECASE)
# An address with a "key" that is given nothing, such as a page about key players, is let through too.
_SECRET_IN_ADDRESS = re.compile(rf"{_SECRET_WORDS}|(?<![a-z0-9])key=", re.IGNORECASE)
# In a value, a secret's name matters only where something is given to it, as in an address with
# ?apiKey=... in it, and after the word that begins a header's key.
_SECRET_GIVEN = re.compile(
    rf"""(?:{_SECRET_WORDS}|(?<![a-z0-9])key)["']?\s*[=:]\s*[^\s&]|\bbearer\s+\S""", re.IGNORECASE
)

README_TEXT = """\
The raw archive: every response swish has fetched, exactly as it arrived.

Files are filed by what was asked for, then by when they are about:

    <source>/<endpoint>/<season>/<date>/<label>_<fetch time in UTC>.<type>

    nba_stats/boxscoretraditionalv3/2025-26/2025-11-18/BOS-at-PHI_0022500123_20251119T110512Z.json.gz

- The date is the game date, the report date or the day of the slate, in Eastern time.
- Each file has a companion beside it, ending .meta.json, which says what was asked, when, and the
  hash of the content. It is plain JSON and opens in any editor.
- Folders that start with an underscore are swish's own. _rejected holds responses that failed a check.

To read a file: `swish archive show <path>` prints it, and `gunzip -c <path> | less` does the same by
hand. Please don't change, move or unzip files in place. Nothing here is ever overwritten or deleted by
swish, and the database is rebuilt from these files.
"""


@dataclass(frozen=True)
class Pull:
    """What was asked for. The collector fills this in before it fetches."""

    source: str
    endpoint: str
    params: Mapping[str, Any] = field(default_factory=dict)
    # The season the file belongs to, such as 2025-26. The collector knows it from the schedule.
    season: str | None = None
    # The date the file is about: the game date, the report date or the day of the slate.
    game_date: date | None = None
    game_id: str | None = None
    # What the file covers, for its name: layout.game_label(...) for a game, or a short word.
    label: str | None = None
    url: str | None = None
    slot_at: datetime | None = None
    reason: str | None = None
    is_backfill: bool = False
    # The planned pull this carries out, from the day's plan file, when there is one.
    pull_id: int | None = None


@dataclass(frozen=True)
class Reply:
    """What came back, exactly as received."""

    content: bytes
    # The kind of file, such as json, pdf or html.
    extension: str
    http_status: int | None = None
    headers: Mapping[str, str] = field(default_factory=dict)
    # When the response arrived. Left empty, it is the time the file is saved.
    fetched_at: datetime | None = None


@dataclass(frozen=True)
class Saved:
    """A file that is now in the archive."""

    companion: Companion
    file: Path
    companion_file: Path


@dataclass(frozen=True)
class Unchanged:
    """Nothing was saved, because the content is the same as the last saved copy."""

    same_as: Companion


def content_hash(content: bytes) -> str:
    return HASH_PREFIX + hashlib.sha256(content).hexdigest()


def _write_whole(file: Path, data: bytes, mode: int = _READ_ONLY) -> None:
    """Write a new file, read-only unless ``mode`` says otherwise, and flush it to disk before returning."""
    handle = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(handle, view) :]
        os.fsync(handle)
    finally:
        os.close(handle)


def _flush_folder(folder: Path, *, drive_too: bool = False) -> None:
    """Flush a folder's list of names to disk. Not every file system allows it, and it is only a help.

    On a Mac this hands the data to the drive, which may still write it in an order of its own. With
    ``drive_too`` the drive is asked to write down everything it was handed so far, so nothing written
    after this can outlive what came before it. That takes some milliseconds more.
    """
    with suppress(OSError):
        handle = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(handle)
            if drive_too and sys.platform == "darwin":
                fcntl.fcntl(handle, fcntl.F_FULLFSYNC)
        finally:
            os.close(handle)


def _secret_in(what: str, value: Any) -> str | None:
    """Where a parameter or a header, or anything inside it, holds a key, in words. None if it doesn't.
    The words never repeat the value."""
    if isinstance(value, Mapping):
        for name, inner in value.items():
            if _SECRET_NAME.search(str(name)):
                return f"{what} {name}"
            if (found := _secret_in(f"{what} {name}", inner)) is not None:
                return found
        return None
    if isinstance(value, Iterable) and not isinstance(value, str | bytes):
        return next((found for inner in value if (found := _secret_in(what, inner)) is not None), None)
    text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
    return f"the value of {what}" if _SECRET_GIVEN.search(text) else None


def _check_no_secret(pull: Pull, reply: Reply) -> None:
    """Raise if anything that goes into the companion file holds a key."""
    asked = _secret_in("the parameter", pull.params)
    if asked is None and pull.url and _SECRET_IN_ADDRESS.search(pull.url):
        asked = "the address"
    if asked is not None:
        raise ArchiveError(
            f"The request for {pull.source}/{pull.endpoint} carries a key in {asked}. "
            "Take the key out before the request is handed to the archive, which writes it to disk."
        )
    answered = _secret_in("the header", reply.headers)
    if answered is not None:
        raise ArchiveError(
            f"The response of {pull.source}/{pull.endpoint} carries a key in {answered}. "
            "Leave the header out before the response is handed to the archive, which writes it to disk."
        )


class Archive:
    """This environment's raw archive, for saving files."""

    def __init__(self, paths: Paths, clock: Clock | None = None, written_by: str | None = None) -> None:
        self._paths = paths
        self._clock = clock or SystemClock()
        self._written_by = written_by
        # The write guard: a program in dev can't write to the live archive.
        self._root = paths.writable(paths.archive)

    def save(
        self,
        pull: Pull,
        reply: Reply,
        *,
        only_if_changed: bool = False,
        rejected: str | None = None,
    ) -> Saved | Unchanged:
        """Save one response and its companion file.

        ``only_if_changed`` is for a page that is polled: when the content is the same as the last saved
        copy of the same request for the same date, nothing is saved. A copy whose file has been deleted
        doesn't count. ``rejected`` is the reason a collector's check turned the response down: the file
        is kept for inspection under ``_rejected`` and never parsed, whether or not it has changed.
        """
        _check_no_secret(pull, reply)
        fetched_at = reply.fetched_at or self._clock.now()
        if fetched_at.tzinfo is None:
            raise ArchiveError(
                f"The fetch time of {pull.source}/{pull.endpoint}, {fetched_at}, doesn't say its time zone."
            )
        fetched_at = fetched_at.astimezone(UTC)
        spot = layout.place(
            source=pull.source,
            endpoint=pull.endpoint,
            season=pull.season,
            covers=pull.game_date,
            label=pull.label,
            extension=reply.extension,
            fetched_at=fetched_at,
            rejected=rejected is not None,
        )
        folder = self._root / spot.folder
        digest = content_hash(reply.content)
        if only_if_changed and rejected is None:
            last = self.last_saved(pull, folder)
            if last is not None and last.content_hash == digest:
                return Unchanged(same_as=last)

        compressed = layout.is_compressed(reply.extension)
        # The companion is made before a file ID is taken, so one that can't be made uses none up. Its ID
        # and its path are filled in below.
        try:
            draft = Companion(
                file_id=1,
                path=(spot.folder / spot.name()).as_posix(),
                source=pull.source,
                endpoint=pull.endpoint,
                params=dict(pull.params),
                url=pull.url,
                season=pull.season,
                game_date=pull.game_date,
                game_id=pull.game_id,
                label=pull.label,
                fetched_at=fetched_at,
                slot_at=pull.slot_at,
                reason=pull.reason,
                is_backfill=pull.is_backfill,
                pull_id=pull.pull_id,
                http_status=reply.http_status,
                headers={name.lower(): value for name, value in reply.headers.items()},
                content_hash=digest,
                content_bytes=len(reply.content),
                compression="gzip" if compressed else "none",
                rejected=rejected,
                written_by=self._written_by,
            )
            draft.to_json()
        except (ValidationError, PydanticSerializationError) as error:
            raise ArchiveError(
                f"What is known of the {pull.source}/{pull.endpoint} pull can't be written in a companion "
                f"file, so nothing was saved: {error}"
            ) from error
        stored = gzip.compress(reply.content, compresslevel=6, mtime=0) if compressed else reply.content
        if not self._root.is_dir():
            raise ArchiveError(f"The folder {self._root} doesn't exist. Run `swish doctor` to create it.")
        for needed in (folder, self._paths.archive_staging, self._paths.archive_pending):
            needed.mkdir(parents=True, exist_ok=True)
        self._write_readme()

        token = uuid.uuid4().hex
        staged_file = self._paths.archive_staging / f"{token}.data"
        staged_companion = self._paths.archive_staging / f"{token}.meta"
        file_id = self._take_file_id()
        try:
            _write_whole(staged_file, stored)
            for copy in range(1, _MOST_COPIES + 1):
                file = folder / spot.name(copy)
                companion_file = folder / layout.companion_name(file.name)
                if companion_file.exists():
                    # Its file was deleted, or it would hold this name. The companion is that file's.
                    continue
                companion = draft.model_copy(
                    update={"file_id": file_id, "path": (spot.folder / file.name).as_posix()}
                )
                # The companion is staged before the file gets its name, so the two links that put
                # them in the archive happen one straight after the other.
                _write_whole(staged_companion, companion.to_json().encode("utf-8"))
                if self._give_name(staged_file, file):
                    break
                staged_companion.unlink()
            else:
                raise ArchiveError(f"{folder} already holds {_MOST_COPIES} files named like {spot.name()}.")
            try:
                os.link(staged_companion, companion_file)
            except FileExistsError:
                raise ArchiveError(
                    f"{companion_file} is already there, though its file was only now saved. "
                    "Run `swish archive check`."
                ) from None
            # A scratch archive's files never go into a manifest: the database is built from the
            # archive of record.
            if self._paths.keeps_the_record:
                with suppress(FileExistsError):
                    os.link(staged_companion, self._paths.archive_pending / pending_name(file_id))
        finally:
            for staged in (staged_file, staged_companion):
                staged.unlink(missing_ok=True)
        _flush_folder(folder)
        _flush_folder(self._paths.archive_pending)
        return Saved(companion=companion, file=file, companion_file=companion_file)

    def copy_in(self, companion: Companion, stored: bytes) -> Saved:
        """Put a file from another environment's archive into this one, at the place its companion gives.

        ``companion`` is the file's companion as it is to be here, with its new file ID. ``stored`` is the
        file exactly as the other archive keeps it, compressed or not. It is written whole to the staging
        folder, read back, and only then given its name with a hard link, as ``save`` does. So it is never
        seen half written, and one that reached the disk damaged never gets its name. Run again for the
        same file, it finishes what an earlier run left undone. A name already taken by a different file,
        or a companion that says something else, is an error, and nothing is overwritten.
        """
        file = self._inside(companion.path)
        companion_file = file.with_name(layout.companion_name(file.name))
        for needed in (file.parent, self._paths.archive_staging, self._paths.archive_pending):
            needed.mkdir(parents=True, exist_ok=True)
        self._write_readme()
        token = uuid.uuid4().hex
        staged_file = self._paths.archive_staging / f"{token}.data"
        staged_companion = self._paths.archive_staging / f"{token}.meta"
        try:
            finished = companion_file.is_file()
            if finished and (there := read_companion(companion_file)) != companion:
                raise ArchiveError(
                    f"{companion.path} already has a companion here, with file ID {there.file_id}, "
                    "which doesn't match. It is left as it is, and nothing was copied."
                )
            if not file.is_file():
                _write_whole(staged_file, stored)
                if staged_file.read_bytes() != stored:
                    raise ArchiveError(
                        f"{companion.path} isn't the same once it is written to this disk, so it wasn't "
                        "copied. Run it again, and look at the disk if this goes on."
                    )
                if not self._give_name(staged_file, file):
                    raise ArchiveError(f"{file} appeared while it was being copied in. Run it again.")
            elif file.read_bytes() != stored:
                raise ArchiveError(
                    f"{companion.path} is already in this archive and is a different file, so it is left "
                    "as it is and nothing was copied."
                )
            if not finished:
                _write_whole(staged_companion, companion.to_json().encode("utf-8"))
                try:
                    os.link(staged_companion, companion_file)
                except FileExistsError:
                    raise ArchiveError(f"{companion_file} appeared while it was being copied in.") from None
            if self._paths.keeps_the_record:
                # Linked from the companion itself, which an earlier run may have left without this link.
                with suppress(FileExistsError):
                    os.link(companion_file, self._paths.archive_pending / pending_name(companion.file_id))
        finally:
            for staged in (staged_file, staged_companion):
                staged.unlink(missing_ok=True)
        _flush_folder(file.parent)
        _flush_folder(self._paths.archive_pending)
        return Saved(companion=companion, file=file, companion_file=companion_file)

    def take_file_id(self) -> int:
        """Hand out the next file ID, under the archive's lock."""
        return self._take_file_id()

    def _inside(self, path: str) -> Path:
        """Where a path below the archive folder points, refusing one that would lead out of it or into
        the archive's own folders."""
        relative = PurePosixPath(path)
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise ArchiveError(f'"{path}" is not a place in the archive.')
        top = relative.parts[0]
        if top.startswith("_") and top != layout.REJECTED:
            raise ArchiveError(f'"{path}" is in one of the archive\'s own folders.')
        # Its source, endpoint, season and date folders, and its name, all one deeper if it was rejected.
        if len(relative.parts) != (6 if top == layout.REJECTED else 5):
            raise ArchiveError(f'"{path}" is not a place in the archive.')
        return self._paths.writable(self._root / relative)

    def last_saved(self, pull: Pull, folder: Path) -> Companion | None:
        """The newest copy of the same request in ``folder`` whose file is there, or None."""
        return newest_in_folder(pull, folder, only_whole=True)

    def clear_stale_staging(self) -> int:
        """Remove staged files that a killed program left behind. Returns how many were removed."""
        staging = self._paths.archive_staging
        if not staging.is_dir():
            return 0
        removed = 0
        cutoff = time.time() - STALE_STAGING_SECONDS
        for file in staging.iterdir():
            with suppress(FileNotFoundError):
                if file.stat().st_mtime < cutoff:
                    file.unlink()
                    removed += 1
        return removed

    def raise_next_file_id(self, above: int) -> bool:
        """Make sure the next file ID handed out is greater than ``above``. Returns True if it changed.

        The manifest loader calls this with the highest ID it found on disk, which repairs a counter
        that was lost or restored from an older backup than the files.
        """
        with self._locked():
            if self._read_next_file_id() > above:
                return False
            self._write_next_file_id(above + 1)
            return True

    # Giving names.

    def _give_name(self, staged_file: Path, file: Path) -> bool:
        """Link the staged file to its name in the archive. Returns False if the name is taken.

        A link never replaces a file, so nothing in the archive is overwritten.
        """
        try:
            os.link(staged_file, file)
        except FileExistsError:
            return False
        except OSError as error:
            raise ArchiveError(
                f"The file {file} can't be saved: {error}. The archive needs a disk that allows hard "
                "links, such as the Mac's internal disk."
            ) from error
        return True

    def _write_readme(self) -> None:
        readme = self._paths.archive_readme
        if readme.exists():
            return
        staged = self._paths.archive_staging / f"{uuid.uuid4().hex}.readme"
        try:
            _write_whole(staged, README_TEXT.encode("utf-8"))
            with suppress(FileExistsError):
                os.link(staged, readme)
        finally:
            staged.unlink(missing_ok=True)

    # File IDs. They are handed out here and written into the companion files, never by the database,
    # so a manifest rebuilt from the companion files gives every file the ID it had before.

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._root.mkdir(parents=True, exist_ok=True)
        with self._paths.archive_lock_file.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def _take_file_id(self) -> int:
        with self._locked():
            file_id = self._read_next_file_id()
            self._write_next_file_id(file_id + 1)
            return file_id

    def _read_next_file_id(self) -> int:
        try:
            return int(self._paths.archive_file_id_file.read_text().strip())
        except (FileNotFoundError, ValueError):
            # The counter is missing or damaged, so it is worked out again from the files themselves.
            return highest_file_id(self._paths) + 1

    def _write_next_file_id(self, value: int) -> None:
        """Move the counter, and flush it to disk before the ID below it is used.

        A companion is flushed as it is saved. Were the counter not, a Mac that lost power could come
        back with a file that has an ID and a counter that hands the same ID out again.
        """
        self._paths.archive_staging.mkdir(parents=True, exist_ok=True)
        staged = self._paths.archive_staging / f"{uuid.uuid4().hex}.counter"
        try:
            _write_whole(staged, f"{value}\n".encode(), mode=0o644)
            staged.replace(self._paths.archive_file_id_file)
        finally:
            staged.unlink(missing_ok=True)
        _flush_folder(self._root, drive_too=True)


def newest_in_folder(pull: Pull, folder: Path, only_whole: bool = False) -> Companion | None:
    """The newest copy of the same request in ``folder``, or None if there is none.

    With ``only_whole``, a companion whose file has been deleted doesn't count.
    """
    if not folder.is_dir():
        return None
    params = dict(pull.params)
    # A file's name starts with its label, so only the files that could match are opened.
    named = f"{pull.label or pull.endpoint}_*{layout.COMPANION_SUFFIX}"
    same = [
        companion
        for file in folder.glob(named)
        if (companion := read_companion(file)).params == params
        and companion.game_id == pull.game_id
        and companion.label == pull.label
        and (not only_whole or file.with_name(file.name.removesuffix(layout.COMPANION_SUFFIX)).is_file())
    ]
    return max(same, key=lambda companion: (companion.fetched_at, companion.file_id), default=None)


def pending_name(file_id: int) -> str:
    return f"{file_id:012d}{layout.COMPANION_SUFFIX}"


def companion_files(paths: Paths) -> Iterator[Path]:
    """Every companion file in the archive, good files and rejected ones, in a steady order."""
    skipped = {paths.archive_staging.name, paths.archive_pending.name}
    if not paths.archive.is_dir():
        return
    for folder, folders, files in os.walk(paths.archive):
        if Path(folder) == paths.archive:
            folders[:] = [name for name in folders if name not in skipped]
        folders.sort()
        for name in sorted(files):
            if name.endswith(layout.COMPANION_SUFFIX):
                yield Path(folder, name)


def pending_file_id(name: str) -> int | None:
    """The file ID a name in the pending folder gives. None for a file that isn't an entry."""
    digits = name.removesuffix(layout.COMPANION_SUFFIX)
    return int(digits) if digits.isascii() and digits.isdigit() else None


def highest_file_id(paths: Paths) -> int:
    """The highest file ID that may have been given to a file, or 0 for an empty archive.

    A companion that can't be read doesn't stop this, because nothing could be saved until somebody had
    mended it. The ID is then looked for in its text, and if it isn't there either the answer is well
    past every ID that is known.
    """
    highest = 0
    unknown = False
    for file in companion_files(paths):
        try:
            file_id = read_companion(file).file_id
        except ArchiveError:
            found = None
            with suppress(OSError):
                found = _ID_IN_TEXT.search(file.read_bytes())
            if found is None:
                unknown = True
                continue
            file_id = int(found[1])
        highest = max(highest, file_id)
    if paths.archive_pending.is_dir():
        for entry in paths.archive_pending.iterdir():
            highest = max(highest, pending_file_id(entry.name) or 0)
    return highest + _ID_GAP if unknown else highest
