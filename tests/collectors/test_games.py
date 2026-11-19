"""The games collector fetches eight files for each finished game, and never one it already holds."""

from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from swish.archive import Archive, companion_files, read_companion
from swish.collectors.fetcher import Answer, Fetcher, Result
from swish.collectors.sources import games, schedule
from tests.collectors.helpers import (
    LIVE_GAME,
    SETTINGS,
    STATS_GAME,
    WEEK_GAMES,
    SavedResponses,
    changed,
    clock,
    saved,
)
from tests.helpers import FakeClock, repo_paths

MONDAY, SUNDAY = date(2026, 11, 9), date(2026, 11, 15)
FILES = {file.endpoint: file for file in games.FILES}


def fetcher(home: Path, transport: SavedResponses, time: FakeClock) -> Fetcher:
    paths = repo_paths(home)
    return Fetcher(paths, SETTINGS, Archive(paths, time), transport, time)


def with_a_schedule(home: Path, transport: SavedResponses, time: FakeClock) -> Fetcher:
    runner = fetcher(home, transport, time)
    (outcome,) = runner.run([schedule.job(repo_paths(home))])
    assert outcome.result is Result.SAVED
    transport.requests.clear()
    return runner


def kept(home: Path) -> Counter[tuple[str, str]]:
    """How many good files the archive holds for each game and endpoint."""
    return Counter(
        (companion.game_id or "", companion.endpoint)
        for file in companion_files(repo_paths(home))
        if not (companion := read_companion(file)).rejected and companion.game_id
    )


# The checks, against the responses the NBA really sent.


def test_there_are_eight_files_for_a_game() -> None:
    assert [(file.source, file.endpoint) for file in games.FILES] == [
        ("nba_live", "playbyplay"),
        ("nba_stats", "playbyplayv3"),
        ("nba_stats", "gamerotation"),
        ("nba_stats", "boxscoretraditionalv3"),
        ("nba_stats", "boxscoreplayertrackv3"),
        ("nba_stats", "boxscorehustlev2"),
        ("nba_stats", "boxscorematchupsv3"),
        ("nba_stats", "boxscoresummaryv3"),
    ]


