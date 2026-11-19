"""The fetcher: carries out pulls, one request at a time for each host, and keeps what comes back.

A collector hands the fetcher a list of jobs. Each job says what to ask for, how to file the answer and
how to check it. For each job the fetcher:

1. waits for its turn at the host, so the host's pace holds across every swish program;
2. sends the request and takes the bytes exactly as they arrived;
3. runs the job's check. A response that passes is saved to the archive. One that fails is kept under
   ``_rejected`` for inspection, and the pull stays undone;
4. when the host gave no usable answer, tries the job again after the host's waits. Other jobs carry on
   in the meantime. Once a host has failed several requests in a row it is left alone, and the jobs
   still waiting for it are reported as stopped without being tried.

Nothing here decides which pulls are due. A collector in ``sources`` does that.
"""

import heapq
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

import requests

from swish.archive import Archive, Companion, Pull, Reply, Saved
from swish.collectors.errors import CollectorError, HostStoppedError
from swish.collectors.hosts import Host, host
from swish.common import Clock, Paths, Settings, SystemClock

# What a check returns: the reason the response is turned down, or None when it is good.
Check = Callable[[bytes], str | None]

# The response headers worth keeping beside a file. The rest say nothing about the content.
_KEPT_HEADERS = frozenset({"content-type", "date", "last-modified", "etag", "age"})


class NoAnswerError(CollectorError):
    """The host gave no answer at all: the request timed out or the connection failed."""


@dataclass(frozen=True)
class Request:
    """One GET request. ``host`` names the host's table in config/collectors.toml."""

    host: str
    url: str
    params: Mapping[str, str] = field(default_factory=dict)
    headers: Mapping[str, str] = field(default_factory=dict)
    # Off for a plain file whose host answers a missing one with a redirect, which is then the answer.
    follow_redirects: bool = True


@dataclass(frozen=True)
class Answer:
    """What a host sent back."""

    status: int
    content: bytes
    headers: Mapping[str, str] = field(default_factory=dict)


class Transport(Protocol):
    """Sends a request. The tests put saved responses behind this."""

    def get(self, request: Request, timeout: float) -> Answer:
        """Send the request. Raises NoAnswerError when the host gives no answer."""
        ...


class WebTransport:
    """Sends requests over the network, on one connection for each host."""

    def __init__(self) -> None:
        self._session = requests.Session()

    def get(self, request: Request, timeout: float) -> Answer:
        try:
            response = self._session.get(
                request.url,
                params=dict(request.params),
                headers=dict(request.headers),
                timeout=timeout,
                allow_redirects=request.follow_redirects,
            )
        except requests.Timeout:
            raise NoAnswerError(f"{request.host} gave no answer within {timeout:g} seconds") from None
        except requests.ConnectionError:
            raise NoAnswerError(f"the connection to {request.host} failed") from None
        except requests.RequestException as error:
            # The error's own text can hold the whole URL, so only its kind is passed on.
            raise NoAnswerError(f"the request to {request.host} failed ({type(error).__name__})") from None
        return Answer(response.status_code, response.content, dict(response.headers))


@dataclass(frozen=True)
class Job:
    """One pull to carry out: what to ask, how to file the answer and how to check it."""

    pull: Pull
    request: Request
    check: Check
    extension: str = "json"
    # For a page that is polled: a response the same as the last saved copy is not saved again.
    only_if_changed: bool = False
    # Fills in what only the response can say, such as the season of the current schedule file.
    fill: Callable[[Pull, bytes], Pull] | None = None
    # The statuses with which this host says it has no such file. The host is working, so the answer
    # is no mark against it and the job is not tried again within the run.
    absent_statuses: frozenset[int] = frozenset({404})
    # Off for a pull made at a set minute: a failure ends the job, and a later run tries it again.
    retry: bool = True


class Result(StrEnum):
    SAVED = "saved"
    # The page is the same as the last saved copy, so nothing was written.
    UNCHANGED = "unchanged"
    # The response failed the job's check. It is kept under _rejected and the pull is not done.
    REJECTED = "rejected"
    # The host gave no usable answer, and the job ran out of tries.
    FAILED = "failed"
    # The host is being left alone, so the job was not tried.
    STOPPED = "stopped"


@dataclass(frozen=True)
class Outcome:
    """How one job ended."""

    job: Job
    result: Result
    detail: str = ""
    companion: Companion | None = None
    tries: int = 0
    # The job failed because the host said it has no such file.
    absent: bool = False

    @property
    def done(self) -> bool:
        """Whether the archive now holds a good copy."""
        return self.result in (Result.SAVED, Result.UNCHANGED)


@dataclass(frozen=True)
class Retry:
    """A job that got no usable answer and will be tried again at ``at``."""

    job: Job
    problem: str
    at: datetime


@dataclass(order=True)
class _Later:
    at: datetime
    order: int
    job: Job = field(compare=False)
    tries: int = field(compare=False)


