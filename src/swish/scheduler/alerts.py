"""Alerts: the problems that are open, and which of them go to the phone.

The watch job looks for problems every minute and hands what it found to ``record``. A problem is
named by its key, such as ``lane_stopped/bulk``, and only one alert for a key is open at a time.

- **It opens** the first minute the problem is seen, and **closes itself** the first minute the same
  check no longer finds it.
- **One alert for one problem.** An open alert that has gone to the phone is not sent again until a
  day has passed.
- **No storms.** At most three messages reach the phone in an hour. When more problems are waiting
  than there is room for, the last message gives the count of the rest.
- **Quiet hours.** Nothing is sent at night. What is still open goes out with the morning message, and
  nothing is sent on its own until that message has gone.

Everything is kept in one file under the data folder's ``state/alerts``, so alerts work when the
database doesn't. ``ops.alerts`` is a copy, loaded from the file.
"""

import fcntl
import json
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from swish.common import EASTERN, AlertSettings, Paths, write_whole
from swish.db import transaction, visit
from swish.scheduler import queries

Level = Literal["now", "morning", "log"]

# A closed alert stays in the file this long, for `swish status` and for the load into the database.
KEEP_CLOSED = timedelta(days=30)
# How long nothing is sent after Pushover gave no answer, and after it refused a message.
RETRY_AFTER = timedelta(minutes=5)
RETRY_REFUSED_AFTER = timedelta(hours=1)
# If the morning message hasn't gone this long after quiet hours end, alerts stop waiting for it.
MORNING_MESSAGE_GRACE = timedelta(hours=1)
# How many of the problems a count message names.
NAMED_IN_COUNT = 3


def _in_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("a time must carry its time zone")
    return value.astimezone(UTC)


UtcTime = Annotated[datetime, AfterValidator(_in_utc)]


@dataclass(frozen=True)
class Problem:
    """Something a check found wrong at this minute."""

    # Names the problem. The part before the first slash is its family, which is the check that
    # looks for it: lane_stopped/bulk.
    key: str
    level: Level
    # What is wrong and what to do next, in a line or two. No prices, bets or personal details.
    message: str
    job_name: str | None = None
    target: str | None = None

    @property
    def family(self) -> str:
        return self.key.split("/", 1)[0]


class Alert(BaseModel):
    """One problem, from when it opened to when it cleared."""

    model_config = ConfigDict(extra="forbid")

    alert_id: Annotated[int, Field(ge=1)]
    key: str
    level: Level
    job_name: str | None = None
    target: str | None = None
    message: str
    opened_at: UtcTime
    last_seen_at: UtcTime
    closed_at: UtcTime | None = None
    sent_at: UtcTime | None = None
    send_count: int = 0

    @property
    def open(self) -> bool:
        return self.closed_at is None

    @property
    def family(self) -> str:
        return self.key.split("/", 1)[0]


class Book(BaseModel):
    """The alerts file."""

    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    next_id: Annotated[int, Field(ge=1)] = 1
    alerts: list[Alert] = []
    # When each message of the last hour went to the phone, for the limit.
    sent: list[UtcTime] = []
    # The Eastern day whose morning message has gone.
    morning_message_for: date | None = None
    # After a message that Pushover didn't take, nothing is tried again before this time.
    retry_after: UtcTime | None = None
    # When the watch job last saw that a host had answered, to within a minute.
    answered_at: UtcTime | None = None
    # When the watch job last ran. A long gap means the laptop slept or a deploy held the lanes.
    watched_at: UtcTime | None = None
    # Whether the database's copy holds the file as it stands.
    loaded: bool = True

    def open_alerts(self) -> list[Alert]:
        return [alert for alert in self.alerts if alert.open]


@dataclass(frozen=True)
class Message:
    """One message for the phone."""

    title: str
    text: str
    # The alerts it covers.
    alert_ids: tuple[int, ...] = ()


def read(paths: Paths) -> Book:
    """The alerts file. One that is missing or can't be read is an empty one."""
    try:
        return Book.model_validate_json(paths.alerts_file.read_text(encoding="utf-8"))
    except (OSError, ValidationError):
        return Book()


@contextmanager
def changing(paths: Paths) -> Iterator[Book]:
    """Read the alerts file, let the caller change it, and write it back, all under its lock."""
    lock = paths.writable(paths.alerts_lock_file)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        book = read(paths)
        yield book
        save(paths, book)


def save(paths: Paths, book: Book) -> None:
    """Write the book as it stands. ``changing`` does it at the end, and whoever has the book from it may
    before that, so that what was done by then is kept whatever happens next."""
    if _content(book) != _content(read(paths)):
        book.loaded = False
    write_whole(paths.writable(paths.alerts_file), book.model_dump_json(indent=1) + "\n")


def _content(book: Book) -> str:
    """What the database's copy holds of the book: its alerts, without the time each was last seen,
    which moves every minute that an alert is open."""
    return json.dumps([alert.model_dump(mode="json", exclude={"last_seen_at"}) for alert in book.alerts])


