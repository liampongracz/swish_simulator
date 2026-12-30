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
# The words on a chart, which read on a light and on a dark page.
INK = "#757b87"
GREEN, AMBER, RED = "#16a34a", "#d97706", "#dc2626"

# What Streamlit calls the three colors that say how something stands.
BADGE = {"green": "green", "amber": "orange", "red": "red"}
# The color of each word a status column can hold. A word that isn't here has none.
_STATUS_COLOR = {
    **dict.fromkeys(
        ("ok", "success", "done", "unchanged", "probable", "available", "Flagged", "alive"), GREEN
    ),
    **dict.fromkeys(
        ("warn", "morning", "partial", "waiting", "running", "missed", "unavailable", "paused"), AMBER
    ),
    **dict.fromkeys(("doubtful", "questionable"), AMBER),
    **dict.fromkeys(("fail", "failed", "now", "timed_out", "not being started", "out"), RED),
}

# Each statistic of a player's by its name in output.projections: as a table's column has it, and in
# full. The order is the one the pages list them in.
STATS = {
    "minutes": ("MIN", "Minutes"),
    "points": ("PTS", "Points"),
    "rebounds": ("REB", "Rebounds"),
    "assists": ("AST", "Assists"),
    "threes_made": ("3PM", "Threes made"),
    "steals": ("STL", "Steals"),
    "blocks": ("BLK", "Blocks"),
    "turnovers": ("TOV", "Turnovers"),
    "points_rebounds_assists": ("PRA", "Points, rebounds and assists"),
    "points_rebounds": ("PR", "Points and rebounds"),
    "points_assists": ("PA", "Points and assists"),
    "rebounds_assists": ("RA", "Rebounds and assists"),
    "blocks_steals": ("BS", "Blocks and steals"),
    "field_goals_made": ("FGM", "Field goals made"),
    "free_throws_made": ("FTM", "Free throws made"),
    "free_throws_attempted": ("FTA", "Free throws attempted"),
    "double_double": ("DD", "Double-double"),
    "triple_double": ("TD", "Triple-double"),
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


def moment(at: datetime, day: date) -> str:
    """The time alone for a moment of a day, and the day before it for a moment of another."""
    return clock(at) if at.astimezone(EASTERN).date() == day else day_and_clock(at)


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


def small_percent(chance: float | None) -> str:
    """The same for a chance that may be very small, which has two decimals below one in a hundred, such as
    ``0.13%``."""
    return f"{100 * chance:.2f}%" if chance is not None and 0 < chance < 0.01 else percent(chance)


def gain(value: float | None) -> str:
    """What a bet is expected to earn on one unit staked, such as ``+4.2%``, or how far apart two chances
    are."""
    return "" if value is None else f"{100 * value:+.1f}%"


def average(value: float | None) -> str:
    """An average to one decimal, such as ``27.4``."""
    return "" if value is None else f"{value:.1f}"


def margin(value: float | None) -> str:
    """How many points a team is expected to win by, such as ``+3.2``, or lose by, such as ``-1.4``."""
    return "" if value is None else f"{value:+.1f}"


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


def break_even(decimal: float) -> str:
    """How often a bet at a decimal price has to win to pay for itself, such as ``52.4%``."""
    return percent(1 / decimal)


def count(number: int, thing: str, things: str | None = None) -> str:
    """Such as ``1 game`` and ``12 games``."""
    return f"{number:,} {thing if number == 1 else things or thing + 's'}"


def stat(name: str) -> str:
    """A statistic in full, such as ``Threes made``."""
    return STATS[name][1] if name in STATS else words(name).capitalize()


def override(kind: str, value: float | None, text: str | None) -> str:
    """What an override says: ``out``, ``25% to play``, ``at most 24 min``, ``30 min``, ``starts``, or a
    note's own words."""
    if kind == "availability" and value is not None:
        return {0.0: "out", 1.0: "plays"}.get(value, f"{100 * value:g}% to play")
    if kind in ("minutes_cap", "minutes_target") and value is not None:
        return f"{'at most ' if kind == 'minutes_cap' else ''}{value:g} min"
    if kind == "starter" and value is not None:
        return "starts" if value else "off the bench"
    return text or words(kind)


def words(key: Any) -> str:
    """A key as words: ``run_projections`` is ``run projections``."""
    return "" if key is None else str(key).replace("_", " ")


def status_style(values: Iterable[Any]) -> list[str]:
    """The style of each cell of a status column, for ``Styler.apply``."""
    found = [_STATUS_COLOR.get(str(value)) for value in values]
    return [f"color: {color}; font-weight: 600" if color else "" for color in found]
