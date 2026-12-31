"""Reading the archive: what it already holds, a file's content as it arrived, and whether a file still
matches its companion."""

import gzip
import zlib
from datetime import UTC, date, datetime
from itertools import groupby
from pathlib import Path

from swish.archive import layout
from swish.archive.companion import Companion, read_companion
from swish.archive.errors import ArchiveError
from swish.archive.writer import Pull, content_hash, newest_in_folder
from swish.common import Paths


def _date_folder(paths: Paths, pull: Pull, rejected: bool, how: str) -> Path:
    if pull.game_date is None:
        raise ArchiveError(
            "Only a pull about a date has one folder to look in. "
            f"The {pull.source}/{pull.endpoint} pull has no date, so {how}."
        )
    spot = layout.place(
        source=pull.source,
        endpoint=pull.endpoint,
        season=pull.season,
        covers=pull.game_date,
        label=pull.label,
        # The folder depends on neither of these.
        extension="json",
        fetched_at=datetime.now(UTC),
        rejected=rejected,
    )
    return paths.archive / spot.folder


def saved_copy(paths: Paths, pull: Pull) -> Companion | None:
    """The newest good copy of a pull that is about a date, such as a game's file, or None.

    This is how a collector knows a pull is done. A rejected copy doesn't count, so the pull is tried
    again, and nor does a copy whose file has been deleted.
    """
    folder = _date_folder(paths, pull, rejected=False, how="use `newest` instead")
    return newest_in_folder(pull, folder, only_whole=True)


def rejected_copy(paths: Paths, pull: Pull) -> Companion | None:
    """The newest copy of a pull about a date that a collector's check turned down, or None.

    A collector asks this to learn that the source has answered a pull with something it can't use.
    """
    folder = _date_folder(paths, pull, rejected=True, how="it has no rejected copies to find")
    return newest_in_folder(pull, folder, only_whole=True)


def seasons(paths: Paths, source: str, endpoint: str) -> list[str]:
    """The seasons an endpoint has good files for, oldest first."""
    folder = paths.archive / layout.check_folder_name("source", source)
    folder /= layout.check_folder_name("endpoint", endpoint)
    if not folder.is_dir():
        return []
    return sorted(entry.name for entry in folder.iterdir() if entry.is_dir())


def _by_name(file: Path) -> datetime:
    return layout.fetched_in_name(file.name) or datetime.min.replace(tzinfo=UTC)


def newest(paths: Paths, source: str, endpoint: str, season: str | None) -> Companion | None:
    """The good file of an endpoint for a season that was fetched last, whichever date it is filed under,
    or None. A companion whose file has been deleted doesn't count."""
    folder = paths.archive / layout.check_folder_name("source", source)
    folder = folder / layout.check_folder_name("endpoint", endpoint) / layout.check_season(season)
    if not folder.is_dir():
        return None
    # A file's name gives the second it was fetched, so only the newest companions are opened.
    files = folder.glob(f"*/*{layout.COMPANION_SUFFIX}")
    for _, same_second in groupby(sorted(files, key=_by_name, reverse=True), key=_by_name):
        whole = [
            read_companion(file)
            for file in same_second
            if file.with_name(file.name.removesuffix(layout.COMPANION_SUFFIX)).is_file()
        ]
        if whole:
            return max(whole, key=lambda companion: (companion.fetched_at, companion.file_id))
    return None


def saved_in_season(paths: Paths, source: str, endpoint: str, season: str | None) -> list[Companion]:
    """Every good file of an endpoint for a season, whichever dates they are filed under, oldest first.
    A companion whose file has been deleted doesn't count.

    For files that are about no date, such as a team's roster, which are filed under the day they were
    fetched on.
    """
    folder = paths.archive / layout.check_folder_name("source", source)
    folder = folder / layout.check_folder_name("endpoint", endpoint) / layout.check_season(season)
    if not folder.is_dir():
        return []
    found = [
        read_companion(file)
        for day in folder.iterdir()
        if day.is_dir()
        for file in day.glob(f"*{layout.COMPANION_SUFFIX}")
        if file.with_name(file.name.removesuffix(layout.COMPANION_SUFFIX)).is_file()
    ]
    return sorted(found, key=lambda companion: (companion.fetched_at, companion.file_id))


def companion_of(paths: Paths, manifest_path: str) -> Companion:
    """The companion of a file the manifest lists, from the path the manifest has for it, which is
    below the data folder. ``paths`` are those of the archive of record, ``Paths.of_record``: in dev
    the manifest lists the live archive's files.
    """
    file = paths.data / manifest_path
    return read_companion(file.with_name(layout.companion_name(file.name)))


def file_of(paths: Paths, companion: Companion) -> Path:
    """Where the companion's file is on disk."""
    return paths.archive / companion.path


def read_content(paths: Paths, companion: Companion) -> bytes:
    """The content exactly as it arrived from the source, with any compression undone."""
    file = file_of(paths, companion)
    try:
        stored = file.read_bytes()
    except OSError as error:
        raise ArchiveError(f"The archive file {file} can't be read: {error}") from error
    if companion.compression == "none":
        return stored
    try:
        return gzip.decompress(stored)
    except (OSError, EOFError, zlib.error) as error:
        raise ArchiveError(f"The archive file {file} is damaged and can't be unzipped: {error}") from error


def problem_with(paths: Paths, companion: Companion) -> str | None:
    """What is wrong with a file, in words, or None if it still matches its companion."""
    file = file_of(paths, companion)
    if not file.is_file():
        return f"{companion.path}: the file is missing, though its companion is there."
    try:
        content = read_content(paths, companion)
    except ArchiveError as error:
        return f"{companion.path}: {error}"
    if len(content) != companion.content_bytes or content_hash(content) != companion.content_hash:
        return f"{companion.path}: the content no longer matches the hash in its companion."
    return None


def saved_on(
    paths: Paths, source: str, endpoint: str, season: str | None, day: date, rejected: bool = False
) -> list[Companion]:
    """Every good file of an endpoint in one date folder, oldest first. A companion whose file has been
    deleted doesn't count.

    With ``rejected``, the files a collector's check turned down are listed instead of the good ones.
    """
    spot = layout.place(
        source=source,
        endpoint=endpoint,
        season=season,
        covers=day,
        label=None,
        # The folder depends on neither of these.
        extension="json",
        fetched_at=datetime.now(UTC),
        rejected=rejected,
    )
    folder = paths.archive / spot.folder
    if not folder.is_dir():
        return []
    found = [
        read_companion(file)
        for file in folder.glob(f"*{layout.COMPANION_SUFFIX}")
        if file.with_name(file.name.removesuffix(layout.COMPANION_SUFFIX)).is_file()
    ]
    return sorted(found, key=lambda companion: (companion.fetched_at, companion.file_id))
