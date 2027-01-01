"""The watch on game files: a file that is missing or incomplete is asked for again once a day, listed
as a gap when asking doesn't help, and asked for once more much later."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from swish.archive import Archive, Companion, Pull, Reply, Saved
from swish.collectors import audit, daily, gaps, planner, plans, watch
from swish.collectors.daily import RunReport
from swish.collectors.fetcher import Fetcher
from swish.collectors.gaps import Gap, Gaps, Kind
from swish.collectors.planner import Status
from swish.collectors.sources import games, schedule
from swish.common import Environment, GapSettings
from tests.collectors.helpers import (
    DAILY,
    GAPS,
    SETTINGS,
    STATS_GAME,
    SavedResponses,
    changed,
    eastern,
    endpoint_of,
    game_of,
    saved,
    two_games_a_day,
)
from tests.helpers import FakeClock, make_paths, repo_paths

THURSDAY = date(2026, 11, 12)
HUSTLE, MATCHUPS = "boxscorehustlev2", "boxscorematchupsv3"
SUMMARY = "boxscoresummaryv3"
ROTATION = "gamerotation"
WITH_MINUTES = ("boxscoretraditionalv3", "boxscoreplayertrackv3", HUSTLE)
NOT_THERE = "the away team has no players listed"


@pytest.fixture
def transport() -> SavedResponses:
    responses = SavedResponses()
    responses.schedule = two_games_a_day()
    return responses


@pytest.fixture(autouse=True)
def by_hand(monkeypatch: pytest.MonkeyPatch) -> list[Gap]:
    """The rows a person listed, in place of the repository's own. A test adds to them."""
    rows: list[Gap] = []
    monkeypatch.setattr(gaps, "load_seed", lambda paths: Gaps(tuple(rows)))
    return rows


def stats_file(endpoint: str, game_id: str, change: Any) -> bytes:
    return changed(saved(f"nba_stats/{endpoint}_{STATS_GAME}"), change).replace(
        STATS_GAME.encode(), game_id.encode()
    )


def all_zero(whole: Any) -> None:
    for side in ("awayTeam", "homeTeam"):
        statistics = whole["boxScoreHustle"][side]["statistics"]
        for name in statistics:
            if name not in ("minutes", "points"):
                statistics[name] = 0


def no_away_players(whole: Any) -> None:
    whole["boxScoreMatchups"]["awayTeam"]["players"] = []


def no_away_players_tracked(whole: Any) -> None:
    whole["boxScorePlayerTrack"]["awayTeam"]["players"] = []


def no_away_hustle(whole: Any) -> None:
    whole["boxScoreHustle"]["awayTeam"]["players"] = []


def a_stint_short(whole: Any) -> None:
    whole["resultSets"][0]["rowSet"].pop()


def thursdays(transport: SavedResponses) -> list[str]:
    """The IDs of Thursday's two games."""
    return [game.game_id for game in schedule.read(transport.schedule).games if game.day == THURSDAY]


def morning(
    home: Path, transport: SavedResponses, day: int, rules: GapSettings = GAPS, hour: int = 6
) -> RunReport:
    """The daily run of a November morning."""
    paths, time = repo_paths(home), FakeClock(eastern(day, hour, 5))
    fetcher = Fetcher(paths, SETTINGS, Archive(paths, time), transport, time)
    transport.requests.clear()
    return daily.run(paths, DAILY, fetcher, time, gap_rules=rules)


def asked_for(transport: SavedResponses, endpoint: str, game_id: str) -> int:
    """How often the last run asked for one file of one game."""
    return sum(
        1
        for request in transport.requests
        if endpoint_of(request) == endpoint and game_of(request) == game_id
    )


def asking_again(home: Path, day: int) -> list[tuple[str | None, str, str]]:
    plan = plans.read_plan(repo_paths(home), date(2026, 11, day))
    assert plan is not None
    return [
        (pull.game_id, pull.endpoint, pull.reason) for pull in plan.pulls if pull.reason in watch.ASKS_AGAIN
    ]


