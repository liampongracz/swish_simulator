"""The games collector fetches eight files for each finished game, and never one it already holds."""

import json
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from swish.archive import Archive, companion_files, read_companion
from swish.collectors import gaps
from swish.collectors.fetcher import Answer, Fetcher, Result
from swish.collectors.gaps import Gaps
from swish.collectors.sources import games, schedule
from tests.collectors.helpers import (
    LIVE_GAME,
    SETTINGS,
    STATS_GAME,
    WEEK_FILES,
    WEEK_GAMES,
    SavedResponses,
    a_gap,
    blank_summary,
    changed,
    clock,
    live_box_score,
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


STOPS_EARLY = "it stops before the end of the game"


def test_a_live_feed_that_stops_before_the_end_of_the_game_fails() -> None:
    content = changed(saved(f"nba_live/playbyplay_{LIVE_GAME}"), cut_short)
    assert games.live_play_by_play_check(LIVE_GAME)(content) == STOPS_EARLY


def after_the_end(action_type: str, sub_type: str | None, **more: Any) -> Any:
    """Adds an action after the live feed's Game End, as the NBA does in about 1 file in 400."""

    def change(whole: Any) -> None:
        actions = whole["game"]["actions"]
        assert (actions[-1]["actionType"], actions[-1]["subType"]) == ("game", "end")
        extra = dict(actions[-1], actionType=action_type, subType=sub_type, description="", **more)
        extra["actionNumber"] += 1
        actions.append(extra)

    return change


@pytest.mark.parametrize(
    ("action_type", "sub_type"), [("memo", None), ("instantreplay", "request"), ("foul", "")]
)
def test_a_live_feed_with_a_note_after_its_game_end_is_whole(action_type: str, sub_type: str | None) -> None:
    # 2021-10-30 OKC at GSW ends with a blank memo, 2022-01-10 MIL at CHA with a replay request and
    # 2024-12-04 ORL at PHI with a team foul, each at 0:00 of the last period with the final score.
    content = changed(saved(f"nba_live/playbyplay_{LIVE_GAME}"), after_the_end(action_type, sub_type))
    assert games.live_play_by_play_check(LIVE_GAME)(content) is None


def test_a_live_feed_whose_play_goes_on_after_its_game_end_fails() -> None:
    content = saved(f"nba_live/playbyplay_{LIVE_GAME}")
    check = games.live_play_by_play_check(LIVE_GAME)
    for more in ({"period": 5}, {"scoreHome": "999"}, {"scoreAway": "999"}):
        played_on = changed(content, after_the_end("2pt", "Layup", **more))
        assert check(played_on) == "play goes on after its end of the game"


def test_a_play_by_play_that_stops_early_or_ends_level_fails() -> None:
    def end_level(whole: Any) -> None:
        for action in whole["game"]["actions"]:
            action["scoreAway"] = action["scoreHome"]

    def no_end_of_the_fourth(whole: Any) -> None:
        whole["game"]["actions"][-1]["period"] = 3

    def stop_after_three(whole: Any) -> None:
        whole["game"]["actions"] = [action for action in whole["game"]["actions"] if action["period"] < 4]

    def no_actions(whole: Any) -> None:
        whole["game"]["actions"] = []

    content = saved(f"nba_stats/playbyplayv3_{STATS_GAME}")
    check = games.play_by_play_v3_check(STATS_GAME)
    for change in (cut_short, end_level, no_end_of_the_fourth, stop_after_three):
        assert check(changed(content, change)) == STOPS_EARLY
    assert check(changed(content, no_actions)) == "it has no actions"


# The last entry of 2021-11-19 CHI at DEN, which follows "End of 4th Period" in the NBA's file.
REPLAY_AFTER_THE_END = {
    "actionNumber": 620,
    "clock": "PT00M00.00S",
    "period": 4,
    "teamId": 0,
    "teamTricode": "",
    "personId": 0,
    "playerName": "",
    "playerNameI": "",
    "xLegacy": 0,
    "yLegacy": 0,
    "shotDistance": 0,
    "shotResult": "",
    "isFieldGoal": 0,
    "scoreHome": "108",
    "scoreAway": "114",
    "pointsTotal": 222,
    "location": "",
    "description": "Instant Replay4th Period (11:23 PM EST)",
    "actionType": "Instant Replay",
    "subType": "Support Ruling",
    "videoAvailable": 0,
    "shotValue": 0,
    "actionId": 470,
}


def test_a_play_by_play_with_entries_after_its_last_period_end_is_whole() -> None:
    def a_replay_review(whole: Any) -> None:
        actions = whole["game"]["actions"]
        end = actions[-1]
        actions.append(REPLAY_AFTER_THE_END | {key: end[key] for key in ("period", "scoreHome", "scoreAway")})

    def a_last_second_miss(whole: Any) -> None:
        # 2022-04-23 DAL at UTA lists a miss at the buzzer and its rebound after the period's end,
        # with no score on either, as on every action that doesn't score.
        actions = whole["game"]["actions"]
        for kind, sub in (("Missed Shot", "Jump Shot"), ("Rebound", "Unknown")):
            actions.append(dict(actions[-1], actionType=kind, subType=sub, scoreHome="", scoreAway=""))

    def an_old_score_on_the_end(whole: Any) -> None:
        # 2025-11-15 DEN at MIN ends "55 to 60" on a game that finished 123 to 112.
        end = whole["game"]["actions"][-1]
        end["scoreHome"], end["scoreAway"] = "60", "60"

    content = saved(f"nba_stats/playbyplayv3_{STATS_GAME}")
    check = games.play_by_play_v3_check(STATS_GAME)
    assert check(content) is None
    for change in (a_replay_review, a_last_second_miss, an_old_score_on_the_end):
        assert check(changed(content, change)) is None


def test_the_final_score_of_a_play_by_play_is_the_highest_score_it_carries() -> None:
    def an_old_score_on_the_end(whole: Any) -> None:
        end = whole["game"]["actions"][-1]
        end["scoreHome"], end["scoreAway"] = "55", "60"

    v3 = json.loads(saved(f"nba_stats/playbyplayv3_{STATS_GAME}"))["game"]
    box = json.loads(saved(f"nba_stats/boxscoretraditionalv3_{STATS_GAME}"))["boxScoreTraditional"]
    official = (box["awayTeam"]["statistics"]["points"], box["homeTeam"]["statistics"]["points"])
    assert games.final_score(v3) == official
    stale = json.loads(changed(saved(f"nba_stats/playbyplayv3_{STATS_GAME}"), an_old_score_on_the_end))
    assert games.final_score(stale["game"]) == official
    assert games.final_score({"actions": []}) == (0, 0)


def test_a_box_score_without_players_for_a_team_fails() -> None:
    def no_home_players(whole: Any) -> None:
        whole["boxScoreHustle"]["homeTeam"]["players"] = []

    def no_away_team(whole: Any) -> None:
        del whole["boxScoreHustle"]["awayTeam"]

    content = saved(f"nba_stats/boxscorehustlev2_{STATS_GAME}")
    check = FILES["boxscorehustlev2"].check(STATS_GAME)
    assert check(changed(content, no_home_players)) == "the home team has no players listed"
    assert check(changed(content, no_away_team)) == "the away team is missing"


def test_the_live_box_score_is_checked_like_a_box_score_and_must_be_final() -> None:
    def still_playing(whole: Any) -> None:
        whole["game"]["gameStatus"] = 2

    def no_away_players(whole: Any) -> None:
        whole["game"]["awayTeam"]["players"] = []

    content = live_box_score(LIVE_GAME)
    check = games.LIVE_BOX_SCORE.check(LIVE_GAME)
    assert check(content) is None
    assert check(live_box_score("0022500999")) == f"it is for game 0022500999, not {LIVE_GAME}"
    assert check(changed(content, still_playing)) == "its game isn't over"
    assert check(changed(content, no_away_players)) == "the away team has no players listed"
    assert check(content[:100]) == "it is not valid JSON"


def test_a_blank_summary_box_score_is_turned_down() -> None:
    check = FILES["boxscoresummaryv3"].check(STATS_GAME)
    assert check(blank_summary(STATS_GAME)) == f"it is for game None, not {STATS_GAME}"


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
    assert len(plan.jobs) == WEEK_FILES and plan.held == 0 and plan.unavailable == 1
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

    assert len(outcomes) == WEEK_FILES
    assert all(outcome.result is Result.SAVED for outcome in outcomes)
    held = kept(home)
    assert len(held) == WEEK_FILES and set(held.values()) == {1}
    # The matchup box score the NBA doesn't have for one game is never asked for.
    assert Counter(endpoint for _, endpoint in held) == {
        **dict.fromkeys(FILES, WEEK_GAMES),
        "boxscorematchupsv3": WEEK_GAMES - 1,
    }
    assert len(transport.asked("cdn.nba.com")) == WEEK_GAMES
    assert len(transport.asked("stats.nba.com")) == WEEK_GAMES * 7 - 1
    # A game's files sit in its date folder, named for the two teams.
    game = schedule.read(transport.schedule).games[0]
    folder = paths.archive / "nba_stats" / "boxscoresummaryv3" / "2026-27" / "2026-11-09"
    assert len(list(folder.glob(f"{game.away}-at-{game.home}_{game.game_id}_*.json.gz"))) == 1

    transport.requests.clear()
    second = games.plan(paths, MONDAY, SUNDAY)
    assert second.jobs == [] and second.held == WEEK_FILES and second.unavailable == 1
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


# Files the NBA doesn't have.


def listing(monkeypatch: pytest.MonkeyPatch, *rows: gaps.Gap) -> None:
    """Put these rows in the list of known gaps, in place of the repository's own."""
    monkeypatch.setattr(gaps, "load", lambda paths: Gaps(rows))


def test_a_file_listed_as_unavailable_is_not_asked_for(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    transport, time = SavedResponses(), clock()
    runner = with_a_schedule(home, transport, time)
    paths = repo_paths(home)
    game_id = games.plan(paths, MONDAY, MONDAY).games[0].game.game_id
    # A file listed as hollow or flawed is one the archive should hold, so it is fetched like any other.
    listing(
        monkeypatch,
        a_gap(game_id, "boxscorematchupsv3"),
        a_gap(game_id, "boxscoreplayertrackv3", "hollow"),
        a_gap(game_id, "playbyplay", "flawed", source="nba_live"),
    )

    plan = games.plan(paths, MONDAY, MONDAY)
    assert (len(plan.jobs), plan.held, plan.unavailable) == (8 * 8 - 1, 0, 1)
    assert (plan.games[0].unavailable, len(plan.games[0].jobs)) == (1, 7)
    assert "boxscorematchupsv3" not in [job.pull.endpoint for job in plan.games[0].jobs]

    outcomes = runner.run(plan.jobs)
    assert all(outcome.result is Result.SAVED for outcome in outcomes)
    assert (game_id, "boxscorematchupsv3") not in kept(home)
    after = games.plan(paths, MONDAY, MONDAY)
    assert (after.jobs, after.held, after.unavailable) == ([], 8 * 8 - 1, 1)


def test_a_summary_listed_as_unavailable_gets_the_live_box_score_in_its_place(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport, time = SavedResponses(), clock()
    runner = with_a_schedule(home, transport, time)
    paths = repo_paths(home)
    game = games.plan(paths, MONDAY, MONDAY).games[0].game
    listing(monkeypatch, a_gap(game.game_id, "boxscoresummaryv3"))

    plan = games.plan(paths, MONDAY, MONDAY)
    asked = [(job.pull.source, job.pull.endpoint) for job in plan.games[0].jobs]
    assert ("nba_stats", "boxscoresummaryv3") not in asked and asked[-1] == ("nba_live", "boxscore")
    assert (len(plan.jobs), plan.unavailable) == (8 * 8, 1)
    stand_in = plan.games[0].jobs[-1]
    assert stand_in.request.host == "cdn.nba.com"
    assert stand_in.request.url.endswith(f"/liveData/boxscore/boxscore_{game.game_id}.json")

    assert all(outcome.result is Result.SAVED for outcome in runner.run(plan.jobs))
    assert kept(home)[game.game_id, "boxscore"] == 1 and (game.game_id, "boxscoresummaryv3") not in kept(home)
    folder = paths.archive / "nba_live" / "boxscore" / "2026-27" / "2026-11-09"
    assert len(list(folder.glob(f"{game.away}-at-{game.home}_{game.game_id}_*.json.gz"))) == 1

    after = games.plan(paths, MONDAY, MONDAY)
    assert (after.jobs, after.held, after.unavailable) == ([], 8 * 8, 1)


def test_a_summary_listed_as_flawed_gets_the_live_box_score_beside_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport, time = SavedResponses(), clock()
    runner = with_a_schedule(home, transport, time)
    paths = repo_paths(home)
    listing(monkeypatch)
    assert all(
        outcome.result is Result.SAVED for outcome in runner.run(games.plan(paths, MONDAY, MONDAY).jobs)
    )
    game = games.plan(paths, MONDAY, MONDAY).games[0].game
    # Its duration is 0:00, which the live box score has.
    listing(monkeypatch, a_gap(game.game_id, "boxscoresummaryv3", "flawed"))

    plan = games.plan(paths, MONDAY, MONDAY)
    assert [(job.pull.endpoint, job.pull.game_id) for job in plan.jobs] == [("boxscore", game.game_id)]
    assert (plan.held, plan.unavailable) == (8 * 8, 0)
    assert all(outcome.result is Result.SAVED for outcome in runner.run(plan.jobs))
    after = games.plan(paths, MONDAY, MONDAY)
    assert (after.jobs, after.held) == ([], 8 * 8 + 1)
    # The daily run's plan gains the same pull, which the saved live box score answers.
    (stand_in,) = games.stand_ins(paths, games.planned(game, time.now()))
    assert (stand_in.source, stand_in.endpoint, stand_in.game_id) == ("nba_live", "boxscore", game.game_id)


def test_a_summary_that_comes_back_blank_gets_the_live_box_score_on_the_next_run(home: Path) -> None:
    transport, time = SavedResponses(), clock()
    runner = with_a_schedule(home, transport, time)
    paths = repo_paths(home)
    game_id = games.plan(paths, MONDAY, MONDAY).games[0].game.game_id
    transport.for_game["boxscoresummaryv3", game_id] = blank_summary(game_id)

    first = games.plan(paths, MONDAY, MONDAY)
    assert "boxscore" not in [job.pull.endpoint for job in first.jobs]
    turned_down = [outcome for outcome in runner.run(first.jobs) if outcome.result is Result.REJECTED]
    assert [outcome.detail for outcome in turned_down] == [f"it is for game None, not {game_id}"]

    # The summary is asked for again, in case the NBA has built it, and so is its stand-in.
    second = games.plan(paths, MONDAY, MONDAY)
    assert [(job.pull.endpoint, job.pull.game_id) for job in second.jobs] == [
        ("boxscore", game_id),
        ("boxscoresummaryv3", game_id),
    ]
    assert [outcome.result for outcome in runner.run(second.jobs)] == [Result.SAVED, Result.REJECTED]

    # The stand-in is fetched once. The summary stays open until it is saved or listed as unavailable.
    third = games.plan(paths, MONDAY, MONDAY)
    assert [job.pull.endpoint for job in third.jobs] == ["boxscoresummaryv3"]
    assert third.held == 8 * 8 - 1 + 1
    del transport.for_game["boxscoresummaryv3", game_id]
    assert [outcome.result for outcome in runner.run(third.jobs)] == [Result.SAVED]
    assert games.plan(paths, MONDAY, MONDAY).jobs == []


def test_every_file_a_game_can_have_has_a_name() -> None:
    assert games.NAMES["nba_live", "boxscore"] == "live box score"
    assert len(games.NAMES) == 9 and games.NAMES["nba_stats", "boxscoresummaryv3"] == "summary box score"