class Fetcher:
    """Carries out jobs for one program. Use it from one thread."""

    def __init__(
        self,
        paths: Paths,
        settings: Settings,
        archive: Archive,
        transport: Transport,
        clock: Clock | None = None,
    ) -> None:
        self._paths = paths
        self._settings = settings
        self._archive = archive
        self._transport = transport
        self._clock = clock or SystemClock()
        self._hosts: dict[str, Host] = {}
        self._stopped: dict[str, datetime] = {}

    def stopped(self) -> dict[str, datetime]:
        """The hosts this fetcher found stopped, and until when."""
        return dict(self._stopped)

    def ready_at(self, host_name: str) -> datetime | None:
        """The earliest time ``host_name`` can be asked without waiting, or None if that is now."""
        return self._host(host_name).ready_at()

    def run(
        self,
        jobs: Iterable[Job],
        report: Callable[[Outcome], None] | None = None,
        on_retry: Callable[[Retry], None] | None = None,
    ) -> list[Outcome]:
        """Carry out every job and return how each ended.

        ``report`` hears of each job as it ends, and ``on_retry`` of each one put aside to be tried
        again. Jobs run in the order given. One that must be tried again waits its turn while the others
        carry on, so the outcomes can come back in a different order.
        """
        waiting = deque(jobs)
        later: list[_Later] = []
        outcomes: list[Outcome] = []
        order = 0

        def ended(outcome: Outcome) -> None:
            outcomes.append(outcome)
            if report is not None:
                report(outcome)

        while waiting or later:
            now = self._clock.now()
            if later and later[0].at <= now:
                due = heapq.heappop(later)
                job, tries = due.job, due.tries
            elif waiting:
                job, tries = waiting.popleft(), 0
            else:
                self._clock.sleep((later[0].at - now).total_seconds())
                continue

            outcome = self._try(job, tries + 1)
            if isinstance(outcome, Outcome):
                ended(outcome)
            else:
                order += 1
                heapq.heappush(later, _Later(outcome.at, order, job, tries + 1))
                if on_retry is not None:
                    on_retry(outcome)
            # Nothing waits out a stop: the jobs put aside for a stopped host end here.
            for entry in [entry for entry in later if entry.job.request.host in self._stopped]:
                later.remove(entry)
                ended(self._stopped_outcome(entry.job, entry.tries))
            heapq.heapify(later)
        return outcomes

    def _try(self, job: Job, tries: int) -> Outcome | Retry:
        """Try a job once. Returns how it ended, or when to try it again."""
        name = job.request.host
        if name in self._stopped:
            return self._stopped_outcome(job, tries - 1)
        called = self._host(name)
        answer: Answer | None = None
        problem: str | None = None
        try:
            with called.turn():
                try:
                    answer = self._transport.get(job.request, called.rule.timeout_seconds)
                except NoAnswerError as error:
                    problem = str(error)
                fetched_at = self._clock.now()
        except HostStoppedError as error:
            self._stopped[name] = error.until
            return self._stopped_outcome(job, tries - 1)

        if answer is not None and answer.status in job.absent_statuses:
            # The host is working and has no such file. Asking again straight away won't change that.
            called.succeeded()
            detail = f"{name} has no such file ({answer.status})"
            return Outcome(job, Result.FAILED, detail, tries=tries, absent=True)
        if answer is not None and answer.status != 200:
            problem = f"{name} answered {answer.status}"
        if answer is None or problem is not None:
            problem = problem or f"{name} gave no answer"
            stopped_until = called.failed()
            if stopped_until is not None:
                self._stopped[name] = stopped_until
                return Outcome(job, Result.FAILED, problem, tries=tries)
            retry_at = called.retry_at(tries, fetched_at) if job.retry else None
            if retry_at is None:
                return Outcome(job, Result.FAILED, problem, tries=tries)
            return Retry(job, problem, retry_at)

        called.succeeded()
        pull = job.fill(job.pull, answer.content) if job.fill is not None else job.pull
        reply = Reply(
            content=answer.content,
            extension=job.extension,
            http_status=answer.status,
            headers={key: value for key, value in answer.headers.items() if key.lower() in _KEPT_HEADERS},
            fetched_at=fetched_at,
        )
        reason = job.check(answer.content)
        if reason is not None:
            kept = self._archive.save(pull, reply, rejected=reason)
            assert isinstance(kept, Saved)
            return Outcome(job, Result.REJECTED, reason, kept.companion, tries)
        saved = self._archive.save(pull, reply, only_if_changed=job.only_if_changed)
        if isinstance(saved, Saved):
            return Outcome(job, Result.SAVED, companion=saved.companion, tries=tries)
        return Outcome(job, Result.UNCHANGED, companion=saved.same_as, tries=tries)

    def _stopped_outcome(self, job: Job, tries: int) -> Outcome:
        return Outcome(job, Result.STOPPED, f"{job.request.host} is being left alone", tries=tries)

    def _host(self, name: str) -> Host:
        if name not in self._hosts:
            self._hosts[name] = host(self._paths, self._settings, name, self._clock)
        return self._hosts[name]
