"""Checks on the archive: every file has its companion, and files still match their hashes."""

import os
import random
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from swish.archive import layout
from swish.archive.companion import Companion, read_companion
from swish.archive.errors import ArchiveError
from swish.archive.reader import problem_with
from swish.archive.writer import STALE_STAGING_SECONDS
from swish.common import Paths

# Files macOS leaves in a folder that a person has opened.
_IGNORED = frozenset({".DS_Store"})


@dataclass(frozen=True)
class CheckReport:
    files: int = 0
    hashed: int = 0
    problems: list[str] = field(default_factory=list)
    # Things worth knowing that are not wrong.
    notes: list[str] = field(default_factory=list)


def check_files(paths: Paths, sample: int | None = 200, seed: int | None = None) -> CheckReport:
    """Look at every file in the archive, and compare ``sample`` of them with their hashes.

    ``sample`` of None compares every file, which reads the whole archive.
    """
    problems: list[str] = []
    notes: list[str] = []
    companions: list[Companion] = []
    own = {paths.archive_staging.name, paths.archive_pending.name, paths.archive_imports.name}
    if paths.archive.is_dir():
        for folder, folders, files in os.walk(paths.archive):
            at_top = Path(folder) == paths.archive
            if at_top:
                folders[:] = [name for name in folders if name not in own]
            folders.sort()
            names = set(files)
            for name in sorted(files):
                here = Path(folder, name).relative_to(paths.archive).as_posix()
                if name in _IGNORED or (at_top and name.startswith(("_", "README"))):
                    continue
                if name.endswith(layout.COMPANION_SUFFIX):
                    try:
                        companion = read_companion(Path(folder, name))
                    except ArchiveError as error:
                        problems.append(str(error))
                        continue
                    if here != layout.companion_name(companion.path):
                        problems.append(f"{here}: its companion says the file is at {companion.path}.")
                    elif not (paths.archive / companion.path).is_file():
                        problems.append(
                            f"{companion.path}: the file is missing, though its companion is there."
                        )
                    else:
                        companions.append(companion)
                elif layout.companion_name(name) not in names:
                    notes.append(
                        f"{here}: has no companion file. Either a save was stopped before it finished, "
                        "or the file was put here by hand. It is not in the manifest and is never parsed."
                    )

    chosen = companions
    if sample is not None and sample < len(companions):
        chosen = random.Random(seed).sample(companions, sample)
    problems.extend(problem for companion in chosen if (problem := problem_with(paths, companion)))

    if paths.archive_staging.is_dir():
        cutoff = time.time() - STALE_STAGING_SECONDS
        stale = 0
        for file in paths.archive_staging.iterdir():
            # The collectors save every minute, so a file listed here can be gone a moment later.
            with suppress(FileNotFoundError):
                stale += file.stat().st_mtime < cutoff
        if stale:
            notes.append(
                f"{stale} unfinished file(s) in {paths.archive_staging.name}, left by a program that was "
                "stopped. `swish archive sync` clears them."
            )
    return CheckReport(files=len(companions), hashed=len(chosen), problems=problems, notes=notes)
