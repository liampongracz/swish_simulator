"""Helpers the tests share. Fixtures are in conftest.py."""

import subprocess
from pathlib import Path

from swish.common import Environment, Paths
from swish.common.paths import WORKING_CLONE

REPO_ROOT = Path(__file__).resolve().parents[1]

# A stand-in for a key. It is built from a short word so the key scan before a commit lets it through.
FAKE_KEY = "-".join(["fake"] * 6)


def make_paths(home: Path, environment: Environment, checkout: str = WORKING_CLONE) -> Paths:
    """Paths for an environment, as if the code ran from the working clone or the live copy in ``home``."""
    return Paths(environment=environment, home=home, checkout=home / checkout)


def git(folder: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-C", str(folder), "-c", "user.name=test", "-c", "user.email=test@example.com", *arguments],
        check=True,
        capture_output=True,
    )
