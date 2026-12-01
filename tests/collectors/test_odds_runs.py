"""Odds through a day: the key stays out of every file, credits are counted, and misses are bought back."""

import gzip
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr

from swish.archive import Archive, companion_files, read_companion
from swish.collectors import credits, daily, planner, plans, pull_log, queries, timed
from swish.collectors.daily import RunReport
from swish.collectors.fetcher import Answer, Fetcher, Job, Outcome, Request, Result
from swish.collectors.planner import Status
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import odds, schedule
from swish.collectors.timed import TimedReport
from swish.common import LocalSettings, OddsApiSettings, Settings
from swish.db import migrate, visit
from tests.collectors.helpers import (
    DAILY,
    ODDS,
    ODDS_HOST,
    SETTINGS,
    TIMED,
    SavedResponses,
    eastern,
    endpoint_of,
    odds_event_id,
    two_games_a_day,
)
from tests.helpers import FAKE_KEY, FakeClock, repo_paths

FRIDAY, SATURDAY = date(2026, 11, 13), date(2026, 11, 14)
# Both of Friday's games tip off at 7 PM Eastern, and the books have them start ten minutes later.
TIP = eastern(13, 19)
START = TIP + timedelta(minutes=10)
MINUTE = timedelta(minutes=1)


@pytest.fixture
def transport() -> SavedResponses:
    responses = SavedResponses()
    responses.schedule = two_games_a_day()
    return responses


def fetcher(home: Path, transport: SavedResponses, time: FakeClock, settings: Settings = SETTINGS) -> Fetcher:
    paths = repo_paths(home)
    transport.odds.clock = time
    return Fetcher(paths, settings, Archive(paths, time), transport, time)


def morning(
    home: Path, transport: SavedResponses, time: FakeClock, spend: bool = True, dry_run: bool = False
) -> RunReport:
    """The daily run, which fetches the schedule, writes the day's plan and buys back what was missed."""
    transport.requests.clear()
    return daily.run(
        repo_paths(home),
        DAILY,
        fetcher(home, transport, time),
        time,
        timed=TIMED,
        odds_rules=ODDS if spend else None,
        dry_run=dry_run,
    )


def run(home: Path, transport: SavedResponses, time: FakeClock, spend: bool = True) -> TimedReport:
    transport.requests.clear()
    return timed.run(
        repo_paths(home),
        DAILY,
        TIMED,
        fetcher(home, transport, time),
        time,
        odds_rules=ODDS if spend else None,
    )


def odds_asked(transport: SavedResponses) -> list[str]:
    return transport.asked(ODDS_HOST)


def odds_pulls(home: Path, day: date = FRIDAY) -> list[PlannedPull]:
    plan = plans.read_plan(repo_paths(home), day)
    assert plan is not None
    return [pull for pull in plan.pulls if pull.source == odds.SOURCE]


def assert_no_key_on_disk(home: Path) -> None:
    """No file swish wrote holds the key: not an archive file, a companion, a plan, a log or a state file."""
    looked = 0
    for file in home.rglob("*"):
        if file.is_file():
            content = file.read_bytes()
            if file.suffix == ".gz":
                content += gzip.decompress(content)
            assert FAKE_KEY.encode() not in content, file
            looked += 1
    assert looked > 10


# The key.


