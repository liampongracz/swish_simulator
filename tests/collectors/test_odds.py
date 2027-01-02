"""The odds collector: which snapshots a day gets, what each call costs, and what a good answer is."""

import json
import shutil
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from pathlib import Path

import pytest

from swish.archive import Archive, Pull, Reply
from swish.collectors.errors import CollectorError
from swish.collectors.sources import odds, schedule
from swish.collectors.sources.odds import Listed
from swish.collectors.sources.schedule import Game
from swish.common import EASTERN, Environment, Paths
from tests.collectors.helpers import (
    ODDS,
    at_once,
    changed,
    eastern,
    note_many_credits,
    odds_event_id,
    saved,
    schedule_file,
    two_games_a_day,
)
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
    for snapshot in ("morning", "afternoon", "pre_tip", "closing"):
        asked = ODDS.props.model_copy(update={snapshot: ["props_first"]})
        with pytest.raises(CollectorError, match='the prop group "props_first"'):
            odds.check_groups(ODDS.model_copy(update={"props": asked}), books)

    (paths.seeds_dir / "market.books.csv").write_text("book_key,is_active\ndraft kings&x=1,true\n")
    with pytest.raises(CollectorError, match="is not a key The Odds API could have"):
        odds.catalog(paths)
    (paths.seeds_dir / "market.books.csv").write_text("book_key,is_active\ndraftkings,false\n")
    with pytest.raises(CollectorError, match="marks no book active"):
        odds.catalog(paths)


# The day's snapshots.


