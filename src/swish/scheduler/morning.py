"""The morning message: one message to the phone each day, whatever happened.

It lists every problem that is open, which includes whatever the quiet hours held back, and each item
of the day's health summary that isn't ok. On a good day it is one line saying so. A morning with no
message is itself a sign that something is wrong.
"""

from datetime import date, datetime

from swish.common import EASTERN, Runtime
from swish.scheduler import health
from swish.scheduler.alerts import Book, Message

# The most lines a message lists before it gives a count.
MOST_LINES = 8


def _good_day(runtime: Runtime, day: date, items: list[health.Item]) -> str:
    parts = ["All good."]
    by_name = {item.item: item for item in items}
    done = by_name["pulls"].value.get("by_status", {}) if "pulls" in by_name else {}
    if done:
        saved = done.get("done", 0) + done.get("unchanged", 0)
        parts.append(f"Yesterday's pulls: {saved:,} made, none missed.")
    finished = health.chain_finished_at(runtime, day)
    if finished is not None:
        parts.append(f"The morning chain finished at {finished.astimezone(EASTERN):%-I:%M %p}.")
    return " ".join(parts)


def _words_of(item: health.Item) -> str:
    """What an item that isn't ok says. One with no words of its own is named, so that it is looked at."""
    judged = "failed" if item.status == "fail" else "warns"
    return item.message or f"The {item.item} check {judged} and says no more. `uv run swish health` shows it."


def build(runtime: Runtime, book: Book, now: datetime) -> Message:
    """The message for this morning."""
    day = health.eastern_day(now)
    alerts = [alert for alert in book.open_alerts() if alert.level in ("now", "morning")]
    lines = [alert.message for alert in sorted(alerts, key=lambda alert: alert.opened_at)]
    items = health.read(runtime.paths, day)
    if items is None:
        lines.append("The morning chain's check step hasn't run today, so there is no health summary.")
    elif not items:
        lines.append("Today's health summary has nothing in it, so nothing says that all is well.")
    else:
        lines.extend(_words_of(item) for item in items if item.status != "ok")
    title = f"swish: {now.astimezone(EASTERN):%a %b %-d}"
    if not lines:
        return Message(title, _good_day(runtime, day, items or []))
    shown = [f"- {line}" for line in lines[:MOST_LINES]]
    if len(lines) > MOST_LINES:
        shown.append(f"and {len(lines) - MOST_LINES} more. `swish live status` lists them all.")
    count = f"{len(lines)} things to look at." if len(lines) > 1 else "1 thing to look at."
    return Message(title, "\n".join([count, *shown]), tuple(alert.alert_id for alert in alerts))