def test_the_key_goes_to_the_host_and_into_no_file(home: Path, transport: SavedResponses) -> None:
    time = FakeClock(eastern(13, 8, 50))
    morning(home, transport, time)
    time.time = eastern(13, 9)
    seen: list[tuple[PlannedPull, Outcome]] = []
    transport.requests.clear()
    timed.run(
        repo_paths(home),
        DAILY,
        TIMED,
        fetcher(home, transport, time),
        time,
        odds_rules=ODDS,
        report=lambda *each: seen.append(each),
    )

    (request,) = [each for each in transport.requests if each.host == ODDS_HOST]
    # The transport was handed the key, apart from the request's own parameters.
    assert request.secret_params["apiKey"].get_secret_value() == FAKE_KEY
    assert "apiKey" not in request.params and FAKE_KEY not in repr(request)
    (outcome,) = [outcome for pull, outcome in seen if pull.source == odds.SOURCE]
    assert outcome.result is Result.SAVED
    assert FAKE_KEY not in repr(outcome) and outcome.job.request.secret_params == {}

    # The companion says what was asked, with the credit counts and without the key.
    companion = outcome.companion
    assert companion is not None
    assert companion.url == "https://api.the-odds-api.com/v4/sports/basketball_nba/odds"
    assert companion.params["markets"] == "h2h,spreads,totals" and "apiKey" not in companion.params
    assert companion.path.startswith("odds_api/odds/2026-27/2026-11-13/odds_20261113T140000Z.json.gz")
    assert companion.headers == {
        "content-type": "application/json; charset=utf-8",
        "x-requests-remaining": "19997",
        "x-requests-used": "3",
        "x-requests-last": "3",
    }
    assert (companion.slot_at, companion.reason, companion.is_backfill) == (
        eastern(13, 9),
        "scheduled",
        False,
    )
    assert odds.read_credits(repo_paths(home)) == odds.Credits(19997, 3, companion.fetched_at)
    assert_no_key_on_disk(home)


def job(home: Path) -> tuple[PlannedPull, Job]:
    books = odds.catalog(repo_paths(home))
    games = [game for game in schedule.read(two_games_a_day()).games if game.day == FRIDAY]
    pull = odds.planned(FRIDAY, games, ODDS, books, "2026-27", {})[0]
    return pull, odds.job_for_pull(pull)


def with_key(key: str | None) -> Settings:
    local = LocalSettings(odds_api=OddsApiSettings(key=SecretStr(key) if key else None))
    return SETTINGS.model_copy(update={"local": local})


def test_without_a_key_nothing_is_sent_and_a_refused_key_is_not_tried_again(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 9))
    pull = odds.job_for_pull(job(home)[0])
    (outcome,) = fetcher(home, transport, time, with_key(None)).run([pull])
    assert outcome.result is Result.FAILED and transport.requests == []
    assert outcome.detail == (
        "settings/config.toml has no key under [odds_api], and api.the-odds-api.com wants one"
    )

    wrong = "-".join(["wrong"] * 6)
    (outcome,) = fetcher(home, transport, time, with_key(wrong)).run([pull])
    # The refusal's own code is passed on, and asking again wouldn't change it.
    assert (outcome.result, outcome.tries) == (Result.FAILED, 1)
    assert outcome.detail == "api.the-odds-api.com answered 401 (INVALID_KEY)"
    assert time.slept == [] and list(companion_files(repo_paths(home))) == []
    assert wrong not in repr(outcome)


def test_an_answer_that_repeats_the_key_is_not_kept(home: Path, transport: SavedResponses) -> None:
    time = FakeClock(eastern(13, 9))
    pull = odds.job_for_pull(job(home)[0])
    echo = f'[{{"message": "you sent {FAKE_KEY}"}}]'.encode()
    headers = {"X-Requests-Remaining": "5", "X-Requests-Used": "1", "X-Requests-Last": "1"}
    transport.instead["odds"] = [Answer(200, echo, headers), Answer(401, echo)]
    for _ in range(2):
        (outcome,) = fetcher(home, transport, time).run([pull])
        assert outcome.result is Result.FAILED
        assert outcome.detail == "api.the-odds-api.com's answer repeats the key, so nothing of it was kept"
    assert list(repo_paths(home).archive.rglob("*.json*")) == []


def test_a_broken_answer_is_tried_again_within_the_minute_and_one_without_credit_counts_is_turned_down(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 9))
    pull = odds.job_for_pull(job(home)[0])
    transport.instead["odds"] = [Answer(500, b"oops"), Answer(429, b'{"error_code": "EXCEEDED_FREQ_LIMIT"}')]
    (outcome,) = fetcher(home, transport, time).run([pull])
    assert (outcome.result, outcome.tries) == (Result.SAVED, 3)
    assert time.slept[:1] == [5] and time.now() < eastern(13, 9, 1)

    lines = transport.odds.get(transport.requests[-1], transport.schedule).content
    transport.instead["odds"] = [Answer(200, lines, {"Content-Type": "application/json"})]
    (outcome,) = fetcher(home, transport, time).run([pull])
    assert outcome.result is Result.REJECTED
    assert outcome.detail == "the response came without the x-requests-last header"
    assert outcome.companion is not None and outcome.companion.path.startswith("_rejected/odds_api/odds/")


