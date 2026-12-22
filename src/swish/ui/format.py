"""How the pages write times, chances, lines and prices, and the few colors they use.

Every time is Eastern, as the NBA's day is. A color always means something: blue is the model, grey is
the market, and green, amber and red say how something stands.
"""

from collections.abc import Iterable
from datetime import date, datetime, time, timedelta
from typing import Any

from swish.common import EASTERN, american_of

MODEL_BLUE = "#2563eb"
MARKET_GREY = "#8a8f98"
GREEN, AMBER, RED = "#16a34a", "#d97706", "#dc2626"

# What Streamlit calls the three colors that say how something stands.
BADGE = {"green": "green", "amber": "orange", "red": "red"}
# The color of each word a status column can hold. A word that isn't here has none.
_STATUS_COLOR = {
    **dict.fromkeys(("ok", "success", "done", "unchanged"), GREEN),
    **dict.fromkeys(("warn", "morning", "partial", "waiting", "running", "missed", "unavailable"), AMBER),
    **dict.fromkeys(("fail", "failed", "now", "timed_out", "not being started"), RED),
}


def eastern_day(day: date) -> tuple[datetime, datetime]:
    """When an Eastern day starts and when the next one does. It is 23 or 25 hours long on the days the
    clocks change."""
    return (
        datetime.combine(day, time(), EASTERN),
        datetime.combine(day + timedelta(days=1), time(), EASTERN),
    )


def clock(at: datetime, *, seconds: bool = False) -> str:
    """The time of day, such as ``7:30 PM`` or ``7:30:05 PM``."""
    return at.astimezone(EASTERN).strftime("%-I:%M:%S %p" if seconds else "%-I:%M %p")


def day_and_clock(at: datetime | None) -> str:
    """The day and the time, such as ``Mon Dec 21, 7:30 PM``. Nothing for no time."""
    return "" if at is None else f"{at.astimezone(EASTERN):%a %b %-d}, {clock(at)}"


def long_day(day: date) -> str:
    """Such as ``Monday, December 21``."""
    return f"{day:%A, %B %-d}"


def span(length: timedelta) -> str:
    """How long something lasted, in the unit that reads best: ``4 s``, ``12 min``, ``3.5 h``, ``2 days``."""
    seconds = max(length.total_seconds(), 0.0)
    if seconds < 120:
        return f"{seconds:.0f} s"
    if seconds < 2 * 3600:
        return f"{seconds / 60:.0f} min"
    if seconds < 2 * 86400:
        return f"{seconds / 3600:.1f} h"
    return f"{seconds / 86400:.0f} days"


def ago(at: datetime | None, now: datetime) -> str:
    """How long ago something was, such as ``12 min ago``."""
    return "never" if at is None else f"{span(now - at)} ago"


def percent(chance: float | None) -> str:
    """A chance to one decimal, such as ``54.3%``."""
    return "" if chance is None else f"{100 * chance:.1f}%"


def line(value: float | None, *, signed: bool = False) -> str:
    """A line to the half point, such as ``27.5``, or ``-3.5`` and ``+3.5`` for a spread."""
    if value is None:
        return ""
    half = round(2 * value) / 2 + 0.0  # Adding zero turns -0.0 into 0.0.
    if signed and half == 0:
        return "PK"
    return f"{half:+.1f}" if signed else f"{half:.1f}"


def american(decimal: float | None) -> str:
    """A decimal price as American odds, such as ``-110`` or ``+105``."""
    return "" if decimal is None else f"{american_of(decimal):+d}"


def count(number: int, thing: str, things: str | None = None) -> str:
    """Such as ``1 game`` and ``12 games``."""
    return f"{number:,} {thing if number == 1 else things or thing + 's'}"


def words(key: Any) -> str:
    """A key as words: ``run_projections`` is ``run projections``."""
    return "" if key is None else str(key).replace("_", " ")


def status_style(values: Iterable[Any]) -> list[str]:
    """The style of each cell of a status column, for ``Styler.apply``."""
    found = [_STATUS_COLOR.get(str(value)) for value in values]
    return [f"color: {color}; font-weight: 600" if color else "" for color in found]
