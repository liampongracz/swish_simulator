"""A live program starts only from the live copy, at a commit pushed to main, with nothing uncommitted."""

from pathlib import Path

import pytest

from swish.common import Environment, StartupError
from swish.common.checkout import read_checkout
from swish.common.guard import check_start
from swish.common.paths import LIVE_COPY, Paths
from tests.helpers import git, make_paths


def start_live(home: Path) -> None:
    paths = make_paths(home, Environment.LIVE, LIVE_COPY)
    check_start(paths, read_checkout(paths))


def commit(folder: Path, name: str) -> None:
    (folder / name).write_text("x = 1\n")
    git(folder, "add", "-A")
    git(folder, "commit", "--quiet", "-m", f"add {name}")


def push_from_working_clone(home: Path, origin: Path, name: str) -> None:
    """Commit a file in the working clone and push it to main, as a normal change would be."""
    clone = home / "swish_sim"
    if not clone.exists():
        git(home, "clone", "--quiet", str(origin), str(clone))
    git(clone, "pull", "--quiet", "origin", "main")
    commit(clone, name)
    git(clone, "push", "--quiet", "origin", "HEAD:main")


def deploy(live_copy: Path, ref: str = "origin/main") -> None:
    """What the deploy command will do: fetch, then move the live copy to a pushed commit."""
    git(live_copy, "fetch", "--quiet", "origin")
    git(live_copy, "checkout", "--quiet", "--detach", ref)


def test_live_starts_from_a_clean_live_copy(home: Path, live_copy: Path) -> None:
    paths = make_paths(home, Environment.LIVE, LIVE_COPY)
    checkout = read_checkout(paths)
    assert checkout.kind == "live copy"
    assert checkout.is_clean
    assert checkout.on_main is True
    check_start(paths, checkout)


def test_live_refuses_to_start_from_the_working_clone(home: Path, live_copy: Path) -> None:
    paths = make_paths(home, Environment.LIVE)
    with pytest.raises(StartupError, match="runs only from the live copy"):
        check_start(paths, read_checkout(paths))


def test_git_settings_and_hooks_dont_change_what_is_seen(
    home: Path, live_copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inside a hook git's own variables name another repository, and a person may hide untracked files."""
    git(live_copy, "config", "status.showUntrackedFiles", "no")
    (live_copy / "left_behind.py").write_text("x = 1\n")
    other = tmp_path / "other"
    git(tmp_path, "init", "--quiet", str(other))
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    monkeypatch.setenv("GIT_INDEX_FILE", str(other / ".git" / "index"))

    checkout = read_checkout(make_paths(home, Environment.LIVE, LIVE_COPY))

    assert checkout.commit is not None and checkout.on_main is True
    assert checkout.changes == ("?? left_behind.py",)


def test_the_live_copy_is_known_however_its_name_is_written(
    home: Path, live_copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("swish.common.paths._ANY_CASE", True)
    # The home folder as someone typed it, which the Mac's disk takes for the same one.
    typed = Paths(Environment.LIVE, home.with_name(home.name.lower()), live_copy)
    checkout = read_checkout(typed)
    assert checkout.kind == "live copy" and checkout.is_clean


def test_live_refuses_an_edited_file(home: Path, live_copy: Path) -> None:
    (live_copy / "pyproject.toml").write_text("edited by hand\n")
    with pytest.raises(StartupError, match=r"uncommitted changes: pyproject\.toml"):
        start_live(home)


def test_live_refuses_a_new_file(home: Path, live_copy: Path) -> None:
    (live_copy / "hotfix.py").write_text("print('quick fix')\n")
    with pytest.raises(StartupError, match=r"uncommitted changes: hotfix\.py"):
        start_live(home)


def test_live_refuses_a_folder_git_cannot_read(home: Path) -> None:
    (home / LIVE_COPY).mkdir(parents=True)
    with pytest.raises(StartupError, match="git can't read"):
        start_live(home)


# A commit has to be on main, not only committed.


def test_live_refuses_a_commit_made_by_hand_in_the_live_copy(home: Path, live_copy: Path) -> None:
    commit(live_copy, "hotfix.py")
    with pytest.raises(StartupError, match="isn't on origin/main"):
        start_live(home)


def test_live_refuses_a_commit_pushed_only_to_another_branch(home: Path, live_copy: Path) -> None:
    commit(live_copy, "hotfix.py")
    git(live_copy, "push", "--quiet", "origin", "HEAD:hotfix")
    with pytest.raises(StartupError, match="isn't on origin/main"):
        start_live(home)


def test_live_refuses_a_checkout_with_no_origin_main(home: Path) -> None:
    folder = home / LIVE_COPY
    folder.mkdir(parents=True)
    git(folder, "init", "--quiet")
    commit(folder, "pyproject.toml")
    with pytest.raises(StartupError, match="no origin/main"):
        start_live(home)


def test_live_starts_after_a_change_is_pushed_and_deployed(home: Path, live_copy: Path, origin: Path) -> None:
    push_from_working_clone(home, origin, "feature.py")
    deploy(live_copy)
    assert (live_copy / "feature.py").exists()
    start_live(home)


def test_live_starts_after_rolling_back_to_an_earlier_commit_on_main(
    home: Path, live_copy: Path, origin: Path
) -> None:
    push_from_working_clone(home, origin, "feature.py")
    deploy(live_copy, "origin/main~1")
    assert not (live_copy / "feature.py").exists()
    start_live(home)


@pytest.mark.parametrize("environment", [Environment.DEV, Environment.TEST])
def test_dev_and_test_start_from_anywhere_with_changes(
    home: Path, live_copy: Path, environment: Environment
) -> None:
    commit(live_copy, "unpushed.py")
    (live_copy / "work_in_progress.py").write_text("x = 1\n")
    for checkout in ["swish_sim", LIVE_COPY]:
        paths = make_paths(home, environment, checkout)
        check_start(paths, read_checkout(paths))
