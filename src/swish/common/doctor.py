"""The doctor: checks this Mac's setup, and creates the folders that are missing.

It creates folders for its own environment only, never changes a file that exists, and can be run as
often as you like. On the Mac it also checks the crontab lines that start the lanes and the wake time.
Once the settings file names a backup folder or the checks at healthchecks.io, it checks those too. It
sends nothing, and never prints an address or a key.
"""

import math
import os
import platform
import stat
import sys
import tempfile
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path

from swish.common import cron, files
from swish.common.checkout import Checkout, read_checkout
from swish.common.errors import SettingsError, StartupError, SwishError
from swish.common.guard import check_start
from swish.common.paths import DATA_FOLDERS, Paths, is_within, resolve_paths, user_home
from swish.common.programs import DEPLOY_VARIABLE
from swish.common.settings import (
    EXAMPLE_FILE,
    LANES,
    AlertSettings,
    HealthchecksSettings,
    Settings,
    load_settings,
)

# macOS can refuse cron access to these folders in the user's home.
_NO_CRON_ACCESS = ("Desktop", "Documents", "Downloads")
# A folder that a sync service uploads would be read while the database is being written.
# The names are in small letters, since a Mac takes any.
_SYNCED = ("mobile documents", "cloudstorage", "icloud drive", "dropbox", "onedrive", "google drive")


class Status(StrEnum):
    OK = "ok"
    CREATED = "created"
    WARN = "warn"
    FAIL = "FAIL"


@dataclass(frozen=True)
class Check:
    status: Status
    name: str
    detail: str


def _short(path: Path) -> str:
    """A path as a person would type it, with ~ for the home directory."""
    try:
        return f"~/{path.relative_to(Path.home())}"
    except ValueError:
        return str(path)


def _existing(path: Path) -> Path:
    """The path itself, or its nearest parent that exists."""
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def _environment(paths: Paths, checkout: Checkout) -> Check:
    if checkout.commit is None:
        state = "which git can't read"
    else:
        state = f"at commit {checkout.commit[:7]}"
        if checkout.changes:
            state += " with uncommitted changes"
    return Check(
        Status.OK,
        "environment",
        f"{paths.environment.value}, running the {checkout.kind} {_short(checkout.root)}, {state}",
    )


def _python(paths: Paths) -> Check:
    version = platform.python_version()
    own = paths.checkout.resolve() / ".venv"
    if Path(sys.prefix).resolve() == own:
        return Check(Status.OK, "python", f"{version}, from this checkout's own .venv")
    return Check(
        Status.WARN,
        "python",
        f"{version}, from {sys.prefix} and not from this checkout's own .venv. Run `uv sync` here.",
    )


def check_location(home: Path, of_user: Path) -> Check:
    """The rules for where the home folder may sit, from the Repository layout tab. ``of_user`` is the
    user's own home directory."""
    resolved = home.resolve()
    for name in _NO_CRON_ACCESS:
        if is_within(home, of_user / name):
            return Check(
                Status.FAIL,
                "location",
                f"{_short(home)} is inside {name}, where macOS can refuse cron access.",
            )
    synced = [part for part in resolved.parts if part.casefold() in _SYNCED]
    if synced:
        return Check(
            Status.FAIL,
            "location",
            f"{_short(home)} is inside a synced folder ({synced[0]}), which can damage the database.",
        )
    try:
        same_disk = _existing(resolved).stat().st_dev == of_user.stat().st_dev
    except OSError:
        same_disk = True
    if not same_disk:
        return Check(
            Status.WARN,
            "location",
            f"{_short(home)} is on a different disk from your home folder. It belongs on the internal disk.",
        )
    return Check(Status.OK, "location", f"{_short(home)} is outside the synced and protected folders")


def _folders(paths: Paths) -> Check:
    wanted = [
        (paths.home, 0o755),
        (paths.settings_dir, 0o700),
        *((folder, 0o755) for folder in paths.data_folders),
    ]
    created: list[str] = []
    try:
        for folder, mode in wanted:
            if folder.exists() and not folder.is_dir():
                return Check(Status.FAIL, "folders", f"{_short(folder)} exists and is not a folder.")
            if not folder.is_dir():
                paths.writable(folder).mkdir(parents=True, mode=mode)
                created.append(
                    "the home folder" if folder == paths.home else str(folder.relative_to(paths.home))
                )
    except (OSError, SwishError) as error:
        return Check(Status.FAIL, "folders", f"can't create a folder: {error}")
    where = f"{_short(paths.data)} has its {len(DATA_FOLDERS)} folders, and the settings folder is in place"
    if created:
        return Check(
            Status.CREATED, "folders", f"created {len(created)} in {_short(paths.home)}: {', '.join(created)}"
        )
    return Check(Status.OK, "folders", where)


