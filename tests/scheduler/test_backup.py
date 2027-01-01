"""Backups: the daily copy of the archive, the weekly export, and a restore that matches the original."""

import errno
import os
import shutil
from datetime import timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from swish.archive import Archive, Saved, sync
from swish.cli import app
from swish.common import Runtime
from swish.common.checkout import Checkout
from swish.common.settings import BackupSettings, load_settings
from swish.db import load_seeds, migrate, visit
from swish.scheduler import backup, health, queries
from swish.scheduler import cli as scheduler_cli
from swish.scheduler.backup import BackupError
from tests.archive.helpers import game_pull, json_reply
from tests.helpers import FakeClock, git, repo_paths
from tests.scheduler.helpers import DAY, an_export, eastern

SEVEN = eastern(7, 0)
ENDPOINTS = ("playbyplayv3", "gamerotation", "boxscoretraditionalv3")


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    clock = FakeClock(SEVEN)
    monkeypatch.setattr(scheduler_cli, "new_clock", lambda: clock)
    return clock


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """A small repository standing in for the live copy, which the weekly step bundles."""
    folder = tmp_path / "checkout"
    folder.mkdir()
    git(folder, "init", "--quiet", "--initial-branch=main")
    (folder / "pyproject.toml").write_text('[project]\nname = "swish"\n')
    git(folder, "add", "-A")
    git(folder, "commit", "--quiet", "-m", "first")
    return folder


def runtime_for(home: Path, target: Path | None, repository: Path) -> Runtime:
    paths = repo_paths(home)
    settings = load_settings(paths)
    local = settings.local.model_copy(update={"backup": BackupSettings(target=target)})
    checkout = Checkout(root=repository, kind="other checkout", commit="0123abc", changes=())
    return Runtime(paths=paths, checkout=checkout, settings=settings.model_copy(update={"local": local}))


@pytest.fixture
def target(tmp_path: Path) -> Path:
    folder = tmp_path / "Backup drive" / "NBA_SIM"
    folder.mkdir(parents=True)
    return folder


@pytest.fixture
def runtime(home: Path, target: Path, repository: Path, clock: FakeClock) -> Runtime:
    """A home with a database, three archive files in its manifest, and a backup target that exists."""
    runtime = runtime_for(home, target, repository)
    migrate(runtime.paths)
    load_seeds(runtime.paths)
    save(runtime, *ENDPOINTS)
    return runtime


def save(runtime: Runtime, *endpoints: str) -> list[Saved]:
    archive = Archive(runtime.paths, FakeClock())
    saved = [archive.save(game_pull(endpoint), json_reply({"endpoint": endpoint})) for endpoint in endpoints]
    sync(runtime.paths)
    return [each for each in saved if isinstance(each, Saved)]


def swish(runtime: Runtime, *command: str) -> Result:
    return CliRunner().invoke(app, list(command), obj=runtime)


def files_in(folder: Path) -> list[str]:
    return sorted(str(file.relative_to(folder)) for file in folder.rglob("*") if file.is_file())


def keep_fits(runtime: Runtime, content: bytes) -> None:
    """A week's fit and a season's league rates, as the daily update and a run keep them."""
    paths = runtime.paths
    for file in (
        paths.table_file("fs_1", "E1", "pace", "ab" * 32),
        paths.league_rates_file(2025, "regular"),
        # Half written by a lane that is working now.
        paths.models / "league_rates" / "2025.regular.json.71.tmp",
    ):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)


def backed_up(archive: Path) -> list[str]:
    """The files of an archive that belong in its backup: all but what it keeps only while it works."""
    working = ("_staging", "_pending", "_lock")
    return [name for name in files_in(archive) if not name.startswith(working)]


