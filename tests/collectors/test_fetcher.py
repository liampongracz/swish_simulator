"""The fetcher carries out pulls at each host's pace, keeps what comes back and tries failures again."""

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest
import requests

from swish.archive import Archive, Pull, companion_files, read_content
from swish.collectors.fetcher import (
    Answer,
    Fetcher,
    Job,
    NoAnswerError,
    Request,
    Result,
    Retry,
    WebTransport,
)
from swish.common import CollectorsSettings, Settings
from tests.collectors.helpers import DAILY, HOSTS, SETTINGS, SavedResponses, clock
from tests.helpers import FakeClock, repo_paths

GAME = "0022600140"


def job(endpoint: str = "boxscoretraditionalv3", host: str = "stats.nba.com", **change: object) -> Job:
    pull = Pull(
        source="nba_stats",
        endpoint=endpoint,
        params={"GameID": GAME},
        season="2026-27",
        game_date=date(2026, 11, 9),
        game_id=GAME,
        label=f"BOS-at-PHI_{GAME}",
    )
    request = Request(host, f"https://{host}/stats/{endpoint}", {"GameID": GAME}, {"Referer": "x"})
    fields: dict[str, object] = {"pull": pull, "request": request, "check": lambda content: None}
    return Job(**(fields | change))  # type: ignore[arg-type]


def fetcher(home: Path, transport: SavedResponses, time: FakeClock) -> Fetcher:
    paths = repo_paths(home)
    return Fetcher(paths, SETTINGS, Archive(paths, time), transport, time)


