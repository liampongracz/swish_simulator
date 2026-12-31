"""The doctor creates its own environment's folders, changes nothing that exists, and reports problems."""

import tempfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.common import DEPLOY_VARIABLE, Environment, files
from swish.common.doctor import Check, Status, check_location, run_doctor
from swish.common.paths import DATA_FOLDERS
from tests.helpers import FAKE_KEY, REPO_ROOT, copy_component_settings, make_paths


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


def test_a_settings_folder_others_can_open_is_a_warning(home: Path) -> None:
    assert "settings folder" not in by_name(run_doctor(environ(home)))
    (home / "settings").chmod(0o755)
    check = by_name(run_doctor(environ(home)))["settings folder"]
    assert check.status is Status.WARN and "Run: chmod 700 " in check.detail


# The disk.


@pytest.mark.parametrize(
    ("free", "status", "detail"),
    [
        (250.0, Status.OK, "250.0 GB free"),
        (20.0, Status.OK, "20.0 GB free"),
        (19.97, Status.WARN, "19.9 GB free, which is below 20 GB"),
    ],
)
def test_the_room_on_the_disk_is_held_to_the_limit_the_alerts_use(
    home: Path, monkeypatch: pytest.MonkeyPatch, free: float, status: Status, detail: str
) -> None:
    monkeypatch.setattr(files, "free_gb", lambda folder: free)
    check = by_name(run_doctor(environ(home)))["disk"]
    assert (check.status, check.detail) == (status, detail)


