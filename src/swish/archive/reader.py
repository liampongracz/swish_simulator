"""Reading the archive: a file's content as it arrived, and whether a file still matches its companion."""

import gzip
import zlib
from pathlib import Path

from swish.archive.companion import Companion
from swish.archive.errors import ArchiveError
from swish.archive.writer import content_hash
from swish.common import Paths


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