def test_the_daily_copy_takes_only_the_files_the_backup_lacks(runtime: Runtime, target: Path) -> None:
    paths = runtime.paths
    # Something half written, and the archive's own staging folder, are not copied.
    paths.archive_staging.mkdir(parents=True, exist_ok=True)
    (paths.archive_staging / "half.json.gz").write_bytes(b"half")

    first = backup.copy_archive(runtime, SEVEN)

    there = target / "test" / "archive"
    here = backed_up(paths.archive)
    assert files_in(there) == here
    # Each file has its companion, and the archive keeps a note for a person and its counter of file
    # IDs beside them.
    assert (first.copied, first.already) == (len(here), 0) and len(here) == 8
    assert "_next_file_id" in here and "README.txt" in here

    # The next morning one more file has been saved. Only it, its companion and the counter are copied.
    save(runtime, "boxscoreadvancedv3")
    second = backup.copy_archive(runtime, SEVEN + timedelta(days=1))
    assert (second.copied, second.already) == (3, 7)
    assert files_in(there) == backed_up(paths.archive)
    state = backup.read_state(paths)
    assert (state.archive_at, state.archive_files) == (SEVEN + timedelta(days=1), 10)

    # A file that was cut short in the backup is copied again.
    victim = next(file for file in there.rglob("*.json.gz"))
    victim.chmod(0o644)
    victim.write_bytes(b"cut")
    assert backup.copy_archive(runtime, SEVEN).copied == 2
    assert victim.stat().st_size > 3


def evict(file: Path) -> None:
    """Take a file off this Mac as iCloud Drive does up to macOS 13, leaving a placeholder."""
    file.with_name(f".{file.name}.icloud").write_bytes(b"placeholder")
    file.unlink()


def test_a_state_that_cannot_be_saved_leaves_the_last_one_and_nothing_beside_it(
    runtime: Runtime, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save(runtime)
    backup.copy_archive(runtime, SEVEN)
    kept, file, replace = backup.read_state(runtime.paths), runtime.paths.backup_state_file, Path.replace
    beside = set(file.parent.iterdir())

    def stopped(self: Path, to: Path) -> Path:
        if to == file:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return replace(self, to)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "replace", stopped)
        with pytest.raises(OSError, match="No space left"):
            backup.copy_archive(runtime, SEVEN + timedelta(days=1))

    assert backup.read_state(runtime.paths) == kept
    assert set(file.parent.iterdir()) == beside


def test_a_file_that_icloud_took_off_this_mac_is_not_copied_again(runtime: Runtime, target: Path) -> None:
    first = backup.copy_archive(runtime, SEVEN)
    there = target / "test" / "archive"
    gone = sorted(there.rglob("*.json.gz"))[:2]
    for file in (*gone, there / "_next_file_id"):
        evict(file)

    daily = swish(runtime, "backup", "daily")

    # The counter of file IDs changes, so it is copied whatever the backup has.
    assert daily.exit_code == 0
    assert daily.output.splitlines() == [
        f"1 archive files copied to {there} (0.0 MB). The backup already had 5.",
        f"Warning: 2 more are only in iCloud, and were not copied again. In Finder, right-click {target} and "
        "choose Keep Downloaded, so that a restore finds them on this Mac.",
    ]
    assert not any(file.exists() for file in gone)
    assert backup.read_state(runtime.paths).archive_files == first.copied == 8

    # Once they are downloaded again, nothing is said of them.
    for file in gone:
        file.with_name(f".{file.name}.icloud").unlink()
    assert backup.copy_archive(runtime, SEVEN).copied == 3
    assert "Warning" not in swish(runtime, "backup", "daily").output


@pytest.mark.parametrize("part", ["archive", "exports", "manifest", "features", "models"])
def test_a_restore_is_refused_while_part_of_the_backup_is_only_in_icloud(
    runtime: Runtime, target: Path, tmp_path: Path, part: str
) -> None:
    keep_fits(runtime, b"fitted")
    there = target / "test"
    # An older export is whole, and must not be restored in place of this week's.
    older = there / "exports" / str(DAY - timedelta(weeks=1))
    for command in ("daily", "weekly"):
        assert swish(runtime, "backup", command).exit_code == 0
    shutil.copytree(there / "exports" / str(DAY), older)
    victims = {
        "archive": next((there / "archive").rglob("*.json.gz")),
        "exports": there / "exports" / str(DAY) / "ops.source_files.parquet",
        "manifest": there / "exports" / str(DAY) / "manifest.json",
        "features": next((there / "features").rglob("*.pickle")),
        "models": next((there / "models").rglob("*.json")),
    }
    evict(victims[part])
    second_home = tmp_path / "restored"

    with pytest.raises(BackupError, match="1 files of the backup are only in iCloud") as refused:
        backup.restore(runtime, second_home)

    assert "choose Keep Downloaded" in str(refused.value)
    assert not second_home.exists()


