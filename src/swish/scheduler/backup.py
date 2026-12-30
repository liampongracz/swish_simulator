"""Backups: a second copy of what can't be fetched or worked out again.

- **Every morning** the chain's back up step copies the archive files the backup doesn't have yet.
  Pre-game files can't be fetched again, so this is daily.
- **Every Monday** the export step writes the ops, model and output schemas to Parquet, and copies
  them to the backup with the seed files, the kept features and models, and a bundle of the
  repository.
- **A restore** builds a home folder from the backup: the archive is copied back, and the database
  is built from the migrations, the seed files and the newest export, then compared with what the
  export says the original held. The features and models are copied back, so the restored machine
  can simulate once its archive is parsed, without fitting the league again.

The backup target is a folder named in the outside settings file. It must exist already: an external
drive that isn't plugged in is then a folder that isn't there, and never a new folder on the laptop's
own disk. Inside it there is one folder for each environment, and the lanes back up only live.
"""

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from swish.archive import check_files, sync
from swish.common import EASTERN, Paths, Runtime, SwishError, files
from swish.db import (
    Export,
    TableState,
    built_from_the_archive,
    differences,
    export_schemas,
    import_schemas,
    load_seeds,
    migrate,
    newest_export,
)

NOT_SET = "no backup target is set"
BUNDLE = "swish.bundle"
# A file that is being written is skipped, and so is what the archive keeps only while it works: its
# staging folder, its list of files the manifest hasn't loaded yet, and its lock.
_PARTIAL = ".part"
# How the features and the models name a file until it is whole.
_BEING_WRITTEN = (".tmp", ".new")
_WORKING_FOLDERS = ("_staging", "_pending")
_WORKING_FILES = ("_lock",)


class BackupError(SwishError):
    """A backup or a restore can't go ahead."""


class BackupState(BaseModel):
    """What the laptop remembers of its backups, for the health summary."""

    model_config = ConfigDict(extra="forbid")

    # When the archive was last copied in full, and how many files the backup then held.
    archive_at: datetime | None = None
    archive_files: int = 0
    # When the last weekly export was copied, and the day it is filed under.
    export_at: datetime | None = None
    export_day: date | None = None


def read_state(paths: Paths) -> BackupState:
    try:
        return BackupState.model_validate_json(paths.backup_state_file.read_text(encoding="utf-8"))
    except (OSError, ValidationError):
        return BackupState()


def _write_state(paths: Paths, state: BackupState) -> None:
    file = paths.writable(paths.backup_state_file)
    file.parent.mkdir(parents=True, exist_ok=True)
    staged = file.with_suffix(".json.new")
    staged.write_text(state.model_dump_json() + "\n", encoding="utf-8")
    staged.replace(file)


@dataclass(frozen=True)
class Target:
    """Where this environment's backup goes."""

    # The folder named in the settings file.
    root: Path
    # This environment's folder inside it.
    folder: Path

    @property
    def archive(self) -> Path:
        return self.folder / "archive"

    @property
    def exports(self) -> Path:
        return self.folder / "exports"

    @property
    def seeds(self) -> Path:
        return self.folder / "seeds"

    @property
    def features(self) -> Path:
        return self.folder / "features"

    @property
    def models(self) -> Path:
        return self.folder / "models"

    @property
    def repository(self) -> Path:
        return self.folder / "repository"


def target(runtime: Runtime) -> Target | None:
    """The backup target, or None if the settings file names none."""
    root = runtime.settings.local.backup.target
    if root is None:
        return None
    root = root.expanduser()
    return Target(root, root / runtime.paths.environment.value)


def missing(place: Target) -> str | None:
    """Why the target can't be used now, in words for a person. None if it can."""
    if not place.root.is_dir():
        return (
            f"the backup folder {place.root} isn't there. If it is on an external drive, plug the drive "
            "in. If it is new, create the folder once by hand"
        )
    return None