# A game day.


def test_a_game_day_costs_what_its_plan_says_and_every_closing_snapshot_is_in_its_last_minute(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 6, 5))
    morning(home, transport, time)
    # In the morning the plan holds the grid and the pre-tip snapshot, and each game's first two props.
    assert Counter(pull.endpoint for pull in odds_pulls(home)) == {"odds": 41, "event_odds": 4}
    transport.requests.clear()
    ended: list[tuple[PlannedPull, Outcome]] = []
    paths = repo_paths(home)
    timed.watch(
        paths,
        DAILY,
        TIMED,
        fetcher(home, transport, time),
        time,
        odds_rules=ODDS,
        report=lambda *each: ended.append(each),
    )

    # Once the first response has listed the games, the snapshots before the books' start are planned.
    pulls = odds_pulls(home)
    assert Counter(pull.endpoint for pull in pulls) == {"odds": 43, "event_odds": 6}
    planned = sum(odds.cost(pull) for pull in pulls)
    assert planned == 43 * 3 + 6 * 17
    # Every call was made once, and the credits charged are the credits planned.
    assert Counter(transport.odds.calls) == {("odds", 3): 43, ("event_odds", 17): 6}
    assert transport.odds.used == planned
    found = credits.day_credits(paths, FRIDAY, DAILY, time.now())
    assert found is not None and (found.planned, found.charged) == (planned, planned)
    assert [(each.kind, each.calls, each.planned, each.charged) for each in found.kinds] == [
        ("game odds", 43, 129, 129),
        ("player props", 6, 102, 102),
    ]
    assert all(each.statuses == {Status.DONE: each.calls} for each in found.kinds)
    assert odds.read_credits(paths) == odds.Credits(
        20_000 - planned, planned, START - MINUTE + timedelta(seconds=2)
    )

    # Each game's closing lines and closing props were saved in the minute before the books' start.
    assert len(found.closings) == 2
    for closing in found.closings:
        assert closing.from_books and closing.starts_at == START
        assert closing.lines_at is not None and START - MINUTE <= closing.lines_at < START
        assert closing.props_at is not None and START - MINUTE <= closing.props_at < START
    # Props go out after the game-line call of their minute, one second apart.
    last = [
        (time, endpoint_of(request))
        for time, request in zip(_times(ended), _requests(transport), strict=True)
    ][-3:]
    assert [endpoint for _, endpoint in last] == ["odds", "event_odds", "event_odds"]
    assert [at - START + MINUTE for at, _ in last] == [
        timedelta(0),
        timedelta(seconds=1),
        timedelta(seconds=2),
    ]

    # Each response is filed under its day: game lines by their time, props by their game.
    saved = [read_companion(file) for file in companion_files(paths)]
    files = Counter(each.endpoint for each in saved if each.source == odds.SOURCE)
    assert files == {"odds": 43, "event_odds": 6}
    props = sorted(each.path for each in saved if each.endpoint == "event_odds")
    assert props[0].startswith("odds_api/event_odds/2026-27/2026-11-13/MIL-at-ORL_0022600035_20261113T2215")
    assert_no_key_on_disk(home)


def _times(ended: list[tuple[PlannedPull, Outcome]]) -> list[datetime]:
    return [
        outcome.companion.fetched_at
        for pull, outcome in ended
        if pull.source == odds.SOURCE and outcome.companion is not None
    ]


def _requests(transport: SavedResponses) -> list[Request]:
    return [request for request in transport.requests if request.host == ODDS_HOST]


def test_markets_no_book_has_posted_are_not_charged(home: Path, transport: SavedResponses) -> None:
    time = FakeClock(eastern(13, 17, 15))
    morning(home, transport, time)
    transport.odds.not_posted = {"player_double_double", "player_triple_double"}
    report = run(home, transport, time)

    assert odds_asked(transport) == ["odds", "event_odds", "event_odds"]
    assert report.charged == 3 + 15 + 15
    found = credits.day_credits(repo_paths(home), FRIDAY, DAILY, time.now())
    assert found is not None
    props = found.kinds[1]
    # The plan is the most the props can cost.
    assert (props.kind, props.statuses[Status.DONE], props.charged) == ("player props", 2, 30)
    assert props.planned == 4 * 17