def test_a_file_that_stays_incomplete_is_asked_for_once_a_day_and_listed_after_a_week_of_asking(
    home: Path, transport: SavedResponses
) -> None:
    game, other = thursdays(transport)
    transport.for_game[HUSTLE, game] = stats_file(HUSTLE, game, all_zero)
    paths = repo_paths(home)

    # Friday's first pull and Saturday's second pull are the daily run's own. From Sunday the file is
    # asked for again, once a day, and nothing is listed while it has been asked for on fewer than
    # seven days.
    for day in range(13, 19):
        report = morning(home, transport, day)
        assert asked_for(transport, HUSTLE, game) == 1, day
        assert asking_again(home, day) == ([(game, HUSTLE, "recheck")] if day >= 15 else []), day
        assert (report.settled.listed, report.settled.withdrawn) == ([], [])
    assert gaps.load(paths).of("nba_stats", HUSTLE, game) is None

    # Thursday is the seventh day. The run asks once more and then lists the file, with what it found.
    report = morning(home, transport, 19)
    assert asked_for(transport, HUSTLE, game) == 1
    [listed] = report.settled.listed
    assert listed == gaps.load(paths).of("nba_stats", HUSTLE, game)
    assert (listed.kind, listed.automatic, listed.checked_on) == (Kind.HOLLOW, True, date(2026, 11, 19))
    assert listed.game_date == THURSDAY and " at " in listed.game
    assert listed.reason == (
        "Every hustle statistic is zero. The newest copy still reads so, after the 7 days it was asked "
        "for, from 2026-11-13 to 2026-11-19. Listed by swish."
    )

    # From then on it is a known gap: not asked for, not listed twice, and the audit has it as known.
    report = morning(home, transport, 20)
    assert asked_for(transport, HUSTLE, game) == 0 and asking_again(home, 20) == []
    assert report.settled.listed == []
    found = audit.audit(paths, THURSDAY, THURSDAY)
    assert [(each.game.game_id, each.known) for each in found.findings] == [(game, True)]
    # The other game's file was whole all along, and never asked for a third time.
    assert gaps.load(paths).of("nba_stats", HUSTLE, other) is None
    # No pull that asked again is left as missed or pending.
    for planned_day in plans.days(paths):
        plan = plans.read_plan(paths, planned_day)
        assert plan is not None
        standings = planner.standings(paths, plan, DAILY, eastern(21, 7))
        assert {standing.status for standing in standings.values()} <= {Status.DONE, Status.UNCHANGED}


def test_a_file_that_comes_whole_is_asked_for_no_more(home: Path, transport: SavedResponses) -> None:
    game, _ = thursdays(transport)
    transport.for_game[HUSTLE, game] = stats_file(HUSTLE, game, all_zero)
    for day in (13, 14, 15):
        morning(home, transport, day)
    assert asking_again(home, 15) == [(game, HUSTLE, "recheck")]

    # On Monday the NBA has charted the game.
    del transport.for_game[HUSTLE, game]
    report = morning(home, transport, 16)
    assert asked_for(transport, HUSTLE, game) == 1
    assert audit.audit(repo_paths(home), THURSDAY, THURSDAY).findings == ()

    for day in range(17, 22):
        report = morning(home, transport, day)
        assert asked_for(transport, HUSTLE, game) == 0 and asking_again(home, day) == []
        assert report.settled.listed == []


def test_a_corrected_rotation_has_the_games_box_scores_asked_for_once_more(
    home: Path, transport: SavedResponses
) -> None:
    game, other = thursdays(transport)
    transport.for_game[ROTATION, game] = stats_file(ROTATION, game, a_stint_short)
    for day in (13, 14, 15):
        morning(home, transport, day)
    assert asking_again(home, 15) == [(game, ROTATION, "recheck")]

    # On Monday the rotation is whole. Its box scores had their last pull on Saturday, so the next run
    # asks for the three that have minutes, and for nothing of the other game.
    del transport.for_game[ROTATION, game]
    morning(home, transport, 16)
    morning(home, transport, 16, hour=13)
    for endpoint in WITH_MINUTES:
        assert (asked_for(transport, endpoint, game), asked_for(transport, endpoint, other)) == (1, 0)
    assert asked_for(transport, ROTATION, game) == 0
    assert asking_again(home, 16) == [(game, endpoint, "recheck") for endpoint in (ROTATION, *WITH_MINUTES)]

    # They came as they were. That is an answer too, and they aren't asked for again or listed.
    for day in (17, 18):
        report = morning(home, transport, day)
        assert asking_again(home, day) == []
        assert report.settled.listed == []