def _settings(paths: Paths) -> tuple[list[Check], Settings | None]:
    """What there is to say of the settings, and the settings themselves if they can be read."""
    checks: list[Check] = []
    file = paths.settings_file
    folder = paths.settings_dir
    if folder.is_dir() and stat.S_IMODE(folder.stat().st_mode) & 0o077:
        checks.append(
            Check(
                Status.WARN,
                "settings folder",
                f"{_short(folder)} can be opened by other users. Run: chmod 700 {_short(folder)}",
            )
        )
    if file.is_file():
        if stat.S_IMODE(file.stat().st_mode) & 0o077:
            checks.append(
                Check(
                    Status.FAIL,
                    "settings file",
                    f"{_short(file)} can be read by other users. Run: chmod 600 {_short(file)}",
                )
            )
        else:
            checks.append(Check(Status.OK, "settings file", f"{_short(file)} can be read only by you"))
    else:
        checks.append(
            Check(
                Status.WARN,
                "settings file",
                f"{_short(file)} doesn't exist yet. When you have a key to add, copy "
                f"config/{EXAMPLE_FILE} there and run: chmod 600 {_short(file)}",
            )
        )
    try:
        settings = load_settings(paths)
    except SettingsError as error:
        checks.extend(Check(Status.FAIL, "settings", problem) for problem in error.problems)
        return checks, None
    checks.append(Check(Status.OK, "settings", "every setting is known and has a valid value"))
    unset = settings.local.unset()
    if file.is_file() and unset:
        checks.append(Check(Status.WARN, "keys", f"not set yet: {', '.join(unset)}"))
    elif file.is_file():
        checks.append(Check(Status.OK, "keys", "every key and address is set"))
    return checks, settings


def check_backup(paths: Paths, target: Path) -> Check:
    """Whether the backup folder the settings file names can be copied to."""
    root = target.expanduser()
    shown = _short(root)
    if is_within(root, paths.home):
        return Check(
            Status.FAIL,
            "backup",
            f"{shown} is inside {_short(paths.home)}, so losing one loses both. Name a folder outside it.",
        )
    try:
        if not root.is_dir():
            return Check(
                Status.FAIL,
                "backup",
                f"{shown} isn't there. swish never creates it, so that an unplugged drive can't turn into "
                "a folder on this disk. Plug the drive in or, if it is new, create the folder once by hand.",
            )
        # Gone again as soon as it is closed, whatever happens in between.
        with tempfile.TemporaryFile(dir=root):
            pass
    except OSError as error:
        return Check(Status.FAIL, "backup", f"{shown} can't be written to: {error.strerror or error}")
    # The layout inside the target is swish.scheduler.backup's, which can't be imported from here. These
    # are the folders a restore copies back.
    evicted = sum(
        files.count_only_in_icloud(root / paths.environment.value / name)
        for name in ("archive", "exports", "features", "models")
    )
    if evicted:
        return Check(
            Status.WARN,
            "backup",
            f"{evicted:,} files in {shown} are only in iCloud, and a restore needs them on this "
            "Mac. In Finder, right-click the folder and choose Keep Downloaded.",
        )
    return Check(Status.OK, "backup", f"{shown} is there and can be written to")


def _names_its_check(url: str) -> bool:
    """Whether a ping address is https and ends in its check's ID, which is what swish pauses it by."""
    scheme, _, rest = url.partition("://")
    host, _, path = rest.partition("/")
    last = path.rstrip("/").rsplit("/", 1)[-1]
    try:
        return scheme.lower() == "https" and bool(host) and str(uuid.UUID(last)) == last.lower()
    except ValueError:
        return False


def check_healthchecks(checks: HealthchecksSettings) -> Check:
    """Whether the two ping addresses and the API key can do their work. Says which is wrong by its
    name in the settings file, and never what it holds."""
    addresses = {
        "morning_chain_url": checks.morning_chain_url,
        "game_day_pulse_url": checks.game_day_pulse_url,
    }
    wrong = [
        name
        for name, url in addresses.items()
        if url is not None and not _names_its_check(url.get_secret_value())
    ]
    if wrong:
        return Check(
            Status.FAIL,
            "healthchecks",
            f"{' and '.join(wrong)}: not an https address that ends in the check's ID (UUID). swish needs "
            "the ID to pause the game-day check, so the address with a name in it (slug) won't do. Copy "
            "the UUID address from the check's page at healthchecks.io.",
        )
    notes = []
    missing = [name for name, url in addresses.items() if url is None]
    if missing:
        notes.append(f"not set yet: {' and '.join(missing)}, so nothing is signaled there.")
    if checks.game_day_pulse_url is not None and checks.api_key is None:
        notes.append(
            "api_key isn't set, so swish can't pause the game-day check after the last tip and it will "
            "email every evening."
        )
    if notes:
        return Check(Status.WARN, "healthchecks", " ".join(notes))
    return Check(Status.OK, "healthchecks", "both checks have their address, and the API key is set")


