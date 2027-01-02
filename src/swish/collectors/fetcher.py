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

A host that wants a key gets it here and nowhere else. The collector's request only names the key. The
fetcher takes it from the settings as the request is sent, so the key is never part of what is planned,
saved, logged or printed. A request with a key never follows a redirect, which would hand the key to
whatever address the answer names.

Nothing here decides which pulls are due. A collector in ``sources`` does that.
"""

import heapq
import json
import logging
import random
import re
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from urllib.parse import quote, unquote_to_bytes

import requests
from pydantic import SecretStr

from swish.archive import Archive, Companion, Pull, Reply, Saved
from swish.collectors.errors import CollectorError, HostStoppedError
from swish.collectors.hosts import Host, host
from swish.common import Clock, Paths, Settings, SystemClock

# What a check returns: the reason the response is turned down, or None when it is good.
Check = Callable[[bytes], str | None]

# The response headers worth keeping beside a file. The rest say nothing about the content.
_KEPT_HEADERS = frozenset({"content-type", "date", "last-modified", "etag", "age"})
# The short code some hosts put in the body of a refusal, such as OUT_OF_USAGE_CREDITS.
_ERROR_CODE = re.compile(r"[A-Z][A-Z_]{2,39}")


class NoAnswerError(CollectorError):
    """The host gave no answer at all: the request timed out or the connection failed."""


@dataclass(frozen=True)
class Request:
    """One GET request. ``host`` names the host's table in config/collectors.toml."""

    host: str
    url: str
    params: Mapping[str, str] = field(default_factory=dict)
    headers: Mapping[str, str] = field(default_factory=dict)
    # Off for a plain file whose host answers a missing one with a redirect, which is then the answer. A
    # request with a key never follows one, whatever this says.
    follow_redirects: bool = True
    # For a host that wants a key: the table in settings/config.toml that holds it, such as odds_api,
    # and the query parameter it is sent as. The collector fills in these two and never sees the key.
    key_from: str | None = None
    key_param: str | None = None
    # The key itself, which only the fetcher fills in, on the copy of the request it hands to the
    # transport. It is left out when a request is printed, and it is sent as a query parameter.
    secret_params: Mapping[str, SecretStr] = field(default_factory=dict, repr=False, compare=False)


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
        # urllib3 can log the whole address of a request, and a key is sent as part of one.
        logging.getLogger("urllib3").setLevel(logging.ERROR)

    def get(self, request: Request, timeout: float) -> Answer:
        try:
            secrets = {name: value.get_secret_value() for name, value in request.secret_params.items()}
            response = self._session.get(
                request.url,
                params=dict(request.params) | secrets,
                headers=dict(request.headers),
                timeout=timeout,
                allow_redirects=request.follow_redirects and not secrets,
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
    # The statuses that asking again won't change, such as a key the host refuses. The job fails at once.
    final_statuses: frozenset[int] = frozenset()
    # More response headers to keep beside the file, in lowercase, such as a host's credit counts. A
    # response without every one of them is turned down.
    needs_headers: frozenset[str] = frozenset()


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
    # The headers kept from the host's last answer, by their lowercase names. Empty if it never answered.
    headers: Mapping[str, str] = field(default_factory=dict)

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


def _error_code(content: bytes) -> str | None:
    """The short code in the body of a refusal, if it has one. Nothing else of the body is passed on."""
    try:
        code = json.loads(content).get("error_code")
    except (ValueError, AttributeError):
        return None
    return code if isinstance(code, str) and _ERROR_CODE.fullmatch(code) else None


def _repeats(secret: SecretStr, answer: Answer, headers: Mapping[str, str]) -> bool:
    """Whether an answer holds the key that was sent, in its body or in a header that would be kept: as it
    is, in other capitals, or written the way an address or JSON writes letters that aren't plain."""
    key = secret.get_secret_value()
    forms = {form.lower().encode() for form in (key, quote(key, safe=""), json.dumps(key)[1:-1])}
    for text in (answer.content, *(value.encode() for value in headers.values())):
        lower = text.lower()
        # An address may write any letter as % and its number, so the text is looked at without those too.
        plain = unquote_to_bytes(lower.replace(b"+", b" ")).lower() if b"%" in lower else lower
        if any(form in lower for form in forms) or key.lower().encode() in plain:
            return True
    return False


def _checked(job: Job, content: bytes) -> str | None:
    """What a job's check says of a response. One the check can't even read is turned down like any other
    bad one, so that it doesn't end the jobs after it."""
    try:
        return job.check(content)
    except Exception as error:
        return f"its check could not read it ({type(error).__name__})"


class Fetcher:
    """Carries out jobs for one program. Use it from one thread."""

    def __init__(
        self,
        paths: Paths,
        settings: Settings,
        archive: Archive,
        transport: Transport,
        clock: Clock | None = None,
        gaps: Mapping[str, tuple[float, float]] | None = None,
        past_stops: Mapping[str, datetime] | None = None,
    ) -> None:
        """``gaps`` are for a program that is to go slower than a host's own pace. For each host it
        names, this program waits a time between the two after its own last request. Other programs keep
        to the host's own gap and can call it meanwhile. ``past_stops`` are the stops this program made
        itself and doesn't wait out, with the end of each, as ``stops_made`` gave them."""
        self._paths = paths
        self._settings = settings
        self._archive = archive
        self._transport = transport
        self._clock = clock or SystemClock()
        self._chance = random.Random()
        self._hosts: dict[str, Host] = {}
        self._gaps = dict(gaps or {})
        # When this program's last request to each host ended.
        self._asked_at: dict[str, datetime] = {}
        self._stopped: dict[str, datetime] = {}
        self._past_stops = dict(past_stops or {})
        self._stops_made: dict[str, datetime] = {}

    def stopped(self) -> dict[str, datetime]:
        """The hosts this fetcher found stopped and that are still to be left alone, and until when."""
        return {name: until for name, until in self._stopped.items() if self._is_stopped(name)}

    def stops_made(self) -> dict[str, datetime]:
        """The hosts that were stopped by this fetcher's own failed requests, and until when."""
        return dict(self._stops_made)

    def _is_stopped(self, name: str) -> bool:
        """Whether this fetcher found the host stopped, and the stop isn't over yet. A watch uses one
        fetcher all day, so a stop ends here when it ends for everybody else."""
        until = self._stopped.get(name)
        return until is not None and self._clock.now() < until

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
            for entry in [entry for entry in later if self._is_stopped(entry.job.request.host)]:
                later.remove(entry)
                ended(self._stopped_outcome(entry.job, entry.tries))
            heapq.heapify(later)
        return outcomes

    def _try(self, job: Job, tries: int) -> Outcome | Retry:
        """Try a job once. Returns how it ended, or when to try it again."""
        name = job.request.host
        if self._is_stopped(name):
            return self._stopped_outcome(job, tries - 1)
        self._stopped.pop(name, None)
        request = job.request
        secret: SecretStr | None = None
        if request.key_from is not None:
            secret = self._key(request.key_from)
            if secret is None or request.key_param is None:
                detail = f"settings/config.toml has no key under [{request.key_from}], and {name} wants one"
                return Outcome(job, Result.FAILED, detail, tries=tries)
            request = replace(request, secret_params={request.key_param: secret})
        called = self._host(name)
        self._wait_own_gap(name)
        answer: Answer | None = None
        problem: str | None = None
        try:
            with called.turn():
                try:
                    answer = self._transport.get(request, called.rule.timeout_seconds)
                except NoAnswerError as error:
                    problem = str(error)
                fetched_at = self._clock.now()
            self._asked_at[name] = fetched_at
        except HostStoppedError as error:
            self._stopped[name] = error.until
            return self._stopped_outcome(job, tries - 1)

        kept_names = _KEPT_HEADERS | job.needs_headers
        headers: dict[str, str] = {}
        if answer is not None:
            headers = {
                key.lower(): value for key, value in answer.headers.items() if key.lower() in kept_names
            }
            if secret is not None and _repeats(secret, answer, headers):
                # Nothing of such an answer is written down, so the key can't reach a file.
                self._failed(called)
                detail = f"{name}'s answer repeats the key, so nothing of it was kept"
                return Outcome(job, Result.FAILED, detail, tries=tries)
        if answer is not None and answer.status in job.absent_statuses:
            # The host is working and has no such file. Asking again straight away won't change that.
            called.succeeded()
            detail = f"{name} has no such file ({answer.status})"
            return Outcome(job, Result.FAILED, detail, tries=tries, absent=True, headers=headers)
        if answer is not None and answer.status != 200:
            code = _error_code(answer.content)
            problem = f"{name} answered {answer.status}" + (f" ({code})" if code else "")
        if answer is None or problem is not None:
            problem = problem or f"{name} gave no answer"
            if self._failed(called):
                return Outcome(job, Result.FAILED, problem, tries=tries, headers=headers)
            refused = answer is not None and answer.status in job.final_statuses
            retry_at = called.retry_at(tries, fetched_at) if job.retry and not refused else None
            if retry_at is None:
                return Outcome(job, Result.FAILED, problem, tries=tries, headers=headers)
            return Retry(job, problem, retry_at)

        called.succeeded()
        pull = job.fill(job.pull, answer.content) if job.fill is not None else job.pull
        reply = Reply(
            content=answer.content,
            extension=job.extension,
            http_status=answer.status,
            headers=headers,
            fetched_at=fetched_at,
        )
        reason = _checked(job, answer.content)
        missing = sorted(job.needs_headers - set(headers))
        if reason is None and missing:
            reason = f"the response came without the {missing[0]} header"
        if reason is not None:
            kept = self._archive.save(pull, reply, rejected=reason)
            assert isinstance(kept, Saved)
            return Outcome(job, Result.REJECTED, reason, kept.companion, tries, headers=headers)
        saved = self._archive.save(pull, reply, only_if_changed=job.only_if_changed)
        if isinstance(saved, Saved):
            return Outcome(job, Result.SAVED, companion=saved.companion, tries=tries, headers=headers)
        return Outcome(job, Result.UNCHANGED, companion=saved.same_as, tries=tries, headers=headers)

    def _failed(self, called: Host) -> bool:
        """Record a failed request, and return whether the host is to be left alone from now on."""
        until = called.failed()
        if until is not None:
            self._stopped[called.name] = self._stops_made[called.name] = until
        return until is not None

    def _wait_own_gap(self, name: str) -> None:
        """Wait out this program's own gap after its last request to a host, if it has one. The host's
        lock isn't held meanwhile. The host's own gap is waited out after it, in the turn."""
        last = self._asked_at.get(name)
        if name not in self._gaps or last is None:
            return
        wait = self._chance.uniform(*self._gaps[name]) - max((self._clock.now() - last).total_seconds(), 0.0)
        if wait > 0:
            self._clock.sleep(wait)

    def _key(self, table: str) -> SecretStr | None:
        """The key in the ``table`` of settings/config.toml, or None if it isn't set."""
        key = getattr(getattr(self._settings.local, table, None), "key", None)
        return key if isinstance(key, SecretStr) else None

    def _stopped_outcome(self, job: Job, tries: int) -> Outcome:
        return Outcome(job, Result.STOPPED, f"{job.request.host} is being left alone", tries=tries)

    def _host(self, name: str) -> Host:
        if name not in self._hosts:
            self._hosts[name] = host(
                self._paths, self._settings, name, self._clock, self._past_stops.get(name)
            )
        return self._hosts[name]