def test_a_box_score_turned_down_after_the_correction_is_asked_for_again_until_a_good_one_comes(
    home: Path, transport: SavedResponses
) -> None:
    game, _ = thursdays(transport)
    transport.for_game[ROTATION, game] = stats_file(ROTATION, game, a_stint_short)
    for day in (13, 14, 15):
        morning(home, transport, day)
    del transport.for_game[ROTATION, game]
    tracking = WITH_MINUTES[1]
    transport.for_game[tracking, game] = stats_file(tracking, game, no_away_players_tracked)
    morning(home, transport, 16)
    morning(home, transport, 16, hour=13)
    assert asked_for(transport, tracking, game) == 1

    # The other two came whole. This one was turned down, so the next day asks for it alone.
    report = morning(home, transport, 17)
    assert asking_again(home, 17) == [(game, tracking, "recheck")]
    assert asked_for(transport, tracking, game) == 1 and report.settled.listed == []

    del transport.for_game[tracking, game]
    morning(home, transport, 18)
    assert asking_again(home, 18) == [(game, tracking, "recheck")]
    morning(home, transport, 19)
    assert asking_again(home, 19) == []


def test_a_rotation_that_stays_wrong_has_no_box_score_asked_for(
    home: Path, transport: SavedResponses
) -> None:
    game, _ = thursdays(transport)
    transport.for_game[ROTATION, game] = stats_file(ROTATION, game, a_stint_short)
    for day in range(13, 18):
        morning(home, transport, day)
    assert asking_again(home, 17) == [(game, ROTATION, "recheck")]


def test_a_file_the_nba_never_has_is_asked_for_once_a_day_and_listed_as_unavailable(
    home: Path, transport: SavedResponses
) -> None:
    game, _ = thursdays(transport)
    transport.for_game[MATCHUPS, game] = stats_file(MATCHUPS, game, no_away_players)
    paths = repo_paths(home)

    # The first pull, its try a day later, the second pull and the pulls that ask again never ask for
    # the file twice on one day.
    for day in range(13, 19):
        report = morning(home, transport, day)
        assert asked_for(transport, MATCHUPS, game) == 1, day
        assert report.settled.listed == []
    report = morning(home, transport, 19)
    [listed] = report.settled.listed
    assert (listed.kind, listed.endpoint, listed.game_id) == (Kind.UNAVAILABLE, MATCHUPS, game)
    assert listed.reason == (
        "The NBA's answer was turned down on each of the 7 days it was asked for, from 2026-11-13 to "
        f"2026-11-19: {NOT_THERE}. Listed by swish."
    )

    # The games collector no longer asks for it, and the audit doesn't call it missing.
    assert gaps.load(paths).unavailable("nba_stats", MATCHUPS, game)
    morning(home, transport, 20)
    assert asked_for(transport, MATCHUPS, game) == 0
    found = audit.audit(paths, THURSDAY, THURSDAY)
    assert (found.missing, found.stale) == ((), ())
    plan = games.plan(paths, THURSDAY, THURSDAY)
    assert MATCHUPS not in {job.pull.endpoint for job in plan.jobs if job.pull.game_id == game}
    # A pull that asked again and was turned down is not a missed pull.
    for planned_day in plans.days(paths):
        plan_of_day = plans.read_plan(paths, planned_day)
        assert plan_of_day is not None
        standings = planner.standings(paths, plan_of_day, DAILY, eastern(21, 7))
        assert Status.MISSED not in {standing.status for standing in standings.values()}, planned_day


