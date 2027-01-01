"""The audit reads a game's saved files side by side and finds what a check on one file can't see."""

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from swish.archive import Archive
from swish.collectors import audit, gaps
from swish.collectors.fetcher import Fetcher, Result
from swish.collectors.gaps import Gap, Gaps, Kind
from swish.collectors.sources import games, schedule
from swish.parsers.sources import box_scores
from tests.collectors.helpers import (
    SETTINGS,
    STATS_GAME,
    SavedResponses,
    a_gap,
    changed,
    clock,
    saved,
    short_live_feed,
)
from tests.helpers import repo_paths

MONDAY = date(2026, 11, 9)
# The final score in the saved box score, away team first, which every game in a test ends on.
OFFICIAL = (106, 111)


def listing(monkeypatch: pytest.MonkeyPatch, *rows: Gap) -> None:
    """Put these rows in the list of known gaps, in place of the repository's own."""
    monkeypatch.setattr(gaps, "load", lambda paths: Gaps(rows))


@pytest.fixture
def no_gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    listing(monkeypatch)


def monday_games(home: Path, transport: SavedResponses, skip: tuple[str, ...] = ()) -> list[str]:
    """Fetch Monday's eight games, each with a live feed that ends on the box score's score unless the
    transport was told otherwise. Returns their game IDs. ``skip`` leaves those endpoints unfetched."""
    paths, time = repo_paths(home), clock()
    runner = Fetcher(paths, SETTINGS, Archive(paths, time), transport, time)
    assert runner.run([schedule.job(paths)])[0].result is Result.SAVED
    plan = games.plan(paths, MONDAY, MONDAY)
    game_ids = [each.game.game_id for each in plan.games]
    for game_id in game_ids:
        transport.for_game.setdefault(("playbyplay", game_id), short_live_feed(game_id, *OFFICIAL))
    outcomes = runner.run([job for job in plan.jobs if job.pull.endpoint not in skip])
    assert all(outcome.result is Result.SAVED for outcome in outcomes)
    return game_ids


def _ids(transport: SavedResponses) -> list[str]:
    """Monday's game IDs, read from the schedule the transport serves, before anything is fetched."""
    return [
        game.game_id
        for game in schedule.read(transport.schedule).games
        if game.day == MONDAY and game.finished
    ]


def stats_file(endpoint: str, game_id: str, change: Any) -> bytes:
    return changed(saved(f"nba_stats/{endpoint}_{STATS_GAME}"), change).replace(
        STATS_GAME.encode(), game_id.encode()
    )


def test_the_saved_box_score_ends_on_the_score_these_tests_use() -> None:
    box = json.loads(saved(f"nba_stats/boxscoretraditionalv3_{STATS_GAME}"))["boxScoreTraditional"]
    assert (box["awayTeam"]["statistics"]["points"], box["homeTeam"]["statistics"]["points"]) == OFFICIAL


def test_whole_games_have_nothing_to_report(home: Path, no_gaps: None) -> None:
    monday_games(home, SavedResponses())
    report = audit.audit(repo_paths(home), MONDAY, MONDAY)

    # Every one of a game's eight files is read.
    assert (report.games, report.files_read) == (8, 8 * 8)
    assert (report.findings, report.stale) == ((), ()) and report.clean
    # Another day's games are not looked at.
    assert audit.audit(repo_paths(home), date(2026, 11, 10), date(2026, 11, 10)).files_read == 0