def _safeguards(paths: Paths, settings: Settings, environ: Mapping[str, str]) -> list[Check]:
    """The backup folder and healthchecks.io, each once the settings file says anything of it."""
    local = settings.local
    checks = []
    if local.backup.target is not None:
        checks.append(check_backup(paths, local.backup.target))
    if local.healthchecks != HealthchecksSettings():
        checks.append(check_healthchecks(local.healthchecks))
    if environ.get(DEPLOY_VARIABLE) == "1":
        # A deploy is undone when its doctor fails. New code has nothing to do with a drive that isn't
        # plugged in or an address that is wrong, and live runs without either.
        checks = [
            replace(check, status=Status.WARN) if check.status is Status.FAIL else check for check in checks
        ]
    return checks


def _disk(paths: Paths, alerts: AlertSettings) -> Check:
    """Whether the disk has the room below which the scheduler sends an alert."""
    least = alerts.min_free_gb
    try:
        free_gb = files.free_gb(_existing(paths.home))
    except OSError as error:
        return Check(Status.WARN, "disk", f"how much is free can't be read: {error.strerror or error}")
    # Rounded down, so that a disk just short of the limit isn't shown as having that much.
    shown = f"{math.floor(free_gb * 10) / 10:.1f} GB free"
    if free_gb < least:
        return Check(Status.WARN, "disk", f"{shown}, which is below {least} GB")
    return Check(Status.OK, "disk", shown)


def check_cron(paths: Paths, crontab: str | None) -> Check | None:
    """Whether the crontab has the four lines that start the lanes from the live copy."""
    if crontab is None:
        return None  # This computer has no crontab tool, so it isn't the Mac the lanes run on.
    missing = cron.missing_lanes(crontab, paths)
    if not missing:
        return Check(Status.OK, "cron", "the crontab starts all four lanes from the live copy")
    if len(missing) == len(LANES):
        return Check(
            Status.WARN,
            "cron",
            "the crontab doesn't start the lanes, so nothing runs by itself. "
            "When the live copy is ready, run `uv run swish cron install`",
        )
    return Check(
        Status.WARN,
        "cron",
        f"the crontab lacks the line for: {', '.join(missing)}, or has an older form of it. "
        "Run `uv run swish cron install`",
    )


def check_wake(wake_at: str, schedule: str | None) -> Check | None:
    """Whether the laptop is set to wake each morning before the morning chain."""
    if schedule is None:
        return None  # No pmset, so not a Mac.
    if cron.wakes_at(schedule, wake_at):
        return Check(Status.OK, "wake", f"the laptop wakes at {wake_at} every day")
    return Check(
        Status.WARN,
        "wake",
        f"no daily wake at {wake_at} is set, so a sleeping laptop misses the morning. "
        f"Run `{cron.wake_command(wake_at)}`",
    )


def _laptop(paths: Paths, wake_at: str) -> list[Check]:
    checks: list[Check | None] = []
    try:
        checks.append(check_cron(paths, cron.read_crontab()))
    except SwishError as error:
        checks.append(Check(Status.WARN, "cron", str(error)))
    try:
        checks.append(check_wake(wake_at, cron.read_wake_schedule()))
    except SwishError as error:
        checks.append(Check(Status.WARN, "wake", str(error)))
    return [check for check in checks if check is not None]


def run_doctor(environ: Mapping[str, str] | None = None) -> list[Check]:
    """Run every check, creating this environment's missing folders on the way."""
    environ = os.environ if environ is None else environ
    try:
        paths = resolve_paths(environ)
    except StartupError as error:
        return [Check(Status.FAIL, "environment", str(error))]
    checkout = read_checkout(paths)
    checks = [_environment(paths, checkout), _python(paths)]

    may_create = True
    try:
        check_start(paths, checkout, environ)
    except StartupError as error:
        checks.append(Check(Status.FAIL, "guard", str(error)))
        may_create = False
    location = check_location(paths.home, user_home(environ))
    checks.append(location)
    may_create = may_create and location.status is not Status.FAIL

    if may_create:
        checks.append(_folders(paths))
    else:
        checks.append(Check(Status.WARN, "folders", "not checked or created, because of the failure above"))
    said, settings = _settings(paths)
    checks.extend(said)
    if settings is not None:
        checks.extend(_safeguards(paths, settings, environ))
    checks.append(_disk(paths, settings.jobs.alerts if settings is not None else AlertSettings()))
    if settings is not None:
        checks.extend(_laptop(paths, settings.jobs.laptop.wake_at))
    return checks
