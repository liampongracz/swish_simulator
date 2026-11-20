"""What the scheduler's tests share: a runtime with a jobs file of the test's own, and a runner that
stands in for the jobs' commands."""

from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import IO, Any

from swish.common import EASTERN, Environment, JobsSettings, Runtime
from swish.common.checkout import Checkout
from swish.common.settings import load_settings
from swish.scheduler import run_log
from swish.scheduler.run_log import Run
from tests.helpers import REPO_ROOT, FakeClock, repo_paths

DAY = date(2026, 11, 19)
COMMIT = "0123abc"


def eastern(hour: int, minute: int = 0, second: int = 0, day: date = DAY) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=EASTERN)


def jobs_of(jobs: dict[str, dict[str, Any]], **daily: Any) -> JobsSettings:
    """The jobs file a test wants, checked as the real one is."""
    return JobsSettings.model_validate({"jobs": jobs, "daily": daily})


def minute(lane: str, *command: str) -> dict[str, Any]:
    return {"lane": lane, "due": "every_minute", "command": list(command)}


def daily(lane: str, at: str, *command: str, waits_for: Sequence[str] = ()) -> dict[str, Any]:
    return {"lane": lane, "due": "daily", "at": at, "command": list(command), "waits_for": list(waits_for)}


# A morning chain like the real one, a job in a second lane, and a job due every minute in two lanes.
CHAIN = jobs_of(
    {
        "timed_pulls": minute("fetch", "timed-pulls"),
        "load_logs": minute("react", "load-logs"),
        "morning_chain.collect": daily("bulk", "06:00", "collect", "daily", "{date}"),
        "morning_chain.buy_back": daily(
            "bulk", "06:00", "buy-back", "{date}", waits_for=["morning_chain.collect"]
        ),
        "morning_chain.parse": daily("bulk", "06:00", "parse", "{date}", waits_for=["morning_chain.collect"]),
        "morning_chain.score": daily("bulk", "06:00", "score", "{date}", waits_for=["morning_chain.parse"]),
        "morning_chain.audit": daily("bulk", "06:00", "audit", "{date}", waits_for=["morning_chain.score"]),
        "morning_chain.back_up": daily(
            "bulk", "06:00", "back-up", "{date}", waits_for=["morning_chain.collect"]
        ),
        "morning_run": daily("run", "10:00", "project", "{date}"),
    }
)


def runtime_with(home: Path, jobs: JobsSettings, environment: Environment = Environment.TEST) -> Runtime:
    paths = repo_paths(home, environment)
    settings = load_settings(paths).model_copy(update={"jobs": jobs})
    checkout = Checkout(root=REPO_ROOT, kind="other checkout", commit=COMMIT, changes=())
    return Runtime(paths=paths, checkout=checkout, settings=settings)


class Commands:
    """Stands in for the jobs' commands. It notes each one with the time it started, and ends it as told."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.started: list[tuple[datetime, str]] = []
        # What a command ends with, by its first word: a code, or something to call for one.
        self.ends: dict[str, int | Callable[[IO[str]], int]] = {}
        # How long each command takes on the test's clock, by its first word.
        self.takes: dict[str, float] = {}

    def __call__(self, runtime: Runtime, command: Sequence[str], log: IO[str]) -> int:
        text = " ".join(command)
        self.started.append((self.clock.now(), text))
        self.clock.advance(self.takes.get(command[0], 0.0))
        end = self.ends.get(command[0], 0)
        return end if isinstance(end, int) else end(log)

    @property
    def texts(self) -> list[str]:
        return [text for _, text in self.started]

    def of(self, word: str) -> list[str]:
        """The commands started so far that begin with this word."""
        return [text for text in self.texts if text.split()[0] == word]


def runs(runtime: Runtime) -> list[Run]:
    return run_log.read(runtime.paths)


def told(run: Run) -> tuple[str, str | None, str, int, str]:
    """A run as a test compares it: job, day, status, try and trigger."""
    return (
        run.job_name,
        run.target.isoformat() if run.target else None,
        run.status,
        run.attempt,
        run.trigger,
    )