def test_a_play_by_play_that_ends_on_another_score_than_the_box_score_is_found(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def a_basket_short(whole: Any) -> None:
        whole["game"]["actions"] = [
            action for action in whole["game"]["actions"] if action["scoreHome"] != str(OFFICIAL[1])
        ]
        whole["game"]["actions"].append({"period": 4, "actionType": "period", "subType": "end"})

    listing(monkeypatch)
    transport = SavedResponses()
    paths = repo_paths(home)
    first, second, *_ = monday_ids = _ids(transport)
    transport.for_game["playbyplay", first] = short_live_feed(first, OFFICIAL[0] - 1, OFFICIAL[1])
    transport.for_game["playbyplayv3", second] = stats_file("playbyplayv3", second, a_basket_short)
    assert monday_games(home, transport) == monday_ids

    report = audit.audit(paths, MONDAY, MONDAY)
    found = {(finding.game.game_id, finding.file.endpoint): finding for finding in report.findings}
    assert set(found) == {(first, "playbyplay"), (second, "playbyplayv3")}
    assert found[first, "playbyplay"].problem == "it ends at 105 to 111, and the box score has 106 to 111"
    assert found[second, "playbyplayv3"].problem.endswith(", and the box score has 106 to 111")
    assert report.new == report.findings and not report.clean

    # Once the list has a row for a file, its finding is known, and there is nothing new to look at.
    listing(
        monkeypatch,
        a_gap(first, "playbyplay", "flawed", source="nba_live"),
        a_gap(second, "playbyplayv3", "flawed"),
    )
    report = audit.audit(paths, MONDAY, MONDAY)
    assert len(report.known) == 2 and report.new == () and report.clean


def test_a_tracking_box_score_of_zeros_is_found(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def all_zero(whole: Any) -> None:
        for side in ("awayTeam", "homeTeam"):
            for name in ("distance", "touches", "passes"):
                whole["boxScorePlayerTrack"][side]["statistics"][name] = 0

    def no_touches(whole: Any) -> None:
        for side in ("awayTeam", "homeTeam"):
            whole["boxScorePlayerTrack"][side]["statistics"]["touches"] = 0

    listing(monkeypatch)
    transport = SavedResponses()
    first, second, *_ = _ids(transport)
    transport.for_game["boxscoreplayertrackv3", first] = stats_file("boxscoreplayertrackv3", first, all_zero)
    transport.for_game["boxscoreplayertrackv3", second] = stats_file(
        "boxscoreplayertrackv3", second, no_touches
    )
    monday_games(home, transport)

    report = audit.audit(repo_paths(home), MONDAY, MONDAY)
    assert {(finding.game.game_id, finding.problem) for finding in report.findings} == {
        (first, "every tracking statistic is zero"),
        (
            second,
            "touches is short: the away team has 0 touches; the home team has 0 touches, where a whole "
            "game has at least 250 touches",
        ),
    }
    assert all(finding.file.name == "tracking box score" for finding in report.findings)


def test_a_row_of_the_list_that_no_longer_holds_is_found(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    listing(monkeypatch)
    first, second, third, *_ = monday_games(home, SavedResponses())
    listing(
        monkeypatch,
        # The NBA has since built this file, and the archive holds it.
        a_gap(first, "boxscorematchupsv3"),
        # These two have nothing wrong with them.
        a_gap(second, "boxscoreplayertrackv3", "hollow"),
        a_gap(third, "playbyplay", "flawed", source="nba_live"),
        a_gap(third, "boxscorehustlev2", "flawed"),
        # A game outside the dates is not looked at.
        a_gap("0022600999", "boxscorematchupsv3"),
    )

    report = audit.audit(repo_paths(home), MONDAY, MONDAY)
    assert {(each.gap.game_id, each.gap.endpoint): each.why for each in report.stale} == {
        (first, "boxscorematchupsv3"): "it is listed as unavailable, and the archive now holds a good copy",
        (
            second,
            "boxscoreplayertrackv3",
        ): "it is listed as hollow, and the audit finds nothing wrong with it",
        (third, "playbyplay"): "it is listed as flawed, and the audit finds nothing wrong with it",
        (third, "boxscorehustlev2"): "it is listed as flawed, and the audit finds nothing wrong with it",
    }
    assert report.findings == () and not report.clean


def test_a_file_listed_as_unavailable_that_the_archive_lacks_is_as_the_list_says(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = SavedResponses()
    (first, *_) = _ids(transport)
    listing(monkeypatch, a_gap(first, "boxscorematchupsv3"))
    monday_games(home, transport)

    report = audit.audit(repo_paths(home), MONDAY, MONDAY)
    assert report.clean and (report.findings, report.stale) == ((), ())


def test_without_a_box_score_a_play_by_play_is_not_held_against_anything(home: Path, no_gaps: None) -> None:
    transport = SavedResponses()
    (first, *_) = _ids(transport)
    transport.for_game["playbyplay", first] = short_live_feed(first, 1, 2)
    monday_games(home, transport, skip=("boxscoretraditionalv3",))

    report = audit.audit(repo_paths(home), MONDAY, MONDAY)
    # Only the three files that aren't held against the box score are read: tracking, hustle and matchups.
    assert (report.files_read, report.findings) == (8 * 3, ())


def test_a_file_that_is_not_what_it_should_be_is_a_finding(home: Path, no_gaps: None) -> None:
    def no_statistics(whole: Any) -> None:
        del whole["boxScorePlayerTrack"]["homeTeam"]["statistics"]

    transport = SavedResponses()
    (first, *_) = _ids(transport)
    transport.for_game["boxscoreplayertrackv3", first] = stats_file(
        "boxscoreplayertrackv3", first, no_statistics
    )
    monday_games(home, transport)

    (finding,) = audit.audit(repo_paths(home), MONDAY, MONDAY).findings
    assert (finding.game.game_id, finding.file.endpoint) == (first, "boxscoreplayertrackv3")
    assert finding.problem == "it can't be read as the file it should be (KeyError: 'statistics')"


def _findings(home: Path, transport: SavedResponses, changes: dict[str, Any]) -> dict[str, str]:
    """Fetch Monday's games with ``changes`` made to the first game's files, by endpoint, and return what
    the audit finds in that game, by endpoint."""
    (first, *_) = _ids(transport)
    for endpoint, change in changes.items():
        transport.for_game[endpoint, first] = stats_file(endpoint, first, change)
    monday_games(home, transport)
    report = audit.audit(repo_paths(home), MONDAY, MONDAY)
    assert all(finding.game.game_id == first for finding in report.findings)
    return {finding.file.endpoint: finding.problem for finding in report.findings}


def test_a_tracking_box_score_measured_for_part_of_the_game_is_found(home: Path, no_gaps: None) -> None:
    def half_a_game(whole: Any) -> None:
        for side, (miles, touches, passes) in (
            ("awayTeam", (8.98, 178, 123)),
            ("homeTeam", (8.54, 180, 121)),
        ):
            whole["boxScorePlayerTrack"][side]["statistics"] |= {
                "distance": miles,
                "touches": touches,
                "passes": passes,
            }

    found = _findings(home, SavedResponses(), {"boxscoreplayertrackv3": half_a_game})
    assert found == {
        "boxscoreplayertrackv3": "it was measured for part of the game at most: the away team has 8.98 "
        "miles, 178 touches, 123 passes; the home team has 8.54 miles, 180 touches, 121 passes, where a "
        "whole game has at least 12 miles, 250 touches, 150 passes"
    }


def test_a_box_score_that_does_not_add_up_is_found(home: Path, no_gaps: None) -> None:
    def wrong_totals(whole: Any) -> None:
        away = whole["boxScoreTraditional"]["awayTeam"]["statistics"]
        away["assists"] += 3
        whole["boxScoreTraditional"]["homeTeam"]["statistics"]["minutes"] = "0:00"

    found = _findings(home, SavedResponses(), {"boxscoretraditionalv3": wrong_totals})
    assert found["boxscoretraditionalv3"].startswith("the away team's assists is ")
    assert found["boxscoretraditionalv3"].endswith(
        "; the home team's minutes are 0:00, and its players' add up to 240"
    )
    # The rest of the game is still held against the box score's score, which is right.
    assert set(found) == {"boxscoretraditionalv3"}


def test_a_rotation_that_does_not_fit_the_game_is_found(home: Path, no_gaps: None) -> None:
    def broken_stints(whole: Any) -> None:
        away, home_team = whole["resultSets"]
        stint = away["rowSet"][0]
        stint[away["headers"].index("OUT_TIME_REAL")] = 0.0
        scorer = home_team["rowSet"][0]
        scorer[home_team["headers"].index("PLAYER_PTS")] += 2

    found = _findings(home, SavedResponses(), {"gamerotation": broken_stints})
    assert found == {
        "gamerotation": "the away team's stints add up to 233 player-minutes, not the 240 of five players "
        "for the whole game; the home team's stints credit 113 points, and the box score has 111"
    }


def test_a_summary_with_no_duration_or_another_score_is_found(home: Path, no_gaps: None) -> None:
    def no_duration(whole: Any) -> None:
        whole["boxScoreSummary"]["duration"] = "0:00"
        whole["boxScoreSummary"]["homeTeam"]["score"] = 113

    found = _findings(home, SavedResponses(), {"boxscoresummaryv3": no_duration})
    assert found == {
        "boxscoresummaryv3": "its score is 106 to 113, and the box score has 106 to 111; its scores by "
        "period add up to 106 to 111, not its final score; its duration is 0:00"
    }


def test_hustle_and_matchups_charted_for_part_of_the_game_are_found(home: Path, no_gaps: None) -> None:
    def few_contests(whole: Any) -> None:
        whole["boxScoreHustle"]["homeTeam"]["statistics"]["contestedShots"] = 3

    def few_matchups(whole: Any) -> None:
        for player in whole["boxScoreMatchups"]["awayTeam"]["players"]:
            for matchup in player["matchups"]:
                matchup["statistics"]["matchupMinutesSort"] /= 10

    found = _findings(
        home, SavedResponses(), {"boxscorehustlev2": few_contests, "boxscorematchupsv3": few_matchups}
    )
    assert found["boxscorehustlev2"] == (
        "it was charted for part of the game at most: the away team has 37 contested shots; the home team "
        "has 3 contested shots, where a whole game has at least 15"
    )
    assert found["boxscorematchupsv3"].startswith(
        "it was measured for part of the game at most: the away team's matchups cover "
    )
    assert found["boxscorematchupsv3"].endswith(" minutes, where a whole game has at least 60")


def test_a_hustle_box_score_of_zeros_is_found(home: Path, no_gaps: None) -> None:
    def all_zero(whole: Any) -> None:
        for side in ("awayTeam", "homeTeam"):
            statistics = whole["boxScoreHustle"][side]["statistics"]
            for name in statistics:
                if name not in ("minutes", "points"):
                    statistics[name] = 0

    found = _findings(home, SavedResponses(), {"boxscorehustlev2": all_zero})
    assert found == {"boxscorehustlev2": "every hustle statistic is zero"}


def _sides(whole: Any) -> list[dict[str, Any]]:
    """Every player's statistics in a tracking or a hustle box score."""
    (box,) = (part for name, part in whole.items() if name.startswith("boxScore"))
    return [player["statistics"] for side in ("awayTeam", "homeTeam") for player in box[side]["players"]]


@pytest.mark.parametrize(
    ("endpoint", "statistics", "problem"),
    [
        (
            # As PHX at UTA of 2024-12-13 has it.
            "boxscoreplayertrackv3",
            ("contestedFieldGoalsMade", "contestedFieldGoalsAttempted"),
            "the players of both teams add up to 0 contestedFieldGoalsAttempted (a whole game has at least "
            "30)",
        ),
        (
            "boxscoreplayertrackv3",
            ("uncontestedFieldGoalsAttempted", "defendedAtRimFieldGoalsAttempted"),
            "the players of both teams add up to 0 uncontestedFieldGoalsAttempted (a whole game has at least "
            "45), 0 defendedAtRimFieldGoalsAttempted (a whole game has at least 12)",
        ),
        (
            "boxscoreplayertrackv3",
            ("reboundChancesTotal",),
            "the players of both teams add up to 0 reboundChancesTotal (a whole game has at least 50)",
        ),
        (
            # Speed is given for each player only, and a team's total of it means nothing.
            "boxscoreplayertrackv3",
            ("speed",),
            "the players of both teams add up to 0 speed (a whole game has at least 30)",
        ),
        (
            # As the NBA has a game's hustle before it has filled all of it in.
            "boxscorehustlev2",
            ("screenAssistPoints", "boxOutPlayerTeamRebounds", "boxOutPlayerRebounds", "defensiveBoxOuts"),
            "the players of both teams add up to 0 screenAssistPoints (a whole game has at least 1), 0 "
            "boxOutPlayerTeamRebounds (a whole game has at least 1)",
        ),
        (
            "boxscorehustlev2",
            ("deflections",),
            "the players of both teams add up to 0 deflections (a whole game has at least 1)",
        ),
    ],
)
def test_a_part_of_a_box_score_that_was_not_measured_is_found(
    home: Path, no_gaps: None, endpoint: str, statistics: tuple[str, ...], problem: str
) -> None:
    def zeros(whole: Any) -> None:
        for player in _sides(whole):
            player.update(dict.fromkeys(statistics, 0))

    assert _findings(home, SavedResponses(), {endpoint: zeros}) == {endpoint: problem}
    # The rest of the file holds, so only that part is to be left out.
    assert audit.kind_of(problem) is Kind.FLAWED


def test_shots_that_were_followed_for_part_of_the_game_are_found(home: Path, no_gaps: None) -> None:
    def a_few(whole: Any) -> None:
        for number, player in enumerate(_sides(whole)):
            player["contestedFieldGoalsAttempted"] = 1 if number < 13 else 0

    found = _findings(home, SavedResponses(), {"boxscoreplayertrackv3": a_few})
    assert found["boxscoreplayertrackv3"].startswith("the players of both teams add up to 13 contested")


def test_a_statistic_that_can_be_zero_for_everyone_is_not_a_finding(home: Path, no_gaps: None) -> None:
    def quiet_night(whole: Any) -> None:
        for player in _sides(whole):
            player.update(
                dict.fromkeys(
                    ("chargesDrawn", "offensiveBoxOuts", "defensiveBoxOuts", "looseBallsRecoveredOffensive"),
                    0,
                )
                if "chargesDrawn" in player
                else dict.fromkeys(("secondaryAssists", "freeThrowAssists"), 0)
            )

    assert (
        _findings(
            home, SavedResponses(), {"boxscorehustlev2": quiet_night, "boxscoreplayertrackv3": quiet_night}
        )
        == {}
    )


def test_the_audit_and_the_parser_hold_a_tracking_box_score_against_the_same_numbers() -> None:
    assert {
        box_scores.stat_name(stat): least for stat, least in audit.LEAST_TRACKED_BY_PLAYERS.items()
    } == box_scores.LEAST_TRACKED


@pytest.mark.parametrize(
    ("problem", "kind"),
    [
        ("every tracking statistic is zero", Kind.HOLLOW),
        ("every hustle statistic is zero", Kind.HOLLOW),
        (
            "it was charted for part of the game at most: the away team has 3 contested shots; the home "
            "team has 20 contested shots, where a whole game has at least 15",
            Kind.PARTIAL,
        ),
        (
            "it was measured for part of the game at most: the away team's matchups cover 47 minutes; "
            "the home team's matchups cover 50 minutes, where a whole game has at least 60",
            Kind.PARTIAL,
        ),
        ("it ends at 105 to 111, and the box score has 106 to 111", Kind.FLAWED),
        ("its duration is 0:00", Kind.FLAWED),
    ],
)
def test_what_is_wrong_with_a_file_says_what_kind_of_gap_it_is(problem: str, kind: Kind) -> None:
    assert audit.kind_of(problem) is kind


def test_a_finding_carries_the_kind_of_gap_its_file_is(home: Path, no_gaps: None) -> None:
    def few_contests(whole: Any) -> None:
        whole["boxScoreHustle"]["homeTeam"]["statistics"]["contestedShots"] = 3

    def all_zero(whole: Any) -> None:
        for side in ("awayTeam", "homeTeam"):
            for name in ("distance", "touches", "passes"):
                whole["boxScorePlayerTrack"][side]["statistics"][name] = 0

    transport = SavedResponses()
    (first, *_) = _ids(transport)
    transport.for_game["playbyplay", first] = short_live_feed(first, OFFICIAL[0] - 1, OFFICIAL[1])
    _findings(home, transport, {"boxscorehustlev2": few_contests, "boxscoreplayertrackv3": all_zero})

    report = audit.audit(repo_paths(home), MONDAY, MONDAY)
    assert {finding.file.endpoint: finding.kind for finding in report.findings} == {
        "boxscorehustlev2": Kind.PARTIAL,
        "boxscoreplayertrackv3": Kind.HOLLOW,
        "playbyplay": Kind.FLAWED,
    }


def test_a_file_without_a_good_copy_is_missing_unless_it_is_listed_as_unavailable(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing(monkeypatch)
    first, *_ = monday_games(home, SavedResponses(), skip=("gamerotation",))
    paths = repo_paths(home)

    # Every game lacks its rotation. Each was collected, since the archive holds its other files.
    report = audit.audit(paths, MONDAY, MONDAY)
    assert len(report.missing) == 8 and all(each.collected for each in report.missing)
    assert {each.file.endpoint for each in report.missing} == {"gamerotation"}
    # A missing file is not a finding in a file, and the report still has nothing new in one.
    assert report.findings == () and report.clean

    # A row that says the NBA doesn't have it takes the file off the missing ones.
    listing(monkeypatch, a_gap(first, "gamerotation"))
    report = audit.audit(paths, MONDAY, MONDAY)
    assert first not in {each.game.game_id for each in report.missing} and len(report.missing) == 7
    assert report.stale == ()

    # Tuesday's games were never fetched: all eight files of each are missing, and none was collected.
    tuesday = audit.audit(paths, date(2026, 11, 10), date(2026, 11, 10))
    assert len(tuesday.missing) == 8 * tuesday.games and not any(each.collected for each in tuesday.missing)