# Spending only with leave, and holding back when credits are short.


def test_without_leave_to_spend_no_odds_are_planned_or_fetched(home: Path, transport: SavedResponses) -> None:
    time = FakeClock(eastern(13, 9))
    morning(home, transport, time, spend=False)
    report = run(home, transport, time, spend=False)
    assert odds_asked(transport) == [] and odds_pulls(home) == []
    assert report.unpaid == () and report.charged == 0

    # A run that may spend plans the day's snapshots and makes the one that is due.
    report = run(home, transport, time)
    assert odds_asked(transport) == ["odds"] and report.charged == 3
    assert len(odds_pulls(home)) == 45

    # After that a run without leave still fetches none of them, and doesn't wake for them either.
    time.time = eastern(13, 9, 15)
    report = run(home, transport, time, spend=False)
    assert odds_asked(transport) == []
    assert [pull.slot_at for pull in report.unpaid] == [eastern(13, 9, 15)]
    assert all(pull.source != odds.SOURCE for pull in report.due)
    assert report.next_at is not None and report.next_at > time.now()
    assert transport.odds.used == 3


def test_while_credits_are_short_only_the_labeled_snapshots_and_the_props_are_pulled(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 9))
    morning(home, transport, time)
    transport.odds.remaining = ODDS.reserve_credits - 100
    # Nothing here knows how many credits are left until a response says, so the first call is made.
    report = run(home, transport, time)
    assert odds_asked(transport) == ["odds"] and report.held == ()

    time.time = eastern(13, 9, 15)
    report = run(home, transport, time)
    assert odds_asked(transport) == []
    assert [pull.slot_at for pull in report.held] == [eastern(13, 9, 15)]
    assert report.credits is not None and report.credits.remaining == ODDS.reserve_credits - 103
    # A held pull is not waited on.
    assert report.next_at is not None and report.next_at > time.now()

    # The morning and afternoon cutoffs, and the snapshots 15 minutes later that the runs are priced
    # against, still go out. So do the afternoon props, with the second.
    for at in (eastern(13, 10), eastern(13, 10, 15), eastern(13, 17)):
        time.time = at
        assert run(home, transport, time).held == () and odds_asked(transport) == ["odds"]
    time.time = eastern(13, 17, 15)
    report = run(home, transport, time)
    assert odds_asked(transport) == ["odds", "event_odds", "event_odds"]
    held = planner.standings(repo_paths(home), report.plan, DAILY, time.now())
    missed = [pull for pull in odds_pulls(home) if held[pull.key].status is Status.MISSED]
    assert missed and not any(pull.labeled for pull in missed)


# Props need the game's ID.


def test_props_are_asked_only_for_a_game_the_books_list(home: Path, transport: SavedResponses) -> None:
    time = FakeClock(eastern(13, 17, 15))
    morning(home, transport, time)
    unlisted, other = "0022600034", "0022600035"
    transport.odds.unlisted = {unlisted}
    report = run(home, transport, time)

    assert odds_asked(transport) == ["odds", "event_odds"]
    assert [pull.game_id for pull in report.unlisted] == [unlisted]
    assert odds_event_id(other) in transport.requests[-1].url
    time.time = eastern(13, 17, 31)
    after = planner.standings(repo_paths(home), report.plan, DAILY, time.now())
    afternoon = {pull.game_id: after[pull.key] for pull in report.unlisted + report.due if pull.game_id}
    assert afternoon[unlisted].status is Status.UNAVAILABLE
    assert afternoon[unlisted].last_error == "The Odds API's game lines don't list this game"
    assert afternoon[other].status is Status.DONE


