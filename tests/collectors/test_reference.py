"""The reference collector: the requests and their checks, the rosters in a day's plan, the weekly
files, and the backfill of past seasons."""

from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from swish.archive import Archive, companion_files, queries, read_companion
from swish.cli import app
from swish.collectors import cli, daily, planner, plans, reference_backfill
from swish.collectors.fetcher import Answer, Fetcher, NoAnswerError, Result
from swish.collectors.planner import Status
from swish.collectors.reference_backfill import Report, Where
from swish.collectors.sources import reference, schedule
from swish.common import SwishError
from swish.db import visit
from tests.collectors.helpers import (
    DAILY,
    REFERENCE,
    SAVED_PLAYER,
    SAVED_TEAM,
    SETTINGS,
    SavedResponses,
    a_deploy_holds,
    another_backfill,
    changed,
    eastern,
    saved,
    stats_answer,
    two_games_a_day,
)
from tests.helpers import FakeClock, repo_paths

FRIDAY, MONDAY = date(2026, 11, 13), date(2026, 11, 16)
ROSTER = saved(f"nba_stats/commonteamroster_{SAVED_TEAM}_2024-25")
# With the test settings the backfill covers two finished seasons, 2024-25 and 2025-26, and four
# combines: the player index, the draft history, 2 season totals, 4 combines and 60 rosters.
FILES = 1 + 1 + 2 + 4 + 60


@pytest.fixture
def transport() -> SavedResponses:
    responses = SavedResponses()
    responses.schedule = two_games_a_day()
    return responses


def fetcher(home: Path, transport: SavedResponses, time: FakeClock) -> Fetcher:
    paths = repo_paths(home)
    return Fetcher(paths, SETTINGS, Archive(paths, time), transport, time)


def good_files(home: Path) -> Counter[str]:
    """How many good files the archive holds for each endpoint."""
    return Counter(
        companion.endpoint
        for file in companion_files(repo_paths(home))
        if not (companion := read_companion(file)).rejected
    )


# The requests and the checks.


def test_each_file_is_asked_for_as_the_probe_asked() -> None:
    def params(endpoint: str, season: str | None = None, item: str | None = None) -> dict[str, Any]:
        pull = reference.pull(endpoint, season=season, item=item, reason="backfill", due_at=eastern(13, 6))
        job = reference.job_for_pull(pull)
        assert job.request.url == f"https://stats.nba.com/stats/{endpoint}"
        assert job.pull.params == dict(job.request.params) == pull.params
        return dict(job.request.params)

    assert params(reference.ROSTER, "2024-25", SAVED_TEAM) == {
        "LeagueID": "00",
        "Season": "2024-25",
        "TeamID": SAVED_TEAM,
    }
    totals = params(reference.TOTALS, "2024-25")
    assert (totals["Season"], totals["PerMode"], totals["SeasonType"]) == (
        "2024-25",
        "Totals",
        "Regular Season",
    )
    # A parameter nba_api leaves empty is sent empty, as nba_api sends it.
    assert totals["ISTRound"] == "" and totals["DateFrom"] == ""
    assert params(reference.COMBINE, "2024-25") == {"LeagueID": "00", "SeasonYear": "2024-25"}
    assert params(reference.DRAFT)["LeagueID"] == "00"
    index = params(reference.PLAYERS, "2026-27")
    assert (index["Historical"], index["Season"]) == ("1", "2026-27")
    assert params(reference.DETAILS, item=SAVED_PLAYER) == {"LeagueID": "00", "PlayerID": SAVED_PLAYER}


def test_a_file_is_named_for_its_team_or_its_player_and_a_past_one_is_marked_a_backfill() -> None:
    def job(endpoint: str, reason: str, **what: Any) -> Any:
        return reference.job_for_pull(reference.pull(endpoint, reason=reason, due_at=eastern(13, 6), **what))

    roster = job(reference.ROSTER, "backfill", season="2024-25", item=SAVED_TEAM).pull
    assert (roster.label, roster.season, roster.game_date, roster.is_backfill) == (
        "LAL",
        "2024-25",
        None,
        True,
    )
    assert job(reference.DETAILS, "backfill", item=SAVED_PLAYER).pull.label == SAVED_PLAYER
    live = job(reference.ROSTER, "scheduled", season="2026-27", item=SAVED_TEAM).pull
    assert not live.is_backfill
    assert job(reference.DRAFT, "scheduled").pull.label is None
    assert len(reference.TEAMS) == 30 and reference.TEAMS[SAVED_TEAM] == "LAL"

    with pytest.raises(SwishError, match="not the ID of one of the 30 teams"):
        reference.pull(
            reference.ROSTER, season="2024-25", item="12", reason="backfill", due_at=eastern(13, 6)
        )
    with pytest.raises(SwishError, match="is for a season"):
        reference.pull(reference.TOTALS, reason="backfill", due_at=eastern(13, 6))


