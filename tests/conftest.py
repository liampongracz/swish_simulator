"""Shared fixtures. Every test runs in the test environment, with a temporary folder as its home."""

import time
from pathlib import Path

import pytest

from swish.common.paths import LIVE_COPY
from tests.helpers import git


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