def test_props_wait_for_a_game_line_response_when_none_is_saved_yet(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 17, 15))
    morning(home, transport, time)
    transport.instead["odds"] = [Answer(503, b"")] * 4
    report = run(home, transport, time)
    # The game-line call used up its tries, so no game has an ID yet and no prop call can be made.
    assert odds_asked(transport) == ["odds"] * 4 and report.unlisted == ()
    assert report.ended[-1][1].detail == "api.the-odds-api.com answered 503"
    assert report.next_at is not None and report.next_at <= time.now() + timedelta(seconds=30)

    time.time = eastern(13, 17, 17)
    report = run(home, transport, time)
    assert odds_asked(transport) == ["odds", "event_odds", "event_odds"]
    assert all(outcome.result is Result.SAVED for _, outcome in report.ended if _.source == odds.SOURCE)


# Buying back.


def a_day_that_missed_most(home: Path, transport: SavedResponses) -> FakeClock:
    """Friday, with the laptop awake for the first two snapshots and asleep from then on."""
    time = FakeClock(eastern(13, 8, 59))
    morning(home, transport, time)
    for at in (eastern(13, 9), eastern(13, 9, 15)):
        time.time = at
        run(home, transport, time)
    time.time = eastern(14, 6, 5)
    return time


def test_missed_labeled_snapshots_are_bought_back_the_next_morning(
    home: Path, transport: SavedResponses
) -> None:
    time = a_day_that_missed_most(home, transport)
    spent = transport.odds.used
    assert spent == 6
    dry = morning(home, transport, time, dry_run=True)
    to_buy = [pull for pull in dry.days[0].to_fetch if pull.reason == "buy_back"]
    assert len(to_buy) == 6 and odds_asked(transport) == []

    report = morning(home, transport, time)
    bought = [request.params["date"] for request in transport.requests if request.host == ODDS_HOST]
    # The morning and afternoon cutoffs, the snapshots 15 minutes later that those runs are priced
    # against, the pre-tip snapshot, and the closing one a minute before the books' start.
    assert bought == [
        "2026-11-13T15:00:00Z",
        "2026-11-13T15:15:00Z",
        "2026-11-13T22:00:00Z",
        "2026-11-13T22:15:00Z",
        "2026-11-13T23:45:00Z",
        "2026-11-14T00:09:00Z",
    ]
    assert odds_asked(transport) == ["historical_odds"] * 6
    assert report.charged == 180 and transport.odds.used == spent + 180
    paths = repo_paths(home)
    saved = [read_companion(file) for file in companion_files(paths)]
    back = [each for each in saved if each.endpoint == "historical_odds"]
    assert len(back) == 6
    assert all(each.is_backfill and each.reason == "buy_back" and each.game_date == FRIDAY for each in back)
    assert back[0].path.startswith("odds_api/historical_odds/2026-27/2026-11-13/historical_odds_20261114T")
    assert back[0].slot_at == eastern(13, 10) and back[0].headers["x-requests-last"] == "30"

    # The day is finished with: its props and the snapshots in between are missed and stay so.
    found = credits.day_credits(paths, FRIDAY, DAILY, time.now())
    assert found is not None
    assert [(each.kind, each.calls, each.charged) for each in found.kinds] == [
        ("game odds", 43, 6),
        ("player props", 6, 0),
        ("odds buy-backs", 6, 180),
    ]
    assert found.kinds[0].statuses == {Status.DONE: 2, Status.MISSED: 41}
    assert found.kinds[1].statuses == {Status.MISSED: 6}
    assert FRIDAY in report.complete

    # A second run buys nothing more.
    time.advance(600)
    assert morning(home, transport, time).charged == 0 and odds_asked(transport) == []
    assert_no_key_on_disk(home)


def test_nothing_is_bought_back_without_leave_or_for_a_day_that_had_no_odds(
    home: Path, transport: SavedResponses
) -> None:
    time = a_day_that_missed_most(home, transport)
    report = morning(home, transport, time, spend=False)
    assert odds_asked(transport) == [] and report.charged == 0
    assert all(pull.reason != "buy_back" for pull in odds_pulls(home))
    # Saturday was planned without odds. A day later, neither day is bought: Friday is too long ago, and
    # nobody meant to pay for Saturday.
    assert odds_pulls(home, SATURDAY) == []
    time.time = eastern(15, 6, 5)
    report = morning(home, transport, time)
    assert "historical_odds" not in odds_asked(transport) and report.charged == 0
    assert odds_pulls(home, SATURDAY) == []
    assert all(pull.reason != "buy_back" for pull in odds_pulls(home))