def test_a_saved_roster_passes_its_check_and_reads_as_two_tables() -> None:
    assert reference.check(reference.ROSTER, "2024-25", SAVED_TEAM)(ROSTER) is None
    found = reference.tables(ROSTER)
    assert (len(found["CommonTeamRoster"]), len(found["Coaches"])) == (17, 8)
    first = found["CommonTeamRoster"][0]
    assert (first["PLAYER"], first["BIRTH_DATE"], first["HEIGHT"]) == (
        "Jarred Vanderbilt",
        "APR 03, 1999",
        "6-8",
    )
    assert found["Coaches"][0]["COACH_TYPE"] == "Head Coach"
    assert len(reference.players_in(reference.ROSTER, ROSTER)) == 17


def test_a_roster_that_is_not_the_one_asked_for_is_turned_down() -> None:
    def empty(whole: Any) -> None:
        whole["resultSets"][0]["rowSet"] = []

    def no_coaches(whole: Any) -> None:
        del whole["resultSets"][1]

    def no_player(whole: Any) -> None:
        whole["resultSets"][0]["rowSet"][3][14] = None

    def one_field_short(whole: Any) -> None:
        whole["resultSets"][0]["rowSet"][0].pop()

    check = reference.check(reference.ROSTER, "2024-25", SAVED_TEAM)
    assert check(changed(ROSTER, empty)) == "it lists no players"
    assert check(changed(ROSTER, no_coaches)) == "it has no Coaches table"
    assert check(changed(ROSTER, no_player)) == "it has a row with no PLAYER_ID"
    assert check(b"<html>Access Denied</html>") == "it is not valid JSON"
    assert str(check(b'{"Message": "An error has occurred."}')).startswith(
        "it doesn't have the shape of a stats.nba.com answer"
    )
    assert str(check(changed(ROSTER, one_field_short))).startswith("it doesn't have the shape")
    assert check(stats_answer("Other", ["A"], [[1]])) == "it has no CommonTeamRoster table"
    other_team = reference.check(reference.ROSTER, "2024-25", "1610612738")
    assert other_team(ROSTER) == f"it is the roster of team {SAVED_TEAM}, and 1610612738 was asked for"
    other_season = reference.check(reference.ROSTER, "2023-24", SAVED_TEAM)
    assert other_season(ROSTER) == "it is for the season that starts in 2024, and 2023-24 was asked for"


def test_the_other_files_are_checked_for_what_was_asked_and_for_being_whole() -> None:
    answers = SavedResponses().reference

    def answer(endpoint: str, season: str | None = None, item: str | None = None) -> bytes:
        pull = reference.pull(endpoint, season=season, item=item, reason="backfill", due_at=eastern(13, 6))
        return answers.get(reference.job_for_pull(pull).request).content

    combine = answer(reference.COMBINE, season="2024-25")
    assert reference.check(reference.COMBINE, "2024-25")(combine) is None
    assert (
        reference.check(reference.COMBINE, "2023-24")(combine)
        == "it is for the season that starts in 2024, and 2023-24 was asked for"
    )
    details = answer(reference.DETAILS, item=SAVED_PLAYER)
    assert reference.check(reference.DETAILS, item=SAVED_PLAYER)(details) is None
    assert reference.check(reference.DETAILS, item="77")(details) == "it is not the details of player 77"
    assert reference.check(reference.DRAFT)(answer(reference.DRAFT)) is None
    index = answer(reference.PLAYERS, season="2026-27")
    assert reference.check(reference.PLAYERS, "2026-27")(index) is None
    # Asked without its history, the index lists only this season's players.
    short = stats_answer("PlayerIndex", ["PERSON_ID"], [[number] for number in range(130)])
    assert (
        reference.check(reference.PLAYERS, "2026-27")(short)
        == "it lists 130 players, and a whole file has 3,000 or more"
    )

    totals = answer(reference.TOTALS, season="2025-26")
    assert reference.check(reference.TOTALS, "2025-26", finished=True)(totals) is None
    headers, few = ["PLAYER_ID", "GP", "MIN"], [[1, 2, 40.0]] * 120

    def of_season(season: str) -> bytes:
        return stats_answer("LeagueDashPlayerStats", headers, few, {"Season": season})

    # A season that has just begun lists few players. A finished one that does is not whole.
    assert reference.check(reference.TOTALS, "2026-27")(of_season("2026-27")) is None
    assert (
        reference.check(reference.TOTALS, "2025-26", finished=True)(of_season("2025-26"))
        == "it lists 120 players, and a whole file has 300 or more"
    )
    no_minutes = stats_answer("LeagueDashPlayerStats", ["PLAYER_ID", "GP"], [[1, 2]] * 400)
    assert reference.check(reference.TOTALS, "2025-26")(no_minutes) == "its rows have no games or minutes"
    # The rows don't say which season they are of, and another season's pass every other check.
    assert (
        reference.check(reference.TOTALS, "2025-26", finished=True)(
            answer(reference.TOTALS, season="2024-25")
        )
        == "it is for 2024-25, and 2025-26 was asked for"
    )
    nameless = stats_answer("LeagueDashPlayerStats", headers, few)
    assert (
        reference.check(reference.TOTALS, "2026-27")(nameless)
        == "it is for a season it does not name, and 2026-27 was asked for"
    )


