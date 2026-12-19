"""Shared fixtures. Every test runs in the test environment, with a temporary folder as its home."""

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import requests

from swish.common.paths import LIVE_COPY
from swish.db import THREADS_VARIABLE
from tests import helpers
from tests.helpers import git


@pytest.fixture(autouse=True, scope="session")
def _seeded_database_folder(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Give ``helpers.seeded_database`` a folder of this run's own to build its database in once."""
    helpers.seeded_database_folder = tmp_path_factory.mktemp("seeded_database")


@pytest.fixture(autouse=True, scope="session")
def _never_the_real_home_between_tests(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Keep SWISH_HOME off ~/projects/NBA_SIM for the whole run, and the environment the test one.

    Each test is given a home of its own below. A fixture built once for a whole file runs before
    that, and without this a swish command it started by mistake would run in dev, in the real home.
    """
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv("SWISH_ENV", "test")
        monkeypatch.setenv("SWISH_HOME", str(tmp_path_factory.mktemp("between_tests") / "NBA_SIM"))
        yield


@pytest.fixture(autouse=True, scope="session")
def _one_database_thread() -> Iterator[None]:
    """Give DuckDB one thread in every connection swish opens, for the whole run.

    The tests run on every core at once, and DuckDB would start a thread for each core in each
    worker. A program a test starts is given the variable too. A deploy's rehearsal isn't, though
    it runs in the test environment: it migrates a copy of the live database and has every core.
    """
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv(THREADS_VARIABLE, "1")
        yield


@pytest.fixture(autouse=True)
def _never_the_real_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point SWISH_HOME at a temporary folder, so no test can reach ~/projects/NBA_SIM."""
    monkeypatch.setenv("SWISH_ENV", "test")
    monkeypatch.setenv("SWISH_HOME", str(tmp_path / "NBA_SIM"))


@pytest.fixture(autouse=True)
def _clock_times_in_utc(monkeypatch: pytest.MonkeyPatch) -> None:
    """Print local times in UTC, so a test of a command's output passes in any time zone."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()


@pytest.fixture(autouse=True)
def _never_the_real_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """A collector in a test that hasn't put saved responses in place fails at its first request."""

    def no_network(self: requests.Session, *what: object, **how: object) -> None:
        raise AssertionError("This test would use the network. Give it saved responses.")

    monkeypatch.setattr(requests.Session, "get", no_network)
    monkeypatch.setattr(requests.Session, "request", no_network)


@pytest.fixture(autouse=True)
def _never_the_real_laptop(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reads or writes this computer's crontab, asks about its wake time or its disk, or holds
    it awake."""
    from swish.common import cron, files
    from swish.scheduler import awake

    def no_writing(text: str) -> None:
        raise AssertionError("This test would change the real crontab. Give it a stand-in.")

    # The alerts and the health summary see a disk with room, whatever this computer's disk has.
    monkeypatch.setattr(files, "free_gb", lambda folder: 250.0)
    monkeypatch.setattr(cron, "read_crontab", lambda: None)
    monkeypatch.setattr(cron, "read_wake_schedule", lambda: None)
    monkeypatch.setattr(cron, "write_crontab", no_writing)
    monkeypatch.setattr(awake, "tool", lambda: None)

    # The J1 probe calls crontab, pmset and sudo itself. A test that wants them gives its own stand-in.
    from scripts.probe_j1 import mac

    def no_tools(*what: object, **how: object) -> None:
        raise AssertionError("This test would run one of this Mac's own tools. Give it a stand-in.")

    monkeypatch.setattr(mac, "run", no_tools)
    monkeypatch.setattr(mac, "run_as_root", no_tools)
    monkeypatch.setattr(mac, "keep_awake", no_tools)


@pytest.fixture
def reports_all_day(monkeypatch: pytest.MonkeyPatch) -> None:
    """Collect every injury report of the day, whatever times of day the settings give. For the tests
    of the daily and timed commands, which start at 6:05 AM Eastern and need a report to be due then."""
    from swish.collectors.sources import injuries

    monkeypatch.setattr(injuries, "collected", lambda slot, rules: True)


@pytest.fixture
def no_reference_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave the team rosters, the weekly reference files and the transaction log out of every plan. For
    the tests of the daily and timed commands that count a day's pulls and are about something else.
    The reference and transactions collectors' own tests run the same commands with them in."""
    from swish.collectors.sources import reference, transactions

    monkeypatch.setattr(reference, "planned", lambda *what, **how: [])
    monkeypatch.setattr(transactions, "planned", lambda *what, **how: [])


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """A temporary home folder, in place of ~/projects/NBA_SIM. It doesn't exist until a test makes it."""
    return tmp_path / "NBA_SIM"


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    """An empty bare repository, standing in for GitHub."""
    folder = tmp_path / "origin.git"
    git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=main", str(folder))
    return folder


@pytest.fixture
def live_copy(home: Path, origin: Path) -> Path:
    """A clean clone of ``origin`` at the live copy's place, at a commit pushed to main."""
    folder = home / LIVE_COPY
    folder.parent.mkdir(parents=True, exist_ok=True)
    git(home, "clone", "--quiet", str(origin), str(folder))
    (folder / "pyproject.toml").write_text('[project]\nname = "swish"\n')
    git(folder, "add", "-A")
    git(folder, "commit", "--quiet", "-m", "first")
    git(folder, "push", "--quiet", "origin", "HEAD:main")
    return folder
