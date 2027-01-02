"""The fetcher carries out pulls at each host's pace, keeps what comes back and tries failures again."""

import json
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest
import requests
from pydantic import SecretStr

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
from tests.collectors.helpers import (
    DAILY,
    GAPS,
    HOSTS,
    ODDS,
    REFERENCE,
    SETTINGS,
    TIMED,
    SavedResponses,
    clock,
)
from tests.helpers import FAKE_KEY, FakeClock, repo_paths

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
    settings = Settings(
        collectors=CollectorsSettings(
            hosts=hosts, daily=DAILY, timed=TIMED, reference=REFERENCE, gaps=GAPS, odds=ODDS
        )
    )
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
    how = {"params": {"GameID": GAME}, "headers": {"Referer": "r"}, "timeout": 30}
    assert sent == [("https://stats.nba.com/stats/x", how | {"allow_redirects": True})]

    # A plain file whose host answers a missing one with a redirect: the redirect is the answer.
    WebTransport().get(replace(request, follow_redirects=False), timeout=30)
    assert sent[-1][1]["allow_redirects"] is False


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


# What the pulls made at a set minute need.


def test_a_job_names_the_statuses_with_which_its_host_says_it_has_no_such_file(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    transport.instead["boxscoretraditionalv3"] = [Answer(403, b"")] * 4
    runner = fetcher(home, transport, time)
    outcomes = runner.run([job(absent_statuses=frozenset({403, 404})) for _ in range(4)])

    # A 403 that means "not there" is an answer: one try, no wait, and no mark against the host.
    assert all(outcome.result is Result.FAILED and outcome.absent for outcome in outcomes)
    assert all(outcome.tries == 1 for outcome in outcomes)
    assert outcomes[0].detail == "stats.nba.com has no such file (403)"
    assert not runner.stopped() and 30 not in time.slept

    # For any other job a 403 is a refusal, tried again and counted against the host.
    transport.instead["boxscoretraditionalv3"] = [Answer(403, b"")]
    (refused,) = runner.run([job()])
    assert refused.result is Result.SAVED and refused.tries == 2 and not refused.absent
    assert 30 in time.slept


def test_a_job_that_must_not_wait_is_tried_once(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    transport.instead["boxscoretraditionalv3"] = [Answer(503, b""), NoAnswerError("timed out")]
    runner = fetcher(home, transport, time)
    first, second = runner.run([job(retry=False), job(retry=False)])

    assert (first.result, first.tries, first.absent) == (Result.FAILED, 1, False)
    assert first.detail == "stats.nba.com answered 503"
    assert (second.result, second.tries) == (Result.FAILED, 1)
    # Nothing waited for a retry. Only the host's own gap between two requests was slept.
    assert all(pause <= 2.0 for pause in time.slept)
    assert len(transport.requests) == 2


def test_the_fetcher_says_when_a_host_can_next_be_asked(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    runner = fetcher(home, transport, time)
    assert runner.ready_at("official.nba.com") is None

    page = job("referee_assignments", host="official.nba.com", retry=False)
    asked = time.now()
    (outcome,) = runner.run([page])
    assert outcome.result is Result.SAVED
    # The referee page's host is asked once in ten minutes.
    assert runner.ready_at("official.nba.com") == asked + timedelta(minutes=10)
    time.advance(600)
    assert runner.ready_at("official.nba.com") is None


def test_a_fetcher_that_is_used_all_day_asks_a_host_again_once_its_stop_is_over(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    transport.instead["playbyplayv3"] = [Answer(500, b"")] * 3
    fetch = fetcher(home, transport, time)
    once = job("playbyplayv3", retry=False)
    for _ in range(3):
        (outcome,) = fetch.run([once])
        assert outcome.result is Result.FAILED
    until = fetch.stopped()["stats.nba.com"]
    (outcome,) = fetch.run([once])
    assert outcome.result is Result.STOPPED

    time.time = until - timedelta(seconds=1)
    assert fetch.run([once])[0].result is Result.STOPPED
    assert set(fetch.stopped()) == {"stats.nba.com"}
    time.time = until
    # A stop that is over isn't told of any more, though nothing has asked the host since.
    assert fetch.stopped() == {}
    transport.for_game["playbyplayv3", GAME] = b"{}"
    assert fetch.run([once])[0].result is Result.SAVED and fetch.stopped() == {}


def test_answers_that_repeat_the_key_stop_the_host_like_any_other_failure(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    keyed = replace(job().request, key_from="odds_api", key_param="apiKey")
    transport.instead["boxscoretraditionalv3"] = [Answer(200, FAKE_KEY.encode())] * 3
    fetch = fetcher(home, transport, time)
    outcomes = fetch.run([job(request=keyed)] * 4)
    assert [outcome.result for outcome in outcomes] == [Result.FAILED] * 3 + [Result.STOPPED]
    assert len(transport.requests) == 3 and set(fetch.stopped()) == {"stats.nba.com"}


@pytest.mark.parametrize(
    "said",
    [
        "{key}",
        "{capitals}",
        "https://elsewhere.example/?apiKey={percent}&x=1",
        "https%3A%2F%2Felsewhere.example%2F%3FapiKey%3D{percent}",
    ],
)
def test_a_key_is_found_in_an_answer_however_it_is_written(home: Path, said: str) -> None:
    percent = "".join(f"%{ord(letter):02x}" for letter in FAKE_KEY)
    body = said.format(key=FAKE_KEY, capitals=FAKE_KEY.upper(), percent=percent)
    keyed = replace(job().request, key_from="odds_api", key_param="apiKey")
    transport, time = SavedResponses(), clock()
    transport.instead["boxscoretraditionalv3"] = [
        Answer(200, body.encode()),
        Answer(200, b"{}", {"ETag": body}),
        Answer(200, b'{"apiKey": "another, 100% %zz"}'),
    ]
    outcomes = fetcher(home, transport, time).run([job(request=keyed)] * 3)
    assert [outcome.result for outcome in outcomes] == [Result.FAILED, Result.FAILED, Result.SAVED]


def test_a_request_with_a_key_never_follows_a_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    followed: list[bool] = []

    def get(self: requests.Session, url: str, **how: Any) -> _Response:
        followed.append(how["allow_redirects"])
        return _Response()

    monkeypatch.setattr(requests.Session, "get", get)
    request = Request("api.the-odds-api.com", "https://api.the-odds-api.com/v4/x")
    WebTransport().get(request, timeout=20)
    WebTransport().get(replace(request, secret_params={"apiKey": SecretStr(FAKE_KEY)}), timeout=20)
    assert followed == [True, False]


def test_an_answer_the_check_cant_even_read_is_turned_down_and_the_next_job_goes_on(home: Path) -> None:
    def check(content: bytes) -> str | None:
        return str(json.loads(content)["games"]["rows"])

    transport, time = SavedResponses(), clock()
    transport.instead["boxscoretraditionalv3"] = [Answer(200, b'{"games": null}')]
    first, second = fetcher(home, transport, time).run([job(check=check), job("gamerotation")])
    assert (first.result, first.detail) == (Result.REJECTED, "its check could not read it (TypeError)")
    assert second.result is Result.SAVED


def test_a_program_with_a_gap_of_its_own_waits_after_its_own_requests_only(home: Path) -> None:
    transport, time, paths = SavedResponses(), clock(), repo_paths(home)
    slow = Fetcher(paths, SETTINGS, Archive(paths, time), transport, time, {"stats.nba.com": (60.0, 60.0)})
    other = fetcher(home, transport, time)
    began = time.now()
    slow.run([job()])
    time.advance(30)
    # The other program keeps to the host's own pace, which has passed.
    other.run([job("gamerotation")])
    assert time.now() == began + timedelta(seconds=30)
    # This one's minute runs from its own request, not from the other's.
    slow.run([job("playbyplayv3")])
    assert time.now() == began + timedelta(seconds=60)
    # It still gives the host its own gap after another program's request.
    time.advance(60)
    other.run([job("gamerotation")])
    asked = time.now()
    slow.run([job()])
    assert timedelta(seconds=1) <= time.now() - asked <= timedelta(seconds=2)
