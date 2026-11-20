"""Which copy of the repository is running, at which commit, and whether it has changes."""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from swish.common.paths import Paths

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


def _run_git(root: Path, *arguments: str) -> subprocess.CompletedProcess[str] | None:
    # These calls only ask questions. Without this, `git status` briefly locks the index to tidy it,
    # and four lanes starting each minute would now and then make someone's own git command fail.
    environ = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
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
    if root == paths.live_copy.resolve():
        kind = "live copy"
    elif root == paths.working_clone.resolve():
        kind = "working clone"

    top = _git(root, "rev-parse", "--show-toplevel")
    if top is None or Path(top.strip()).resolve() != root:
        return Checkout(root=root, kind=kind, commit=None, changes=None)
    commit = _git(root, "rev-parse", "HEAD")
    status = _git(root, "status", "--porcelain")
    return Checkout(
        root=root,
        kind=kind,
        commit=commit.strip() if commit else None,
        changes=tuple(line for line in status.splitlines() if line) if status is not None else None,
        on_main=_is_on_main(root),
    )
