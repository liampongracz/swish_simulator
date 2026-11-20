"""The environment guard: a live program starts only from the live copy, at a commit pushed to main,
with nothing uncommitted.

The commit recorded with every run is then always the code that ran, and GitHub always holds it. The
other half of the guard, which keeps one environment from writing another's data, is ``Paths.writable``.

A live program also waits out a deploy: while the hold file exists beside the live copy, it doesn't start.
"""

from collections.abc import Mapping

from swish.common.checkout import Checkout
from swish.common.environment import ENV_VARIABLE, Environment
from swish.common.errors import StartupError
from swish.common.paths import Paths
from swish.common.programs import check_hold

_SHOWN_CHANGES = 5


def check_start(paths: Paths, checkout: Checkout, environ: Mapping[str, str] | None = None) -> None:
    """Raise StartupError if this program must not start in this environment."""
    if paths.environment is not Environment.LIVE:
        return
    if checkout.kind != "live copy":
        raise StartupError(
            f"{ENV_VARIABLE}=live runs only from the live copy, {paths.live_copy}. "
            f"This is {checkout.root}. Unset {ENV_VARIABLE} to work in dev."
        )
    # While a deploy moves the live copy its files are part old and part new, so the hold comes first.
    check_hold(paths, environ)
    if checkout.commit is None or checkout.changes is None:
        raise StartupError(f"git can't read the live copy at {checkout.root}, so its commit is unknown.")
    if checkout.changes:
        shown = ", ".join(line[3:] for line in checkout.changes[:_SHOWN_CHANGES])
        more = len(checkout.changes) - _SHOWN_CHANGES
        raise StartupError(
            f"The live copy at {checkout.root} has uncommitted changes: {shown}"
            f"{f' and {more} more' if more > 0 else ''}. "
            "Make the change in the working clone and deploy it."
        )
    if checkout.on_main is None:
        raise StartupError(
            f"The live copy at {checkout.root} has no origin/main to check its commit against. "
            "Run `git fetch origin` in the live copy."
        )
    if not checkout.on_main:
        raise StartupError(
            f"The live copy at {checkout.root} is at commit {checkout.commit[:7]}, "
            "which isn't on origin/main. Only commits pushed to main run live. "
            "Make the change in the working clone, push it to main and deploy it."
        )