def _copy(source: Path, to: Path) -> None:
    """Copy one file so that it appears under its name only when it is whole."""
    to.parent.mkdir(parents=True, exist_ok=True)
    staged = to.with_name(to.name + _PARTIAL)
    shutil.copyfile(source, staged)
    shutil.copystat(source, staged)
    staged.replace(to)


@dataclass(frozen=True)
class Copied:
    """What one pass over a folder copied."""

    copied: int = 0
    megabytes: float = 0.0
    # The files the other side already had.
    already: int = 0
    # The files the other side has only in iCloud, with a placeholder in their place on this Mac.
    evicted: int = 0


def copy_new_files(source: Path, to: Path) -> Copied:
    """Copy every file under ``source`` that ``to`` doesn't have at the same size.

    Archive files are written once and never changed, so a file of the same size is the same file. The
    few files the archive keeps for itself, whose names begin with an underscore, are copied every time.

    For the same reason a file that iCloud Drive has taken off this Mac isn't copied again: its
    placeholder says that iCloud holds it.
    """
    copied = already = evicted = size = 0
    for folder, folders, names in os.walk(source):
        folders[:] = sorted(name for name in folders if name not in _WORKING_FOLDERS)
        for name in sorted(names):
            if name.endswith(_PARTIAL) or name.startswith(".") or name in _WORKING_FILES:
                continue
            file = Path(folder) / name
            there = to / file.relative_to(source)
            bytes_here = file.stat().st_size
            try:
                bytes_there = there.stat().st_size
            except OSError:
                bytes_there = None
            if not name.startswith("_"):
                if bytes_there == bytes_here:
                    already += 1
                    continue
                if bytes_there is None and files.icloud_placeholder(there).exists():
                    evicted += 1
                    continue
            _copy(file, there)
            copied += 1
            size += bytes_here
    return Copied(copied, size / 1e6, already, evicted)


def _aside(folder: Path) -> Path:
    """Where the last copy of a folder waits while a new one takes its place."""
    return folder.with_name(folder.name + ".old")


def _put_in_place(staged: Path, to: Path) -> None:
    """Move a whole new copy of a folder to where the last one is. The last one is deleted only once the
    new one is there, so a drive that goes away in the middle leaves one or the other."""
    aside = _aside(to)
    if to.exists():
        if aside.exists():
            shutil.rmtree(aside)
        to.replace(aside)
    staged.replace(to)
    if aside.exists():
        shutil.rmtree(aside)


def _held(folder: Path) -> Path:
    """A folder of the backup, or its last copy where putting a new one in its place was cut short."""
    return folder if folder.exists() or not _aside(folder).exists() else _aside(folder)


def replace_folder(source: Path, to: Path) -> Copied:
    """Make ``to`` a fresh copy of ``source``, whole or not at all. The kept features and models are
    small, and are written again under the same name, so size says nothing of whether one changed.

    The lanes work on while it runs, so a file being written is left out and so is one that has gone
    by the time its turn comes. A source that isn't there leaves the copy as it is."""
    if not source.is_dir():
        return Copied()
    staged = to.with_name(to.name + ".new")
    if staged.exists():
        shutil.rmtree(staged)
    staged.mkdir(parents=True)
    copied = size = 0
    for folder, _, names in os.walk(source):
        for name in sorted(names):
            if name.endswith((_PARTIAL, *_BEING_WRITTEN)) or name.startswith("."):
                continue
            file = Path(folder) / name
            there = staged / file.relative_to(source)
            there.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(file, there)
            except FileNotFoundError:
                continue
            copied += 1
            size += there.stat().st_size
    _put_in_place(staged, to)
    return Copied(copied, size / 1e6)


