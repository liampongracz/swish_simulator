"""Backups: the daily copy of the archive, the weekly export, and a restore that matches the original."""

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
from tests.scheduler.helpers import DAY, eastern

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

    status = swish(runtime, "backup", "status").output.splitlines()
    assert status == [
        f"Target: {there}",
        "Archive last copied: never",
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
    assert "    ops.health_checks                   11 rows" in lines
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
        assert len(db.execute(queries.HEALTH_CHECKS).fetchall()) == 11
    with visit(runtime.paths) as db:
        assert len(db.execute(queries.HEALTH_CHECKS).fetchall()) == 22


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
    assert "  Database: ops.health_checks has 22 rows here and had 11 in the original." in restored.output
    assert "The restored copy does not match the original." in restored.output


def test_a_restore_goes_only_to_a_new_or_empty_folder_outside_the_home(
    runtime: Runtime, target: Path, home: Path, tmp_path: Path
) -> None:
    with pytest.raises(BackupError, match=r"holds no export yet. `swish backup weekly` makes one"):
        backup.restore(runtime, tmp_path / "restored")
    swish(runtime, "backup", "weekly")

    with pytest.raises(BackupError, match="A restore goes to a folder of its own"):
        backup.restore(runtime, home / "restored")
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
    fresh = health.backups(runtime, DAY + timedelta(days=1), SEVEN + timedelta(hours=24))
    assert (fresh.status, fresh.message, fresh.value["archive_age_hours"]) == ("ok", None, 24.0)

    # The drive stays unplugged over a long weekend, and then for more than a week.
    old = health.backups(runtime, DAY, SEVEN + timedelta(hours=72))
    assert (old.status, old.message) == ("warn", "The newest backup of the archive is 3 days old.")
    older = health.backups(runtime, DAY, SEVEN + timedelta(days=8))
    assert (older.status, older.message) == ("fail", "The newest backup of the archive is 8 days old.")

    no_target = health.backups(runtime_for(home, None, repository), DAY, SEVEN)
    assert no_target.status == "warn" and no_target.value["target_set"] is False


def test_old_exports_are_pruned_here_and_in_the_backup(runtime: Runtime, target: Path) -> None:
    there = target / "test" / "exports"
    for week in range(10):
        day = DAY - timedelta(weeks=week)
        for folder in (runtime.paths.exports, there):
            (folder / str(day)).mkdir(parents=True)
            (folder / str(day) / "manifest.json").write_text("{}")
    (runtime.paths.exports / "notes").mkdir()

    assert backup.prune_exports(runtime) == 4

    kept = sorted(str(DAY - timedelta(weeks=week)) for week in range(8))
    assert sorted(each.name for each in there.iterdir()) == kept
    assert sorted(each.name for each in runtime.paths.exports.iterdir()) == [*kept, "notes"]
