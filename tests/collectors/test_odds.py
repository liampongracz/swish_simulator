"""The odds collector: which snapshots a day gets, what each call costs, and what a good answer is."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path

import pytest

from swish.collectors.errors import CollectorError
from swish.collectors.sources import odds, schedule
from swish.collectors.sources.odds import Listed
from swish.collectors.sources.schedule import Game
from swish.common import Environment, Paths
from tests.collectors.helpers import ODDS, eastern, odds_event_id, saved, schedule_file, two_games_a_day
from tests.helpers import FAKE_KEY, REPO_ROOT, repo_paths, scratch_paths

FRIDAY = date(2026, 11, 13)
# Both of Friday's games tip off at 7 PM Eastern, and the books have them start ten minutes later.
TIP = eastern(13, 19)
START = TIP + timedelta(minutes=10)
# The repository's own seed files. Reading them touches no data folder, so the home folder is one that
# doesn't exist and is never made.
SEEDS = Paths(environment=Environment.TEST, home=Path("/nowhere"), checkout=REPO_ROOT)


def fridays_games() -> list[Game]:
    return [game for game in schedule.read(two_games_a_day()).games if game.day == FRIDAY]


def listed(games: list[Game]) -> dict[str, Listed]:
    return {game.game_id: Listed(odds_event_id(game.game_id), START) for game in games}


def planned(games: list[Game], known: dict[str, Listed], **how: datetime) -> list:  # type: ignore[type-arg]
    books = odds.catalog(SEEDS)
    return odds.planned(FRIDAY, games, ODDS, books, "2026-27", known, **how)


# The books and the markets.


def test_the_books_and_markets_come_from_the_seed_files(home: Path) -> None:
    books = odds.catalog(repo_paths(home))
    assert len(books.books) == 10 and books.books[0] == "draftkings" and "pinnacle" in books.books
    assert books.groups["game_lines"] == ("h2h", "spreads", "totals")
    assert {group: len(markets) for group, markets in books.groups.items()} == {
        "game_lines": 3,
        "props_standard": 17,
        "props_alternate": 11,
        "props_first": 6,
    }
    assert len(books.markets(["props_standard", "props_first"])) == 23
    odds.check_groups(ODDS, books)


def test_a_book_that_is_not_active_is_not_asked_for_and_a_bad_key_is_refused(home: Path) -> None:
    markets = "market_key,collect_group\nh2h,game_lines\nplayer_points,props_standard\nteam_totals,\n"
    paths = scratch_paths(
        home,
        seeds={
            "market.books.csv": "book_key,is_active\ndraftkings,true\nbovada,false\n",
            "market.markets.csv": markets,
        },
    )
    books = odds.catalog(paths)
    assert books.books == ("draftkings",)
    # A market with no group is not collected.
    assert books.groups == {"game_lines": ("h2h",), "props_standard": ("player_points",)}
    with pytest.raises(CollectorError, match='the prop group "props_first"'):
        odds.check_groups(
            ODDS.model_copy(update={"props": ODDS.props.model_copy(update={"closing": ["props_first"]})}),
            books,
        )

    (paths.seeds_dir / "market.books.csv").write_text("book_key,is_active\ndraft kings&x=1,true\n")
    with pytest.raises(CollectorError, match="is not a key The Odds API could have"):
        odds.catalog(paths)
    (paths.seeds_dir / "market.books.csv").write_text("book_key,is_active\ndraftkings,false\n")
    with pytest.raises(CollectorError, match="marks no book active"):
        odds.catalog(paths)


# The day's snapshots.


def test_a_game_day_gets_the_grid_and_a_snapshot_half_an_hour_before_each_tip() -> None:
    pulls = planned(fridays_games(), {})
    lines = [pull for pull in pulls if pull.endpoint == "odds"]
    # Every 15 minutes from 9:00 AM to the 7:00 PM tip. The pre-tip snapshot falls on the grid.
    assert len(lines) == 41
    assert (lines[0].slot_at, lines[-1].slot_at) == (eastern(13, 9), TIP)
    gaps = {later.due_at - earlier.due_at for earlier, later in pairwise(lines)}
    assert gaps == {timedelta(minutes=15)}
    assert all(pull.timed and pull.game_id is None and pull.due_at == pull.slot_at for pull in lines)
    # The morning, afternoon and pre-tip snapshots are the labeled ones.
    assert [pull.slot_at for pull in lines if pull.labeled] == [
        eastern(13, 10),
        eastern(13, 17),
        eastern(13, 18, 30),
    ]
    # A snapshot must be fetched within five minutes of its time.
    assert {pull.expires_at - pull.due_at for pull in lines if pull.expires_at} == {timedelta(minutes=5)}
    # Each asks for the three game-line markets from the ten books, which is charged as 3 credits.
    assert lines[0].params["markets"] == "h2h,spreads,totals"
    assert lines[0].params["bookmakers"].count(",") == 9
    assert {odds.cost(pull) for pull in lines} == {3}


def test_the_last_snapshots_wait_for_the_books_start_time() -> None:
    games = fridays_games()
    before = planned(games, {})
    after = planned(games, listed(games))
    new = [pull for pull in after if pull.key not in {each.key for each in before}]
    lines = [pull for pull in new if pull.endpoint == "odds"]
    # Five minutes and one minute before the books' start, which is ten minutes after the NBA's time.
    assert [(pull.slot_at, pull.labeled, pull.expires_at) for pull in lines] == [
        (START - timedelta(minutes=5), False, START - timedelta(minutes=1)),
        (START - timedelta(minutes=1), True, START),
    ]
    # And each game's closing props, which run out when the game starts.
    props = [pull for pull in new if pull.endpoint == "event_odds"]
    assert [(pull.game_id, pull.slot_at, pull.expires_at) for pull in props] == [
        (game.game_id, START - timedelta(minutes=1), START) for game in games
    ]
    # Planning again with the same start times adds nothing.
    assert {pull.key for pull in planned(games, listed(games))} == {pull.key for pull in after}


def test_a_game_the_books_never_listed_gets_its_last_snapshots_only_once_its_day_is_priced_or_over() -> None:
    games = fridays_games()
    one = {games[0].game_id: Listed(odds_event_id(games[0].game_id), START)}
    while_going = planned(games, one, assume_from=TIP - timedelta(minutes=1))
    assert sum(pull.slot_at == TIP - timedelta(minutes=1) for pull in while_going) == 0
    # Once the listed tip has passed, the NBA's time stands in for the game that has no other.
    over = planned(games, one, assume_from=TIP + timedelta(hours=12))
    closing = [pull for pull in over if pull.slot_at == TIP - timedelta(minutes=1)]
    assert [(pull.endpoint, pull.game_id, pull.labeled) for pull in closing] == [
        ("odds", None, True),
        ("event_odds", games[1].game_id, True),
    ]


def test_each_game_gets_three_prop_calls_of_seventeen_markets() -> None:
    games = fridays_games()
    props = [pull for pull in planned(games, listed(games)) if pull.endpoint == "event_odds"]
    assert len(props) == 6
    for game in games:
        mine = [pull for pull in props if pull.game_id == game.game_id]
        # The afternoon, pre-tip and closing snapshots.
        assert [pull.slot_at for pull in mine] == [
            eastern(13, 17),
            TIP - timedelta(minutes=30),
            START - timedelta(minutes=1),
        ]
        assert all(pull.label == f"{game.away}-at-{game.home}_{game.game_id}" for pull in mine)
        assert {odds.cost(pull) for pull in mine} == {17}
        assert "player_points" in mine[0].params["markets"] and "h2h" not in mine[0].params["markets"]


def test_an_early_game_has_no_afternoon_props_and_no_group_means_no_call() -> None:
    early = [replace(fridays_games()[0], tip_at=eastern(13, 15))]
    props = [pull for pull in planned(early, {}) if pull.endpoint == "event_odds"]
    assert [pull.slot_at for pull in props] == [eastern(13, 14, 30)]

    books = odds.catalog(SEEDS)
    quiet = ODDS.model_copy(update={"props": ODDS.props.model_copy(update={"afternoon": [], "pre_tip": []})})
    pulls = odds.planned(FRIDAY, fridays_games(), quiet, books, "2026-27", {})
    assert [pull for pull in pulls if pull.endpoint == "event_odds"] == []


def test_a_game_whose_teams_are_not_known_yet_gets_game_lines_and_no_props() -> None:
    final = [game for game in schedule.read(schedule_file()).games if game.day == date(2026, 12, 11)]
    assert [(game.away, game.home, game.kind) for game in final] == [("", "", "NBA Cup final")]
    books = odds.catalog(SEEDS)
    pulls = odds.planned(date(2026, 12, 11), final, ODDS, books, "2026-27", {})
    assert pulls and {pull.endpoint for pull in pulls} == {"odds"}


def test_a_day_without_games_has_no_odds_pulls() -> None:
    assert planned([], {}) == []
    no_time = [replace(game, tip_at=None) for game in fridays_games()]
    assert planned(no_time, {}) == []


# Finding the schedule's games in a response.


def nets_and_hornets() -> list[Game]:
    tip = datetime(2026, 11, 19, 0, 30, tzinfo=UTC)
    return [
        Game("0022600201", "2026-27", date(2026, 11, 18), "CHI", "BKN", 1, tip, "Bulls", "Nets"),
        Game("0022600202", "2026-27", date(2026, 11, 18), "CHA", "LAL", 1, tip, "Hornets", "Lakers"),
        Game(
            "0022600203",
            "2026-27",
            date(2026, 11, 18),
            "PHI",
            "ORL",
            1,
            tip - timedelta(minutes=30),
            "76ers",
            "Magic",
        ),
    ]


def test_games_are_found_in_a_real_response_by_their_teams_and_their_time() -> None:
    events = json.loads(saved("odds_api/odds_20261117"))
    found = odds.match(nets_and_hornets(), events, datetime(2026, 11, 18, 4, 20, tzinfo=UTC))
    # Brooklyn's game is found. The Hornets, whose name ends in "nets", are not taken for the Nets, and
    # their game the night before had started when the response was read.
    assert set(found) == {"0022600201", "0022600203"}
    assert found["0022600201"].starts_at == datetime(2026, 11, 19, 0, 40, tzinfo=UTC)
    assert found["0022600201"].event_id.startswith("6a72c23d")
    assert found["0022600203"].starts_at == datetime(2026, 11, 19, 0, 10, tzinfo=UTC)


def test_a_game_at_another_time_or_one_that_has_started_is_not_matched() -> None:
    events = json.loads(saved("odds_api/odds_20261117"))
    games = nets_and_hornets()
    next_week = [replace(game, tip_at=game.tip_at + timedelta(days=7)) for game in games if game.tip_at]
    assert odds.match(next_week, events, datetime(2026, 11, 18, 4, 20, tzinfo=UTC)) == {}
    assert odds.match(games, events, datetime(2026, 11, 19, 0, 45, tzinfo=UTC)) == {}
    assert odds.match(games, {"message": "no"}, datetime(2026, 11, 18, tzinfo=UTC)) == {}


# What a good answer is.


def test_the_real_responses_pass_their_checks() -> None:
    lines = saved("odds_api/odds_20261117")
    assert odds.check_lines(lines) is None
    assert odds.check_lines(b"[]") is None
    assert odds.check_bought_back(saved("odds_api/historical_odds_20231213")) is None
    event = json.loads(lines)[2]
    assert odds.check_props(event["id"])(json.dumps(event).encode()) is None
    assert FAKE_KEY.encode() not in lines


def test_answers_of_the_wrong_shape_are_turned_down() -> None:
    event = json.loads(saved("odds_api/odds_20261117"))[2]
    assert odds.check_lines(b"<html>") == "it is not valid JSON"
    assert odds.check_lines(b'{"message": "no"}') == "it is not a list of games"
    assert "lacks an ID" in str(odds.check_lines(json.dumps([event | {"bookmakers": None}]).encode()))
    assert (
        odds.check_props("0" * 32)(json.dumps(event).encode())
        == "it is a different game from the one asked for"
    )
    assert "not one game" in str(odds.check_props(event["id"])(json.dumps([event]).encode()))
    assert odds.check_bought_back(json.dumps([event]).encode()) == "it doesn't say which snapshot it is"
    assert (
        odds.check_bought_back(b'{"timestamp": "2026-11-13T15:00:00Z", "data": 5}')
        == "it is not a list of games"
    )


# Requests, credits and buying back.


def test_a_request_names_the_key_and_never_holds_it() -> None:
    games = fridays_games()
    pulls = planned(games, listed(games))
    lines = odds.job_for_pull(pulls[0])
    assert lines.request.url == "https://api.the-odds-api.com/v4/sports/basketball_nba/odds"
    assert lines.request.params == {
        "bookmakers": pulls[0].params["bookmakers"],
        "markets": "h2h,spreads,totals",
        "oddsFormat": "american",
        "dateFormat": "iso",
    }
    assert (lines.request.key_from, lines.request.key_param) == ("odds_api", "apiKey")
    assert lines.request.secret_params == {} and lines.pull.params == lines.request.params
    assert lines.needs_headers == {"x-requests-remaining", "x-requests-used", "x-requests-last"}

    props = next(pull for pull in pulls if pull.endpoint == "event_odds")
    event_id = odds_event_id(props.game_id or "")
    job = odds.job_for_pull(props, event_id)
    assert job.request.url == f"https://api.the-odds-api.com/v4/sports/basketball_nba/events/{event_id}/odds"
    assert job.pull.game_id == props.game_id and job.pull.label == props.label
    for bad in (None, "../../account", "abc"):
        with pytest.raises(CollectorError, match="needs The Odds API's ID for its game"):
            odds.job_for_pull(props, bad)


def test_a_missed_snapshot_is_bought_back_as_it_stood_at_its_time() -> None:
    missed = next(pull for pull in planned(fridays_games(), {}) if pull.labeled)
    due = eastern(14, 6)
    bought = odds.buy_back(missed, due)
    assert (bought.endpoint, bought.reason, bought.slot_at) == (
        "historical_odds",
        "buy_back",
        eastern(13, 10),
    )
    assert bought.params["date"] == "2026-11-13T15:00:00Z" and bought.game_date == FRIDAY
    assert (bought.due_at, bought.expires_at, bought.timed) == (due, due + timedelta(days=7), False)
    # A past snapshot costs ten times a live one.
    assert odds.cost(bought) == 30
    job = odds.job_for_pull(bought)
    assert job.request.url == "https://api.the-odds-api.com/v4/historical/sports/basketball_nba/odds"
    assert job.request.params["date"] == "2026-11-13T15:00:00Z" and job.pull.is_backfill

    props = next(pull for pull in planned(fridays_games(), {}) if pull.endpoint == "event_odds")
    with pytest.raises(CollectorError, match="can't be bought back"):
        odds.buy_back(props, due)


def test_credit_counts_are_read_from_a_responses_headers_and_remembered(home: Path) -> None:
    paths = repo_paths(home)
    at = eastern(13, 9)
    headers = {"x-requests-remaining": "19997", "x-requests-used": "3", "x-requests-last": "3"}
    assert odds.charged(headers) == 3 and odds.charged({}) is None
    assert odds.charged({"x-requests-last": "lots"}) is None
    assert odds.read_credits(paths) is None
    assert odds.note_credits(paths, {"content-type": "application/json"}, at) is None
    assert odds.read_credits(paths) is None

    assert odds.note_credits(paths, headers, at) == odds.Credits(remaining=19997, used=3, at=at)
    assert odds.read_credits(paths) == odds.Credits(remaining=19997, used=3, at=at)
    paths.odds_credits_file.write_text("not json")
    assert odds.read_credits(paths) is None