def test_a_file_the_nba_says_it_does_not_have_keeps_no_day_open_and_is_listed_after_a_week(
    home: Path, transport: SavedResponses
) -> None:
    game, _ = thursdays(transport)
    transport.gone.add((MATCHUPS, game))
    paths = repo_paths(home)

    for day in range(13, 19):
        report = morning(home, transport, day)
        assert asked_for(transport, MATCHUPS, game) == 1, day
        assert report.settled.listed == []
        # An answer of "no such file" leaves no copy behind, and its day still counts as one of asking.
        assert asking_again(home, day) == ([(game, MATCHUPS, "recheck")] if day >= 15 else []), day
    # Friday's pull was given up once it was told so again a day later, and its day was complete then.
    friday = plans.read_plan(paths, date(2026, 11, 13))
    assert friday is not None and friday.complete
    [pull] = [each for each in friday.pulls if (each.game_id, each.endpoint) == (game, MATCHUPS)]
    standing = planner.standings(paths, friday, DAILY, eastern(18, 7))[pull.key]
    assert standing.status is Status.UNAVAILABLE
    assert report.first_day == date(2026, 11, 18)

    [listed] = morning(home, transport, 19).settled.listed
    assert (listed.kind, listed.endpoint, listed.game_id) == (Kind.UNAVAILABLE, MATCHUPS, game)
    assert listed.reason == (
        "The NBA's answer was turned down on each of the 7 days it was asked for, from 2026-11-13 to "
        "2026-11-19: stats.nba.com has no such file (404). Listed by swish."
    )
    # It is asked for again a set time after the last answer, whatever the answer was, and not daily.
    rules = GAPS.model_copy(update={"reask_after_days": 3})
    asked = []
    for day in range(20, 26):
        morning(home, transport, day, rules)
        asked.append(asking_again(home, day))
    assert asked == [[], [], [(game, MATCHUPS, "reask")], [], [], [(game, MATCHUPS, "reask")]]


def test_an_error_page_or_a_run_past_midnight_adds_no_day_of_asking(home: Path) -> None:
    paths, pull = repo_paths(home), Pull("nba_stats", MATCHUPS, game_id=STATS_GAME, season="2025-26")

    def turned_down(at: datetime, reason: str) -> Companion:
        kept = Archive(paths, FakeClock(at)).save(pull, Reply(b"{}", "json", fetched_at=at), rejected=reason)
        assert isinstance(kept, Saved)
        return kept.companion

    copies = [
        turned_down(eastern(13, 6, 5), NOT_THERE),
        # A run that began in the evening and was still at it after midnight.
        turned_down(eastern(14, 23, 50), NOT_THERE),
        turned_down(eastern(15, 1, 20), NOT_THERE),
        # A page from a machine in front of the NBA's says nothing of the file.
        turned_down(eastern(16, 6, 5), games.NOT_JSON),
    ]
    assert watch._days(copies) == {date(2026, 11, 13), date(2026, 11, 14)}


def test_a_rotation_that_comes_days_late_has_the_games_box_scores_asked_for_once_more(
    home: Path, transport: SavedResponses
) -> None:
    game, other = thursdays(transport)
    transport.gone.add((ROTATION, game))
    for day in (13, 14, 15):
        morning(home, transport, day)
    assert asking_again(home, 15) == [(game, ROTATION, "recheck")]

    # The box scores were saved on Friday and Saturday, and the rotation first comes on Monday.
    transport.gone.clear()
    morning(home, transport, 16)
    morning(home, transport, 16, hour=13)
    for endpoint in WITH_MINUTES:
        assert (asked_for(transport, endpoint, game), asked_for(transport, endpoint, other)) == (1, 0)
    for day in (17, 18):
        morning(home, transport, day)
        assert asking_again(home, day) == []


def test_a_rotation_corrected_by_its_second_pull_takes_a_box_score_with_it_that_was_turned_down(
    home: Path, transport: SavedResponses
) -> None:
    game, _ = thursdays(transport)
    tracking = WITH_MINUTES[1]
    transport.for_game[ROTATION, game] = stats_file(ROTATION, game, a_stint_short)
    morning(home, transport, 13)
    # Saturday's second pulls bring the whole rotation and two of the box scores. They came together, so
    # those two are of the same game as the NBA has it now. The third was turned down.
    del transport.for_game[ROTATION, game]
    transport.for_game[tracking, game] = stats_file(tracking, game, no_away_players_tracked)
    morning(home, transport, 14)
    del transport.for_game[tracking, game]
    morning(home, transport, 15)
    assert asking_again(home, 15) == [(game, tracking, "recheck")]
    morning(home, transport, 16)
    assert asking_again(home, 16) == []


