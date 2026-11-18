"""Which copy of the repository is running, at which commit, and whether it has changes."""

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
    """

    root: Path
    kind: CheckoutKind
    commit: str | None
    changes: tuple[str, ...] | None

    @property
    def is_clean(self) -> bool:
        return self.commit is not None and self.changes == ()


def _git(root: Path, *arguments: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *arguments],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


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
    )