# The day's plan.


def schedules(home: Path, transport: SavedResponses, time: FakeClock) -> list[schedule.Schedule]:
    paths = repo_paths(home)
    fetcher(home, transport, time).run([schedule.job(paths)])
    return schedule.load_all(paths)


def test_every_days_plan_holds_the_30_rosters_and_the_weekly_day_the_slow_files(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 6, 5))
    paths, saved_schedules = repo_paths(home), schedules(home, transport, time)

    plain = planner.plan_day(paths, FRIDAY, saved_schedules, DAILY, time.now(), write=False)
    assert not [pull for pull in plain.pulls if pull.collector == reference.COLLECTOR]

    friday = planner.plan_day(
        paths, FRIDAY, saved_schedules, DAILY, time.now(), write=False, reference_rules=REFERENCE
    )
    rosters = [pull for pull in friday.pulls if pull.collector == reference.COLLECTOR]
    assert len(rosters) == 30 and {pull.endpoint for pull in rosters} == {reference.ROSTER}
    # Each is its own pull, due when the day starts and gone when it ends.
    assert len({pull.key for pull in rosters}) == 30
    assert {pull.item for pull in rosters} == set(reference.TEAMS)
    first = next(pull for pull in rosters if pull.label == "ATL")
    assert (first.season, first.due_at, first.expires_at, first.timed) == (
        "2026-27",
        eastern(13, 6),
        eastern(14, 6),
        False,
    )
    assert first.key == "nba_stats/commonteamroster/1610612737/2026-11-13T11:00:00+00:00/scheduled"
    assert planner.host_of(first) == "stats.nba.com"
    # A pull that is about a game or a time keeps the key it had before rosters were planned.
    assert next(pull for pull in friday.pulls if pull.collector == "schedule").key == (
        "nba_live/scheduleleaguev2/-/2026-11-13T11:00:00+00:00/scheduled"
    )

    time.time = eastern(16, 6, 5)
    monday = planner.plan_day(
        paths, MONDAY, saved_schedules, DAILY, time.now(), write=False, reference_rules=REFERENCE
    )
    weekly = [
        pull
        for pull in monday.pulls
        if pull.collector == reference.COLLECTOR and pull.endpoint != reference.ROSTER
    ]
    assert [(pull.endpoint, pull.season) for pull in weekly] == [
        (reference.PLAYERS, "2026-27"),
        (reference.DRAFT, None),
        (reference.COMBINE, "2026-27"),
        (reference.TOTALS, "2026-27"),
    ]
    # They stay due until they are fetched, so a Monday slept through is made up for the next morning.
    assert all(pull.expires_at is None and pull.due_at == eastern(16, 6) for pull in weekly)
    assert sum(1 for pull in monday.pulls if pull.endpoint == reference.ROSTER) == 30