@pytest.mark.parametrize("file", games.FILES, ids=lambda file: file.endpoint)
def test_each_real_response_passes_its_check_and_fails_it_for_another_game(file: games.GameFile) -> None:
    game = LIVE_GAME if file.source == "nba_live" else STATS_GAME
    content = saved(f"{file.source}/{file.endpoint}_{game}")

    assert file.check(game)(content) is None
    assert file.check("0022500999")(content) in (
        f"it is for game {game}, not 0022500999",
        "it is not for game 0022500999",
    )
    assert file.check(game)(content[: len(content) // 2]) == "it is not valid JSON"
    assert file.check(game)(b'{"meta": {}}') is not None


def cut_short(whole: Any) -> None:
    del whole["game"]["actions"][-40:]


def test_a_live_feed_that_stops_before_the_end_of_the_game_fails() -> None:
    content = changed(saved(f"nba_live/playbyplay_{LIVE_GAME}"), cut_short)
    assert games.live_play_by_play_check(LIVE_GAME)(content) == "its last action doesn't end the game"


def test_a_play_by_play_that_stops_early_or_ends_level_fails() -> None:
    def end_level(whole: Any) -> None:
        last = whole["game"]["actions"][-1]
        last["scoreAway"] = last["scoreHome"]

    def end_the_third(whole: Any) -> None:
        whole["game"]["actions"][-1]["period"] = 3

    def no_actions(whole: Any) -> None:
        whole["game"]["actions"] = []

    content = saved(f"nba_stats/playbyplayv3_{STATS_GAME}")
    check = games.play_by_play_v3_check(STATS_GAME)
    for change in (cut_short, end_level, end_the_third):
        assert check(changed(content, change)) == "its last action doesn't end the game"
    assert check(changed(content, no_actions)) == "it has no actions"


def test_a_box_score_without_players_for_a_team_fails() -> None:
    def no_home_players(whole: Any) -> None:
        whole["boxScoreHustle"]["homeTeam"]["players"] = []

    def no_away_team(whole: Any) -> None:
        del whole["boxScoreHustle"]["awayTeam"]

    content = saved(f"nba_stats/boxscorehustlev2_{STATS_GAME}")
    check = FILES["boxscorehustlev2"].check(STATS_GAME)
    assert check(changed(content, no_home_players)) == "the home team has no players listed"
    assert check(changed(content, no_away_team)) == "the away team is missing"


def test_a_rotation_without_rows_for_a_team_fails() -> None:
    def no_away_rows(whole: Any) -> None:
        whole["resultSets"][0]["rowSet"] = []

    content = saved(f"nba_stats/gamerotation_{STATS_GAME}")
    assert games.rotation_check(STATS_GAME)(changed(content, no_away_rows)) == (
        "the away team has no players listed"
    )


# The plan.


def test_no_schedule_means_no_plan(home: Path) -> None:
    plan = games.plan(repo_paths(home), MONDAY, SUNDAY)
    assert (plan.schedules, plan.games, plan.jobs) == ((), (), [])


def test_the_plan_is_eight_files_for_each_finished_game_in_the_dates(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    with_a_schedule(home, transport, time)
    plan = games.plan(repo_paths(home), MONDAY, SUNDAY)

    assert len(plan.games) == WEEK_GAMES and plan.not_finished == ()
    assert len(plan.jobs) == WEEK_GAMES * 8 and plan.held == 0
    assert {game.game.day for game in plan.games} == {date(2026, 11, day) for day in range(9, 16)}
    assert transport.requests == []

    job = plan.games[0].jobs[3]
    game = plan.games[0].game
    assert job.request.url == "https://stats.nba.com/stats/boxscoretraditionalv3"
    assert job.request.params["GameID"] == game.game_id
    assert (job.pull.source, job.pull.endpoint, job.pull.season) == (
        "nba_stats",
        "boxscoretraditionalv3",
        "2026-27",
    )
    assert (job.pull.game_date, job.pull.game_id) == (game.day, game.game_id)
    assert job.pull.label == f"{game.away}-at-{game.home}_{game.game_id}"
    assert job.pull.params == dict(job.request.params)
    live = plan.games[0].jobs[0]
    assert live.request.host == "cdn.nba.com"
    assert live.request.url.endswith(f"/liveData/playbyplay/playbyplay_{game.game_id}.json")


def test_games_that_are_not_finished_and_preseason_games_are_left_out(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    with_a_schedule(home, transport, time)
    paths = repo_paths(home)

    tuesday = games.plan(paths, date(2026, 11, 17), date(2026, 11, 18))
    assert len(tuesday.games) == 3 and len(tuesday.not_finished) == 2 + 12
    assert all(game.game.day == date(2026, 11, 17) for game in tuesday.games)

    # 3 October had one game, a preseason game.
    october = games.plan(paths, date(2026, 10, 3), date(2026, 10, 3))
    assert (october.games, october.not_finished) == ((), ())
    assert len(october.schedules) == 1


# Fetching.


def test_a_past_week_gets_all_eight_files_for_each_game_and_a_second_run_fetches_nothing(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    runner = with_a_schedule(home, transport, time)
    paths = repo_paths(home)

    outcomes = runner.run(games.plan(paths, MONDAY, SUNDAY).jobs)

    assert len(outcomes) == WEEK_GAMES * 8
    assert all(outcome.result is Result.SAVED for outcome in outcomes)
    held = kept(home)
    assert len(held) == WEEK_GAMES * 8 and set(held.values()) == {1}
    assert Counter(endpoint for _, endpoint in held) == dict.fromkeys(FILES, WEEK_GAMES)
    assert len(transport.asked("cdn.nba.com")) == WEEK_GAMES
    assert len(transport.asked("stats.nba.com")) == WEEK_GAMES * 7
    # A game's files sit in its date folder, named for the two teams.
    game = schedule.read(transport.schedule).games[0]
    folder = paths.archive / "nba_stats" / "boxscoresummaryv3" / "2026-27" / "2026-11-09"
    assert len(list(folder.glob(f"{game.away}-at-{game.home}_{game.game_id}_*.json.gz"))) == 1

    transport.requests.clear()
    second = games.plan(paths, MONDAY, SUNDAY)
    assert second.jobs == [] and second.held == WEEK_GAMES * 8
    assert runner.run(second.jobs) == [] and transport.requests == []


def test_a_box_score_that_is_not_out_yet_is_kept_apart_and_fetched_by_the_next_run(home: Path) -> None:
    def no_players(whole: Any) -> None:
        for side in ("homeTeam", "awayTeam"):
            whole["boxScoreHustle"][side]["players"] = []

    transport, time = SavedResponses(), clock()
    runner = with_a_schedule(home, transport, time)
    paths = repo_paths(home)
    empty = changed(saved(f"nba_stats/boxscorehustlev2_{STATS_GAME}"), no_players)
    game_id = games.plan(paths, MONDAY, MONDAY).games[0].game.game_id
    transport.instead["boxscorehustlev2"] = [
        Answer(200, empty.replace(STATS_GAME.encode(), game_id.encode()))
    ]

    first = runner.run(games.plan(paths, MONDAY, MONDAY).jobs)
    turned_down = [outcome for outcome in first if outcome.result is Result.REJECTED]
    assert len(first) == 8 * 8 and len(turned_down) == 1
    assert turned_down[0].detail == "the away team has no players listed"
    assert turned_down[0].companion is not None
    assert turned_down[0].companion.path.startswith(
        "_rejected/nba_stats/boxscorehustlev2/2026-27/2026-11-09/"
    )

    transport.requests.clear()
    again = games.plan(paths, MONDAY, MONDAY)
    assert [(job.pull.endpoint, job.pull.game_id) for job in again.jobs] == [("boxscorehustlev2", game_id)]
    (outcome,) = runner.run(again.jobs)
    assert outcome.result is Result.SAVED and transport.asked() == ["boxscorehustlev2"]
    assert games.plan(paths, MONDAY, MONDAY).jobs == []


def test_a_run_that_is_stopped_part_way_picks_up_where_it_left_off(home: Path) -> None:
    class StopsAfter(SavedResponses):
        def get(self, request: Any, timeout: float) -> Answer:
            if len(self.requests) == 20:
                raise KeyboardInterrupt  # Ctrl-C.
            return super().get(request, timeout)

    transport, time = StopsAfter(), clock()
    runner = with_a_schedule(home, transport, time)
    paths = repo_paths(home)
    with pytest.raises(KeyboardInterrupt):
        runner.run(games.plan(paths, MONDAY, MONDAY).jobs)
    assert sum(kept(home).values()) == 20

    rest = SavedResponses()
    outcomes = fetcher(home, rest, time).run(games.plan(paths, MONDAY, MONDAY).jobs)
    assert len(outcomes) == 8 * 8 - 20 and len(rest.requests) == 8 * 8 - 20
    assert set(kept(home).values()) == {1} and len(kept(home)) == 8 * 8
