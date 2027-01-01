"""The schedule collector saves a season's schedule when it changes, and reads which games to pull."""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from swish.archive import Archive, companion_files
from swish.collectors import CollectorError
from swish.collectors.fetcher import Fetcher, Result
from swish.collectors.sources import schedule
from swish.parsers.sources.schedule import read_schedule
from tests.collectors.helpers import SETTINGS, SavedResponses, changed, clock, schedule_file
from tests.helpers import FakeClock, repo_paths
from tests.parsers.helpers import database, team_names


def fetcher(home: Path, transport: SavedResponses, time: FakeClock) -> Fetcher:
    paths = repo_paths(home)
    return Fetcher(paths, SETTINGS, Archive(paths, time), transport, time)


def without_the_last_day(whole: Any) -> None:
    whole["leagueSchedule"]["gameDates"].pop()


# Reading a schedule.


def test_a_schedule_file_reads_to_the_games_swish_collects() -> None:
    read = schedule.read(schedule_file())

    assert read.season == "2026-27"
    # The file lists 70 games. One is a preseason game, which is left out.
    assert (read.listed, len(read.games)) == (70, 69)
    assert not any(game.game_id.startswith("001") for game in read.games)
    assert [game.day for game in read.games] == sorted(game.day for game in read.games)

    first = read.games[0]
    assert (first.day, first.season, first.finished, first.kind) == (
        date(2026, 11, 9),
        "2026-27",
        True,
        "regular season",
    )
    assert first.tip_at is not None and first.tip_at.tzinfo is UTC
    assert len(first.away) == 3 and len(first.home) == 3

    # The NBA Cup final has its own kind of game ID and is kept. Its teams aren't known yet.
    final = read.games[-1]
    assert (final.game_id[:3], final.kind, final.finished) == ("006", "NBA Cup final", False)
    # Tuesday the 17th had three finished games, one being played and one still to start.
    statuses = sorted(game.status for game in read.games if game.day == date(2026, 11, 17))
    assert statuses == [1, 2, 3, 3, 3]


