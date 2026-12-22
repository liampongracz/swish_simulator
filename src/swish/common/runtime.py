"""What a program knows once it has started: its paths, its checkout and its settings."""

from collections.abc import Mapping
from dataclasses import dataclass

from swish.common.checkout import Checkout, read_checkout
from swish.common.clock import SystemClock
from swish.common.environment import Environment
from swish.common.guard import check_start
from swish.common.paths import Paths, resolve_paths
from swish.common.programs import announce, check_hold
from swish.common.settings import Settings, load_settings


@dataclass(frozen=True)
class Runtime:
    """Handed to every command. Nothing else reads the environment variables or the settings files."""

    paths: Paths
    checkout: Checkout
    settings: Settings

    @property
    def environment(self) -> Environment:
        return self.paths.environment


def start(environ: Mapping[str, str] | None = None, *, announces: bool = True) -> Runtime:
    """Start a program: find the paths, run the guard and check every setting.

    A live program says that it is running, and a deploy waits for it to end. The UI is left running for
    days, so it doesn't say so (``announces``): it looks out for a deploy itself, and shows a page
    nothing once the live copy has moved from under it.

    Raises StartupError, with a message for a person, if the program must not start.
    """
    paths = resolve_paths(environ)
    checkout = read_checkout(paths)
    check_start(paths, checkout, environ)
    # A live program says it is running, so a deploy waits for it. A deploy may have begun between the
    # guard's look at the hold and this, so the hold is looked at once more.
    if announces:
        announce(paths, SystemClock().now())
    check_hold(paths, environ)
    return Runtime(paths=paths, checkout=checkout, settings=load_settings(paths))