def test_a_day_that_is_over_gains_no_rosters_and_a_season_not_begun_no_totals(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(17, 6, 5))
    paths, saved_schedules = repo_paths(home), schedules(home, transport, time)

    # Planned on Tuesday, Monday is over: its rosters can't be fetched any more, its slow files can.
    monday = planner.plan_day(
        paths, MONDAY, saved_schedules, DAILY, time.now(), write=False, reference_rules=REFERENCE
    )
    kinds = Counter(pull.endpoint for pull in monday.pulls if pull.collector == reference.COLLECTOR)
    assert kinds == {reference.PLAYERS: 1, reference.DRAFT: 1, reference.COMBINE: 1, reference.TOTALS: 1}

    # In the summer the next season has no finished game, so its totals would list nobody.
    start = eastern(16, 6) + timedelta(days=245)
    july = start.date()
    assert july.weekday() == 0 and july.month == 7
    summer = reference.planned(july, start, start + timedelta(days=1), REFERENCE, saved_schedules)
    assert {pull.season for pull in summer if pull.season} == {"2027-28"}
    assert reference.TOTALS not in {pull.endpoint for pull in summer}
    assert sum(1 for pull in summer if pull.endpoint == reference.ROSTER) == 30


def run_daily(home: Path, transport: SavedResponses, time: FakeClock) -> daily.RunReport:
    transport.requests.clear()
    return daily.run(repo_paths(home), DAILY, fetcher(home, transport, time), time, reference_rules=REFERENCE)


def test_the_daily_run_saves_every_roster_once_a_day(home: Path, transport: SavedResponses) -> None:
    time = FakeClock(eastern(13, 6, 5))
    report = run_daily(home, transport, time)

    assert transport.asked().count(reference.ROSTER) == 30
    # The schedule, last night's games, the rosters and the transaction log.
    assert report.statuses(FRIDAY)[Status.DONE] == 1 + 32 + 30 + 1 and report.complete == [FRIDAY]
    lakers = [
        companion
        for file in companion_files(repo_paths(home))
        if (companion := read_companion(file)).endpoint == reference.ROSTER and companion.label == "LAL"
    ]
    assert [(each.season, each.reason, each.is_backfill) for each in lakers] == [
        ("2026-27", "scheduled", False)
    ]
    # It is filed under the day it was fetched on, and named for its team.
    assert lakers[0].path.startswith("nba_stats/commonteamroster/2026-27/2026-11-13/LAL_20261113T")
    assert lakers[0].params == {"LeagueID": "00", "Season": "2026-27", "TeamID": SAVED_TEAM}

    # A second run the same day asks for none of them again.
    time.time = eastern(13, 13, 0)
    run_daily(home, transport, time)
    assert reference.ROSTER not in transport.asked()

    # The next morning's answers are saved though nothing has changed, so the archive shows that each
    # roster was looked at that day.
    time.time = eastern(14, 6, 5)
    run_daily(home, transport, time)
    assert transport.asked().count(reference.ROSTER) == 30
    assert good_files(home)[reference.ROSTER] == 60


def test_an_empty_roster_is_turned_down_and_asked_for_again_until_its_day_ends(
    home: Path, transport: SavedResponses
) -> None:
    def empty(whole: Any) -> None:
        whole["resultSets"][0]["rowSet"] = []

    time = FakeClock(eastern(13, 6, 5))
    transport.instead[reference.ROSTER] = [Answer(200, changed(ROSTER, empty))]
    report = run_daily(home, transport, time)
    turned_down = [outcome for outcome in report.outcomes if outcome.result is Result.REJECTED]
    assert [outcome.detail for outcome in turned_down] == ["it lists no players"]
    assert report.statuses(FRIDAY)[Status.FAILED] == 1 and report.complete == []

    # The afternoon run asks for that one again.
    time.time = eastern(13, 13, 0)
    run_daily(home, transport, time)
    assert transport.asked().count(reference.ROSTER) == 1
    assert good_files(home)[reference.ROSTER] == 30


