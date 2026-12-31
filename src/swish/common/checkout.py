"""Which copy of the repository is running, at which commit, and whether it has changes."""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from swish.common.paths import Paths, is_same_folder

CheckoutKind = Literal["live copy", "working clone", "other checkout"]


@dataclass(frozen=True)
class Checkout:
    """The state of the checkout the code runs from.

    ``commit`` and ``changes`` are None when git can't say, such as when the folder isn't a repository.
    ``changes`` lists the changed and untracked files, and is empty for a clean checkout.
    ``on_main`` says whether the commit is on ``origin/main`` as of the last fetch, so it has been pushed.
    It is None when the checkout has no ``origin/main`` to compare with.
    """

    root: Path
    kind: CheckoutKind
    commit: str | None
    changes: tuple[str, ...] | None
    on_main: bool | None = None

    @property
    def is_clean(self) -> bool:
        return self.commit is not None and self.changes == ()


MAIN = "refs/remotes/origin/main"

# Git sets these for the hooks it runs, and each has it look at another repository than the folder's own.
_ANOTHER_REPOSITORY = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_NAMESPACE"}
)


def _run_git(root: Path, *arguments: str) -> subprocess.CompletedProcess[str] | None:
    # These calls only ask questions. Without this, `git status` briefly locks the index to tidy it,
    # and four lanes starting each minute would now and then make someone's own git command fail.
    environ = {name: value for name, value in os.environ.items() if name not in _ANOTHER_REPOSITORY}
    environ["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        return subprocess.run(
            ["git", "-C", str(root), *arguments],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            env=environ,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _git(root: Path, *arguments: str) -> str | None:
    result = _run_git(root, *arguments)
    return result.stdout if result is not None and result.returncode == 0 else None


def _is_on_main(root: Path) -> bool | None:
    """Whether HEAD is on origin/main, using what the last fetch saw. None if there is no origin/main."""
    if _git(root, "rev-parse", "--verify", "--quiet", MAIN) is None:
        return None
    result = _run_git(root, "merge-base", "--is-ancestor", "HEAD", MAIN)
    if result is None or result.returncode not in (0, 1):
        return None
    return result.returncode == 0


def read_checkout(paths: Paths) -> Checkout:
    """Ask git about the checkout this code runs from."""
    root = paths.checkout.resolve()
    kind: CheckoutKind = "other checkout"
    if is_same_folder(root, paths.live_copy):
        kind = "live copy"
    elif is_same_folder(root, paths.working_clone):
        kind = "working clone"

    top = _git(root, "rev-parse", "--show-toplevel")
    if top is None or not is_same_folder(Path(top.strip()), root):
        return Checkout(root=root, kind=kind, commit=None, changes=None)
    commit = _git(root, "rev-parse", "HEAD")
    # A person's own git settings may leave untracked files out, so they are asked for by name.
    status = _git(root, "status", "--porcelain", "--untracked-files=normal")
    return Checkout(
        root=root,
        kind=kind,
        commit=commit.strip() if commit else None,
        changes=tuple(line for line in status.splitlines() if line) if status is not None else None,
        on_main=_is_on_main(root),
    )
