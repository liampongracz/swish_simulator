"""The outside watcher: the two signals healthchecks.io waits for.

Every alert is sent by the laptop, so a laptop that is asleep, off or logged out can send none. Two
checks at healthchecks.io cover that, and it emails when a signal is late:

- **Morning chain:** a signal when the chain finishes. The check is set there to expect one by noon.
- **Game-day pulse:** a signal from the fetch lane every 5 minutes, from 9:00 AM Eastern to the last
  tip on a game day. The check is set there to a period of 5 minutes and a grace of 15, so 20 minutes
  without a signal brings its email.

After the last tip the fetch lane pauses the pulse check, and the next day's first signal resumes it.
A laptop that dies in the afternoon can't pause it, so the email goes out. Pausing needs an API key;
without one the check is left running and emails every evening.

Only the fact that a signal arrived leaves the laptop. The addresses are secrets and are never
printed or logged.
"""

import fcntl
import json
from datetime import date, datetime, timedelta

from pydantic import BaseModel, ConfigDict, ValidationError

from swish.collectors import planner
from swish.common import EASTERN, Paths, Runtime, SwishError, write_whole
from swish.scheduler import awake
from swish.scheduler.due import clock_time
from swish.scheduler.web import Web, WebError

# A signal is a small request, and the fetch lane must not be kept from its pulls by a slow one.
PING_TIMEOUT_SECONDS = 5.0
PAUSE_API = "https://healthchecks.io/api/v3/checks/{check}/pause"
NOT_SET_UP = "healthchecks.io is not set up"
# Cron starts the lane a second or two after the minute, never at the same moment twice.
_SLACK = timedelta(seconds=20)


class SignalError(SwishError):
    """healthchecks.io couldn't be told something. The message says what, and never the address."""


class PulseState(BaseModel):
    """What the laptop remembers about its signals."""

    model_config = ConfigDict(extra="forbid")

    pulse_at: datetime | None = None
    # The collecting day whose pulse check has been paused after its last tip. None once a signal has
    # gone since, which starts the check again.
    paused_for: date | None = None
    morning_chain_at: datetime | None = None


def read(paths: Paths) -> PulseState:
    try:
        return PulseState.model_validate_json(paths.pulse_file.read_text(encoding="utf-8"))
    except (OSError, ValidationError):
        return PulseState()


def _note(paths: Paths, **changed: datetime | date | None) -> None:
    """Write down what has just been done, and leave the rest of the file as it stands.

    The fetch lane and the bulk lane both write here, and each sends its signal first, which may take
    seconds. So the file is read again under its lock. Written back from what was read before the signal,
    it would lose what the other lane wrote meanwhile."""
    lock = paths.writable(paths.pulse_lock_file)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        state = read(paths).model_copy(update=changed)
        write_whole(paths.writable(paths.pulse_file), json.dumps(state.model_dump(mode="json")) + "\n")


def _ping(url: str, web: Web) -> str | None:
    """Send one signal. Returns why it didn't arrive, or None if it did."""
    try:
        status = web.get(url, timeout=PING_TIMEOUT_SECONDS)
    except WebError as error:
        return f"healthchecks.io gave {error}"
    return None if status == 200 else f"healthchecks.io answered {status}"


def window(runtime: Runtime, now: datetime) -> tuple[datetime, datetime] | None:
    """When the game-day pulse runs on this collecting day. None on a day without games."""
    last = awake.last_timed_pull(runtime, now)
    if last is None:
        return None
    day = planner.collecting_day(now, runtime.settings.collectors.daily)
    start = datetime.combine(day, clock_time(runtime.settings.jobs.alerts.pulse_from), tzinfo=EASTERN)
    return start, last


