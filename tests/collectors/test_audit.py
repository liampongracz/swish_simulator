"""The audit reads a game's saved files side by side and finds what a check on one file can't see."""

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from swish.archive import Archive
from swish.collectors import audit, gaps
from swish.collectors.fetcher import Fetcher, Result
from swish.collectors.gaps import Gap, Gaps
from swish.collectors.sources import games, schedule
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

    # Four files are read for each game: the box score, the two play-by-plays and the tracking box score.
    assert (report.games, report.files_read) == (8, 8 * 4)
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
        (second, "touches is zero"),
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
        # A file the audit doesn't read is left to the person who listed it.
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
    # Only the tracking box score of each game is read.
    assert (report.files_read, report.findings) == (8, ())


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
