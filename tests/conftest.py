"""Shared fixtures. Every test runs in the test environment, with a temporary folder as its home."""

from pathlib import Path

import pytest

from swish.common.paths import LIVE_COPY
from tests.helpers import git


@pytest.fixture(autouse=True)
def _never_the_real_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point SWISH_HOME at a temporary folder, so no test can reach ~/projects/NBA_SIM."""
    monkeypatch.setenv("SWISH_ENV", "test")
    monkeypatch.setenv("SWISH_HOME", str(tmp_path / "NBA_SIM"))


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """A temporary home folder, in place of ~/projects/NBA_SIM. It doesn't exist until a test makes it."""
    return tmp_path / "NBA_SIM"


@pytest.fixture
def live_copy(home: Path) -> Path:
    """A committed, clean git checkout at the live copy's place in the temporary home."""
    folder = home / LIVE_COPY
    folder.mkdir(parents=True)
    (folder / "pyproject.toml").write_text('[project]\nname = "swish"\n')
    git(folder, "init", "--quiet")
    git(folder, "add", "-A")
    git(folder, "commit", "--quiet", "-m", "first")
    return folder