def test_an_old_export_that_is_only_in_icloud_does_not_stop_a_restore(
    runtime: Runtime, target: Path, tmp_path: Path
) -> None:
    for command in ("daily", "weekly"):
        assert swish(runtime, "backup", command).exit_code == 0
    exports = target / "test" / "exports"
    older = exports / str(DAY - timedelta(weeks=1))
    shutil.copytree(exports / str(DAY), older)
    evict(older / "manifest.json")

    assert backup.restore(runtime, tmp_path / "restored").export.folder == exports / str(DAY)


def test_an_export_only_in_icloud_is_noticed_when_the_one_it_replaced_is_found(
    runtime: Runtime, target: Path, tmp_path: Path
) -> None:
    """The new one is missing a file, so the search falls back to the one of the same day it replaced."""
    for command in ("daily", "weekly"):
        assert swish(runtime, "backup", command).exit_code == 0
    new = target / "test" / "exports" / str(DAY)
    shutil.copytree(new, new.with_name(f"{new.name}.old"))
    evict(new / "ops.source_files.parquet")

    with pytest.raises(BackupError, match="1 files of the backup are only in iCloud"):
        backup.restore(runtime, tmp_path / "restored")

    assert not (tmp_path / "restored").exists()


def test_a_target_that_is_not_there_is_never_created(
    home: Path, tmp_path: Path, repository: Path, clock: FakeClock
) -> None:
    unplugged = tmp_path / "Volumes" / "Backup" / "NBA_SIM"
    runtime = runtime_for(home, unplugged, repository)
    migrate(runtime.paths)

    with pytest.raises(
        BackupError, match="isn't there. If it is on an external drive, plug the drive in".replace(".", r"\.")
    ):
        backup.copy_archive(runtime, SEVEN)
    daily = swish(runtime, "backup", "daily")
    assert daily.exit_code == 0
    assert daily.output.startswith(f"Nothing was backed up: the backup folder {unplugged} isn't there.")
    assert not (tmp_path / "Volumes").exists()

    weekly = swish(runtime, "backup", "weekly")
    assert weekly.exit_code == 0 and "The export was not copied to the backup" in weekly.output
    # The export itself is still made, under the data folder.
    assert (runtime.paths.exports / str(DAY) / "manifest.json").is_file()
    assert not (tmp_path / "Volumes").exists()


def test_without_a_target_the_commands_say_how_to_set_one(
    home: Path, repository: Path, clock: FakeClock
) -> None:
    runtime = runtime_for(home, None, repository)
    migrate(runtime.paths)

    daily = swish(runtime, "backup", "daily")

    assert daily.exit_code == 0
    assert daily.output == (
        "Nothing was backed up: no backup target is set. Add a [backup] table with `target` to "
        f"{runtime.paths.settings_file}, naming a folder that exists.\n"
    )
    status = swish(runtime, "backup", "status").output.splitlines()
    assert status[0].startswith("Target: not set.")
    assert status[1:] == ["Archive last copied: never", "Export last copied: never"]
    with pytest.raises(BackupError, match="no backup target is set"):
        backup.restore(runtime, home.parent / "restored")