def test_a_box_score_listed_as_unavailable_is_asked_for_once_more_when_the_rotation_is_corrected(
    home: Path, transport: SavedResponses, by_hand: list[Gap]
) -> None:
    game, _ = thursdays(transport)
    row = unavailable(game, date(2026, 11, 13))
    by_hand.append(replace(row, endpoint=HUSTLE))
    transport.for_game[HUSTLE, game] = stats_file(HUSTLE, game, no_away_hustle)
    transport.for_game[ROTATION, game] = stats_file(ROTATION, game, a_stint_short)
    for day in (13, 14, 15):
        morning(home, transport, day)
    del transport.for_game[ROTATION, game]
    morning(home, transport, 16)
    morning(home, transport, 16, hour=13)
    assert asked_for(transport, HUSTLE, game) == 1
    # It isn't there now either. One answer is enough for a file that is on the list.
    for day in (17, 18):
        morning(home, transport, day)
        assert asking_again(home, day) == []


def test_after_days_asleep_one_fetch_serves_the_second_pull_and_the_pull_that_asks_again(
    home: Path, transport: SavedResponses
) -> None:
    game, _ = thursdays(transport)
    transport.for_game[HUSTLE, game] = stats_file(HUSTLE, game, all_zero)
    morning(home, transport, 13)

    # Nothing runs on Saturday. On Sunday the file's second pull, in Saturday's plan, is still to make,
    # and Sunday's plan asks for the file again. It is fetched once, and both pulls are done.
    report = morning(home, transport, 15)
    assert asked_for(transport, HUSTLE, game) == 1
    assert asking_again(home, 15) == [(game, HUSTLE, "recheck")]
    assert report.statuses(date(2026, 11, 15)) == {Status.DONE: len(report.days[-1].plan.pulls)}


def test_a_game_that_was_never_collected_is_left_to_the_games_collector(
    home: Path, transport: SavedResponses
) -> None:
    # The first run is on Sunday. Thursday's games were never fetched, and their days are past.
    report = morning(home, transport, 15)
    assert asking_again(home, 15) == []
    found = audit.audit(repo_paths(home), date(2026, 11, 9), date(2026, 11, 14))
    never = {each.game.day for each in found.missing if not each.collected}
    assert THURSDAY in never and all(not each.collected for each in found.missing)
    assert watch.open_files(repo_paths(home), found) == []
    assert report.settled == watch.Settled()


def test_no_more_files_are_asked_for_again_in_a_day_than_the_limit(
    home: Path, transport: SavedResponses
) -> None:
    first, second = thursdays(transport)
    for game in (first, second):
        transport.for_game[HUSTLE, game] = stats_file(HUSTLE, game, all_zero)
    one_a_day = GAPS.model_copy(update={"recheck_at_most": 1})
    for day in (13, 14):
        morning(home, transport, day, one_a_day)

    morning(home, transport, 15, one_a_day)
    assert asking_again(home, 15) == [(first, HUSTLE, "recheck")]
    # A second run on the same day adds no second file.
    morning(home, transport, 15, one_a_day, hour=9)
    assert asking_again(home, 15) == [(first, HUSTLE, "recheck")]


def test_when_too_many_files_are_open_at_once_none_is_listed(home: Path, transport: SavedResponses) -> None:
    first, second = thursdays(transport)
    for game in (first, second):
        transport.for_game[HUSTLE, game] = stats_file(HUSTLE, game, all_zero)
    # Two days of asking are enough here, and one file is the most a day asks for again.
    rules = GAPS.model_copy(update={"list_after_days": 2, "recheck_at_most": 1})
    morning(home, transport, 13, rules)
    report = morning(home, transport, 14, rules)
    assert (report.settled.listed, report.settled.held_back) == ([], 2)
    assert gaps.listed(repo_paths(home)) == ()

    # With room for both, both are listed.
    report = morning(home, transport, 14, rules.model_copy(update={"recheck_at_most": 2}), hour=9)
    assert {gap.game_id for gap in report.settled.listed} == {first, second}
    assert report.settled.held_back == 0