def test_the_disks_limit_is_the_one_in_the_jobs_file(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = (REPO_ROOT / "config" / "jobs.toml").read_text().replace("min_free_gb = 20", "min_free_gb = 300")
    copy_component_settings(make_paths(home, Environment.DEV))
    (home / "swish_sim" / "config" / "jobs.toml").write_text(text)
    monkeypatch.setattr("swish.common.paths.find_checkout", lambda: home / "swish_sim")
    assert by_name(run_doctor(environ(home)))["disk"].detail == "250.0 GB free, which is below 300 GB"


def test_a_disk_that_cant_be_asked_is_a_warning(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(folder: Path) -> float:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(files, "free_gb", refused)
    check = by_name(run_doctor(environ(home)))["disk"]
    assert check.status is Status.WARN and "Input/output error" in check.detail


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


def test_where_the_home_folder_is_doesnt_depend_on_capital_letters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("swish.common.paths._ANY_CASE", True)
    user_home = tmp_path / "liam"
    user_home.mkdir()
    for refused in ("desktop/NBA_SIM", "DROPBOX/NBA_SIM"):
        assert check_location(user_home / refused, user_home).status is Status.FAIL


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


# The backup folder and healthchecks.io, once the settings file names them.

MORNING_ID = "11111111-aaaa-4aaa-8aaa-111111111111"
GAME_DAY_ID = "22222222-bbbb-4bbb-8bbb-222222222222"
MORNING = f'morning_chain_url = "https://hc-ping.com/{MORNING_ID}"'
GAME_DAY = f'game_day_pulse_url = "https://hc-ping.com/{GAME_DAY_ID}"'
API_KEY = f'api_key = "{FAKE_KEY}"'


def with_settings(home: Path, *lines: str, **extra: str) -> dict[str, Check]:
    """What the doctor finds with these lines in the outside settings file."""
    file = home / "settings" / "config.toml"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("\n".join(lines) + "\n")
    file.chmod(0o600)
    return by_name(run_doctor({**environ(home), **extra}))


@pytest.fixture
def target(tmp_path: Path) -> Path:
    folder = tmp_path / "Backup drive" / "NBA_SIM"
    folder.mkdir(parents=True)
    return folder


def backup_check(home: Path, target: Path, **extra: str) -> Check:
    return with_settings(home, "[backup]", f'target = "{target}"', **extra)["backup"]


def test_nothing_is_said_of_a_backup_or_healthchecks_that_the_settings_do_not_name(home: Path) -> None:
    checks = with_settings(home, "[odds_api]", f'key = "{FAKE_KEY}"')
    assert "backup" not in checks and "healthchecks" not in checks


def test_a_backup_folder_that_can_be_written_to_is_fine_and_is_left_as_it_was(
    home: Path, target: Path
) -> None:
    check = backup_check(home, target)
    assert (check.status, check.detail) == (Status.OK, f"{target} is there and can be written to")
    assert list(target.iterdir()) == []


def test_a_backup_folder_that_is_not_there_fails_and_is_not_created(home: Path, tmp_path: Path) -> None:
    unplugged = tmp_path / "Volumes" / "Backup" / "NBA_SIM"
    check = backup_check(home, unplugged)
    assert check.status is Status.FAIL
    assert "isn't there. swish never creates it" in check.detail
    assert not (tmp_path / "Volumes").exists()

    a_file = tmp_path / "notes.txt"
    a_file.write_text("mine")
    assert backup_check(home, a_file).status is Status.FAIL


def test_a_backup_folder_inside_the_home_folder_fails_however_it_is_named(home: Path, tmp_path: Path) -> None:
    inside = home / "backup"
    inside.mkdir(parents=True)
    link = tmp_path / "elsewhere"
    link.symlink_to(inside)
    for target in (home, inside, link, home / "not made yet"):
        check = backup_check(home, target)
        assert check.status is Status.FAIL and "Name a folder outside it" in check.detail, target
    # A folder beside the home folder, whose name only begins the same way, is outside it.
    beside = home.with_name(f"{home.name}_backup")
    beside.mkdir()
    assert backup_check(home, beside).status is Status.OK


def test_a_home_directory_mark_in_the_backup_folder_is_understood(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "liam"))
    (tmp_path / "liam" / "NBA_SIM_backup").mkdir(parents=True)
    check = backup_check(home, Path("~/NBA_SIM_backup"))
    assert (check.status, check.detail) == (Status.OK, "~/NBA_SIM_backup is there and can be written to")


def test_a_backup_folder_that_can_not_be_written_to_fails(
    home: Path, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(**where: object) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(tempfile, "TemporaryFile", refused)
    check = backup_check(home, target)
    assert (check.status, check.detail) == (
        Status.FAIL,
        f"{target} can't be written to: Operation not permitted",
    )


def test_archive_files_that_are_only_in_icloud_are_a_warning(home: Path, target: Path) -> None:
    # Another environment's backup isn't this one's to look at.
    for environment in ("dev", "live"):
        day = target / environment / "archive" / "2026-11-19"
        day.mkdir(parents=True)
        (day / "whole.json.gz").write_bytes(b"whole")
        (day / ".DS_Store").write_bytes(b"")
    (target / "live" / "archive" / ".one.json.gz.icloud").write_bytes(b"")
    assert backup_check(home, target).status is Status.OK

    (target / "dev" / "archive" / "2026-11-19" / ".one.json.gz.icloud").write_bytes(b"")
    check = backup_check(home, target)
    assert check.status is Status.WARN
    assert check.detail.startswith(f"1 files in {target} are only in iCloud")
    assert "Keep Downloaded" in check.detail

    # A restore reads the other folders too.
    for name in ("exports/2026-11-16", "features", "models"):
        (target / "dev" / name).mkdir(parents=True)
        (target / "dev" / name / ".two.icloud").write_bytes(b"")
    assert backup_check(home, target).detail.startswith("4 files in ")


def test_healthchecks_with_both_addresses_and_the_key_is_fine(home: Path) -> None:
    check = with_settings(home, "[healthchecks]", MORNING, GAME_DAY, API_KEY)["healthchecks"]
    assert check.status is Status.OK


@pytest.mark.parametrize(
    "url",
    [
        # The address with the check's name in it. A signal sent there arrives, and pausing fails.
        "https://hc-ping.com/abcdefghijklmnopqrstuv/swish-game-day",
        f"http://hc-ping.com/{GAME_DAY_ID}",
        f"https://hc-ping.com/{GAME_DAY_ID}/start",
        f"https://hc-ping.com/{GAME_DAY_ID}?create=1",
        f"https://hc-ping.com/{GAME_DAY_ID.replace('-', '')}",
        f"https://{GAME_DAY_ID}",
        "https://hc-ping.com/",
        GAME_DAY_ID,
        "https://[",
    ],
)
def test_an_address_swish_can_not_pause_a_check_by_fails_and_is_not_shown(home: Path, url: str) -> None:
    lines = ("[healthchecks]", MORNING, f'game_day_pulse_url = "{url}"', API_KEY)
    check = with_settings(home, *lines)["healthchecks"]
    assert check.status is Status.FAIL
    assert check.detail.startswith("game_day_pulse_url: ") and "(slug)" in check.detail
    for secret in (url, GAME_DAY_ID, MORNING_ID, FAKE_KEY):
        assert secret not in check.detail


def test_a_ping_address_may_end_in_a_slash(home: Path) -> None:
    url = f'game_day_pulse_url = "https://hc-ping.com/{GAME_DAY_ID}/"'
    assert with_settings(home, "[healthchecks]", MORNING, url, API_KEY)["healthchecks"].status is Status.OK


@pytest.mark.parametrize(
    ("lines", "said", "not_said"),
    [
        ((MORNING, GAME_DAY), ["api_key isn't set", "email every evening"], ["not set yet"]),
        ((MORNING, API_KEY), ["not set yet: game_day_pulse_url,"], ["api_key"]),
        ((MORNING,), ["not set yet: game_day_pulse_url,"], ["api_key"]),
        ((GAME_DAY, API_KEY), ["not set yet: morning_chain_url,"], ["api_key"]),
        ((GAME_DAY,), ["not set yet: morning_chain_url,", "api_key isn't set"], []),
        ((API_KEY,), ["not set yet: morning_chain_url and game_day_pulse_url,"], ["api_key"]),
    ],
)
def test_healthchecks_set_up_in_part_is_a_warning(
    home: Path, lines: tuple[str, ...], said: list[str], not_said: list[str]
) -> None:
    check = with_settings(home, "[healthchecks]", *lines)["healthchecks"]
    assert check.status is Status.WARN
    assert all(words in check.detail for words in said), check.detail
    assert not any(words in check.detail for words in not_said), check.detail
    for secret in (MORNING_ID, GAME_DAY_ID, FAKE_KEY):
        assert secret not in check.detail


def test_the_command_ends_well_with_pushover_left_unset(home: Path, target: Path) -> None:
    lines = ("[healthchecks]", MORNING, GAME_DAY, API_KEY, "[backup]", f'target = "{target}"')
    with_settings(home, *lines)
    ended = CliRunner().invoke(app, ["doctor"])
    assert ended.exit_code == 0, ended.output
    assert "not set yet: odds_api.key, pushover.app_token, pushover.user_key" in ended.output
    assert MORNING_ID not in ended.output and FAKE_KEY not in ended.output


def test_a_deploy_is_not_undone_by_an_unplugged_drive_or_a_wrong_address(home: Path, tmp_path: Path) -> None:
    lines = (
        "[healthchecks]",
        'morning_chain_url = "https://hc-ping.com/key/slug"',
        "[backup]",
        f'target = "{tmp_path / "gone"}"',
    )
    by_hand = with_settings(home, *lines)
    assert [by_hand[name].status for name in ("backup", "healthchecks")] == [Status.FAIL] * 2
    deploying = with_settings(home, *lines, **{DEPLOY_VARIABLE: "1"})
    assert [deploying[name].status for name in ("backup", "healthchecks")] == [Status.WARN] * 2
    assert deploying["backup"].detail == by_hand["backup"].detail