def test_a_good_response_is_saved_as_it_arrived_with_the_facts_of_its_pull(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    transport.instead["boxscoretraditionalv3"] = [
        Answer(200, b'{"exactly": "these bytes" }', {"Content-Type": "application/json", "Set-Cookie": "id"})
    ]
    (outcome,) = fetcher(home, transport, time).run([job()])

    assert outcome.result is Result.SAVED and outcome.done and outcome.tries == 1
    companion = outcome.companion
    assert companion is not None
    assert read_content(repo_paths(home), companion) == b'{"exactly": "these bytes" }'
    assert companion.path.startswith(f"nba_stats/boxscoretraditionalv3/2026-27/2026-11-09/BOS-at-PHI_{GAME}_")
    assert (companion.game_id, companion.http_status, companion.fetched_at) == (GAME, 200, time.now())
    # Only the headers that say something about the content are kept.
    assert companion.headers == {"content-type": "application/json"}
    assert transport.requests[0].headers == {"Referer": "x"}


def test_requests_to_one_host_keep_its_pace_and_another_host_does_not_wait_for_it(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    jobs = [job("playbyplayv3"), job("gamerotation"), job("playbyplay", host="cdn.nba.com"), job()]
    outcomes = fetcher(home, transport, time).run(jobs)

    assert [outcome.result for outcome in outcomes] == [Result.SAVED] * 4
    # The first request to each host goes at once. The second and third to stats.nba.com each wait.
    assert len(time.slept) == 2 and all(1.0 <= wait <= 2.0 for wait in time.slept)


def test_a_response_that_fails_its_check_is_kept_apart_and_the_pull_is_not_done(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    (outcome,) = fetcher(home, transport, time).run(
        [job(check=lambda content: "the home team has no players")]
    )

    assert outcome.result is Result.REJECTED and not outcome.done
    assert outcome.detail == "the home team has no players"
    assert outcome.companion is not None
    assert outcome.companion.path.startswith("_rejected/nba_stats/boxscoretraditionalv3/2026-27/2026-11-09/")
    assert outcome.companion.rejected == "the home team has no players"
    # The host answered, so this is no mark against it.
    assert transport.asked() == ["boxscoretraditionalv3"]


def test_a_request_with_no_answer_is_tried_again_while_the_other_jobs_carry_on(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    transport.instead["playbyplayv3"] = [NoAnswerError("stats.nba.com gave no answer within 30 seconds")]
    retries: list[Retry] = []
    started = time.now()
    outcomes = fetcher(home, transport, time).run(
        [job("playbyplayv3"), job("gamerotation"), job()], on_retry=retries.append
    )

    assert transport.asked() == ["playbyplayv3", "gamerotation", "boxscoretraditionalv3", "playbyplayv3"]
    assert [outcome.job.pull.endpoint for outcome in outcomes] == [
        "gamerotation",
        "boxscoretraditionalv3",
        "playbyplayv3",
    ]
    assert all(outcome.result is Result.SAVED for outcome in outcomes)
    assert outcomes[-1].tries == 2
    assert [(retry.problem, retry.at) for retry in retries] == [
        ("stats.nba.com gave no answer within 30 seconds", started + timedelta(seconds=30))
    ]
    # The retry was not made early.
    assert time.now() >= started + timedelta(seconds=30)


def test_a_refusal_is_tried_again_after_each_of_the_hosts_waits_and_then_fails(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    transport.instead["playbyplayv3"] = [Answer(403, b"Access Denied")] * 4
    # With no stop rule, one job can use up all of its tries.
    never_stopped = HOSTS["stats.nba.com"].model_copy(update={"stop_after_failures": None})
    hosts = HOSTS | {"stats.nba.com": never_stopped}
    settings = Settings(collectors=CollectorsSettings(hosts=hosts, daily=DAILY))
    paths = repo_paths(home)
    runner = Fetcher(paths, settings, Archive(paths, time), transport, time)
    started = time.now()
    retries: list[Retry] = []
    (outcome,) = runner.run([job("playbyplayv3")], on_retry=retries.append)

    assert outcome.result is Result.FAILED and outcome.tries == 4
    assert outcome.detail == "stats.nba.com answered 403"
    assert [(retry.at - started).total_seconds() for retry in retries] == [30, 30 + 120, 30 + 120 + 600]
    assert time.slept == [30, 120, 600]
    # Nothing of a refusal is saved.
    assert list(companion_files(paths)) == []


def test_three_failures_in_a_row_stop_the_host_and_its_other_jobs_are_not_tried(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    for endpoint in ("playbyplayv3", "gamerotation", "boxscoretraditionalv3"):
        transport.instead[endpoint] = [Answer(403, b"Access Denied")]
    jobs = [
        job("playbyplayv3"),
        job("gamerotation"),
        job("boxscoretraditionalv3"),
        job("boxscorehustlev2"),
        job("playbyplay", host="cdn.nba.com"),
    ]
    runner = fetcher(home, transport, time)
    started = time.now()
    outcomes = {outcome.job.pull.endpoint: outcome for outcome in runner.run(jobs)}

    assert transport.asked("stats.nba.com") == ["playbyplayv3", "gamerotation", "boxscoretraditionalv3"]
    assert outcomes["boxscoretraditionalv3"].result is Result.FAILED
    assert {outcomes[name].result for name in ("playbyplayv3", "gamerotation", "boxscorehustlev2")} == {
        Result.STOPPED
    }
    # The other host carries on, and nothing sleeps through the stop.
    assert outcomes["playbyplay"].result is Result.SAVED
    assert time.now() - started < timedelta(seconds=30)
    # The stop runs for an hour from the third failure.
    assert runner.stopped() == {"stats.nba.com": time.now() + timedelta(seconds=3600)}

    # A later program finds the host stopped and asks it nothing.
    later = SavedResponses()
    (again,) = fetcher(home, later, time).run([job("boxscorehustlev2")])
    assert again.result is Result.STOPPED and later.requests == []

    # Once the stop is over, the host is called again.
    time.advance(3601)
    (after,) = fetcher(home, later, time).run([job("boxscorehustlev2")])
    assert after.result is Result.SAVED


def test_a_file_the_host_does_not_have_fails_at_once_and_is_no_mark_against_the_host(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    transport.instead["playbyplay"] = [Answer(404, b"")] * 5
    runner = fetcher(home, transport, time)
    outcomes = runner.run([job("playbyplay", host="cdn.nba.com") for _ in range(5)])

    assert all(outcome.result is Result.FAILED and outcome.tries == 1 for outcome in outcomes)
    assert outcomes[0].detail == "cdn.nba.com has no such file (404)"
    assert not runner.stopped()


def test_a_polled_page_that_has_not_changed_is_not_saved_again(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    runner = fetcher(home, transport, time)
    first, second = runner.run([job(only_if_changed=True), job(only_if_changed=True)])

    assert (first.result, second.result) == (Result.SAVED, Result.UNCHANGED)
    assert second.done and second.companion == first.companion
    assert len(list(companion_files(repo_paths(home)))) == 1


def test_a_job_can_file_its_response_by_what_the_response_says(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    undated = Pull(source="nba_live", endpoint="scheduleleaguev2")
    request = Request("cdn.nba.com", "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json")
    filed = Job(
        undated, request, lambda content: None, fill=lambda pull, content: replace(pull, season="2026-27")
    )
    (outcome,) = fetcher(home, transport, time).run([filed])

    assert outcome.companion is not None
    assert outcome.companion.path.startswith("nba_live/scheduleleaguev2/2026-27/2026-11-18/scheduleleaguev2_")


# The transport that really sends requests. No test lets it reach the network.


class _Response:
    status_code = 200
    content = b'{"ok": true}'
    headers: ClassVar[dict[str, str]] = {"Content-Type": "application/json"}


def test_the_web_transport_sends_what_the_request_says_and_returns_the_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[str, dict[str, Any]]] = []

    def get(self: requests.Session, url: str, **how: Any) -> _Response:
        sent.append((url, how))
        return _Response()

    monkeypatch.setattr(requests.Session, "get", get)
    request = Request("stats.nba.com", "https://stats.nba.com/stats/x", {"GameID": GAME}, {"Referer": "r"})
    answer = WebTransport().get(request, timeout=30)

    assert answer == Answer(200, b'{"ok": true}', {"Content-Type": "application/json"})
    assert sent == [
        (
            "https://stats.nba.com/stats/x",
            {"params": {"GameID": GAME}, "headers": {"Referer": "r"}, "timeout": 30},
        )
    ]


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (requests.ReadTimeout("slow"), "stats.nba.com gave no answer within 30 seconds"),
        (requests.ConnectionError("refused"), "the connection to stats.nba.com failed"),
        (
            requests.TooManyRedirects("https://stats.nba.com/stats/x?apiKey=abc"),
            "the request to stats.nba.com failed (TooManyRedirects)",
        ),
    ],
)
def test_the_web_transport_reports_no_answer_without_repeating_the_address(
    monkeypatch: pytest.MonkeyPatch, error: Exception, message: str
) -> None:
    def get(self: requests.Session, url: str, **how: Any) -> _Response:
        raise error

    monkeypatch.setattr(requests.Session, "get", get)
    with pytest.raises(NoAnswerError) as raised:
        WebTransport().get(Request("stats.nba.com", "https://stats.nba.com/stats/x"), timeout=30)
    assert str(raised.value) == message
