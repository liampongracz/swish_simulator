"""The three environments, and the one variable that chooses between them."""

import os
from collections.abc import Mapping
from enum import StrEnum

from swish.common.errors import StartupError

ENV_VARIABLE = "SWISH_ENV"


class Environment(StrEnum):
    """Where a program reads and writes. The code is the same in all three."""

    LIVE = "live"
    DEV = "dev"
    TEST = "test"


def current_environment(environ: Mapping[str, str] | None = None) -> Environment:
    """Read SWISH_ENV. Unset means dev, so a command typed by hand can't reach live data by accident."""
    value = (os.environ if environ is None else environ).get(ENV_VARIABLE, "")
    if not value:
        return Environment.DEV
    try:
        return Environment(value)
    except ValueError:
        raise StartupError(
            f'{ENV_VARIABLE} is "{value}". It must be live, dev or test, or unset for dev.'
        ) from None
