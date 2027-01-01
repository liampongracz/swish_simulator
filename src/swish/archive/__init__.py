"""Writes and reads raw files, their companion files and the manifest.

Other components may call what is listed here. A collector saves a response with ``Archive.save``, and
a parser reads one with ``read_content``.
"""

from swish.archive.check import CheckReport, check_files
from swish.archive.companion import Companion, read_companion
from swish.archive.errors import ArchiveError, PendingError
from swish.archive.layout import game_label
from swish.archive.manifest import SyncReport, load_pending, path_in_manifest, sync
from swish.archive.reader import (
    companion_of,
    file_of,
    newest,
    problem_with,
    read_content,
    rejected_copy,
    saved_copy,
    saved_in_season,
    saved_on,
    seasons,
)
from swish.archive.writer import Archive, Pull, Reply, Saved, Unchanged, companion_files, content_hash

__all__ = [
    "Archive",
    "ArchiveError",
    "CheckReport",
    "Companion",
    "PendingError",
    "Pull",
    "Reply",
    "Saved",
    "SyncReport",
    "Unchanged",
    "check_files",
    "companion_files",
    "companion_of",
    "content_hash",
    "file_of",
    "game_label",
    "load_pending",
    "newest",
    "path_in_manifest",
    "problem_with",
    "read_companion",
    "read_content",
    "rejected_copy",
    "saved_copy",
    "saved_in_season",
    "saved_on",
    "seasons",
    "sync",
]
