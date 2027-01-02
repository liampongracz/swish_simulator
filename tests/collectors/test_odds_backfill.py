"""The odds backfill: a past day gets a live day's snapshots, nothing is bought twice, and credits are
counted."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.archive import Archive, Companion, companion_files, read_companion, read_content, saved_on
from swish.cli import app
from swish.collectors import cli, odds_backfill, planner
from swish.collectors.fetcher import Answer, Fetcher, Request
from swish.collectors.odds_backfill import DayBought, Ended, Report, Where
from swish.collectors.sources import odds, schedule
from swish.common import OddsSettings, SwishError
from swish.common.settings import load_settings
from tests.collectors.helpers import (
    DAILY,
    ODDS,
    ODDS_HOST,
    SETTINGS,
    TIMED,
    SavedResponses,
    a_deploy_holds,
    another_backfill,
    eastern,
    endpoint_of,
    odds_event_id,
    two_games_a_day,
)
from tests.collectors.test_odds_runs import assert_no_key_on_disk
from tests.helpers import FAKE_KEY, FakeClock, repo_paths

THURSDAY, FRIDAY, SATURDAY = date(2026, 11, 12), date(2026, 11, 13), date(2026, 11, 14)
# Both of Friday's games tip off at 7 PM Eastern, and the books have them start ten minutes later.
TIP = eastern(13, 19)
START = TIP + timedelta(minutes=10)
# The grid from 9:00 AM to the 7:00 PM tip, which holds the pre-tip snapshot, and the closing one.
GRID, FRIDAY_LINES = 41, 42
LINES, CLOSING, DAYTIME, ALTERNATE, MORNING = (1, 2, 3, 4, 5)


@pytest.fixture
def transport() -> SavedResponses:
    responses = SavedResponses()
    responses.schedule = two_games_a_day()
    return responses


@pytest.fixture
def time() -> FakeClock:
    """The week after the saved schedule's games, so each of its days is over."""
    return FakeClock(eastern(20, 12))


def fetcher(home: Path, transport: SavedResponses, time: FakeClock) -> Fetcher:
    paths = repo_paths(home)
    transport.odds.clock = time
    return Fetcher(paths, SETTINGS, Archive(paths, time), transport, time)


def buy(
    home: Path,
    transport: SavedResponses,
    time: FakeClock,
    *numbers: int,
    first: date = FRIDAY,
    last: date = FRIDAY,
    rules: OddsSettings = ODDS,
    dry_run: bool = False,
) -> Report:
    """Run the backfill for some steps and dates of the saved season. The requests it makes are the
    transport's only ones afterwards."""
    paths = repo_paths(home)
    fetch = fetcher(home, transport, time)
    if schedule.load(paths, "2026-27") is None:
        assert fetch.run([schedule.job(paths)])[0].done
    transport.requests.clear()
    loaded = schedule.load(paths, "2026-27")
    assert loaded is not None
    steps = [step for step in odds_backfill.steps_of(rules) if not numbers or step.number in numbers]
    return odds_backfill.run(
        paths, rules, DAILY, fetch, time, [loaded], steps=steps, first=first, last=last, dry_run=dry_run
    )


def asked(transport: SavedResponses, endpoint: str) -> list[Request]:
    return [request for request in transport.requests if endpoint_of(request) == endpoint]


def stamp(when: datetime | None) -> str:
    assert when is not None
    return f"{when.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"


def saved(home: Path, endpoint: str, day: date = FRIDAY) -> list[Companion]:
    return saved_on(repo_paths(home), odds.SOURCE, endpoint, "2026-27", day)


def friday_games(home: Path) -> list[str]:
    loaded = schedule.load(repo_paths(home), "2026-27")
    assert loaded is not None
    return [game.game_id for game in loaded.games if game.day == FRIDAY]


def credit_headers(last: int, remaining: int = 19_000) -> dict[str, str]:
    return {
        "X-Requests-Remaining": str(remaining),
        "X-Requests-Used": str(20_000 - remaining),
        "X-Requests-Last": str(last),
    }


# Game lines.