def test_the_weekly_step_exports_and_copies_the_export_the_seeds_and_the_repository(
    runtime: Runtime, target: Path, clock: FakeClock
) -> None:
    keep_fits(runtime, b"fitted")

    weekly = swish(runtime, "backup", "weekly")

    assert weekly.exit_code == 0, weekly.output
    there = target / "test"
    lines = weekly.output.splitlines()
    assert lines[0].startswith("Exported ") and lines[0].endswith(f"to {runtime.paths.exports / str(DAY)}.")
    assert lines[1:] == [
        f"Copied the export, 11 seed files and 2 files of kept features and models (0.0 MB) to {there}.",
        f"Bundled the repository to {there / 'repository' / 'swish.bundle'}.",
    ]
    assert files_in(there / "exports" / str(DAY)) == files_in(runtime.paths.exports / str(DAY))
    assert files_in(there / "seeds") == [
        "market.books.csv",
        "market.markets.csv",
        "ops.source_gaps.csv",
        "ref.coach_spells.csv",
        "ref.codes.csv",
        "ref.player_names.csv",
        "ref.reason_keywords.csv",
        "ref.team_names.csv",
        "ref.teams.csv",
        "ref.venue_names.csv",
        "ref.venues.csv",
    ]
    assert files_in(there / "features") == [f"fs_1/tables/E1.pace.{'ab' * 16}.pickle"]
    assert files_in(there / "models") == ["league_rates/2025.regular.json"]
    # The bundle is a whole repository: it can be cloned.
    clone = target.parent / "clone"
    git(target.parent, "clone", "--quiet", str(there / "repository" / "swish.bundle"), str(clone))
    assert (clone / "pyproject.toml").is_file()
    state = backup.read_state(runtime.paths)
    assert (state.export_at, state.export_day) == (SEVEN, DAY)

    # The archive files the export lists come with it, whether or not the daily step has run.
    assert files_in(there / "archive") == backed_up(runtime.paths.archive)
    status = swish(runtime, "backup", "status").output.splitlines()
    assert status == [
        f"Target: {there}",
        "Archive last copied: Nov 19 at 7:00 AM Eastern, 0 hours ago",
        "  The backup then held 8 archive files.",
        "Export last copied: Nov 19 at 7:00 AM Eastern, 0 hours ago",
    ]


def test_the_kept_features_and_models_are_copied_whole_each_week(runtime: Runtime, target: Path) -> None:
    there = target / "test" / "models" / "league_rates"
    keep_fits(runtime, b"fitted")
    assert swish(runtime, "backup", "weekly").exit_code == 0

    # Written again at the same size, and another season's gone.
    keep_fits(runtime, b"fitter")
    (there / "2024.regular.json").write_bytes(b"old")
    # What a copy that was cut short left behind.
    (target / "test" / "models.new").mkdir()
    assert swish(runtime, "backup", "weekly").exit_code == 0

    assert files_in(there) == ["2025.regular.json"]
    assert (there / "2025.regular.json").read_bytes() == b"fitter"
    assert not (target / "test" / "models.new").exists()


@pytest.mark.parametrize("goes_at", ["features", "features.new"])
def test_a_drive_that_goes_away_while_a_copy_is_put_in_place_leaves_the_last_one_to_restore(
    runtime: Runtime, target: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, goes_at: str
) -> None:
    """The last copy is moved aside before the new one is moved in, and the drive goes at either move."""
    there = target / "test"
    keep_fits(runtime, b"fitted")
    swish(runtime, "backup", "daily")
    assert swish(runtime, "backup", "weekly").exit_code == 0
    [fit] = files_in(there / "features")

    keep_fits(runtime, b"fitter")
    move = Path.replace

    def until_it_goes(self: Path, to: Path) -> Path:
        if self == there / goes_at:
            raise OSError("The drive is gone.")
        return move(self, to)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "replace", until_it_goes)
        assert swish(runtime, "backup", "weekly").exit_code != 0

    # A restore finds the last whole copy, wherever it was left.
    second_home = tmp_path / "second"
    restored = swish(runtime, "backup", "restore", "--to", str(second_home))
    assert restored.exit_code == 0, restored.output
    assert (repo_paths(second_home).features / fit).read_bytes() == b"fitted"

    # The next week's copy goes in, and leaves nothing else behind.
    assert swish(runtime, "backup", "weekly").exit_code == 0
    assert (there / "features" / fit).read_bytes() == b"fitter"
    assert not [each.name for each in there.iterdir() if each.suffix in (".new", ".old")]


def test_a_checkout_that_cannot_be_bundled_leaves_the_rest_copied(
    home: Path, target: Path, tmp_path: Path, clock: FakeClock
) -> None:
    not_a_repository = tmp_path / "plain"
    not_a_repository.mkdir()
    runtime = runtime_for(home, target, not_a_repository)
    migrate(runtime.paths)

    weekly = swish(runtime, "backup", "weekly")

    assert weekly.exit_code == 0
    assert "The repository was not bundled: " in weekly.output
    assert (target / "test" / "exports" / str(DAY) / "manifest.json").is_file()
    assert not (target / "test" / "repository" / "swish.bundle.part").exists()