def test_a_buy_back_that_fails_is_tried_again_by_the_next_run(home: Path, transport: SavedResponses) -> None:
    time = a_day_that_missed_most(home, transport)
    left, transport.odds.remaining = transport.odds.remaining, 0
    report = morning(home, transport, time)
    failed = [outcome for outcome in report.outcomes if outcome.job.pull.reason == "buy_back"]
    assert len(failed) == 6 and report.charged == 0
    assert {outcome.detail for outcome in failed} == {
        "api.the-odds-api.com answered 401 (OUT_OF_USAGE_CREDITS)"
    }
    assert {outcome.tries for outcome in failed} == {1}

    transport.odds.remaining = left
    time.advance(3600)
    assert morning(home, transport, time).charged == 180


def test_the_pull_log_holds_what_each_odds_pull_was_charged(home: Path, transport: SavedResponses) -> None:
    paths = repo_paths(home)
    migrate(paths)
    time = FakeClock(eastern(13, 17, 15))
    morning(home, transport, time)
    run(home, transport, time)
    pull_log.load(paths, DAILY, time.now())
    with visit(paths) as db:
        rows = db.execute(queries.PULLS).fetchall()
    charged = Counter((row[2], row[-1]) for row in rows if row[1] == odds.SOURCE and row[8] == "done")
    assert charged == {("odds", 3): 1, ("event_odds", 17): 2}
    # A pull from a source that doesn't charge has none.
    assert {row[-1] for row in rows if row[1] != odds.SOURCE} == {None}


def test_a_day_that_is_otherwise_complete_still_has_its_missed_snapshots_bought_back(
    home: Path, transport: SavedResponses
) -> None:
    time = a_day_that_missed_most(home, transport)
    # A run without leave catches up everything else Friday owed, so Friday is complete.
    report = morning(home, transport, time, spend=False)
    assert FRIDAY in report.complete
    time.advance(900)
    report = morning(home, transport, time, spend=False)
    assert report.first_day == SATURDAY and [work.day for work in report.days] == [SATURDAY]

    # A run that may spend looks at yesterday again all the same.
    report = morning(home, transport, time)
    assert [work.day for work in report.days] == [FRIDAY, SATURDAY]
    assert odds_asked(transport) == ["historical_odds"] * 6 and report.charged == 180
    assert FRIDAY in report.complete


def test_an_answer_that_was_turned_down_is_charged_once_and_never_bought_back(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 9, 58))
    morning(home, transport, time)
    time.time = eastern(13, 10)
    # The 10:00 AM snapshot is labeled. The Odds API answers it with something that is not a list.
    headers = {"X-Requests-Remaining": "19997", "X-Requests-Used": "3", "X-Requests-Last": "3"}
    transport.instead["odds"] = [Answer(200, b'{"message": "try later"}', headers)]
    report = run(home, transport, time)
    ((_, outcome),) = [each for each in report.ended if each[0].source == odds.SOURCE]
    assert outcome.result is Result.REJECTED and outcome.detail == "it is not a list of games"

    # It is not asked for again while its five minutes last,
    for minutes in (1, 2, 4):
        time.time = eastern(13, 10, minutes)
        run(home, transport, time)
        assert odds_asked(transport) == []
    # and the next morning it is not bought back: the answer is kept, and a second would be charged too.
    time.time = eastern(14, 6, 5)
    next_day = morning(home, transport, time)
    bought = [request.params["date"] for request in transport.requests if request.host == ODDS_HOST]
    assert "2026-11-13T15:00:00Z" not in bought and len(bought) == 5
    where = planner.standings(repo_paths(home), next_day.days[0].plan, DAILY, time.now())
    turned_down = next(pull for pull in odds_pulls(home) if pull.slot_at == eastern(13, 10) and pull.timed)
    assert where[turned_down.key].status is Status.UNAVAILABLE
    assert where[turned_down.key].credits == 3