def copy_archive(runtime: Runtime, now: datetime) -> Copied:
    """The daily step: copy the archive files the backup doesn't have yet."""
    place = target(runtime)
    if place is None:
        raise BackupError(NOT_SET)
    if (why := missing(place)) is not None:
        raise BackupError(why)
    result = copy_new_files(runtime.paths.archive, place.archive)
    state = read_state(runtime.paths)
    held = result.copied + result.already + result.evicted
    _write_state(runtime.paths, state.model_copy(update={"archive_at": now, "archive_files": held}))
    return result


def export_folder(paths: Paths, day: date) -> Path:
    return paths.exports / day.isoformat()


def export(runtime: Runtime, now: datetime) -> Export:
    """Write this week's export under the data folder. It needs no backup target."""
    day = now.astimezone(EASTERN).date()
    return export_schemas(runtime.paths, export_folder(runtime.paths, day), now, runtime.checkout.commit)


def _bundle(checkout: Path, file: Path) -> str | None:
    """Write the repository, with its whole history, to one file. Returns why it couldn't be, or None."""
    file.parent.mkdir(parents=True, exist_ok=True)
    staged = file.with_name(file.name + _PARTIAL)
    try:
        done = subprocess.run(
            ["git", "-C", str(checkout), "bundle", "create", str(staged), "--all"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as error:
        return f"git could not be started ({error})"
    if done.returncode != 0:
        staged.unlink(missing_ok=True)
        return (done.stderr.strip().splitlines() or ["git bundle failed"])[-1]
    staged.replace(file)
    return None


@dataclass(frozen=True)
class WeeklyCopy:
    """What the weekly step put in the backup."""

    export_files: int
    seed_files: int
    # The kept features and the league's rates.
    fitted: Copied = field(default_factory=Copied)
    # Why the repository wasn't bundled. None when it was.
    bundle_problem: str | None = None


def copy_weekly(runtime: Runtime, made: Export, now: datetime) -> WeeklyCopy:
    """Copy an export to the backup, with the seed files, the kept features and models, and a bundle
    of the repository."""
    place = target(runtime)
    if place is None:
        raise BackupError(NOT_SET)
    if (why := missing(place)) is not None:
        raise BackupError(why)
    paths = runtime.paths
    there = place.exports / made.folder.name
    staged = there.with_name(there.name + ".new")
    if staged.exists():
        shutil.rmtree(staged)
    shutil.copytree(made.folder, staged)
    _put_in_place(staged, there)
    seeds = sorted(paths.seeds_dir.glob("*.csv"))
    for seed in seeds:
        _copy(seed, place.seeds / seed.name)
    kept = [replace_folder(paths.features, place.features), replace_folder(paths.models, place.models)]
    fitted = Copied(sum(each.copied for each in kept), sum(each.megabytes for each in kept))
    problem = _bundle(runtime.checkout.root, place.repository / BUNDLE)
    state = read_state(paths)
    _write_state(
        paths, state.model_copy(update={"export_at": now, "export_day": date.fromisoformat(there.name)})
    )
    return WeeklyCopy(len(list(there.iterdir())), len(seeds), fitted, problem)


def _dated(folder: Path) -> list[Path]:
    """The dated folders in a folder, oldest first."""
    found = []
    for each in folder.iterdir() if folder.is_dir() else ():
        try:
            date.fromisoformat(each.name)
        except ValueError:
            continue
        if each.is_dir():
            found.append(each)
    return sorted(found)


def prune_exports(runtime: Runtime) -> int:
    """Delete all but the newest exports, here and in the backup. Returns how many were deleted."""
    keep = runtime.settings.jobs.tidy.keep_exports
    folders = [runtime.paths.writable(runtime.paths.exports)]
    place = target(runtime)
    if place is not None and missing(place) is None:
        folders.append(place.exports)
    deleted = 0
    for folder in folders:
        for old in _dated(folder)[:-keep]:
            shutil.rmtree(old)
            deleted += 1
    return deleted


@dataclass(frozen=True)
class Restored:
    """What a restore built, and how it compares with the original."""

    home: Path
    archive: Copied
    export: Export
    seeds: int
    # The tables that were compared with the original: the exported ones and the seed tables.
    compared: list[TableState] = field(default_factory=list)
    # The tables that held rows in the original and are built from the archive, so are empty here.
    to_build: list[TableState] = field(default_factory=list)
    # One line for each table that differs from the original as the export describes it.
    differences: list[str] = field(default_factory=list)
    # Archive files saved after the export, which were added to the manifest once it had been compared.
    newer_files: int = 0
    # What the check of the restored archive's files found wrong.
    archive_problems: list[str] = field(default_factory=list)
    archive_hashed: int = 0
    # The kept features and models. None were in a backup made before they were part of it.
    fitted: Copied = field(default_factory=Copied)


def _only_in_icloud(place: Target, made: Export | None) -> int:
    """How many of the files a restore would read have only a placeholder on this Mac.

    An export with a file missing is passed over for an older one, so every export newer than the one
    that was found is looked through too, and all of them when none was.
    """
    exports = [each for each in place.exports.iterdir() if each.is_dir()] if place.exports.is_dir() else []
    return sum(
        files.count_icloud_placeholders(folder)
        for folder in (
            place.archive,
            *(each for each in exports if made is None or each.name >= made.folder.name),
            _held(place.features),
            _held(place.models),
        )
    )


def restore(runtime: Runtime, home: Path, sample: int | None = 200) -> Restored:
    """Build a home folder from the backup, and compare its database with the original.

    The archive is copied back. The database is built from this checkout's migrations and seed files
    and the newest export in the backup. Nothing is read from the home folder the backup was made in.
    A backup that is partly in iCloud and not on this Mac is refused before anything is copied.
    """
    place = target(runtime)
    if place is None:
        raise BackupError(NOT_SET)
    if (why := missing(place)) is not None:
        raise BackupError(why)
    home = home.expanduser().resolve()
    if home == runtime.paths.home.resolve() or home.is_relative_to(runtime.paths.home.resolve()):
        raise BackupError(f"{home} is inside {runtime.paths.home}. A restore goes to a folder of its own.")
    if home.exists() and any(home.iterdir()):
        raise BackupError(f"{home} is not empty. A restore goes to a new or empty folder.")
    made = newest_export(place.exports)
    if evicted := _only_in_icloud(place, made):
        raise BackupError(
            f"{evicted:,} files of the backup are only in iCloud and not on this Mac, so a restore would "
            f"leave them out. In Finder, right-click {place.root} and choose Keep Downloaded. When the "
            "download has finished, run `swish backup restore` again."
        )
    if made is None:
        raise BackupError(
            f"{place.exports} holds no export yet. `swish backup weekly` makes one and copies it there."
        )
    paths = Paths(environment=runtime.paths.environment, home=home, checkout=runtime.paths.checkout)
    for folder in paths.data_folders:
        folder.mkdir(parents=True, exist_ok=True)
    archive = copy_new_files(place.archive, paths.archive) if place.archive.is_dir() else Copied()
    kept = [
        replace_folder(_held(there), here)
        for there, here in ((place.features, paths.features), (place.models, paths.models))
    ]
    migrate(paths)
    seeds = load_seeds(paths)
    import_schemas(paths, made)
    seeded = {seed.table_name for seed in seeds}
    differ = differences(paths, made, seeded)
    # The archive is copied every morning and the export is made once a week, so the backup can hold
    # files the exported manifest has no row for. They are added after the comparison.
    added = sync(paths).added if not differ else 0
    report = check_files(paths, sample=sample)
    return Restored(
        home=home,
        archive=archive,
        export=made,
        seeds=len(seeds),
        compared=[table for table in made.tables if table.file is not None or table.name in seeded],
        to_build=built_from_the_archive(made, seeded),
        differences=differ,
        newer_files=added,
        archive_problems=report.problems,
        archive_hashed=report.hashed,
        fitted=Copied(sum(each.copied for each in kept), sum(each.megabytes for each in kept)),
    )