def test_a_file_swish_listed_is_taken_off_again_once_it_is_whole(
    home: Path, transport: SavedResponses
) -> None:
    game, _ = thursdays(transport)
    transport.for_game[HUSTLE, game] = stats_file(HUSTLE, game, all_zero)
    rules = GAPS.model_copy(update={"list_after_days": 2})
    paths = repo_paths(home)
    morning(home, transport, 13, rules)
    [listed] = morning(home, transport, 14, rules).settled.listed

    # Someone fetches the file again by hand, and it is whole now.
    del transport.for_game[HUSTLE, game]
    time = FakeClock(eastern(14, 12))
    [played] = [each for each in schedule.load_all(paths)[0].games if each.game_id == game]
    [hustle] = [file for file in games.FILES if file.endpoint == HUSTLE]
    Fetcher(paths, SETTINGS, Archive(paths, time), transport, time).run([games.job_for(played, hustle)])

    report = morning(home, transport, 15, rules)
    assert report.settled.withdrawn == [listed] and report.settled.listed == []
    assert gaps.listed(paths) == () and gaps.load(paths).of("nba_stats", HUSTLE, game) is None


def unavailable(game_id: str, checked_on: date) -> Gap:
    """A row a person listed for the matchup box score of one of Thursday's games."""
    return Gap("nba_stats", MATCHUPS, game_id, THURSDAY, "AWY at HOM", Kind.UNAVAILABLE, "Gone.", checked_on)


def test_a_file_listed_as_unavailable_is_asked_for_again_after_a_long_while(
    home: Path, transport: SavedResponses, by_hand: list[Gap]
) -> None:
    game, _ = thursdays(transport)
    by_hand.append(unavailable(game, date(2026, 8, 1)))
    transport.for_game[MATCHUPS, game] = stats_file(MATCHUPS, game, no_away_players)
    paths = repo_paths(home)

    # The daily run's own first and second pulls ask for it for a few days, and are turned down. The
    # watch adds nothing: the file is listed, and it was asked for days ago, not months.
    asked = {}
    for day in range(13, 22):
        morning(home, transport, day)
        assert asking_again(home, day) == []
        asked[day] = asked_for(transport, MATCHUPS, game)
    last = max(day for day, times in asked.items() if times)
    assert set(asked.values()) == {0, 1} and last < 19

    # Ninety days after the last answer it is asked for once more.
    schedules = schedule.load_all(paths)
    then = date(2026, 11, last) + timedelta(days=90)
    start = datetime(then.year, then.month, then.day, 11, tzinfo=eastern(1, 0).tzinfo)
    end = start + timedelta(days=1)
    assert watch.planned(paths, then - timedelta(days=1), schedules, GAPS, start, end, []) == []
    pulls = watch.planned(paths, then, schedules, GAPS, start, end, [])
    assert [(pull.game_id, pull.endpoint, pull.reason) for pull in pulls] == [(game, MATCHUPS, "reask")]
    assert (pulls[0].due_at, pulls[0].expires_at, pulls[0].game_date) == (start, end, THURSDAY)

    # This time the NBA has it. A row a person listed is a person's to take out: the watch names the
    # row and leaves the list alone.
    del transport.for_game[MATCHUPS, game]
    time = FakeClock(start + timedelta(minutes=5))
    Fetcher(paths, SETTINGS, Archive(paths, time), transport, time).run(
        [planner.job_for(paths, pull) for pull in pulls]
    )
    assert [(each.gap.game_id, each.problem) for each in watch.repaired(paths, schedules)] == [(game, None)]
    assert watch.settle(paths, schedules, then, GAPS, time.now()) == watch.Settled()
    assert gaps.load(paths).unavailable("nba_stats", MATCHUPS, game)


