"""The errors the collectors raise on purpose. Each message is written for a person to read."""

from datetime import datetime

from swish.common import SwishError


class CollectorError(SwishError):
    """A collector can't do what was asked."""


class HostStoppedError(CollectorError):
    """A host failed several pulls in a row and is being left alone until ``until``."""

    def __init__(self, host: str, until: datetime) -> None:
        super().__init__(
            f"{host} failed several pulls in a row, so it isn't called again before {until:%H:%M} UTC."
        )
        self.host = host
        self.until = until
