"""Pacing, retries and host locks: how every collector calls a host.

Each host has a lock file and a small state file under the data folder's ``state/hosts``. Every swish
program that calls a host goes through ``Host.turn``, so the rules hold across programs: the overnight
backfill can't double the pace of the morning run.

- **One at a time:** a turn holds the host's lock, so a second program waits until the first has its answer.
- **Pace:** a turn waits until the host's gap has passed since the last request ended, whoever made it. It
  doesn't hold the lock while it waits, so a program with a longer gap never keeps another one from calling.
- **Stopping:** after the set number of failed pulls in a row, the host is left alone for a while, and a
  turn is refused with ``HostStoppedError`` until then. The next pull that works wipes the stop out.
  A program can look past a stop it made itself, to ask again sooner than the others may.
- **Retries:** ``retry_at`` says when a failed pull may be tried again, or that it has run out of tries.

The values for each host are in ``config/collectors.toml``. Nothing here makes a request: the caller
does that inside its turn, with the host's timeout.
"""

import fcntl
import json
import random
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from swish.collectors.errors import CollectorError, HostStoppedError
from swish.common import Clock, HostSettings, Paths, Settings, SystemClock, write_whole


@dataclass(frozen=True)
class HostState:
    """What every program needs to know about a host, kept in its state file."""

    last_request_at: datetime | None = None
    failures_in_a_row: int = 0
    stopped_until: datetime | None = None

    def to_json(self) -> str:
        return json.dumps(
            {
                "last_request_at": self.last_request_at.isoformat() if self.last_request_at else None,
                "failures_in_a_row": self.failures_in_a_row,
                "stopped_until": self.stopped_until.isoformat() if self.stopped_until else None,
            }
        )

    @classmethod
    def from_json(cls, text: str) -> "HostState":
        """Read a state file. One that can't be read counts as a host that was never called."""
        try:
            raw = json.loads(text)
            return cls(
                last_request_at=_time(raw.get("last_request_at")),
                failures_in_a_row=int(raw.get("failures_in_a_row", 0)),
                stopped_until=_time(raw.get("stopped_until")),
            )
        except (ValueError, TypeError, AttributeError):
            return cls()


def _time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value).astimezone(UTC) if value else None


class Host:
    """One host, as one program sees it. Use it from one thread."""

    def __init__(
        self,
        paths: Paths,
        name: str,
        rule: HostSettings,
        clock: Clock | None = None,
        chance: random.Random | None = None,
        past: datetime | None = None,
    ) -> None:
        """``past`` is the end of a stop that doesn't hold for this program, which made it. It holds for
        all others, and a stop with any other end holds for this one too."""
        self.name = name
        self.rule = rule
        self._clock = clock or SystemClock()
        self._chance = chance or random.Random()
        self._lock_file = paths.writable(paths.host_lock_file(name))
        self._state_file = paths.writable(paths.host_state_file(name))
        self._past = past
        self._in_turn = False

    @contextmanager
    def turn(self) -> Iterator[None]:
        """Hold the host for one request: wait for the gap and for the lock, and make the request inside.

        Raises HostStoppedError, without waiting, while the host is being left alone.
        """
        if self._in_turn:
            raise CollectorError(f"A turn at {self.name} is already open. Finish it before starting another.")
        gap = self._chance.uniform(self.rule.min_gap_seconds, self.rule.max_gap_seconds)
        # The request this turn has waited out the gap after.
        waited_out: datetime | None = None
        while True:
            with self._locked():
                state = self.state()
                now = self._clock.now()
                until = state.stopped_until
                if until is not None and now < until and until != self._past:
                    raise HostStoppedError(self.name, until)
                wait = 0.0
                if state.last_request_at is not None and state.last_request_at != waited_out:
                    # A clock that was set back must not make the wait longer than the gap itself.
                    wait = gap - max((now - state.last_request_at).total_seconds(), 0.0)
                if wait <= 0:
                    self._in_turn = True
                    try:
                        yield
                    finally:
                        self._in_turn = False
                        # The gap runs from the end of a request, so a slow answer is not followed by a
                        # quick call.
                        self._write(replace(self.state(), last_request_at=self._clock.now()))
                    return
            # The wait is outside the lock. If another program calls the host meanwhile, this one waits
            # out the gap after that call.
            waited_out = state.last_request_at
            self._clock.sleep(wait)

    def succeeded(self) -> None:
        """Record that a pull from this host worked. May be called inside a turn or after it.

        It works again, so a stop that is over is forgotten. With it still there, a single failure weeks
        later would read as a host that has kept failing ever since.
        """
        with self._locked():
            self._write(replace(self.state(), failures_in_a_row=0, stopped_until=None))

    def failed(self) -> datetime | None:
        """Record that a pull from this host failed. Returns the time the host is stopped until, if it is.

        May be called inside a turn or after it.
        """
        with self._locked():
            state = self.state()
            failures = state.failures_in_a_row + 1
            limit = self.rule.stop_after_failures
            if limit is None or failures < limit:
                self._write(replace(state, failures_in_a_row=failures))
                return None
            until = self._clock.now() + timedelta(seconds=self.rule.stop_for_seconds)
            # The count starts again, so the host gets the same number of tries after the stop.
            self._write(replace(state, failures_in_a_row=0, stopped_until=until))
            return until

    def ready_at(self) -> datetime | None:
        """The earliest time a request can be sent without waiting, or None if that is now.

        A program that must not wait, such as a timed run, asks this before taking a turn at a host
        with a long gap.
        """
        state = self.state()
        times = [state.stopped_until] if state.stopped_until is not None else []
        if state.last_request_at is not None:
            times.append(state.last_request_at + timedelta(seconds=self.rule.max_gap_seconds))
        latest = max(times, default=None)
        return latest if latest is not None and latest > self._clock.now() else None

    def retry_at(self, tries: int, failed_at: datetime) -> datetime | None:
        """When a pull that has failed ``tries`` times may be tried again, or None if it has run out."""
        waits = self.rule.retry_after_seconds
        if tries < 1 or tries > len(waits):
            return None
        return failed_at + timedelta(seconds=waits[tries - 1])

    def state(self) -> HostState:
        try:
            return HostState.from_json(self._state_file.read_text())
        except FileNotFoundError:
            return HostState()

    def _write(self, state: HostState) -> None:
        write_whole(self._state_file, state.to_json())

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Hold the host's lock file. Inside a turn the lock is already held."""
        if self._in_turn:
            yield
            return
        self._lock_file.parent.mkdir(parents=True, exist_ok=True)
        with self._lock_file.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def host(
    paths: Paths, settings: Settings, name: str, clock: Clock | None = None, past: datetime | None = None
) -> Host:
    """The host called ``name``, with its rules from config/collectors.toml. ``past`` is the end of a stop
    that doesn't hold for this program."""
    rule = settings.collectors.hosts.get(name)
    if rule is None:
        raise CollectorError(
            f'{paths.config_dir / "collectors.toml"} has no [hosts."{name}"] table, so swish doesn\'t know '
            "how fast it may call that host. Add one before calling it."
        )
    return Host(paths, name, rule, clock, past=past)