def test_a_file_swish_listed_as_unavailable_is_taken_off_when_asking_again_finds_it(
    home: Path, transport: SavedResponses
) -> None:
    game, _ = thursdays(transport)
    transport.for_game[MATCHUPS, game] = stats_file(MATCHUPS, game, no_away_players)
    rules = GapSettings(list_after_days=2, recheck_at_most=40, reask_after_days=7, reask_at_most=5)
    paths = repo_paths(home)
    morning(home, transport, 13, rules)
    [listed] = morning(home, transport, 14, rules).settled.listed
    assert listed.kind is Kind.UNAVAILABLE

    # The second pull, planned before the file was listed, still asks for a few days. Then the file is
    # left alone until a week after the last answer.
    asked = {}
    for day in range(15, 19):
        morning(home, transport, day, rules)
        asked[day] = asked_for(transport, MATCHUPS, game)
    last = max(day for day, times in asked.items() if times)
    assert last < 18
    for day in range(19, last + 7):
        morning(home, transport, day, rules)
        assert asked_for(transport, MATCHUPS, game) == 0 and asking_again(home, day) == [], day
    # Then it is asked for again, and the NBA has it now.
    del transport.for_game[MATCHUPS, game]
    report = morning(home, transport, last + 7, rules)
    assert asking_again(home, last + 7) == [(game, MATCHUPS, "reask")]
    assert asked_for(transport, MATCHUPS, game) == 1
    assert report.settled.withdrawn == [listed]
    assert gaps.listed(paths) == () and audit.audit(paths, THURSDAY, THURSDAY).missing == ()


def test_no_more_listed_files_are_asked_for_again_in_a_day_than_the_limit(
    home: Path, transport: SavedResponses, by_hand: list[Gap]
) -> None:
    game, other = thursdays(transport)
    for game_id, checked in ((game, date(2026, 11, 20)), (other, date(2026, 11, 18))):
        by_hand.append(unavailable(game_id, checked))
        transport.for_game[MATCHUPS, game_id] = stats_file(MATCHUPS, game_id, no_away_players)
    morning(home, transport, 13)
    paths = repo_paths(home)
    schedules = schedule.load_all(paths)
    one = GAPS.model_copy(update={"reask_at_most": 1})
    then = date(2027, 2, 20)
    start, end = eastern(14, 6), eastern(15, 6)

    assert len(watch.planned(paths, then, schedules, GAPS, start, end, [])) == 2
    pulls = watch.planned(paths, then, schedules, one, start, end, [])
    # The one that was looked at longest ago goes first.
    assert [(pull.game_id, pull.reason) for pull in pulls] == [(other, "reask")]
    # A plan that already holds the day's one gets no more.
    assert watch.planned(paths, then, schedules, one, start, end, [], pulls) == []


def test_in_dev_nothing_is_asked_for_again_and_nothing_is_listed(
    home: Path, transport: SavedResponses
) -> None:
    game, _ = thursdays(transport)
    transport.for_game[HUSTLE, game] = stats_file(HUSTLE, game, all_zero)
    rules = GAPS.model_copy(update={"list_after_days": 2})
    for day in (13, 14):
        morning(home, transport, day, GAPS)
    dev = make_paths(home, Environment.DEV)
    schedules = schedule.load_all(repo_paths(home))

    assert watch.planned(dev, date(2026, 11, 15), schedules, rules, eastern(15, 6), eastern(16, 6), []) == []
    assert watch.settle(dev, schedules, date(2026, 11, 15), rules, eastern(15, 7)) == watch.Settled()
    # The same asked of the copy that keeps the archive lists the file.
    settled = watch.settle(repo_paths(home), schedules, date(2026, 11, 15), rules, eastern(15, 7))
    assert [gap.game_id for gap in settled.listed] == [game]


def test_the_seasons_games_are_read_until_a_month_after_its_last_game(
    home: Path, transport: SavedResponses
) -> None:
    morning(home, transport, 13)
    schedules = schedule.load_all(repo_paths(home))
    first, last = schedules[0].games[0].day, schedules[0].games[-1].day

    assert watch.window(schedules, first) is None
    assert watch.window(schedules, first + timedelta(days=1)) == (first, first)
    assert watch.window(schedules, last + timedelta(days=30)) == (first, last + timedelta(days=29))
    assert watch.window(schedules, last + timedelta(days=31)) is None


def test_a_watch_that_breaks_leaves_the_daily_run_to_do_the_rest(
    home: Path, transport: SavedResponses, monkeypatch: pytest.MonkeyPatch
) -> None:
    morning(home, transport, 13)

    def broken(*arguments: Any, **named: Any) -> Any:
        raise ValueError("a file it can't read")

    monkeypatch.setattr(audit, "audit", broken)
    report = morning(home, transport, 14)

    # Saturday's own pulls were planned and fetched: last night's games and the second pulls.
    assert report.statuses(date(2026, 11, 14)) == {Status.DONE: 1 + 16 + 16}
    assert report.settled == watch.Settled()
    # The run says what happened, once for the plan and once for the list.
    assert report.gap_problems == ["ValueError: a file it can't read"] * 2


