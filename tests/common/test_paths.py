"""Paths come from SWISH_HOME and SWISH_ENV, and one environment can't write another's data."""

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from swish.common import Environment, StartupError, WrongEnvironmentError, is_within
from swish.common import paths as paths_module
from swish.common.paths import DATA_FOLDERS, is_same_folder, resolve_paths
from tests.helpers import REPO_ROOT, make_paths


def test_the_home_folder_defaults_to_projects_nba_sim() -> None:
    paths = resolve_paths({})
    assert paths.home == Path.home() / "projects" / "NBA_SIM"
    assert paths.environment is Environment.DEV
    assert paths.data == paths.home / "data" / "dev"


def test_swish_home_moves_everything(home: Path) -> None:
    paths = resolve_paths({"SWISH_HOME": str(home), "SWISH_ENV": "live"})
    assert paths.database_file == home / "data" / "live" / "db" / "swish.duckdb"
    assert paths.settings_file == home / "settings" / "config.toml"
    assert paths.working_clone == home / "swish_sim"
    assert paths.live_copy == home / "swish_sim_live"


def test_the_checkout_is_the_repository_the_code_runs_from() -> None:
    paths = resolve_paths({})
    assert paths.checkout == REPO_ROOT
    assert paths.config_dir == REPO_ROOT / "config"
    assert paths.migrations_dir.is_dir()
    assert paths.seeds_dir.is_dir()


def test_each_environment_has_the_same_folders(home: Path) -> None:
    for environment in Environment:
        paths = make_paths(home, environment)
        assert [folder.name for folder in paths.data_folders] == list(DATA_FOLDERS)
        assert all(folder.parent == home / "data" / environment.value for folder in paths.data_folders)


def test_a_relative_home_stops_the_program() -> None:
    with pytest.raises(StartupError, match="full path"):
        resolve_paths({"SWISH_HOME": "somewhere/NBA_SIM"})


def test_the_test_environment_needs_its_own_home() -> None:
    with pytest.raises(StartupError, match="temporary folder"):
        resolve_paths({"SWISH_ENV": "test"})


# The write guard.


def test_dev_cannot_write_under_the_live_data_folder(home: Path) -> None:
    dev = make_paths(home, Environment.DEV)
    live = make_paths(home, Environment.LIVE)
    for target in [live.database_file, live.archive / "odds" / "2026" / "file.json", live.data, live.logs]:
        with pytest.raises(WrongEnvironmentError, match="can't write"):
            dev.writable(target)


def test_dev_can_write_its_own_data(home: Path) -> None:
    dev = make_paths(home, Environment.DEV)
    assert dev.writable(dev.database_file) == dev.database_file
    dev.writable(dev.runs / "run_1" / "sims.parquet")


def test_live_cannot_write_dev_data_either(home: Path) -> None:
    live = make_paths(home, Environment.LIVE)
    with pytest.raises(WrongEnvironmentError):
        live.writable(make_paths(home, Environment.DEV).database_file)


def test_dot_dot_does_not_get_around_the_guard(home: Path) -> None:
    dev = make_paths(home, Environment.DEV)
    with pytest.raises(WrongEnvironmentError):
        dev.writable(dev.data / ".." / "live" / "db" / "swish.duckdb")


def test_a_link_into_live_does_not_get_around_the_guard(home: Path) -> None:
    dev = make_paths(home, Environment.DEV)
    live = make_paths(home, Environment.LIVE)
    live.db.mkdir(parents=True)
    dev.data.mkdir(parents=True)
    (dev.data / "shortcut").symlink_to(live.db)
    with pytest.raises(WrongEnvironmentError):
        dev.writable(dev.data / "shortcut" / "swish.duckdb")


def test_a_dev_folder_that_is_a_link_to_live_is_refused(home: Path) -> None:
    dev = make_paths(home, Environment.DEV)
    live = make_paths(home, Environment.LIVE)
    live.data.mkdir(parents=True)
    dev.data.symlink_to(live.data)
    with pytest.raises(WrongEnvironmentError):
        dev.writable(dev.database_file)