def test_rosters_the_host_never_gave_are_missed_once_their_day_is_over(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 6, 5))
    # The host stops answering at the rosters: after three requests in a row it is left alone.
    transport.instead[reference.ROSTER] = [NoAnswerError("timed out")] * 3
    report = run_daily(home, transport, time)
    # The rosters come after last night's games, so those were in before the host stopped. The
    # transaction log, from the same host, is left too.
    assert report.statuses(FRIDAY) == {Status.DONE: 33, Status.FAILED: 1, Status.PENDING: 30}

    time.time = eastern(14, 6, 5)
    report = run_daily(home, transport, time)
    # Friday's is not asked for on Saturday: the answer would be Saturday's roster.
    assert transport.asked().count(reference.ROSTER) == 30
    # Friday needs nothing more, so the run starts at Saturday.
    assert [work.day for work in report.days] == [date(2026, 11, 14)]
    paths = repo_paths(home)
    plan = plans.read_plan(paths, FRIDAY)
    assert plan is not None
    standings = planner.standings(paths, plan, DAILY, time.now())
    assert Counter(standing.status for standing in standings.values()) == {Status.DONE: 33, Status.MISSED: 31}


def test_a_monday_slept_through_gets_its_weekly_files_the_next_morning(
    home: Path, transport: SavedResponses
) -> None:
    run_daily(home, transport, FakeClock(eastern(15, 6, 5)))
    report = run_daily(home, transport, FakeClock(eastern(17, 6, 5)))

    assert [work.day for work in report.days] == [MONDAY, date(2026, 11, 17)]
    asked = Counter(transport.asked("stats.nba.com"))
    weekly = (reference.PLAYERS, reference.DRAFT, reference.COMBINE, reference.TOTALS)
    assert [asked[endpoint] for endpoint in weekly] == [1, 1, 1, 1]
    # Only Tuesday's rosters: Monday's can't be had any more, so Monday's plan never lists them.
    assert asked[reference.ROSTER] == 30
    monday = plans.read_plan(repo_paths(home), MONDAY)
    assert monday is not None and not [pull for pull in monday.pulls if pull.endpoint == reference.ROSTER]
    assert MONDAY in report.complete
    filed = [
        read_companion(file).path
        for file in companion_files(repo_paths(home))
        if read_companion(file).endpoint in weekly
    ]
    assert sorted(path.rsplit("/", 1)[0] for path in filed) == [
        "nba_stats/draftcombinestats/2026-27/2026-11-17",
        "nba_stats/drafthistory/no-season/2026-11-17",
        "nba_stats/leaguedashplayerstats/2026-27/2026-11-17",
        "nba_stats/playerindex/2026-27/2026-11-17",
    ]


# The backfill.


def backfill(home: Path, transport: SavedResponses, time: FakeClock, **how: Any) -> Report:
    transport.requests.clear()
    return reference_backfill.run(
        repo_paths(home), REFERENCE, fetcher(home, transport, time), time, "2026-27", **how
    )


def test_the_backfill_lists_the_files_of_every_finished_season_newest_first() -> None:
    pulls = reference.past(REFERENCE, "2026-27", eastern(13, 6))

    assert len(pulls) == FILES and {pull.reason for pull in pulls} == {"backfill"}
    assert [(pull.endpoint, pull.season) for pull in pulls[:8]] == [
        (reference.PLAYERS, "2026-27"),
        (reference.DRAFT, None),
        (reference.TOTALS, "2025-26"),
        (reference.TOTALS, "2024-25"),
        # The combine is held before its season starts, so this season's is there to fetch.
        (reference.COMBINE, "2026-27"),
        (reference.COMBINE, "2025-26"),
        (reference.COMBINE, "2024-25"),
        (reference.COMBINE, "2023-24"),
    ]
    rosters = pulls[8:]
    assert [pull.season for pull in rosters] == ["2025-26"] * 30 + ["2024-25"] * 30

    one = reference.past(REFERENCE, "2026-27", eastern(13, 6), only=["2025-26"])
    assert Counter(pull.endpoint for pull in one) == {
        reference.PLAYERS: 1,
        reference.DRAFT: 1,
        reference.TOTALS: 1,
        reference.COMBINE: 1,
        reference.ROSTER: 30,
    }
    assert reference.seasons_between("2010-11", "2025-26")[::15] == ["2010-11", "2025-26"]
    assert reference.before("2000-01") == "1999-00"


def test_a_dry_run_counts_and_fetches_nothing(home: Path, transport: SavedResponses) -> None:
    heard: list[Report] = []
    report = backfill(home, transport, FakeClock(eastern(13, 9)), dry_run=True, on_survey=heard.append)

    assert heard == [report] and transport.requests == []
    assert len(report.files) == len(report.to_fetch) == FILES
    assert report.details is None and report.ended == []