def test_all_star_and_preseason_games_are_left_out() -> None:
    def make_them_exhibitions(whole: Any) -> None:
        games = whole["leagueSchedule"]["gameDates"][1]["games"]
        games[0]["gameId"] = "0032600001"
        games[1]["gameId"] = "0012600099"

    before = schedule.read(schedule_file())
    after = schedule.read(changed(schedule_file(), make_them_exhibitions))
    assert (after.listed, len(after.games)) == (before.listed, len(before.games) - 2)
    assert {game.game_id[2] for game in after.games} == {"2", "6"}


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"<html>Access Denied</html>", "it is not valid JSON"),
        (b'{"leagueSchedule": {"seasonYear": "2026-27"}}', "it doesn't have the shape of a schedule"),
        (b'{"leagueSchedule": {"seasonYear": "2026", "gameDates": []}}', 'its season is "2026"'),
    ],
)
def test_a_file_that_is_not_a_schedule_says_why(content: bytes, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        schedule.read(content)


# Pulling a schedule.


def test_the_current_schedule_is_saved_under_the_season_it_says_it_is_for(home: Path) -> None:
    paths, transport, time = repo_paths(home), SavedResponses(), clock()
    (outcome,) = fetcher(home, transport, time).run([schedule.job(paths)])

    assert outcome.result is Result.SAVED
    assert outcome.companion is not None
    assert outcome.companion.path == (
        "nba_live/scheduleleaguev2/2026-27/2026-11-18/scheduleleaguev2_20261118T233000Z.json.gz"
    )
    (request,) = transport.requests
    assert (request.host, request.url) == (
        "cdn.nba.com",
        "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json",
    )
    assert request.headers["Referer"] == "https://www.nba.com/"

    loaded = schedule.load(paths, "2026-27")
    assert loaded is not None
    assert (len(loaded.games), loaded.fetched_at) == (69, datetime(2026, 11, 18, 23, 30, tzinfo=UTC))
    assert schedule.saved_seasons(paths) == ["2026-27"]
    assert schedule.load(paths, "2025-26") is None


def test_a_schedule_is_saved_again_only_when_it_has_changed(home: Path) -> None:
    paths, transport, time = repo_paths(home), SavedResponses(), clock()
    runner = fetcher(home, transport, time)
    runner.run([schedule.job(paths)])
    (same,) = runner.run([schedule.job(paths)])
    assert same.result is Result.UNCHANGED
    assert len(list(companion_files(paths))) == 1

    def finish_a_game(whole: Any) -> None:
        whole["leagueSchedule"]["gameDates"][-2]["games"][0]["gameStatus"] = 3

    transport.schedule = changed(schedule_file(), finish_a_game)
    time.advance(3600)
    (newer,) = runner.run([schedule.job(paths)])
    assert newer.result is Result.SAVED
    loaded = schedule.load(paths, "2026-27")
    assert loaded is not None and loaded.fetched_at == time.now()


def test_a_game_with_no_time_yet_and_a_postponed_one_have_no_tip_time(home: Path) -> None:
    def alter(whole: Any) -> None:
        by_id = {
            game["gameId"]: game for day in whole["leagueSchedule"]["gameDates"] for game in day["games"]
        }
        ids = sorted(game_id for game_id, game in by_id.items() if game["gameStatus"] == 1)[:5]
        midnight, words, off, flagged, moved = (by_id[game_id] for game_id in ids)
        # A Cup game before its opponent and its time are known, as the NBA listed six in November 2026.
        midnight["gameDateTimeEst"] = f"{midnight['gameDateEst'][:10]}T00:00:00Z"
        midnight["gameDateTimeUTC"] = f"{midnight['gameDateEst'][:10]}T05:00:00Z"
        words["gameStatusText"] = "TBD "
        # A postponed game keeps the time it was to be played at, and even a status.
        off["gameStatusText"] = "PPD"
        flagged["postponedStatus"], flagged["gameStatus"] = "Y", 3
        # A game that was postponed and has its new time is a game like any other.
        moved["postponedStatus"] = "A"
        whole["changed"] = ids

    content = changed(schedule_file(), alter)
    games = {game.game_id: game for game in schedule.read(content).games}
    before = {game.game_id: game for game in schedule.read(schedule_file()).games}
    midnight, words, off, flagged, moved = (games[game_id] for game_id in json.loads(content)["changed"])

    assert all(each.tip_at is None for each in (midnight, words, off, flagged))
    assert [each.postponed for each in (midnight, words, off, flagged, moved)] == [
        False, False, True, True, False,
    ]  # fmt: skip
    assert not flagged.finished and not flagged.in_progress
    assert moved == before[moved.game_id] and moved.tip_at is not None
    assert all(games[each] == before[each] for each in set(before) - set(json.loads(content)["changed"]))

    # The parser reads the same file the same way, game by game.
    names = team_names(database(home))
    both = [read for read in read_schedule(content, names).games if read.game_id in games]
    assert len(both) == len(games) - 1  # The Cup final's teams aren't known, which the parser leaves out.
    for read in both:
        mine = games[read.game_id]
        assert (read.status == "postponed") == mine.postponed, read.game_id
        # The parser keeps the time a postponed game was to be played at, and marks the game. No pull
        # may be planned for that time, so the collectors have none.
        assert mine.tip_at == (None if mine.postponed else read.tip_at), read.game_id


def test_a_schedule_that_drops_games_nobody_will_play_is_kept(home: Path) -> None:
    paths, transport, time = repo_paths(home), SavedResponses(), clock()
    runner = fetcher(home, transport, time)
    runner.run([schedule.job(paths)])
    # As when a playoff series ends early and its last games are taken off.
    transport.schedule = changed(schedule_file(), without_the_last_day)
    (outcome,) = runner.run([schedule.job(paths)])

    assert outcome.result is Result.SAVED
    loaded = schedule.load(paths, "2026-27")
    assert loaded is not None and loaded.listed == 69


def test_a_schedule_that_lost_a_finished_game_is_turned_down(home: Path) -> None:
    paths, transport, time = repo_paths(home), SavedResponses(), clock()
    runner = fetcher(home, transport, time)
    runner.run([schedule.job(paths)])
    before = schedule.load(paths, "2026-27")
    assert before is not None
    gone = next(game.game_id for game in before.games if game.finished)

    def without_it(whole: Any) -> None:
        for day in whole["leagueSchedule"]["gameDates"]:
            day["games"] = [game for game in day["games"] if game["gameId"] != gone]

    transport.schedule = changed(schedule_file(), without_it)
    (outcome,) = runner.run([schedule.job(paths)])
    assert outcome.result is Result.REJECTED
    assert outcome.detail == (
        f"it no longer lists 1 of the finished games in the last saved copy, such as {gone}"
    )


def test_a_schedule_with_far_fewer_games_than_the_last_copy_is_turned_down(home: Path) -> None:
    paths, transport, time = repo_paths(home), SavedResponses(), clock()
    runner = fetcher(home, transport, time)
    runner.run([schedule.job(paths)])

    def cut_short(whole: Any) -> None:
        # Every finished game is still there.
        for day in whole["leagueSchedule"]["gameDates"]:
            day["games"] = [game for game in day["games"] if game["gameStatus"] == 3]

    transport.schedule = changed(schedule_file(), cut_short)
    (outcome,) = runner.run([schedule.job(paths)])

    assert outcome.result is Result.REJECTED
    assert outcome.detail.endswith("games, far fewer than the 70 in the last saved copy")
    assert outcome.companion is not None
    assert outcome.companion.path.startswith("_rejected/nba_live/scheduleleaguev2/2026-27/")
    # The good copy is still the one the other collectors read.
    loaded = schedule.load(paths, "2026-27")
    assert loaded is not None and loaded.listed == 70


def test_a_response_that_is_not_a_schedule_is_turned_down_and_filed_under_no_season(home: Path) -> None:
    paths, transport, time = repo_paths(home), SavedResponses(), clock()
    transport.schedule = b"<html>Access Denied</html>"
    (outcome,) = fetcher(home, transport, time).run([schedule.job(paths)])

    assert (outcome.result, outcome.detail) == (Result.REJECTED, "it is not valid JSON")
    assert outcome.companion is not None
    assert outcome.companion.path.startswith("_rejected/nba_live/scheduleleaguev2/no-season/")
    assert schedule.saved_seasons(paths) == []


def test_a_past_season_is_asked_of_stats_nba_com_by_name(home: Path) -> None:
    def as_last_season(whole: Any) -> None:
        whole["leagueSchedule"]["seasonYear"] = "2025-26"

    paths, transport, time = repo_paths(home), SavedResponses(), clock()
    transport.schedule = changed(schedule_file(), as_last_season)
    (outcome,) = fetcher(home, transport, time).run([schedule.job(paths, "2025-26")])

    (request,) = transport.requests
    assert (request.host, request.url) == ("stats.nba.com", "https://stats.nba.com/stats/scheduleleaguev2")
    assert request.params == {"LeagueID": "00", "Season": "2025-26"}
    assert request.headers["Host"] == "stats.nba.com"
    assert outcome.result is Result.SAVED
    assert outcome.companion is not None
    assert outcome.companion.path.startswith("nba_stats/scheduleleaguev2/2025-26/2026-11-18/")
    assert outcome.companion.params == {"LeagueID": "00", "Season": "2025-26"}
    assert schedule.saved_seasons(paths) == ["2025-26"]


def test_a_schedule_for_the_wrong_season_is_turned_down(home: Path) -> None:
    paths, transport, time = repo_paths(home), SavedResponses(), clock()
    (outcome,) = fetcher(home, transport, time).run([schedule.job(paths, "2025-26")])

    assert outcome.result is Result.REJECTED
    assert outcome.detail == "it is the 2026-27 schedule, and 2025-26 was asked for"


def test_a_season_must_be_written_as_a_season(home: Path) -> None:
    with pytest.raises(CollectorError, match="Write it like 2025-26"):
        schedule.job(repo_paths(home), "2025-27")