def test_another_way_to_write_a_folders_name_does_not_get_around_the_guard(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Mac's disk takes DATA/Live and data/live for one folder, whether or not it is there yet."""
    dev = make_paths(home, Environment.DEV)
    targets = [home / "DATA" / "live" / "db" / "swish.duckdb", home / "data" / "Live" / "archive"]
    # On a disk that tells the two apart they are different folders, and not the guard's business.
    monkeypatch.setattr(paths_module, "_ANY_CASE", False)
    assert not is_within(targets[0], home / "data")

    monkeypatch.setattr(paths_module, "_ANY_CASE", True)
    for target in targets:
        with pytest.raises(WrongEnvironmentError, match="can't write"):
            dev.writable(target)
    own = home / "Data" / "DEV" / "runs"
    assert dev.writable(own) == own
    # An accent can be written in two ways that look the same.
    assert is_within(home / "Jose\u0301" / "x", home / "Jos\u00e9")
    assert not is_within(home / "data" / "live2", home / "data" / "live")


def test_a_folder_is_known_by_more_than_its_name(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A Mac has a second name for the whole of the user's disk, which no link shows."""
    live = home / "data" / "live"
    other_name = home / "system" / "data" / "live"
    for folder in (live, other_name):
        folder.mkdir(parents=True)
    known = paths_module._on_disk
    monkeypatch.setattr(paths_module, "_on_disk", lambda path: known(live if path == other_name else path))

    assert is_within(other_name / "db" / "new.duckdb", live) and is_same_folder(other_name, live)
    with pytest.raises(WrongEnvironmentError, match="can't write"):
        make_paths(home, Environment.DEV).writable(other_name / "db" / "new.duckdb")


def test_the_home_directory_mark_is_the_users_own(tmp_path: Path) -> None:
    environ = {"HOME": str(tmp_path), "SWISH_HOME": "~/sims"}
    assert resolve_paths(environ).home == tmp_path / "sims"
    assert resolve_paths({"HOME": str(tmp_path)}).home == tmp_path / "projects" / "NBA_SIM"


def test_data_outside_any_environment_folder_is_refused(home: Path) -> None:
    dev = make_paths(home, Environment.DEV)
    with pytest.raises(WrongEnvironmentError, match="only below"):
        dev.writable(dev.data_root / "stray.duckdb")


def test_paths_outside_the_data_folder_are_not_the_guards_business(home: Path, tmp_path: Path) -> None:
    dev = make_paths(home, Environment.DEV)
    dev.writable(tmp_path / "report.html")
    dev.writable(dev.settings_dir)


def test_another_environments_paths_are_for_reading_only(home: Path) -> None:
    dev = make_paths(home, Environment.DEV)
    live = dev.for_reading(Environment.LIVE)
    assert live.database_file == home / "data" / "live" / "db" / "swish.duckdb"
    assert live.checkout == dev.checkout
    for target in [live.database_file, live.state / "running", home / "elsewhere.txt"]:
        with pytest.raises(WrongEnvironmentError, match="nothing may be written through them"):
            live.writable(target)
    # Its own environment's paths are the same paths, and still its own to write.
    assert dev.for_reading(Environment.DEV).writable(dev.database_file) == dev.database_file


def test_paths_for_reading_never_become_writable_by_asking_again(home: Path) -> None:
    dev = make_paths(home, Environment.DEV)
    live = make_paths(home, Environment.LIVE)
    for reading in [
        dev.for_reading(Environment.LIVE).for_reading(Environment.LIVE),
        dev.of_record().for_reading(Environment.LIVE),
        dev.for_reading(Environment.LIVE).for_reading(Environment.DEV),
        dev.for_reading(Environment.DEV).for_reading(Environment.LIVE).of_record(),
        live.for_reading(Environment.DEV).for_reading(Environment.DEV),
    ]:
        for target in [reading.database_file, live.database_file, dev.database_file]:
            with pytest.raises(WrongEnvironmentError, match="nothing may be written through them"):
                reading.writable(target)


def test_a_feature_file_is_named_for_its_feature_set_game_cutoff_and_stage(home: Path) -> None:
    paths = make_paths(home, Environment.DEV)
    cutoff = datetime(2026, 1, 20, 17, tzinfo=timezone(timedelta(hours=-5)))
    file = paths.feature_file("fs_0123456789ab", 2025, "0022500615", cutoff, 1)
    assert file == (
        home / "data/dev/features/fs_0123456789ab/2025/0022500615/20260120T220000Z.stage1.parquet"
    )
    assert file.is_relative_to(paths.feature_set_folder("fs_0123456789ab"))
    # A cutoff is kept to the fraction of a second it was given with, so two cutoffs never share a file.
    exact = datetime(2026, 1, 20, 22, 0, 0, 250000, tzinfo=UTC)
    assert paths.feature_file("fs_0123456789ab", 2025, "0022500615", exact, 2).name == (
        "20260120T220000.250000Z.stage2.parquet"
    )