def test_the_backfill_fetches_every_file_then_the_players_no_roster_lists(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 9))
    counted: list[int] = []
    report = backfill(
        home, transport, time, on_details=lambda found: counted.append(len(found.details or []))
    )

    # The stand-in's season totals list three players who are on no roster.
    assert counted == [3]
    assert [ask.pull.item for ask in report.details or []] == ["9001", "9002", "9003"]
    assert len(report.ended) == FILES + 3 and all(outcome.done for _, outcome in report.ended)
    assert good_files(home) == {
        reference.PLAYERS: 1,
        reference.DRAFT: 1,
        reference.TOTALS: 2,
        reference.COMBINE: 4,
        reference.ROSTER: 60,
        reference.DETAILS: 3,
    }
    asked = transport.asked()
    assert asked[:2] == [reference.PLAYERS, reference.DRAFT] and asked[-3:] == [reference.DETAILS] * 3
    one = next(
        read_companion(file)
        for file in companion_files(repo_paths(home))
        if read_companion(file).endpoint == reference.DETAILS
    )
    assert one.path.startswith("nba_stats/commonplayerinfo/no-season/2026-11-13/9001_")
    assert (one.is_backfill, one.reason, one.params["PlayerID"]) == (True, "backfill", "9001")

    # The archive is the record: a second run finds everything saved and asks for nothing.
    again = backfill(home, transport, time)
    assert transport.requests == [] and again.to_fetch == [] and again.ended == []
    assert {ask.where for ask in [*again.files, *(again.details or [])]} == {Where.SAVED}


def test_the_season_under_way_adds_nobody_to_the_players_asked_for_one_by_one(
    home: Path, transport: SavedResponses
) -> None:
    # On Monday the daily run fetches this season's totals. They list a player who was signed and waived
    # since the season began, so he is on no roster.
    transport.reference.waived.append(9004)
    run_daily(home, transport, FakeClock(eastern(16, 6, 5)))
    assert good_files(home)[reference.TOTALS] == 1
    transport.reference.waived.remove(9004)
    report = backfill(home, transport, FakeClock(eastern(16, 9)))
    assert [ask.pull.item for ask in report.details or []] == ["9001", "9002", "9003"]


def test_a_stopped_backfill_carries_on_and_counts_the_players_only_once_all_is_saved(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 9))
    # The host stops answering at the roster files: three requests in a row get nothing.
    transport.instead[reference.ROSTER] = [NoAnswerError("timed out")] * 3
    first = backfill(home, transport, time)

    results = Counter(outcome.result for _, outcome in first.ended)
    assert results[Result.SAVED] == 8 and results[Result.FAILED] == 1
    assert results[Result.STOPPED] == 59
    # With rosters missing, nearly everyone would look to be on no roster, so nobody is asked for.
    assert first.details is None and reference.DETAILS not in transport.asked()

    time.advance(3700)
    second = backfill(home, transport, time)
    assert Counter(ask.where for ask in second.files) == {Where.SAVED: 8, Where.TO_FETCH: 60}
    assert len(second.ended) == 60 + 3 and all(outcome.done for _, outcome in second.ended)
    assert good_files(home)[reference.ROSTER] == 60 and good_files(home)[reference.DETAILS] == 3


def test_a_run_for_one_season_leaves_the_players_alone(home: Path, transport: SavedResponses) -> None:
    report = backfill(home, transport, FakeClock(eastern(13, 9)), only=["2025-26"])

    assert len(report.ended) == 34 and report.details is None
    assert reference.DETAILS not in transport.asked()
    assert {
        read_companion(file).season
        for file in companion_files(repo_paths(home))
        if read_companion(file).endpoint == reference.ROSTER
    } == {"2025-26"}


def test_a_player_on_a_roster_of_any_saved_season_is_not_asked_for(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 6, 5))
    # The morning's poll saved this season's rosters, and one of them lists a player the past
    # seasons' rosters don't.
    signed = 9002

    def with_him(whole: Any) -> None:
        whole["resultSets"][0]["rowSet"][0][14] = signed

    lakers = transport.reference.roster(SAVED_TEAM, "2026-27")
    transport.instead[reference.ROSTER] = [
        Answer(200, lakers if team == SAVED_TEAM else transport.reference.roster(team, "2026-27"))
        for team in reference.TEAMS
    ]
    position = list(reference.TEAMS).index(SAVED_TEAM)
    transport.instead[reference.ROSTER][position] = Answer(200, changed(lakers, with_him))
    run_daily(home, transport, time)

    report = backfill(home, transport, time)
    # 9002 has a birth date on this season's roster. The player he replaced there is on the Lakers'
    # past rosters, so he isn't asked for either.
    assert [ask.pull.item for ask in report.details or []] == ["9001", "9003"]
    # This season's rosters are the daily run's, not the backfill's.
    assert good_files(home)[reference.ROSTER] == 30 + 60


