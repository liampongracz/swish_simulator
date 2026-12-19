"""Helpers the tests share. Fixtures are in conftest.py."""

import shutil
import subprocess
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path

from swish.common import Environment, Paths
from swish.common.paths import WORKING_CLONE
from swish.db import load_seeds, migrate

REPO_ROOT = Path(__file__).resolve().parents[1]

# A stand-in for a key. It is built from a short word so the key scan before a commit lets it through.
FAKE_KEY = "-".join(["fake"] * 6)


class FakeClock:
    """A clock a test sets. ``sleep`` moves it forward at once, and ``slept`` lists every pause asked for."""

    def __init__(self, start: datetime = datetime(2025, 11, 19, 11, 5, 12, tzinfo=UTC)) -> None:
        self.time = start
        self.slept: list[float] = []

    def now(self) -> datetime:
        return self.time

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.advance(seconds)

    def advance(self, seconds: float) -> None:
        self.time += timedelta(seconds=max(seconds, 0.0))


def make_paths(home: Path, environment: Environment, checkout: str = WORKING_CLONE) -> Paths:
    """Paths for an environment, as if the code ran from the working clone or the live copy in ``home``."""
    return Paths(environment=environment, home=home, checkout=home / checkout)


def copy_component_settings(paths: Paths) -> None:
    """Give a stand-in checkout the repository's own settings files, which every program needs to start."""
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    for file in (REPO_ROOT / "config").glob("*.toml"):
        (paths.config_dir / file.name).write_text(file.read_text())


def git(folder: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-C", str(folder), "-c", "user.name=test", "-c", "user.email=test@example.com", *arguments],
        check=True,
        capture_output=True,
    )


def repo_paths(home: Path, environment: Environment = Environment.TEST) -> Paths:
    """Paths that use this repository's own migrations and seeds, with data folders in ``home``."""
    paths = Paths(environment=environment, home=home, checkout=REPO_ROOT)
    for folder in paths.data_folders:
        folder.mkdir(parents=True, exist_ok=True)
    return paths


# Where the database that tests copy is built: a folder of pytest's own temporary folder for the run,
# which conftest.py sets and pytest removes in time. With pytest-xdist each worker has its own.
seeded_database_folder: Path | None = None


@cache
def _built_database() -> Path:
    """The file of a database with every migration applied and every seed file loaded, built the
    first time a test asks."""
    assert seeded_database_folder is not None, "conftest.py sets the folder before any test runs."
    paths = repo_paths(seeded_database_folder)
    migrate(paths)
    load_seeds(paths)
    return paths.database_file


def seeded_database(home: Path) -> Paths:
    """A database in ``home`` with every migration applied and every seed file loaded.

    Building one takes about half a second, nearly all of it the seed files, and about a thousand
    tests want one. So it is built once and each test gets a copy of the file, which takes a few
    milliseconds. A home that already has a database is brought up to date where it is."""
    paths = repo_paths(home)
    if paths.database_file.exists():
        migrate(paths)
        load_seeds(paths)
    else:
        shutil.copyfile(_built_database(), paths.database_file)
    return paths


def copy_of(built: Paths, home: Path) -> Paths:
    """A test's own copy, in ``home``, of a home folder that a fixture built once for its whole file.

    A database with a season of made-up games takes seconds to build, row by row, and copying its
    folder takes a few milliseconds. So a fixture of the whole file (``scope="module"``) builds the
    home once, in a folder from ``tmp_path_factory``, and each test gets a copy it may change as it
    likes. With pytest-xdist each worker that runs tests of the file builds its own.

    The fixture that builds runs before a test's own fixtures, so SWISH_HOME doesn't name its folder:
    it builds with functions that take ``Paths``, and never by running a swish command.
    """
    shutil.copytree(built.home, home, dirs_exist_ok=True)
    return replace(built, home=home)


def scratch_paths(
    home: Path,
    migrations: dict[str, str] | None = None,
    seeds: dict[str, str] | None = None,
    environment: Environment = Environment.TEST,
) -> Paths:
    """Paths for a stand-in checkout in ``home`` holding only the given migration and seed files."""
    paths = make_paths(home, environment)
    for folder in (*paths.data_folders, paths.migrations_dir, paths.seeds_dir):
        folder.mkdir(parents=True, exist_ok=True)
    for name, sql in (migrations or {}).items():
        (paths.migrations_dir / name).write_text(sql)
    for name, text in (seeds or {}).items():
        (paths.seeds_dir / name).write_text(text)
    return paths


# The smallest first migration: the log the runner writes to, and nothing else.
LOG_MIGRATION = """
CREATE SCHEMA ops;
CREATE TABLE ops.schema_migrations (
    version INTEGER PRIMARY KEY,
    name VARCHAR NOT NULL,
    checksum VARCHAR NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL
);
"""