def test_a_past_day_is_priced_before_any_of_it_is_bought(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    report = buy(home, transport, time, dry_run=True)
    assert transport.requests == [] and not report.bought
    by_step = {step: [work for work in report.survey if work.step.number == step] for step in range(1, 6)}
    assert all(len(works) == 1 and works[0].day == FRIDAY for works in by_step.values())

    lines = by_step[LINES][0].asks
    assert len(lines) == FRIDAY_LINES
    assert {ask.pull.endpoint for ask in lines} == {"historical_odds"}
    assert all(ask.cost == 30 and ask.where is Where.TO_BUY for ask in lines)
    # Two games, and a call for each at each snapshot a step names. Each market costs 10 credits.
    assert [ask.cost for ask in by_step[CLOSING][0].asks] == [170, 170]
    assert [ask.cost for ask in by_step[DAYTIME][0].asks] == [170] * 4
    assert [ask.cost for ask in by_step[ALTERNATE][0].asks] == [110, 110]
    assert [ask.cost for ask in by_step[MORNING][0].asks] == [170, 170]
    where, to_buy, planned, charged = odds_backfill.totals(report.survey)
    assert where == {Where.TO_BUY: FRIDAY_LINES + 10}
    assert (to_buy, planned, charged) == (FRIDAY_LINES * 30 + 6 * 170 + 2 * 110 + 2 * 170, 0, 0)


def test_a_past_day_gets_the_snapshots_a_live_day_gets(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    report = buy(home, transport, time, LINES)
    assert report.ended is None
    [bought] = report.bought
    assert bought.results == {Where.SAVED: FRIDAY_LINES}
    assert bought.charged == bought.planned == report.charged == FRIDAY_LINES * 30

    requests = asked(transport, "historical_odds")
    assert len(requests) == len(transport.requests) == FRIDAY_LINES
    dates = [request.params["date"] for request in requests]
    grid = [stamp(eastern(13, 9) + timedelta(minutes=15 * step)) for step in range(GRID)]
    # The closing snapshot is a minute before the start the books gave, which the grid's snapshots say.
    assert dates == [*grid, stamp(START - timedelta(minutes=1))]
    assert stamp(TIP - timedelta(minutes=15)) in grid
    assert all(request.params["markets"] == "h2h,spreads,totals" for request in requests)

    files = saved(home, "historical_odds")
    assert len(files) == FRIDAY_LINES
    for file in files:
        assert (file.season, file.game_date, file.reason) == ("2026-27", FRIDAY, "backfill")
        assert file.is_backfill and file.pull_id is None and file.game_id is None
        assert file.params["date"] == stamp(file.slot_at) and file.headers["x-requests-last"] == "30"
    assert sorted(stamp(file.slot_at) for file in files if file.slot_at) == sorted(dates)
    assert odds.read_credits(repo_paths(home)).remaining == 20_000 - FRIDAY_LINES * 30  # type: ignore[union-attr]
    assert_no_key_on_disk(home)


def test_a_start_the_books_moved_during_the_day_is_the_one_the_closing_snapshot_is_planned_around(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    buy(home, transport, time, dry_run=True)
    first, _ = friday_games(home)
    # As on 2026-03-14 for DEN at LAL: until 1:40 PM the books had the game two hours early, at
    # 5:10 PM, and from then on at 7:10 PM, ten minutes after the NBA's tip like the other game.
    transport.odds.listed_wrong = {first: (eastern(13, 13, 40), -timedelta(hours=2))}

    report = buy(home, transport, time, LINES, CLOSING)
    lines, props = report.bought
    assert lines.results == {Where.SAVED: FRIDAY_LINES} and props.results == {Where.SAVED: 2}
    # One closing snapshot for both games, a minute before 7:10 PM, and none before 5:10 PM.
    closing = stamp(START - timedelta(minutes=1))
    dates = [request.params["date"] for request in asked(transport, "historical_odds")]
    assert dates[-1] == closing and stamp(START - timedelta(hours=2, minutes=1)) not in dates
    assert {request.params["date"] for request in asked(transport, "historical_event_odds")} == {closing}

    # The listings come from the whole day, so a run started part way through it agrees.
    after = buy(home, transport, time, LINES, CLOSING, dry_run=True)
    assert odds_backfill.totals(after.survey)[0] == {Where.SAVED: FRIDAY_LINES + 2}


def test_what_the_archive_holds_is_never_bought_again(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    # The Odds API is down. The run ends once a call has failed every try, with nothing bought, and
    # each failure is followed by a pause, so few calls were made by then.
    transport.instead["historical_odds"] = [Answer(500, b"")] * 100
    report = buy(home, transport, time, LINES)
    assert (report.ended, report.problem) == (Ended.FAILED, f"{ODDS_HOST} answered 500")
    assert report.ended_at is not None and report.ended_at.day == FRIDAY
    assert 4 <= len(transport.requests) <= 20 and saved(home, "historical_odds") == []
    assert time.slept.count(5.0) >= 3
    transport.instead.clear()

    assert buy(home, transport, time, LINES).bought[0].results == {Where.SAVED: FRIDAY_LINES}
    again = buy(home, transport, time, LINES)
    assert transport.requests == [] and again.bought == [] and again.ended is None
    assert odds_backfill.totals(again.survey)[0] == {Where.SAVED: FRIDAY_LINES}

    # Three files are lost, as when a run is stopped part way. Only those are bought.
    paths = repo_paths(home)
    lost = saved(home, "historical_odds")[5:8]
    for companion in lost:
        (paths.archive / companion.path).unlink()
    mended = buy(home, transport, time, LINES)
    assert mended.bought[0].results == {Where.SAVED: 3}
    assert sorted(request.params["date"] for request in transport.requests) == sorted(
        stamp(companion.slot_at) for companion in lost if companion.slot_at
    )


def test_a_game_the_books_never_listed_has_no_closing_line_and_no_props(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    buy(home, transport, time, dry_run=True)
    first, second = friday_games(home)
    transport.odds.unlisted = {first, second}
    report = buy(home, transport, time, LINES, CLOSING)
    # Priced, the day had a closing snapshot and props. Bought, it has neither, because no game was ever
    # listed, and the props step finds nothing to buy.
    (lines,) = report.bought
    assert lines.results == {Where.SAVED: GRID} and lines.work.unlisted == 2
    assert report.ended is None and report.waiting == []
    assert asked(transport, "historical_event_odds") == []

    after = buy(home, transport, time, LINES, CLOSING, dry_run=True)
    assert odds_backfill.totals(after.survey)[0] == {Where.SAVED: GRID}


# Props.


def test_props_are_bought_one_game_at_a_time_once_the_days_game_lines_are_in(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    early = buy(home, transport, time, CLOSING)
    assert transport.requests == [] and early.bought == [] and early.charged == 0
    assert [work.day for work in early.waiting] == [FRIDAY] and early.waiting[0].needs_lines
    # The price of such a day is shown, with the word that it can't be bought yet.
    priced = buy(home, transport, time, LINES, CLOSING, dry_run=True).survey
    assert [(work.needs_lines, len(work.to_buy)) for work in priced] == [(False, FRIDAY_LINES), (True, 2)]

    transport.odds.not_posted = {"player_triple_double", "player_blocks_alternate"}
    report = buy(home, transport, time, LINES, CLOSING, DAYTIME, ALTERNATE)
    assert report.ended is None and [each.work.step.number for each in report.bought] == [1, 2, 3, 4]
    closing, daytime, alternate = report.bought[1:]
    # A market no book had posted costs nothing, so a step is charged less than it could have cost.
    assert (closing.results, closing.planned, closing.charged) == ({Where.SAVED: 2}, 340, 320)
    assert (daytime.results, daytime.planned, daytime.charged) == ({Where.SAVED: 4}, 680, 640)
    assert (alternate.results, alternate.planned, alternate.charged) == ({Where.SAVED: 2}, 220, 200)

    requests = asked(transport, "historical_event_odds")
    events = {odds_event_id(game_id) for game_id in friday_games(home)}
    assert len(requests) == 8 and {request.url.rsplit("/", 2)[-2] for request in requests} == events
    assert all("/historical/sports/basketball_nba/events/" in request.url for request in requests)
    standard, extra = odds.catalog(repo_paths(home)).groups["props_standard"], "player_points_alternate"
    at = {
        (request.params["date"], extra in request.params["markets"])
        for request in requests
        if extra in request.params["markets"] or request.params["markets"] == ",".join(standard)
    }
    assert at == {
        (stamp(START - timedelta(minutes=1)), False),
        # The afternoon props, bought when the afternoon run is priced, as live.
        (stamp(eastern(13, 17, 15)), False),
        (stamp(TIP - timedelta(minutes=15)), False),
        (stamp(START - timedelta(minutes=1)), True),
    }

    files = saved(home, "historical_event_odds")
    assert len(files) == 8 and {file.game_id for file in files} == set(friday_games(home))
    for file in files:
        assert file.is_backfill and file.reason == "backfill" and file.label is not None
        assert file.path.startswith(f"odds_api/historical_event_odds/2026-27/2026-11-13/{file.label}_")
        whole = json.loads(read_content(repo_paths(home), file))
        assert whole["data"]["id"] in events and whole["timestamp"] <= file.params["date"]

    assert buy(home, transport, time, CLOSING, DAYTIME, ALTERNATE).bought == [] and transport.requests == []
    after = buy(home, transport, time, dry_run=True)
    where, to_buy, planned, charged = odds_backfill.totals(after.survey)
    assert where == {Where.SAVED: FRIDAY_LINES + 8, Where.TO_BUY: 2}
    assert (to_buy, planned, charged) == (340, FRIDAY_LINES * 30 + 1240, FRIDAY_LINES * 30 + 1160)
    assert_no_key_on_disk(home)


def test_an_ask_the_odds_api_has_nothing_for_is_written_down_and_not_asked_again(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    buy(home, transport, time, LINES)
    gone = Answer(404, json.dumps({"message": "Event not found.", "error_code": "EVENT_NOT_FOUND"}).encode())
    transport.instead["historical_event_odds"] = [gone]
    report = buy(home, transport, time, CLOSING)
    assert report.ended is None
    assert report.bought[0].results == {Where.NOT_THERE: 1, Where.SAVED: 1} and report.charged == 170
    log = repo_paths(home).odds_backfill_log.read_text().splitlines()
    assert len(log) == 1 and json.loads(log[0])["endpoint"] == "historical_event_odds"

    again = buy(home, transport, time, CLOSING)
    assert transport.requests == [] and again.bought == []
    assert odds_backfill.totals(again.survey)[0] == {Where.NOT_THERE: 1, Where.SAVED: 1}


# Answers that fail their check.


def test_an_answer_that_fails_its_check_is_charged_once_and_not_asked_for_again(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    no_snapshot = Answer(200, b'{"data": []}', credit_headers(30))
    transport.instead["historical_odds"] = [no_snapshot]
    report = buy(home, transport, time, LINES)
    [bought] = report.bought
    assert report.ended is None
    assert bought.results == {Where.TURNED_DOWN: 1, Where.SAVED: FRIDAY_LINES - 1}
    assert bought.charged == FRIDAY_LINES * 30
    [kept] = saved_on(repo_paths(home), odds.SOURCE, "historical_odds", "2026-27", FRIDAY, rejected=True)
    assert kept.rejected == "it doesn't say which snapshot it is" and kept.slot_at == eastern(13, 9)

    again = buy(home, transport, time, LINES)
    assert transport.requests == [] and again.bought == []
    assert odds_backfill.totals(again.survey)[0] == {Where.TURNED_DOWN: 1, Where.SAVED: FRIDAY_LINES - 1}


def test_an_answer_that_is_turned_down_without_a_charge_is_asked_for_again(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    # An error page that isn't The Odds API's own carries no credit counts, so it cost nothing.
    transport.instead["historical_odds"] = [Answer(200, b"<html>Bad gateway</html>")]
    report = buy(home, transport, time, LINES)
    [bought] = report.bought
    assert report.ended is None and report.charged == FRIDAY_LINES * 30
    assert bought.results == {Where.TURNED_DOWN: 1, Where.SAVED: FRIDAY_LINES}
    assert len(saved(home, "historical_odds")) == FRIDAY_LINES
    after = buy(home, transport, time, LINES, dry_run=True)
    assert odds_backfill.totals(after.survey)[0] == {Where.SAVED: FRIDAY_LINES}


def test_three_answers_in_a_row_that_fail_their_check_end_the_run(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    transport.always["historical_odds"] = b"<html>maintenance</html>"
    # An answer without the credit counts is turned down as well, whatever it holds.
    report = buy(home, transport, time, LINES, first=THURSDAY)
    assert (report.ended, report.problem) == (Ended.TURNED_DOWN, "it is not valid JSON")
    assert len(transport.requests) == 3 and report.bought[0].results == {Where.TURNED_DOWN: 3}
    assert report.ended_at is not None and report.ended_at.day == THURSDAY


# Credits.


def test_it_stops_before_a_step_or_a_day_that_would_leave_too_few_credits(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    buy(home, transport, time, LINES)
    left = 20_000 - FRIDAY_LINES * 30
    backfill = ODDS.backfill.model_copy(update={"keep_credits": left - 300})
    tight = ODDS.model_copy(update={"backfill": backfill})
    # Friday's closing props can cost 340 credits, which would leave fewer than are kept.
    report = buy(home, transport, time, CLOSING, DAYTIME, rules=tight)
    assert report.ended is Ended.STEP_NOT_COVERED and transport.requests == [] and report.bought == []
    assert report.ended_at is not None and report.ended_at.step.number == CLOSING

    # Two days of game lines: the step is covered when it starts, and the second day no longer is
    # once another program has spent from the same credits. The day's first answer says so.
    backfill = ODDS.backfill.model_copy(update={"keep_credits": left - 2 * FRIDAY_LINES * 30})
    tight = ODDS.model_copy(update={"backfill": backfill})
    spent: list[int] = []

    def spend_elsewhere(bought: DayBought) -> None:
        transport.odds.remaining -= 500
        spent.append(bought.charged)

    paths = repo_paths(home)
    loaded = schedule.load(paths, "2026-27")
    assert loaded is not None
    transport.requests.clear()
    report = odds_backfill.run(
        paths, tight, DAILY, fetcher(home, transport, time), time, [loaded],
        steps=odds_backfill.steps_of(tight)[:1], first=date(2026, 11, 11), last=THURSDAY,
        on_day=spend_elsewhere,
    )  # fmt: skip
    assert report.ended is Ended.DAY_NOT_COVERED and report.partway
    assert [bought.work.day for bought in report.bought] == [date(2026, 11, 11), THURSDAY]
    assert transport.odds.remaining >= left - 2 * FRIDAY_LINES * 30
    more = odds_backfill.run(
        paths, tight, DAILY, fetcher(home, transport, time), time, [loaded],
        steps=odds_backfill.steps_of(tight)[:1], first=date(2026, 11, 9), last=date(2026, 11, 10),
    )  # fmt: skip
    assert more.ended in (Ended.STEP_NOT_COVERED, Ended.DAY_NOT_COVERED) and more.bought == []


def test_the_second_round_of_a_day_and_every_call_are_held_against_the_credits(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    keep = 20_000 - FRIDAY_LINES * 30
    backfill = ODDS.backfill.model_copy(update={"keep_credits": keep})
    tight = ODDS.model_copy(update={"backfill": backfill})
    # Before its first call a copy knows nothing of the credits. Just enough remain for the day.
    report = buy(home, transport, time, LINES, rules=tight)
    assert report.ended is None and report.bought[0].results == {Where.SAVED: FRIDAY_LINES}
    assert transport.odds.remaining == keep

    # A live snapshot spends 3 credits as Thursday begins, which nobody allowed for. The first answer
    # says what remains, and the day goes on until the next call could cut into what is kept.
    repo_paths(home).odds_credits_file.unlink()
    transport.odds.remaining = keep + 5 * 30 - 3
    report = buy(home, transport, time, LINES, rules=tight, first=THURSDAY, last=THURSDAY)
    assert (report.ended, report.partway) == (Ended.DAY_NOT_COVERED, True)
    assert report.bought[0].results == {Where.SAVED: 4} and transport.odds.remaining == keep + 27
    assert len(transport.requests) == 4

    # With the grid in, the day is short of its closing line alone, and that isn't covered either.
    transport.odds.remaining = 20_000
    assert buy(home, transport, time, LINES, first=THURSDAY, last=THURSDAY).ended is None
    closing = saved(home, "historical_odds", THURSDAY)[-1]
    (repo_paths(home).archive / closing.path).unlink()
    transport.odds.remaining = keep + 29
    odds.note_credits(
        repo_paths(home), {"x-requests-remaining": str(keep + 29), "x-requests-used": "0"}, time.now()
    )
    report = buy(home, transport, time, LINES, rules=tight, first=THURSDAY, last=THURSDAY)
    assert report.ended is Ended.STEP_NOT_COVERED and transport.requests == []


def test_a_round_that_is_not_covered_ends_the_run_with_the_first_round_kept(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    keep = 20_000 - FRIDAY_LINES * 30
    tight = ODDS.model_copy(update={"backfill": ODDS.backfill.model_copy(update={"keep_credits": keep})})
    odds.note_credits(repo_paths(home), {"x-requests-remaining": "20000", "x-requests-used": "0"}, time.now())
    real = transport.odds.get

    def one_credit_goes_elsewhere(request: Request, schedule: bytes) -> Answer:
        answer = real(request, schedule)
        if len(asked(transport, "historical_odds")) == GRID:
            # As the last of the grid is answered, a live call has been charged.
            transport.odds.remaining -= 1
            answer = Answer(200, answer.content, credit_headers(30, transport.odds.remaining))
        return answer

    transport.odds.get = one_credit_goes_elsewhere  # type: ignore[method-assign]
    report = buy(home, transport, time, LINES, rules=tight)
    assert (report.ended, report.partway) == (Ended.DAY_NOT_COVERED, True)
    assert report.bought[0].results == {Where.SAVED: GRID} and len(transport.requests) == GRID


def test_each_step_is_priced_from_what_the_steps_before_it_bought(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    buy(home, transport, time, dry_run=True)
    first, second = friday_games(home)
    transport.odds.unlisted = {first}
    # Priced beforehand, the day has props for both games. Its lines show the books never listed one,
    # so the props step costs half as much, and is covered.
    keep = 20_000 - FRIDAY_LINES * 30 - 170
    tight = ODDS.model_copy(update={"backfill": ODDS.backfill.model_copy(update={"keep_credits": keep})})
    report = buy(home, transport, time, LINES, CLOSING, rules=tight)
    assert report.ended is None
    assert [dict(each.results) for each in report.bought] == [
        {Where.SAVED: FRIDAY_LINES},
        {Where.SAVED: 1},
    ]
    assert {file.game_id for file in saved(home, "historical_event_odds")} == {second}


def test_a_group_no_market_belongs_to_is_refused_in_any_snapshot_of_a_step(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    *rest, morning = ODDS.backfill.steps
    wrong = morning.model_copy(update={"morning": ["props_standrad"]})
    backfill = ODDS.backfill.model_copy(update={"steps": [*rest, wrong]})
    with pytest.raises(SwishError, match='the prop group "props_standrad"'):
        buy(home, transport, time, rules=ODDS.model_copy(update={"backfill": backfill}))
    assert transport.requests == []


def test_a_step_that_needs_credits_left_over_is_held_back_when_fewer_remain(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    # Before any call, the credits remaining aren't known, so the step is not bought on a guess.
    buy(home, transport, time, LINES)
    transport.odds.remaining = 14_000
    report = buy(home, transport, time, CLOSING, MORNING)
    assert [step.number for step in report.held_back] == [MORNING] and report.ended is None
    assert [each.work.step.number for each in report.bought] == [CLOSING]

    transport.odds.remaining = 19_000
    buy(home, transport, time, DAYTIME)
    report = buy(home, transport, time, MORNING)
    assert report.held_back == [] and report.bought[0].results == {Where.SAVED: 2}
    # When the morning run is priced, 15 minutes after its cutoff.
    assert {request.params["date"] for request in transport.requests} == {stamp(eastern(13, 10, 15))}


# Which days.


def collect_live(home: Path, transport: SavedResponses, *slots: datetime, rules: OddsSettings = ODDS) -> None:
    """Save Friday's live pulls that are due at some of its snapshots, as the timed run does, with what
    its plan then holds."""
    paths = repo_paths(home)
    schedules = schedule.load_all(paths)
    for slot in slots:
        at = FakeClock(slot)
        plan = planner.plan_day(paths, FRIDAY, schedules, DAILY, at.now(), timed=TIMED, odds_rules=rules)
        fetch = fetcher(home, transport, at)
        playing = [game for each in schedules for game in each.games if game.day == FRIDAY]
        due = [pull for pull in plan.pulls if pull.source == odds.SOURCE and pull.slot_at == slot]
        for pull in sorted(due, key=lambda pull: pull.endpoint, reverse=True):
            known = odds.listings(paths, "2026-27", FRIDAY, playing).get(pull.game_id or "")
            job = odds.job_for_pull(pull, known.event_id if known is not None else None)
            assert fetch.run([job])[0].done


def test_on_a_day_the_live_collectors_had_only_what_is_missing_is_bought(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    buy(home, transport, time, dry_run=True)
    # Live began in the evening: the two snapshots of 6:30 and 6:45 PM with the pre-tip props, the tip,
    # and the closing line with its props.
    evening = (TIP - timedelta(minutes=30), TIP - timedelta(minutes=15), TIP, START - timedelta(minutes=1))
    collect_live(home, transport, *evening)
    assert len(saved(home, "odds")) == 4 and len(saved(home, "event_odds")) == 4

    report = buy(home, transport, time, dry_run=True)
    assert report.left_to_live == []
    stands = {
        step: odds_backfill.totals(work for work in report.survey if work.step.number == step)[0]
        for step in range(1, 6)
    }
    assert stands == {
        LINES: {Where.SAVED: 4, Where.TO_BUY: FRIDAY_LINES - 4},
        CLOSING: {Where.SAVED: 2},
        # The afternoon props were before live began, and the pre-tip ones were saved.
        DAYTIME: {Where.SAVED: 2, Where.TO_BUY: 2},
        ALTERNATE: {Where.TO_BUY: 2},
        MORNING: {Where.TO_BUY: 2},
    }
    # What the live pulls were charged says nothing of what a past snapshot costs.
    assert odds_backfill.totals(report.survey)[2:] == (0, 0)
    # The evening's snapshots say what the books had of each game, so props can be bought at once.
    assert not any(work.needs_lines for work in report.survey)

    bought = buy(home, transport, time, DAYTIME, ALTERNATE)
    assert [dict(each.results) for each in bought.bought] == [{Where.SAVED: 2}, {Where.SAVED: 2}]
    assert {request.params["date"] for request in transport.requests} == {
        stamp(eastern(13, 17, 15)),
        stamp(START - timedelta(minutes=1)),
    }
    lines = buy(home, transport, time, LINES)
    assert lines.bought[0].results == {Where.SAVED: FRIDAY_LINES - 4}
    assert all(stamp(slot) not in {each.params["date"] for each in transport.requests} for slot in evening)
    assert buy(home, transport, time, LINES, CLOSING, DAYTIME, ALTERNATE).bought == []


def test_a_live_day_that_ended_before_its_last_snapshots_needs_its_game_lines_first(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    buy(home, transport, time, dry_run=True)
    # The laptop was shut from noon, so nobody knows what the books said of the games in the evening.
    collect_live(home, transport, eastern(13, 11, 45), eastern(13, 12))
    report = buy(home, transport, time, CLOSING)
    assert [work.day for work in report.waiting] == [FRIDAY] and transport.requests == []
    report = buy(home, transport, time, LINES, CLOSING)
    assert report.waiting == [] and [dict(each.results) for each in report.bought] == [
        {Where.SAVED: FRIDAY_LINES - 2},
        {Where.SAVED: 2},
    ]


def test_a_day_from_before_the_snapshots_moved_does_not_need_its_game_lines_again(
    home: Path, transport: SavedResponses, time: FakeClock
) -> None:
    buy(home, transport, time, dry_run=True)
    # Until November 30 the pre-tip snapshot was 30 minutes before the tip, and a run was priced at its
    # cutoff. This day has those and no others.
    before = ODDS.model_copy(update={"pre_tip_minutes": 30, "priced_after_minutes": 0})
    collect_live(
        home, transport, eastern(13, 17), TIP - timedelta(minutes=30), START - timedelta(minutes=1),
        rules=before,
    )  # fmt: skip
    report = buy(home, transport, time, CLOSING, DAYTIME, dry_run=True)
    closing, daytime = report.survey
    assert not closing.needs_lines and [ask.where for ask in closing.asks] == [Where.SAVED] * 2
    # Props at the new times were never pulled, so those are still to buy.
    assert not daytime.needs_lines and len(daytime.to_buy) == 4


def test_the_order_of_the_markets_does_not_make_an_ask_another_one(
    home: Path, transport: SavedResponses, time: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    buy(home, transport, time, LINES, CLOSING)
    real = odds.catalog(repo_paths(home))
    turned = replace(real, groups={name: markets[::-1] for name, markets in real.groups.items()})
    monkeypatch.setattr(odds, "catalog", lambda paths: turned)
    again = buy(home, transport, time, LINES, CLOSING)
    assert again.bought == [] and again.waiting == [] and transport.requests == []


def test_a_day_the_daily_run_may_still_mend_and_a_day_that_is_not_over_are_left_alone(
    home: Path, transport: SavedResponses
) -> None:
    saturday = FakeClock(eastern(14, 10))
    buy(home, transport, saturday, dry_run=True)
    paths = repo_paths(home)
    schedules = schedule.load_all(paths)
    # Friday was collected live: its own plan holds odds pulls.
    planner.plan_day(paths, FRIDAY, schedules, DAILY, eastern(13, 8), timed=TIMED, odds_rules=ODDS)

    report = buy(home, transport, saturday, LINES, first=THURSDAY, last=date(2026, 11, 15))
    assert sorted(report.left_to_live) == [FRIDAY, SATURDAY, date(2026, 11, 15)]
    assert [each.work.day for each in report.bought] == [THURSDAY]
    assert {date.fromisoformat(request.params["date"][:10]) for request in transport.requests} <= {
        THURSDAY,
        FRIDAY,
    }
    assert saved(home, "historical_odds", FRIDAY) == [] and saved(home, "historical_odds", THURSDAY)
    # A day later the daily run has had its turn at what Friday missed, and the rest is the backfill's.
    after = buy(home, transport, FakeClock(eastern(15, 10)), LINES, dry_run=True)
    assert after.left_to_live == [] and len(after.survey[0].to_buy) == FRIDAY_LINES


# The command.


@pytest.fixture
def command(monkeypatch: pytest.MonkeyPatch, transport: SavedResponses, time: FakeClock) -> SavedResponses:
    """Saved responses in place of the network, a clock that never really waits, and a key."""
    monkeypatch.setattr(cli, "new_transport", lambda: transport)
    monkeypatch.setattr(cli, "new_clock", lambda: time)
    monkeypatch.setattr(cli, "keep_awake", lambda: None)
    transport.odds.clock = time
    assert CliRunner().invoke(app, ["doctor"]).exit_code == 0
    assert CliRunner().invoke(app, ["db", "migrate"]).exit_code == 0
    return transport


def run(*arguments: str, code: int = 0) -> str:
    result = CliRunner().invoke(app, ["collect", *arguments])
    assert result.exit_code == code, result.output
    if isinstance(result.exception, SwishError):
        return result.output + str(result.exception)
    return result.output


def with_key(home: Path) -> None:
    file = repo_paths(home).settings_file
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(f'[odds_api]\nkey = "{FAKE_KEY}"\n')


FRIDAY_ONLY = ("--from", "2026-11-13", "--to", "2026-11-13")


def test_the_command_says_what_it_needs_before_it_buys(home: Path, command: SavedResponses) -> None:
    output = run("backfill", "odds", "--dry-run", code=1)
    assert "No schedule is saved here for 2025-26, 2024-25, 2023-24, so its game days aren't known." in output
    assert "`swish collect schedule --season 2025-26`" in output

    run("schedule")
    command.requests.clear()
    assert "There is no step 9. The steps are: 1 game lines, 2 standard props at closing" in run(
        "backfill", "odds", "--step", "9", *FRIDAY_ONLY, code=1
    )
    output = run("backfill", "odds", *FRIDAY_ONLY, code=1)
    assert "This is the dev copy, and past odds belong in the live archive" in output
    assert "`uv run swish live collect backfill odds`" in output and "add --spend" in output
    output = run("backfill", "odds", "--spend", *FRIDAY_ONLY, code=1)
    assert "has no key for The Odds API" in output
    assert command.requests == []


def test_the_command_prices_a_day_and_then_buys_it(home: Path, command: SavedResponses) -> None:
    with_key(home)
    command.odds.remaining = 100_000
    run("schedule")
    command.requests.clear()
    output = run("backfill", "odds", "--dry-run", *FRIDAY_ONLY)
    assert "Odds backfill: 2026-27, 2026-11-13 to 2026-11-13. 1 game day." in output
    assert "1. game lines" in output and "42 calls: 42 to buy for 1,260 credits" in output
    assert "2. standard props at closing" in output and "2 calls: 2 to buy for up to 340 credits" in output
    assert "5. first-quarter and first-basket props at closing" in output
    assert "To buy: 54 calls for up to 2,960 credits. With 0.1 seconds between calls that takes " in output
    assert "No odds call has been made from this copy yet" in output
    assert "Dry run: nothing was bought." in output and command.requests == []

    output = run("backfill", "odds", "--spend", "--step", "1", "--step", "2", *FRIDAY_ONLY)
    assert "Step 1, game lines: 1 day, 1,260 credits." in output
    assert "[1/1] 2026-11-13  42 calls: 42 saved. 1,260 credits. 98,740 remain." in output
    assert "Step 2, standard props at closing: 1 day, up to 340 credits." in output
    assert "[1/1] 2026-11-13  2 calls: 2 saved. 340 credits. 98,400 remain." in output
    assert "44 calls: 44 saved." in output
    assert "Credits: 1,600 charged in this run. The Odds API says 98,400 remain." in output
    assert FAKE_KEY not in output
    assert len(list(companion_files(repo_paths(home)))) == 45
    # The pace is the backfill's own, and the host's rule for every other program is as it was.
    assert {read_companion(file).is_backfill for file in companion_files(repo_paths(home))} == {True, False}

    output = run("backfill", "odds", "--spend", "--step", "1", "--step", "2", *FRIDAY_ONLY)
    assert "42 calls: 42 saved" in output and "Nothing is left to buy." in output
    assert "Bought so far: 1,600 credits charged, of the 1,600 those calls could have cost (100%)." in output
    assert "Nothing to buy." in output
    # The key is in the settings file outside the repository and nowhere else.
    holding = [file for file in home.rglob("*") if file.is_file() and FAKE_KEY.encode() in file.read_bytes()]
    assert holding == [repo_paths(home).settings_file]


def test_the_command_ends_with_an_error_when_a_call_fails(home: Path, command: SavedResponses) -> None:
    with_key(home)
    run("schedule")
    command.instead["historical_odds"] = [Answer(401, b'{"error_code": "OUT_OF_USAGE_CREDITS"}')]
    output = run("backfill", "odds", "--spend", "--step", "1", *FRIDAY_ONLY, code=1)
    assert f"Stopped at 2026-11-13: {ODDS_HOST} answered 401 (OUT_OF_USAGE_CREDITS)." in output
    assert "Run the same command again to carry on." in output


def test_the_command_ends_with_an_error_when_the_credits_run_short(
    home: Path, command: SavedResponses
) -> None:
    with_key(home)
    run("schedule")
    # The first answer is the first to say how many credits remain, and it's fewer than the live
    # snapshots are to have.
    settings = load_settings(repo_paths(home)).collectors.odds.backfill
    command.odds.remaining = settings.keep_credits + 100
    output = run("backfill", "odds", "--spend", "--step", "1", *FRIDAY_ONLY, code=1)
    assert "Stopped partway through 2026-11-13: " in output
    assert f"would leave fewer than the {settings.keep_credits:,} kept for the live snapshots." in output
    # Now that they are known, nothing of the step is bought, and that is an error too.
    command.requests.clear()
    output = run("backfill", "odds", "--spend", "--step", "1", *FRIDAY_ONLY, code=1)
    assert "Stopped before step 1, game lines: " in output and command.requests == []


def test_the_command_makes_way_for_a_deploy_and_carries_on_after_it(
    home: Path, command: SavedResponses, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_key(home)
    command.odds.remaining = 100_000
    run("schedule")
    command.requests.clear()
    bought = ("backfill", "odds", "--spend", "--step", "1", *FRIDAY_ONLY)
    with monkeypatch.context() as deploying:
        a_deploy_holds(deploying, lambda: len(command.requests) >= 3)
        output = run(*bought, code=1)
    assert "A deploy is waiting to move the live copy, so this run ended early. What was bought is" in output
    assert "Run the same command again after the deploy to carry on." in output
    assert len(command.requests) == 3
    # What was paid for is kept, and isn't bought twice.
    command.requests.clear()
    assert "39 calls: 39 saved" in run(*bought) and len(command.requests) == 39


def test_a_second_backfill_of_odds_is_refused_before_it_spends_and_a_dry_run_is_not(
    home: Path, command: SavedResponses
) -> None:
    with_key(home)
    command.odds.remaining = 100_000
    run("schedule")
    command.requests.clear()
    with another_backfill(repo_paths(home), "odds"):
        output = run("backfill", "odds", "--spend", *FRIDAY_ONLY, code=1)
        assert "Another program is already running the odds backfill in test, and two at once" in output
        assert "42 to buy for 1,260 credits" in run("backfill", "odds", "--dry-run", *FRIDAY_ONLY)
    assert command.requests == []
    # The lock ends with the program that held it.
    assert "42 saved" in run("backfill", "odds", "--spend", "--step", "1", *FRIDAY_ONLY)