def test_a_file_that_is_turned_down_is_asked_for_again_by_the_next_run(
    home: Path, transport: SavedResponses
) -> None:
    time = FakeClock(eastern(13, 9))
    transport.instead[reference.DRAFT] = [Answer(200, stats_answer("DraftHistory", ["PERSON_ID"], [[1]]))]
    first = backfill(home, transport, time)

    turned_down = [(pull.endpoint, outcome.detail) for pull, outcome in first.ended if not outcome.done]
    assert turned_down == [(reference.DRAFT, "it lists 1 players, and a whole file has 5,000 or more")]
    # The draft history has nothing to do with who is on a roster, so the players were still counted.
    assert len(first.details or []) == 3

    second = backfill(home, transport, time)
    assert transport.asked() == [reference.DRAFT] and second.ended[0][1].done


# The commands.


@pytest.fixture
def typed(monkeypatch: pytest.MonkeyPatch, transport: SavedResponses) -> FakeClock:
    """Saved responses and a clock in place of the real ones, for a command typed at five past six on
    Friday morning, Eastern."""
    time = FakeClock(eastern(13, 6, 5))
    monkeypatch.setattr(cli, "new_transport", lambda: transport)
    monkeypatch.setattr(cli, "new_clock", lambda: time)
    monkeypatch.setattr(cli, "keep_awake", lambda: None)
    assert CliRunner().invoke(app, ["doctor"]).exit_code == 0
    assert CliRunner().invoke(app, ["db", "migrate"]).exit_code == 0
    return time


def run(*arguments: str, code: int = 0) -> str:
    result = CliRunner().invoke(app, ["collect", *arguments])
    assert result.exit_code == code, result.output
    if isinstance(result.exception, SwishError):
        return result.output + str(result.exception)
    return result.output


def test_the_daily_command_counts_the_rosters_and_fetches_them(
    home: Path, transport: SavedResponses, typed: FakeClock
) -> None:
    output = run("daily")

    assert "  2026-11-13    64 pulls: 1 done, 63 pending. 63 to fetch." in output
    assert "      team rosters: 30 to fetch\n" in output
    assert "      transaction log: 1 to fetch\n" in output
    assert "63 pulls to fetch: 4 from cdn.nba.com, 59 from stats.nba.com. That takes about " in output
    assert "63 pulls: 63 saved, 0 turned down, 0 failed, 0 not tried." in output
    plan = run("plan")
    assert "    team rosters      30: 30 done\n" in plan
    # The morning's transaction log is in, and the afternoon's is still to come.
    assert "    transaction log    2: 1 done, 1 to come\n" in plan
    assert "LAL roster 2026-27  1 try" in run("plan", "--all")

    again = run("daily")
    assert "64 done" in again and "team rosters" not in again and "Nothing to fetch." in again


def test_the_daily_command_names_a_roster_that_failed_and_a_mondays_slow_files(
    home: Path, transport: SavedResponses, typed: FakeClock
) -> None:
    run("daily")
    typed.time = eastern(16, 6, 5)
    transport.instead[reference.ROSTER] = [Answer(200, b"<html>Access Denied</html>")]
    output = run("daily")

    assert "      team rosters: 30 to fetch\n      reference files: 4 to fetch\n" in output
    assert "  ATL roster 2026-27: it is not valid JSON\n" in output
    plan = run("plan")
    assert "    reference files    4: 4 done\n" in plan
    assert "    team rosters      30: 29 done, 1 failed\n" in plan
    assert "ATL roster 2026-27  1 try: it is not valid JSON" in plan