def game_day_pulse(runtime: Runtime, now: datetime, web: Web) -> str | None:
    """What the fetch lane does for the pulse check at this minute. Returns what it did, in words, or
    None when there was nothing to do.

    Raises SignalError when a signal didn't arrive or the check wasn't paused. Either is tried again at
    the next minute.
    """
    checks = runtime.settings.local.healthchecks
    if checks.game_day_pulse_url is None:
        return None
    url = checks.game_day_pulse_url.get_secret_value()
    times = window(runtime, now)
    if times is None:
        return None
    start, end = times
    state = read(runtime.paths)
    day = planner.collecting_day(now, runtime.settings.collectors.daily)
    if start <= now <= end:
        every = timedelta(minutes=runtime.settings.jobs.alerts.pulse_every_minutes)
        if state.pulse_at is not None and now - state.pulse_at < every - _SLACK:
            return None
        failed = _ping(url, web)
        if failed is not None:
            raise SignalError(f"The game-day signal didn't arrive: {failed}.")
        # The signal starts a check that was paused, as when a tip is moved to after the last one of the
        # day has passed. It is then paused again after that tip.
        _note(runtime.paths, pulse_at=now, paused_for=None)
        return "Sent the game-day signal."
    if now > end and state.paused_for != day and state.pulse_at is not None and state.pulse_at >= start:
        if checks.api_key is None:
            return None
        failed = _pause(runtime, web)
        if failed is not None:
            raise SignalError(f"The game-day check wasn't paused: {failed}.")
        _note(runtime.paths, paused_for=day)
        return "The last tip has passed, so the game-day check is paused until tomorrow's first signal."
    return None


def _pause(runtime: Runtime, web: Web) -> str | None:
    """Pause the game-day check through the API. Returns why it wasn't paused, or None if it was."""
    checks = runtime.settings.local.healthchecks
    if checks.game_day_pulse_url is None or checks.api_key is None:
        return NOT_SET_UP
    # The check's ID is the last part of its ping address.
    check = checks.game_day_pulse_url.get_secret_value().rstrip("/").rsplit("/", 1)[-1]
    try:
        status = web.post(
            PAUSE_API.format(check=check),
            headers={"X-Api-Key": checks.api_key.get_secret_value()},
            timeout=PING_TIMEOUT_SECONDS,
        )
    except WebError as error:
        return f"healthchecks.io gave {error}"
    return None if status == 200 else f"healthchecks.io answered {status}"


def pause_after_test(runtime: Runtime, now: datetime, web: Web) -> str | None:
    """After a test signal outside game hours, pause the game-day check again, so that it doesn't
    email twenty minutes later. Returns a line for the person, or None when the pulse is running and
    the check should be left as it is."""
    checks = runtime.settings.local.healthchecks
    times = window(runtime, now)
    if checks.game_day_pulse_url is None or (times is not None and times[0] <= now <= times[1]):
        return None
    if checks.api_key is None:
        return (
            "No signal is due now, and without an API key swish can't pause the game-day check, so it "
            "will email in about 20 minutes. Pause it on its page at healthchecks.io."
        )
    failed = _pause(runtime, web)
    if failed is not None:
        return f"The game-day check wasn't paused again: {failed}. Pause it on its page at healthchecks.io."
    return "No signal is due now, so the game-day check is paused again until the next game day."


def test_signals(runtime: Runtime, web: Web) -> dict[str, str | None]:
    """Send one signal to each check, for `swish alerts --test`. Gives, for each, why it didn't arrive
    or None if it did."""
    checks = runtime.settings.local.healthchecks
    found: dict[str, str | None] = {}
    for name, url in (("morning chain", checks.morning_chain_url), ("game day", checks.game_day_pulse_url)):
        found[name] = NOT_SET_UP if url is None else _ping(url.get_secret_value(), web)
    return found


def morning_chain_signal(runtime: Runtime, now: datetime, web: Web) -> str | None:
    """Tell healthchecks.io that the morning chain finished. Returns why the signal didn't arrive, or
    None if it did."""
    url = runtime.settings.local.healthchecks.morning_chain_url
    if url is None:
        return NOT_SET_UP
    failed = _ping(url.get_secret_value(), web)
    if failed is None:
        _note(runtime.paths, morning_chain_at=now)
    return failed