def test_a_restore_builds_a_home_that_matches_the_original(
    runtime: Runtime, target: Path, clock: FakeClock, tmp_path: Path
) -> None:
    keep_fits(runtime, b"fitted")
    assert swish(runtime, "health").exit_code == 0
    assert swish(runtime, "backup", "daily").exit_code == 0
    assert swish(runtime, "backup", "weekly").exit_code == 0
    # After the export, the original goes on: a file is saved and backed up, and a table changes.
    save(runtime, "boxscoreadvancedv3")
    assert swish(runtime, "backup", "daily").exit_code == 0
    clock.advance(86400)
    assert swish(runtime, "health").exit_code == 0
    second_home = tmp_path / "NBA_SIM restored"

    restored = swish(runtime, "backup", "restore", "--to", str(second_home))

    assert restored.exit_code == 0, restored.output
    lines = restored.output.splitlines()
    assert lines[0] == f"Restored to {second_home}"
    assert lines[1] == "  Archive: 10 files, 0.0 MB. 4 of them were compared with their hashes."
    assert lines[2] == "  Kept features and models: 2 files, 0.0 MB."
    assert lines[3] == (
        "  Database: built from the migrations, 11 seed files and the export of Nov 19 at 7:00 AM Eastern."
    )
    assert "    ops.source_files                     3 rows" in lines
    assert "    ops.health_checks                   12 rows" in lines
    assert lines[-3:] == [
        "  1 archive files saved since the export were then added to the list of files.",
        f"Every one of the {len(lines) - 7} tables matches the original as it was at the export.",
        f"Delete {second_home} when you have looked at it.",
    ]

    # The second home has its own archive and database, and nothing of the first was touched.
    there = repo_paths(second_home)
    assert backed_up(there.archive) == backed_up(runtime.paths.archive)
    assert there.league_rates_file(2025, "regular").read_bytes() == b"fitted"
    assert files_in(there.features) == files_in(runtime.paths.features)
    with visit(there) as db:
        assert len(db.execute(queries.HEALTH_CHECKS).fetchall()) == 12
    with visit(runtime.paths) as db:
        assert len(db.execute(queries.HEALTH_CHECKS).fetchall()) == 24


def test_a_restore_that_does_not_match_says_which_table_and_fails(
    runtime: Runtime, target: Path, clock: FakeClock, tmp_path: Path
) -> None:
    assert swish(runtime, "health").exit_code == 0
    swish(runtime, "backup", "daily")
    swish(runtime, "backup", "weekly")
    # The export in the backup loses a table's file to a later, different one.
    exported = target / "test" / "exports" / str(DAY) / "ops.health_checks.parquet"
    clock.advance(86400)
    swish(runtime, "health")
    with visit(runtime.paths) as db:
        db.execute(f"COPY ops.health_checks TO '{exported}' (FORMAT PARQUET)")

    restored = swish(runtime, "backup", "restore", "--to", str(tmp_path / "restored"))

    assert restored.exit_code == 1
    assert "  Database: ops.health_checks has 24 rows here and had 12 in the original." in restored.output
    assert "The restored copy does not match the original." in restored.output


def test_a_file_saved_between_the_mornings_copy_and_the_export_is_in_the_backup(
    runtime: Runtime, target: Path, tmp_path: Path
) -> None:
    assert swish(runtime, "backup", "daily").exit_code == 0
    save(runtime, "boxscoreadvancedv3")
    assert swish(runtime, "backup", "weekly").exit_code == 0

    restored = swish(runtime, "backup", "restore", "--to", str(tmp_path / "restored"))
    assert restored.exit_code == 0, restored.output
    assert "    ops.source_files                     4 rows" in restored.output