def record(book: Book, problems: Sequence[Problem], checked: Collection[str], now: datetime) -> None:
    """Bring the book up to date with what the checks found at this minute.

    ``checked`` names the families whose checks ran. An open alert of one of those families that was
    not found again is closed. An alert whose check could not run is left as it is.
    """
    by_key = {alert.key: alert for alert in book.open_alerts()}
    found: set[str] = set()
    for problem in problems:
        found.add(problem.key)
        alert = by_key.get(problem.key)
        if alert is None:
            alert = Alert(
                alert_id=book.next_id,
                key=problem.key,
                level=problem.level,
                job_name=problem.job_name,
                target=problem.target,
                message=problem.message,
                opened_at=now,
                last_seen_at=now,
            )
            book.alerts.append(alert)
            book.next_id += 1
            # Two checks may find the same problem in one look, and it is one alert.
            by_key[problem.key] = alert
        else:
            # Its message may name another job or day by now, as when a second one fails behind the first,
            # and the job and the day beside it are of the same problem.
            alert.level, alert.message, alert.last_seen_at = problem.level, problem.message, now
            alert.job_name, alert.target = problem.job_name, problem.target
    for alert in book.open_alerts():
        if alert.key not in found and alert.family in checked:
            alert.closed_at = now
    book.alerts = [
        alert for alert in book.alerts if alert.closed_at is None or now - alert.closed_at < KEEP_CLOSED
    ]
    book.watched_at = now


def _clock(text: str) -> time:
    hour, minute = text.split(":")
    return time(int(hour), int(minute))


def quiet(now: datetime, rules: AlertSettings) -> bool:
    """Whether this is a quiet hour, when nothing is sent."""
    at = now.astimezone(EASTERN).time()
    start, end = _clock(rules.quiet_from), _clock(rules.quiet_until)
    if start <= end:
        return start <= at < end
    return at >= start or at < end


def morning_message_owed(book: Book, now: datetime, rules: AlertSettings) -> bool:
    """Whether today's morning message is still to come, so that alerts wait and go out with it."""
    local = now.astimezone(EASTERN)
    if book.morning_message_for == local.date():
        return False
    ended = datetime.combine(local.date(), _clock(rules.quiet_until), tzinfo=EASTERN)
    return ended <= local < ended + MORNING_MESSAGE_GRACE


def waiting(book: Book, now: datetime, rules: AlertSettings) -> list[Alert]:
    """The open alerts that should go to the phone: never sent, or sent a day or more ago."""
    again = timedelta(hours=rules.repeat_after_hours)
    return sorted(
        (
            alert
            for alert in book.open_alerts()
            if alert.level == "now" and (alert.sent_at is None or now - alert.sent_at >= again)
        ),
        key=lambda alert: (alert.opened_at, alert.alert_id),
    )


def _title(alert: Alert) -> str:
    return "swish: " + alert.key.replace("_", " ").replace("/", ", ")


def to_send(book: Book, now: datetime, rules: AlertSettings) -> list[Message]:
    """The messages to send to the phone at this minute. Call ``sent`` for each one that went."""
    if quiet(now, rules) or morning_message_owed(book, now, rules):
        return []
    if book.retry_after is not None and now < book.retry_after:
        return []
    alerts = waiting(book, now, rules)
    room = rules.max_per_hour - sum(1 for at in book.sent if now - at < timedelta(hours=1))
    if not alerts or room <= 0:
        return []
    if len(alerts) <= room:
        return [Message(_title(alert), alert.message, (alert.alert_id,)) for alert in alerts]
    alone, rest = alerts[: room - 1], alerts[room - 1 :]
    messages = [Message(_title(alert), alert.message, (alert.alert_id,)) for alert in alone]
    named = "\n".join(f"- {alert.message}" for alert in rest[:NAMED_IN_COUNT])
    more = len(rest) - NAMED_IN_COUNT
    text = f"{len(rest)} more problems are open. `swish live status` lists them all.\n{named}"
    if more > 0:
        text += f"\nand {more} more."
    messages.append(Message(f"swish: {len(rest)} more problems", text, tuple(a.alert_id for a in rest)))
    return messages


def sent(book: Book, message: Message, now: datetime, counts: bool = True) -> None:
    """Write down that a message went to the phone. The morning message doesn't count towards the
    hour's limit."""
    for alert in book.alerts:
        if alert.alert_id in message.alert_ids:
            alert.sent_at = now
            alert.send_count += 1
    book.sent = [at for at in book.sent if now - at < timedelta(hours=1)]
    if counts:
        book.sent.append(now)
    book.retry_after = None


def not_sent(book: Book, now: datetime, try_again: bool) -> None:
    """Write down that Pushover didn't take a message. The alerts stay unsent, and the next try waits
    a few minutes, or an hour if Pushover refused the keys or the message and would again."""
    book.retry_after = now + (RETRY_AFTER if try_again else RETRY_REFUSED_AFTER)


def row_of(alert: Alert) -> tuple[Any, ...]:
    """One row of ops.alerts, in the order ``queries.upsert_alerts`` expects."""
    return (
        alert.alert_id,
        alert.key,
        alert.level,
        alert.job_name,
        alert.target,
        alert.message,
        alert.opened_at,
        alert.last_seen_at,
        alert.closed_at,
        alert.sent_at,
        alert.send_count,
    )


def load(paths: Paths, everything: bool = False) -> int:
    """Bring ops.alerts up to date with the alerts file. Returns the number of rows written.

    On most minutes nothing has changed and the database is not opened.
    """
    book = read(paths)
    if book.loaded and not everything:
        return 0
    if book.alerts:
        values = [value for alert in book.alerts for value in row_of(alert)]
        with visit(paths) as db, transaction(db):
            db.execute(queries.upsert_alerts(len(book.alerts)), values)
    with changing(paths) as current:
        # Marked as loaded only if nothing changed while the database was being written.
        if _content(current) == _content(book):
            current.loaded = True
    return len(book.alerts)
