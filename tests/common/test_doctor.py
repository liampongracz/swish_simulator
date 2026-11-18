"""The doctor creates its own environment's folders, changes nothing that exists, and reports problems."""

from pathlib import Path

from swish.common.doctor import Check, Status, check_location, run_doctor
from swish.common.paths import DATA_FOLDERS
from tests.helpers import FAKE_KEY


def by_name(checks: list[Check]) -> dict[str, Check]:
    return {check.name: check for check in checks}


def environ(home: Path, environment: str = "dev") -> dict[str, str]:
    return {"SWISH_HOME": str(home), "SWISH_ENV": environment}


def test_it_creates_the_home_folder_and_this_environments_folders(home: Path) -> None:
    checks = by_name(run_doctor(environ(home)))
    assert checks["folders"].status is Status.CREATED
    assert (home / "settings").is_dir()
    assert sorted(folder.name for folder in (home / "data" / "dev").iterdir()) == sorted(DATA_FOLDERS)
    assert not any(check.status is Status.FAIL for check in checks.values())


def test_dev_creates_nothing_under_the_live_data_folder(home: Path) -> None:
    run_doctor(environ(home))
    assert not (home / "data" / "live").exists()


def test_the_settings_folder_is_private(home: Path) -> None:
    run_doctor(environ(home))
    assert (home / "settings").stat().st_mode & 0o077 == 0


def test_a_second_run_creates_and_changes_nothing(home: Path) -> None:
    run_doctor(environ(home))
    kept = home / "data" / "dev" / "db" / "swish.duckdb"
    kept.write_text("not really a database")
    before = sorted(home.rglob("*"))
    checks = by_name(run_doctor(environ(home)))
    assert checks["folders"].status is Status.OK
    assert sorted(home.rglob("*")) == before
    assert kept.read_text() == "not really a database"


def test_it_fills_in_only_the_folders_that_are_missing(home: Path) -> None:
    (home / "data" / "dev" / "db").mkdir(parents=True)
    checks = by_name(run_doctor(environ(home)))
    assert checks["folders"].status is Status.CREATED
    assert "data/dev/db" not in checks["folders"].detail
    assert "data/dev/archive" in checks["folders"].detail


def test_live_from_the_wrong_folder_fails_and_creates_nothing(home: Path) -> None:
    checks = by_name(run_doctor(environ(home, "live")))
    assert checks["guard"].status is Status.FAIL
    assert not home.exists()


def test_a_bad_environment_name_fails(home: Path) -> None:
    [check] = run_doctor(environ(home, "production"))
    assert check.status is Status.FAIL


def test_a_missing_settings_file_is_only_a_warning(home: Path) -> None:
    checks = by_name(run_doctor(environ(home)))
    assert checks["settings file"].status is Status.WARN
    assert checks["settings"].status is Status.OK


def test_a_settings_file_others_can_read_fails(home: Path) -> None:
    run_doctor(environ(home))
    file = home / "settings" / "config.toml"
    file.write_text(f'[odds_api]\nkey = "{FAKE_KEY}"\n')
    file.chmod(0o644)
    assert by_name(run_doctor(environ(home)))["settings file"].status is Status.FAIL
    file.chmod(0o600)
    checks = by_name(run_doctor(environ(home)))
    assert checks["settings file"].status is Status.OK
    assert checks["keys"].status is Status.WARN
    assert "pushover.user_key" in checks["keys"].detail
    assert "odds_api.key" not in checks["keys"].detail
    assert FAKE_KEY not in "".join(check.detail for check in checks.values())


def test_an_unknown_setting_fails(home: Path) -> None:
    run_doctor(environ(home))
    file = home / "settings" / "config.toml"
    file.write_text(f'[odds_api]\nkee = "{FAKE_KEY}"\n')
    file.chmod(0o600)
    checks = by_name(run_doctor(environ(home)))
    assert checks["settings"].status is Status.FAIL
    assert "unknown setting odds_api.kee" in checks["settings"].detail


# Where the home folder may sit.


def test_a_home_folder_in_documents_fails(tmp_path: Path) -> None:
    user_home = tmp_path / "liam"
    (user_home / "Documents").mkdir(parents=True)
    check = check_location(user_home / "Documents" / "NBA_SIM", user_home)
    assert check.status is Status.FAIL
    assert "cron" in check.detail


def test_a_home_folder_in_a_synced_folder_fails(tmp_path: Path) -> None:
    user_home = tmp_path / "liam"
    user_home.mkdir()
    for synced in ["Library/Mobile Documents/com~apple~CloudDocs/NBA_SIM", "Dropbox/NBA_SIM"]:
        assert check_location(user_home / synced, user_home).status is Status.FAIL


def test_a_home_folder_in_projects_is_fine(tmp_path: Path) -> None:
    user_home = tmp_path / "liam"
    user_home.mkdir()
    assert check_location(user_home / "projects" / "NBA_SIM", user_home).status is Status.OK


def test_a_bad_location_creates_nothing(tmp_path: Path) -> None:
    user_home = tmp_path / "liam"
    (user_home / "Desktop").mkdir(parents=True)
    home = user_home / "Desktop" / "NBA_SIM"
    checks = by_name(run_doctor({**environ(home), "HOME": str(user_home)}))
    assert checks["location"].status is Status.FAIL
    assert not home.exists()