@pytest.mark.parametrize("and_a_table", [False, True])
def test_a_restore_whose_archive_lacks_files_says_which_and_fails(
    runtime: Runtime, target: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, and_a_table: bool
) -> None:
    (first, *_) = save(runtime, "boxscoreadvancedv3", "boxscorehustlev2")
    assert swish(runtime, "backup", "weekly").exit_code == 0
    there = target / "test"
    lost = there / "archive" / first.companion.path
    lost.unlink()
    lost.with_name(first.companion_file.name).unlink()
    if and_a_table:
        exported = there / "exports" / str(DAY) / "ops.health_checks.parquet"
        with visit(runtime.paths) as db:
            db.execute(
                "INSERT INTO ops.health_checks (check_date, item, status, computed_at)"
                " VALUES (?, 'disk', 'ok', ?)",
                [DAY, SEVEN],
            )
            db.execute(f"COPY ops.health_checks TO '{exported}' (FORMAT PARQUET)")

    restored = swish(runtime, "backup", "restore", "--to", str(tmp_path / "restored"))

    assert restored.exit_code == 1
    missing = f"  Archive: in the manifest, not in the archive: archive/{first.companion.path}"
    assert restored.output.splitlines().count(missing) == 1
    assert ("  Database: ops.health_checks has 1 rows here" in restored.output) is and_a_table
    assert "The restored copy does not match the original." in restored.output

    # A backup with no archive in it at all has a line for each file, up to a point.
    shutil.rmtree(there / "archive")
    monkeypatch.setattr(scheduler_cli, "MOST_PROBLEMS", 2)
    empty = swish(runtime, "backup", "restore", "--to", str(tmp_path / "empty"))
    assert empty.exit_code == 1
    assert empty.output.count("in the manifest, not in the archive") == 2
    assert "  Archive: and 3 more." in empty.output


def test_a_restore_goes_only_to_a_new_or_empty_folder_outside_the_home(
    runtime: Runtime, target: Path, home: Path, tmp_path: Path
) -> None:
    with pytest.raises(BackupError, match=r"holds no export yet. `swish backup weekly` makes one"):
        backup.restore(runtime, tmp_path / "restored")
    swish(runtime, "backup", "weekly")

    with pytest.raises(BackupError, match="A restore goes to a folder of its own"):
        backup.restore(runtime, home / "restored")
    # A restore inside the backup would be copied and pruned with it.
    with pytest.raises(BackupError, match="is inside the backup itself"):
        backup.restore(runtime, target / "restored")
    assert not (target / "restored").exists()
    file = tmp_path / "restored.txt"
    file.write_text("mine")
    with pytest.raises(BackupError, match=r"is a file\. A restore goes to a new or empty folder"):
        backup.restore(runtime, file)
    assert file.read_text() == "mine"
    full = tmp_path / "full"
    full.mkdir()
    (full / "notes.txt").write_text("mine")
    with pytest.raises(BackupError, match="is not empty"):
        backup.restore(runtime, full)
    assert (full / "notes.txt").read_text() == "mine"


def test_the_health_summary_reports_the_age_of_the_backup(
    runtime: Runtime, home: Path, repository: Path
) -> None:
    never = health.backups(runtime, DAY, SEVEN)
    assert (never.status, never.message) == ("warn", "The archive has not been backed up yet.")

    backup.copy_archive(runtime, SEVEN)
    no_export = health.backups(runtime, DAY, SEVEN)
    assert (no_export.status, no_export.message) == (
        "warn",
        "No weekly export has been copied to the backup yet. Run `uv run swish live backup weekly`.",
    )

    assert swish(runtime, "backup", "weekly").exit_code == 0
    fresh = health.backups(runtime, DAY + timedelta(days=1), SEVEN + timedelta(hours=24))
    assert (fresh.status, fresh.message, fresh.value["archive_age_hours"]) == ("ok", None, 24.0)

    # The drive stays unplugged over a long weekend, and then for more than a week.
    old = health.backups(runtime, DAY, SEVEN + timedelta(hours=72))
    assert (old.status, old.message) == ("warn", "The newest backup of the archive is 3 days old.")
    older = health.backups(runtime, DAY, SEVEN + timedelta(days=8))
    assert (older.status, older.message) == ("fail", "The newest backup of the archive is 8 days old.")

    # The archive is copied every morning, and the Monday chain's export hasn't gone for ten days.
    backup.copy_archive(runtime, SEVEN + timedelta(days=10))
    stale = health.backups(runtime, DAY, SEVEN + timedelta(days=10))
    assert (stale.status, stale.message) == ("warn", "The last weekly export in the backup is 10 days old.")

    no_target = health.backups(runtime_for(home, None, repository), DAY, SEVEN)
    assert no_target.status == "warn" and no_target.value["target_set"] is False