def test_a_game_day_gets_the_grid_and_a_snapshot_a_quarter_of_an_hour_before_each_tip() -> None:
    pulls = planned(fridays_games(), {})
    lines = [pull for pull in pulls if pull.endpoint == "odds"]
    # Every 15 minutes from 9:00 AM to the 7:00 PM tip. The pre-tip snapshot falls on the grid.
    assert len(lines) == 41
    assert (lines[0].slot_at, lines[-1].slot_at) == (eastern(13, 9), TIP)
    gaps = {later.due_at - earlier.due_at for earlier, later in pairwise(lines)}
    assert gaps == {timedelta(minutes=15)}
    assert all(pull.timed and pull.game_id is None and pull.due_at == pull.slot_at for pull in lines)
    # The labeled ones: the morning and afternoon cutoffs, the snapshots 15 minutes later that the
    # morning and afternoon runs are priced against, and the pre-tip snapshot.
    assert [pull.slot_at for pull in lines if pull.labeled] == [
        eastern(13, 10),
        eastern(13, 10, 15),
        eastern(13, 17),
        eastern(13, 17, 15),
        eastern(13, 18, 45),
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


def test_a_start_with_seconds_in_it_has_its_last_snapshots_on_the_minute() -> None:
    games = fridays_games()
    books = {
        game.game_id: Listed(odds_event_id(game.game_id), START + timedelta(seconds=10)) for game in games
    }
    # Ten seconds after the minute, the last snapshot would run out ten seconds after the one before it.
    assert {pull.key for pull in planned(games, books)} == {
        pull.key for pull in planned(games, listed(games))
    }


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
        # When the afternoon run is priced, 15 minutes after its cutoff, and the pre-tip and closing
        # snapshots.
        assert [pull.slot_at for pull in mine] == [
            eastern(13, 17, 15),
            TIP - timedelta(minutes=15),
            START - timedelta(minutes=1),
        ]
        assert all(pull.label == f"{game.away}-at-{game.home}_{game.game_id}" for pull in mine)
        assert {odds.cost(pull) for pull in mine} == {17}
        assert "player_points" in mine[0].params["markets"] and "h2h" not in mine[0].params["markets"]


def test_a_game_that_tips_before_six_has_its_afternoon_cutoff_an_hour_before_its_tip() -> None:
    first, second = fridays_games()
    games = [replace(first, tip_at=eastern(13, 17, 30)), second]
    pulls = planned(games, {})
    lines = [pull for pull in pulls if pull.endpoint == "odds"]
    assert [pull.slot_at for pull in lines if pull.labeled] == [
        eastern(13, 10),
        eastern(13, 10, 15),
        # The early game's afternoon cutoff, and the snapshot its afternoon run is priced against.
        eastern(13, 16, 30),
        eastern(13, 16, 45),
        # The later game's, and the early game's pre-tip snapshot at the same minute.
        eastern(13, 17),
        eastern(13, 17, 15),
        eastern(13, 18, 45),
    ]
    # Each game's afternoon props move to when its afternoon run is priced.
    props = [(pull.game_id, pull.slot_at) for pull in pulls if pull.endpoint == "event_odds"]
    assert props == [
        (first.game_id, eastern(13, 16, 45)),
        (first.game_id, eastern(13, 17, 15)),
        (second.game_id, eastern(13, 17, 15)),
        (second.game_id, eastern(13, 18, 45)),
    ]


def test_a_game_that_tips_by_five_has_no_afternoon_props_and_no_group_means_no_call() -> None:
    early = [replace(fridays_games()[0], tip_at=eastern(13, 15))]
    pulls = planned(early, {})
    props = [pull for pull in pulls if pull.endpoint == "event_odds"]
    assert [pull.slot_at for pull in props] == [eastern(13, 14, 45)]
    # Its afternoon run is still priced 15 minutes after its cutoff, an hour before the tip.
    assert [pull.slot_at for pull in pulls if pull.endpoint == "odds" and pull.labeled] == [
        eastern(13, 10),
        eastern(13, 10, 15),
        eastern(13, 14),
        eastern(13, 14, 15),
        eastern(13, 14, 45),
    ]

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


def test_a_past_snapshot_of_a_games_props_is_asked_for_as_it_stood_at_its_time() -> None:
    games = fridays_games()
    live = next(pull for pull in planned(games, listed(games)) if pull.endpoint == "event_odds")
    bought = odds.past(live)
    assert (bought.endpoint, bought.reason, bought.slot_at) == (
        "historical_event_odds",
        "backfill",
        live.slot_at,
    )
    assert (bought.game_id, bought.label, bought.game_date) == (live.game_id, live.label, FRIDAY)
    assert bought.params == live.params | {"date": "2026-11-13T22:15:00Z"} and not bought.timed
    # Seventeen markets at ten credits each.
    assert (odds.cost(live), odds.cost(bought)) == (17, 170)

    event_id = odds_event_id(games[0].game_id)
    job = odds.job_for_pull(bought, event_id)
    assert job.request.url == (
        f"https://api.the-odds-api.com/v4/historical/sports/basketball_nba/events/{event_id}/odds"
    )
    assert job.request.params["date"] == "2026-11-13T22:15:00Z" and job.pull.is_backfill
    assert job.request.key_from == "odds_api" and "apiKey" not in job.request.params
    with pytest.raises(CollectorError, match="needs The Odds API's ID for its game"):
        odds.job_for_pull(bought)
    with pytest.raises(CollectorError, match="doesn't say which past snapshot to buy"):
        odds.job_for_pull(bought.model_copy(update={"params": live.params}), event_id)
    with pytest.raises(CollectorError, match="is not an odds snapshot"):
        odds.past(bought)

    event = json.loads(saved("odds_api/odds_20261117"))[2]
    check = odds.check_past_props(event["id"])
    assert check(json.dumps({"timestamp": "2026-11-13T21:55:00Z", "data": event}).encode()) is None
    assert check(json.dumps(event).encode()) == "it doesn't say which snapshot it is"
    assert "not one game" in str(check(b'{"timestamp": "2026-11-13T21:55:00Z", "data": null}'))
    other = odds.check_past_props("0" * 32)
    assert (
        other(json.dumps({"timestamp": "2026-11-13T21:55:00Z", "data": event}).encode())
        == "it is a different game from the one asked for"
    )


def test_morning_props_are_planned_only_when_a_group_is_set_for_them() -> None:
    games = fridays_games()
    live = [pull for pull in planned(games, listed(games)) if pull.endpoint == "event_odds"]
    assert eastern(13, 10, 15) not in {pull.slot_at for pull in live}

    props = ODDS.props.model_copy(update={"morning": ["props_standard"]})
    rules = ODDS.model_copy(update={"props": props})
    pulls = odds.planned(FRIDAY, games, rules, odds.catalog(SEEDS), "2026-27", listed(games))
    # When the morning run is priced, 15 minutes after its cutoff.
    priced = eastern(13, 10, 15)
    morning = [pull for pull in pulls if pull.endpoint == "event_odds" and pull.slot_at == priced]
    assert (
        len(morning) == 2 and len([pull for pull in pulls if pull.endpoint == "event_odds"]) == len(live) + 2
    )


def test_a_past_days_games_are_found_in_its_last_snapshots_before_each_start(home: Path) -> None:
    paths = repo_paths(home)
    day = date(2023, 12, 13)
    tip = datetime(2023, 12, 14, 0, 0, tzinfo=UTC)
    games = [
        Game("0022300321", "2023-24", day, "PHI", "DET", 3, tip, "76ers", "Pistons"),
        Game("0022300322", "2023-24", day, "NOP", "WAS", 3, tip, "Pelicans", "Wizards"),
    ]

    def save(content: bytes, slot_at: datetime) -> None:
        pull = Pull(
            source="odds_api", endpoint="historical_odds", season="2023-24", game_date=day, slot_at=slot_at
        )
        # Fetched years after the fact, which must not count as the time the snapshot was taken.
        Archive(paths).save(pull, Reply(content, "json", fetched_at=datetime(2026, 11, 24, tzinfo=UTC)))

    assert odds.past_listings(paths, "2023-24", day, games) == {}
    real = saved("odds_api/historical_odds_20231213")

    def taken_after_the_start(whole: dict) -> None:  # type: ignore[type-arg]
        whole["timestamp"] = "2023-12-14T00:15:39Z"
        for event in whole["data"]:
            if event["home_team"] == "Washington Wizards":
                event["commence_time"] = "2023-12-14T00:25:00Z"

    # A game that had started by a snapshot's own time is not read from it.
    save(changed(real, taken_after_the_start), datetime(2023, 12, 14, 0, 15, tzinfo=UTC))
    late = odds.past_listings(paths, "2023-24", day, games)
    assert set(late) == {"0022300322"}
    assert late["0022300322"].starts_at == datetime(2023, 12, 14, 0, 25, tzinfo=UTC)

    # The earlier snapshot is saved after it. The last snapshot taken before a game started decides:
    # the later one for the game the books moved to 7:25 PM, and the earlier one for the game that had
    # started by the later one's time.
    save(real, datetime(2023, 12, 13, 23, 0, tzinfo=UTC))
    found = odds.past_listings(paths, "2023-24", day, games)
    assert set(found) == {"0022300321", "0022300322"}
    assert found["0022300321"].starts_at == tip + timedelta(minutes=10)
    assert found["0022300322"].starts_at == datetime(2023, 12, 14, 0, 25, tzinfo=UTC)
    assert found["0022300321"].event_id.startswith("ce6c9aa5")

    def taken_as_the_game_starts(whole: dict) -> None:  # type: ignore[type-arg]
        whole["timestamp"] = "2023-12-14T00:08:30Z"
        for event in whole["data"]:
            if event["home_team"] == "Philadelphia 76ers":
                event["commence_time"] = "2023-12-14T00:11:00Z"

    # In the last minutes before a start the books set the minute the game really starts. A snapshot
    # taken then says nothing of that game, so its closing snapshot doesn't move by a minute.
    save(changed(real, taken_as_the_game_starts), datetime(2023, 12, 14, 0, 9, tzinfo=UTC))
    assert odds.past_listings(paths, "2023-24", day, games) == found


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

    # Another program's answer, from a moment before, is heard of later. The newer count stays.
    before = {"x-requests-remaining": "20000", "x-requests-used": "0"}
    newest = odds.Credits(remaining=19997, used=3, at=at)
    assert odds.note_credits(paths, before, at - timedelta(seconds=2)) == newest
    assert odds.read_credits(paths) == newest

    paths.odds_credits_file.write_text("not json")
    assert odds.read_credits(paths) is None


def test_credits_can_be_recorded_before_the_folder_for_them_is_there(tmp_path: Path) -> None:
    paths = scratch_paths(tmp_path / "new")
    shutil.rmtree(paths.state)
    headers = {"x-requests-remaining": "19997", "x-requests-used": "3"}
    assert odds.note_credits(paths, headers, eastern(13, 9)) == odds.read_credits(paths) is not None


def test_programs_that_record_credits_at_once_keep_the_newest_count(home: Path) -> None:
    at_once(note_many_credits, home, 3)
    found = odds.read_credits(repo_paths(home))
    assert found is not None and (found.used, found.remaining) == (59, 19_941)


# What the books say of a day's games while it goes on.


def save_lines(paths: Paths, at: datetime, starts: dict[Game, datetime]) -> None:
    """Save a game-line response of Friday that lists these games, each with its start."""
    template = json.loads(saved("odds_api/odds_20261117"))[2]
    events = [
        {
            **template,
            "id": odds_event_id(game.game_id),
            "commence_time": f"{start.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}",
            "home_team": f"The {game.home_name}",
            "away_team": f"The {game.away_name}",
        }
        for game, start in starts.items()
    ]
    pull = Pull(source="odds_api", endpoint="odds", season="2026-27", game_date=FRIDAY, slot_at=at)
    Archive(paths).save(pull, Reply(json.dumps(events).encode(), "json", fetched_at=at))


def starts_of(paths: Paths, games: list[Game]) -> dict[str, datetime]:
    return {key: each.starts_at for key, each in odds.listings(paths, "2026-27", FRIDAY, games).items()}


def test_the_newest_response_that_lists_a_game_says_when_it_starts(home: Path) -> None:
    paths, (first, second) = repo_paths(home), fridays_games()
    save_lines(paths, eastern(13, 10), {first: START, second: START})
    assert starts_of(paths, [first, second]) == {first.game_id: START, second.game_id: START}

    # At a quarter to six the books move one game by an hour, and the other one is not in the answer.
    later = START + timedelta(hours=1)
    save_lines(paths, eastern(13, 17, 45), {first: later})
    assert starts_of(paths, [first, second]) == {first.game_id: later, second.game_id: START}
    # They can move it back.
    save_lines(paths, eastern(13, 18), {first: START})
    assert starts_of(paths, [first]) == {first.game_id: START}


def test_a_start_set_in_the_last_five_minutes_changes_nothing(home: Path) -> None:
    paths, (first, second) = repo_paths(home), fridays_games()
    minute = timedelta(minutes=1)
    save_lines(paths, START - 6 * minute, {first: START})
    # By now the books are setting the minute the game really starts.
    for before in (5, 4, 1):
        save_lines(paths, START - before * minute, {first: START + minute * (4 - before)})
    assert starts_of(paths, [first]) == {first.game_id: START}

    # A game that is first listed within those minutes keeps the start it was first listed with.
    save_lines(paths, START - 3 * minute, {second: START})
    save_lines(paths, START - 2 * minute, {second: START + minute})
    assert starts_of(paths, [second]) == {second.game_id: START}


def test_a_snapshot_taken_while_the_clocks_change_is_planned_for_the_hours_that_pass() -> None:
    # Clocks go back on 1 November 2026, a Sunday: 9 AM is an hour later than the day before in UTC.
    [game] = [replace(fridays_games()[0], tip_at=eastern(1, 15, 30), day=date(2026, 11, 1))]
    books = odds.catalog(SEEDS)
    pulls = odds.planned(game.day, [game], ODDS, books, "2026-27", {})
    slots = sorted(pull.slot_at for pull in pulls if pull.slot_at is not None)
    first = time.fromisoformat(ODDS.grid_from)
    assert slots[0] == eastern(1, first.hour, first.minute) and slots[0].utcoffset() == timedelta(0)
    assert f"{slots[0].astimezone(EASTERN):%H:%M %z}" == f"{first:%H:%M} -0500"
    assert eastern(1, 15, 15) in slots and slots[-1] == eastern(1, 15, 30)
