"""The clock. Code that needs the time or a pause takes a clock, so a test can set one and never waits."""

import time
from datetime import UTC, datetime
from typing import Protocol
from zoneinfo import ZoneInfo

# The NBA's day: game dates, report times and tip times are all Eastern.
EASTERN = ZoneInfo("America/New_York")


class Clock(Protocol):
    def now(self) -> datetime:
        """The time now, in UTC, carrying its time zone."""
        ...

    def sleep(self, seconds: float) -> None:
        """Wait this long."""
        ...


class SystemClock:
    """The real clock."""

    def now(self) -> datetime:
        return datetime.now(UTC)

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)
