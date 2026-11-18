"""A live program starts only from the live copy, with nothing uncommitted."""

from pathlib import Path

import pytest

from swish.common import Environment, StartupError
from swish.common.checkout import read_checkout
from swish.common.guard import check_start
from swish.common.paths import LIVE_COPY
from tests.helpers import git, make_paths


def test_live_starts_from_a_clean_live_copy(home: Path, live_copy: Path) -> None:
    paths = make_paths(home, Environment.LIVE, LIVE_COPY)
    checkout = read_checkout(paths)
    assert checkout.kind == "live copy"
    assert checkout.is_clean
    check_start(paths, checkout)


def test_live_refuses_to_start_from_the_working_clone(home: Path, live_copy: Path) -> None:
    paths = make_paths(home, Environment.LIVE)
    with pytest.raises(StartupError, match="runs only from the live copy"):
        check_start(paths, read_checkout(paths))


def test_live_refuses_an_edited_file(home: Path, live_copy: Path) -> None:
    (live_copy / "pyproject.toml").write_text("edited by hand\n")
    paths = make_paths(home, Environment.LIVE, LIVE_COPY)
    with pytest.raises(StartupError, match=r"uncommitted changes: pyproject\.toml"):
        check_start(paths, read_checkout(paths))


def test_live_refuses_a_new_file(home: Path, live_copy: Path) -> None:
    (live_copy / "hotfix.py").write_text("print('quick fix')\n")
    paths = make_paths(home, Environment.LIVE, LIVE_COPY)
    with pytest.raises(StartupError, match=r"uncommitted changes: hotfix\.py"):
        check_start(paths, read_checkout(paths))


def test_live_refuses_a_folder_git_cannot_read(home: Path) -> None:
    (home / LIVE_COPY).mkdir(parents=True)
    paths = make_paths(home, Environment.LIVE, LIVE_COPY)
    with pytest.raises(StartupError, match="git can't read"):
        check_start(paths, read_checkout(paths))


def test_live_is_clean_again_once_the_change_is_committed(home: Path, live_copy: Path) -> None:
    (live_copy / "new.py").write_text("x = 1\n")
    git(live_copy, "add", "-A")
    git(live_copy, "commit", "--quiet", "-m", "second")
    paths = make_paths(home, Environment.LIVE, LIVE_COPY)
    check_start(paths, read_checkout(paths))


@pytest.mark.parametrize("environment", [Environment.DEV, Environment.TEST])
def test_dev_and_test_start_from_anywhere_with_changes(
    home: Path, live_copy: Path, environment: Environment
) -> None:
    (live_copy / "work_in_progress.py").write_text("x = 1\n")
    for checkout in ["swish_sim", LIVE_COPY]:
        paths = make_paths(home, environment, checkout)
        check_start(paths, read_checkout(paths))