def test_the_backfill_command_says_what_there_is_and_a_dry_run_fetches_nothing(
    home: Path, transport: SavedResponses, typed: FakeClock
) -> None:
    output = run("backfill", "reference", "--dry-run")

    assert (
        "Reference backfill: 2010-11 to 2025-26. Rosters and season totals go back to 2010-11, the draft "
        "combine to 2000-01.\n"
    ) in output
    assert "  player index        1: 1 to fetch\n" in output
    assert "  draft history       1: 1 to fetch\n" in output
    assert "  season totals      16: 16 to fetch\n" in output
    assert "  draft combine      27: 27 to fetch\n" in output
    assert "  team rosters      480: 480 to fetch\n" in output
    assert "Player details, for those who played and are on no roster, are counted once" in output
    assert "To fetch: 525 files from stats.nba.com. That takes about 18 minutes.\n" in output
    assert output.endswith("Dry run: nothing was fetched.\n")
    assert transport.requests == [] and good_files(home) == {}

    assert '"1999-00" is not a season the backfill covers. It fetches 2000-01 to 2026-27.' in run(
        "backfill", "reference", "--season", "1999-00", code=1
    )


def test_the_backfill_command_fetches_a_season_and_says_how_each_group_ended(
    home: Path, transport: SavedResponses, typed: FakeClock
) -> None:
    transport.instead[reference.COMBINE] = [Answer(200, b"{}")]
    output = run("backfill", "reference", "--season", "2025-26")

    assert "Reference backfill: 2025-26 only." in output
    assert "  team rosters       30: 30 to fetch\n" in output
    assert "  Player details are left to a run of every season.\n" in output
    assert "[1/5] player index: 1 saved\n" in output
    assert "[2/5] draft history: 1 saved\n" in output
    assert "[3/5] season totals: 1 saved\n" in output
    assert (
        "[4/5] draft combine: 1 turned down\n      draft combine 2025-26: it doesn't have the shape" in output
    )
    assert "[5/5] 2025-26 team rosters: 30 saved\n" in output
    assert "34 files: 33 saved, 1 turned down.\n" in output
    assert "is asked for again by the next run." in output
    assert "Run the same command again to fetch what is missing." in output

    again = run("backfill", "reference", "--season", "2025-26")
    assert "  draft combine       1: 1 to fetch\n" in again and "[1/1] draft combine: 1 saved\n" in again
    assert "  team rosters       30: 30 saved\n" in again
    assert "Nothing is left to fetch." in run("backfill", "reference", "--season", "2025-26")
    # The files are in the database's list of files, the turned-down combine among them.
    with visit(repo_paths(home)) as db:
        assert len(db.execute(queries.KNOWN_FILES).fetchall()) == 34 + 1


def test_the_backfill_command_ends_with_an_error_when_the_host_stops_answering(
    home: Path, transport: SavedResponses, typed: FakeClock
) -> None:
    transport.instead[reference.ROSTER] = [NoAnswerError("timed out")] * 3
    output = run("backfill", "reference", "--season", "2025-26", code=1)

    assert "  stats.nba.com gave no answer" not in output
    assert "[5/5] 2025-26 team rosters: 1 failed, 29 not tried\n" in output
    assert "34 files: 4 saved, 1 failed, 29 not tried.\n" in output
    assert "stats.nba.com failed several requests in a row, so swish is leaving it alone until" in output
    assert "Run the same command again after that." in output


def test_the_backfill_command_makes_way_for_a_deploy_and_carries_on_after_it(
    home: Path, transport: SavedResponses, typed: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as deploying:
        a_deploy_holds(deploying, lambda: len(transport.requests) >= 6)
        output = run("backfill", "reference", "--season", "2025-26", code=1)
    assert "A deploy is waiting to move the live copy, so this run ended early. What was fetched is" in output
    assert len(transport.requests) == 6
    assert "28 files: 28 saved.\n" in run("backfill", "reference", "--season", "2025-26")


def test_a_backfill_that_begins_with_a_season_to_come_says_so(
    home: Path, transport: SavedResponses, typed: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reference, "seasons_between", lambda first, last: [])
    output = run("backfill", "reference", "--season", "2025-26", code=1)
    assert "The backfill covers no season yet: config/collectors.toml has it begin with 2000-01" in output
    assert "the season now is 2026-27." in output and transport.requests == []


def test_a_second_backfill_of_the_reference_files_is_refused_and_a_dry_run_is_not(
    home: Path, transport: SavedResponses, typed: FakeClock
) -> None:
    with another_backfill(repo_paths(home), "reference"):
        output = run("backfill", "reference", "--season", "2025-26", code=1)
        assert "Another program is already running the reference backfill in test, and two at once" in output
        assert transport.requests == []
        assert "30 to fetch" in run("backfill", "reference", "--season", "2025-26", "--dry-run")