def no_duration(whole: Any) -> None:
    whole["boxScoreSummary"]["duration"] = "0:00"


def test_a_summary_listed_after_its_days_of_asking_gets_its_stand_in_the_next_morning(
    home: Path, transport: SavedResponses
) -> None:
    game, _ = thursdays(transport)
    transport.for_game[SUMMARY, game] = stats_file(SUMMARY, game, no_duration)
    for day in range(13, 20):
        report = morning(home, transport, day)
        assert asked_for(transport, "boxscore", game) == 0, day
    assert [(gap.endpoint, gap.kind) for gap in report.settled.listed] == [(SUMMARY, Kind.FLAWED)]

    morning(home, transport, 20)
    assert asking_again(home, 20) == [(game, "boxscore", "recheck")]
    assert asked_for(transport, "boxscore", game) == 1
    # One good copy is enough.
    morning(home, transport, 21)
    assert asking_again(home, 21) == [] and asked_for(transport, "boxscore", game) == 0


def test_a_file_that_comes_after_all_with_little_in_it_stays_on_the_list_for_that(
    home: Path, transport: SavedResponses
) -> None:
    game, _ = thursdays(transport)
    transport.for_game[MATCHUPS, game] = stats_file(MATCHUPS, game, no_away_players)
    rules = GapSettings(list_after_days=2, recheck_at_most=40, reask_after_days=7, reask_at_most=5)
    paths = repo_paths(home)
    for day in (13, 14):
        report = morning(home, transport, day, rules)
    [listed] = report.settled.listed
    assert listed.kind is Kind.UNAVAILABLE

    # Months later, in another season, the NBA answers with a file in which next to nothing was
    # measured. It passes its check: every player is there.
    def hardly_measured(whole: Any) -> None:
        for side in ("awayTeam", "homeTeam"):
            for player in whole["boxScoreMatchups"][side]["players"]:
                player["matchups"] = player["matchups"][:1]

    schedules = schedule.load_all(paths)
    later = FakeClock(eastern(13, 6) + timedelta(days=300))
    transport.for_game[MATCHUPS, game] = stats_file(MATCHUPS, game, hardly_measured)
    playing = next(each for season in schedules for each in season.games if each.game_id == game)
    again = Fetcher(paths, SETTINGS, Archive(paths, later), transport, later)
    file = next(each for each in games.FILES if each.endpoint == MATCHUPS)
    assert again.run([games.job_for(playing, file)])[0].done

    settled = watch.settle(paths, schedules, later.now().date(), rules, later.now())
    assert settled.listed == settled.withdrawn == []
    [replaced] = settled.replaced
    assert replaced == gaps.load(paths).of("nba_stats", MATCHUPS, game)
    assert (replaced.kind, replaced.automatic) == (Kind.PARTIAL, True)
    assert replaced.reason.startswith("It was measured for part of the game at most: ")
    assert replaced.reason.endswith(
        "It was listed as unavailable until the NBA answered with this copy, on 2027-09-09. Listed by swish."
    )
    # It is settled: the next run changes nothing.
    assert watch.settle(paths, schedules, later.now().date(), rules, later.now()) == watch.Settled()


def test_a_row_a_person_listed_says_what_is_wrong_with_a_file_that_came_after_all(
    home: Path, transport: SavedResponses, by_hand: list[Gap]
) -> None:
    game, _ = thursdays(transport)
    by_hand.append(replace(unavailable(game, date(2026, 11, 13)), endpoint=HUSTLE))
    transport.for_game[HUSTLE, game] = stats_file(HUSTLE, game, all_zero)
    report = morning(home, transport, 13)
    assert report.settled == watch.Settled()
    paths = repo_paths(home)
    [row] = watch.repaired(paths, schedule.load_all(paths))
    why = (
        "it is listed as unavailable, and the archive now holds a copy that belongs on the list as hollow: "
        "every hustle statistic is zero"
    )
    assert row.why == why
    found = audit.audit(paths, THURSDAY, THURSDAY)
    assert [each.why for each in found.stale] == [why] and found.new == ()
