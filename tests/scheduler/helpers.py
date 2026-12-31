"""What the scheduler's tests share: a runtime with a jobs file of the test's own, and a runner that
stands in for the jobs' commands."""

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import IO, Any

from pydantic import SecretStr

from swish.common import EASTERN, Environment, JobsSettings, Runtime
from swish.common.checkout import Checkout
from swish.common.settings import HealthchecksSettings, PushoverSettings, load_settings
from swish.scheduler import run_log
from swish.scheduler.run_log import Run
from swish.scheduler.web import WebError
from tests.helpers import FAKE_KEY, REPO_ROOT, FakeClock, repo_paths

DAY = date(2026, 11, 19)
COMMIT = "0123abc"
# Stand-ins for the keys and addresses in the outside settings file. None of them is a real one.
APP_TOKEN, USER_KEY, API_KEY = f"app-{FAKE_KEY}", f"user-{FAKE_KEY}", f"api-{FAKE_KEY}"
MORNING_URL = "https://hc-ping.com/11111111-fake-fake-fake-111111111111"
PULSE_URL = "https://hc-ping.com/22222222-fake-fake-fake-222222222222"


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


def an_export(folder: Path, whole: bool = True) -> Path:
    """A dated folder with an export of no tables in it, or with one that lost what its manifest says."""
    folder.mkdir(parents=True)
    manifest: dict[str, Any] = {
        "exported_at": eastern(7).isoformat(),
        "code_commit": None,
        "migrations": [],
        "tables": [],
    }
    (folder / "manifest.json").write_text(json.dumps(manifest if whole else {}))
    return folder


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


class FakeWeb:
    """Stands in for Pushover and healthchecks.io. It notes every request and answers 200, or what a
    test says for an address that holds a given piece of text."""

    def __init__(self) -> None:
        self.gets: list[str] = []
        self.posts: list[tuple[str, dict[str, str], dict[str, str]]] = []
        self.answers: dict[str, int] = {}
        # With no network, nothing gets an answer.
        self.down = False

    def _answer(self, url: str) -> int:
        if self.down:
            raise WebError("no answer (ConnectionError)")
        return next((status for part, status in self.answers.items() if part in url), 200)

    def get(self, url: str, timeout: float = 10.0) -> int:
        self.gets.append(url)
        return self._answer(url)

    def post(
        self,
        url: str,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = 10.0,
    ) -> int:
        self.posts.append((url, dict(data or {}), dict(headers or {})))
        return self._answer(url)

    @property
    def messages(self) -> list[tuple[str, str]]:
        """The title and text of each message that went to the phone."""
        return [(form["title"], form["message"]) for url, form, _ in self.posts if "pushover" in url]


def with_keys(runtime: Runtime, pushover: bool = True, checks: bool = True, api_key: bool = True) -> Runtime:
    """The same runtime with stand-in keys for Pushover and addresses for healthchecks.io."""
    local = runtime.settings.local.model_copy(
        update={
            "pushover": PushoverSettings(app_token=SecretStr(APP_TOKEN), user_key=SecretStr(USER_KEY))
            if pushover
            else PushoverSettings(),
            "healthchecks": HealthchecksSettings(
                morning_chain_url=SecretStr(MORNING_URL),
                game_day_pulse_url=SecretStr(PULSE_URL),
                api_key=SecretStr(API_KEY) if api_key else None,
            )
            if checks
            else HealthchecksSettings(),
        }
    )
    settings = runtime.settings.model_copy(update={"local": local})
    return Runtime(paths=runtime.paths, checkout=runtime.checkout, settings=settings)