def test_old_exports_are_pruned_here_and_in_the_backup(runtime: Runtime, target: Path) -> None:
    there = target / "test" / "exports"
    for week in range(10):
        for folder in (runtime.paths.exports, there):
            an_export(folder / str(DAY - timedelta(weeks=week)))
    (runtime.paths.exports / "notes").mkdir()

    assert backup.prune_exports(runtime) == 4

    kept = sorted(str(DAY - timedelta(weeks=week)) for week in range(8))
    assert sorted(each.name for each in there.iterdir()) == kept
    assert sorted(each.name for each in runtime.paths.exports.iterdir()) == [*kept, "notes"]
    assert backup.prune_exports(runtime) == 0


def test_an_export_that_is_not_whole_does_not_push_out_one_that_is(runtime: Runtime, target: Path) -> None:
    there = target / "test" / "exports"
    days = [str(DAY - timedelta(weeks=week)) for week in range(12)]
    # The newest three are broken. Eight whole ones stand behind them, and then a broken one.
    for number, day in enumerate(days):
        an_export(there / day, whole=number not in (0, 1, 2, 11))
    # One that was moved aside while its day's new one took its place, and one that is the last of its day.
    an_export(there / f"{days[4]}.old")
    an_export(there / f"{days[1]}.old")

    assert backup.prune_exports(runtime) == 3

    # What was moved aside from a broken export counts as its day's, so it takes the last whole one's place.
    assert sorted(each.name for each in there.iterdir()) == sorted([*days[:10], f"{days[1]}.old"])


def test_an_export_that_icloud_took_off_this_mac_counts_as_one_that_is_kept(
    runtime: Runtime, target: Path
) -> None:
    there = target / "test" / "exports"
    for week in range(10):
        evict(an_export(there / str(DAY - timedelta(weeks=week))) / "manifest.json")
    assert backup.prune_exports(runtime) == 2


def test_a_copy_stopped_just_before_it_got_its_name_is_made_again(
    runtime: Runtime, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An archive file is read-only, and so is the copy once it has its mode. It can't be written over."""
    paths = runtime.paths
    here = next(paths.archive.rglob("*.json.gz"))
    there = target / "test" / "archive" / here.relative_to(paths.archive)
    there.parent.mkdir(parents=True)
    left = there.with_name(there.name + ".part")
    shutil.copy2(here, left)
    assert not left.stat().st_mode & 0o222

    # The tests may run as root, whom no mode stops.
    copyfile = shutil.copyfile

    def as_a_user(source: Path, to: Path) -> Path:
        if to.exists() and not to.stat().st_mode & 0o222:
            raise PermissionError(errno.EACCES, "Permission denied", str(to))
        return Path(copyfile(source, to))

    monkeypatch.setattr(shutil, "copyfile", as_a_user)
    backup.copy_archive(runtime, SEVEN)
    assert files_in(target / "test" / "archive") == backed_up(paths.archive)

    # One that fails there and then leaves nothing.
    def full(*_: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    there.unlink()
    monkeypatch.setattr(shutil, "copystat", full)
    with pytest.raises(OSError, match="No space left"):
        backup.copy_archive(runtime, SEVEN)
    assert not left.exists() and not there.exists()


def test_a_backup_folder_inside_the_home_is_refused(home: Path, repository: Path, clock: FakeClock) -> None:
    inside = home / "data" / "backup"
    inside.mkdir(parents=True)
    runtime = runtime_for(home, inside, repository)
    migrate(runtime.paths)
    daily = swish(runtime, "backup", "daily")
    assert daily.exit_code == 0
    assert "Nothing was backed up: the backup folder" in daily.output
    assert "so losing one would lose both. Name a folder outside it." in daily.output
    with pytest.raises(BackupError, match="losing one would lose both"):
        backup.copy_archive(runtime, SEVEN)
    assert list(inside.iterdir()) == []


def test_what_a_stopped_weekly_copy_left_goes_with_the_next(runtime: Runtime, target: Path) -> None:
    left = target / "test" / "exports" / f"{DAY - timedelta(weeks=1)}.new"
    an_export(left)
    # A file of such a name was put there by someone else, and doesn't stop the copy.
    another = left.with_name("notes.new")
    another.write_text("Not an export.")
    assert swish(runtime, "backup", "weekly").exit_code == 0
    assert not left.exists() and another.exists()
