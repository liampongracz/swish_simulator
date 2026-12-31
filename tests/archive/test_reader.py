"""Asking the archive what it already holds."""

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from swish.archive import (
    Archive,
    ArchiveError,
    Pull,
    Saved,
    file_of,
    newest,
    rejected_copy,
    saved_copy,
    saved_in_season,
    seasons,
)
from tests.archive.helpers import game_pull, json_reply
from tests.helpers import FakeClock, repo_paths


def test_a_game_file_is_held_once_a_good_copy_is_saved(home: Path) -> None:
    paths, clock = repo_paths(home), FakeClock()
    archive = Archive(paths, clock)
    pull = game_pull()
    assert saved_copy(paths, pull) is None

    # A copy that was turned down doesn't count, and nor does another game's file or another request.
    archive.save(pull, json_reply(), rejected="the home team has no players listed")
    archive.save(replace(pull, game_id="0022500124", label="LAL-at-DEN_0022500124"), json_reply())
    archive.save(replace(pull, params={"GameID": "0022500123", "RangeType": "1"}), json_reply())
    archive.save(game_pull("boxscorehustlev2"), json_reply())
    assert saved_copy(paths, pull) is None

    first = archive.save(pull, json_reply())
    clock.advance(3600)
    second = archive.save(pull, json_reply({"corrected": True}))
    assert isinstance(first, Saved) and isinstance(second, Saved)
    assert saved_copy(paths, pull) == second.companion

    # A copy whose file has been deleted doesn't count, even though its companion is still there.
    second.file.unlink()
    assert saved_copy(paths, pull) == first.companion
    first.file.unlink()
    assert saved_copy(paths, pull) is None


def test_a_copy_that_was_turned_down_can_be_found_too(home: Path) -> None:
    paths, clock = repo_paths(home), FakeClock()
    archive = Archive(paths, clock)
    pull = game_pull()
    assert rejected_copy(paths, pull) is None

    # A good copy is not a rejected one, and nor is another game's rejected file.
    archive.save(pull, json_reply())
    other = replace(pull, game_id="0022500124", label="LAL-at-DEN_0022500124")
    archive.save(other, json_reply(), rejected="it is for game None, not 0022500124")
    assert rejected_copy(paths, pull) is None

    first = archive.save(pull, json_reply(), rejected="the home team has no players listed")
    clock.advance(3600)
    second = archive.save(pull, json_reply({"again": True}), rejected="the away team has no players listed")
    assert isinstance(first, Saved) and isinstance(second, Saved)
    found = rejected_copy(paths, pull)
    assert found == second.companion and found.rejected == "the away team has no players listed"
    assert found.path.startswith("_rejected/")

    second.file.unlink()
    assert rejected_copy(paths, pull) == first.companion
    with pytest.raises(ArchiveError, match="has no date"):
        rejected_copy(paths, Pull("nba_live", "scheduleleaguev2", season="2026-27"))


def test_only_a_pull_about_a_date_can_be_looked_up_by_its_folder(home: Path) -> None:
    with pytest.raises(ArchiveError, match="has no date"):
        saved_copy(repo_paths(home), Pull("nba_live", "scheduleleaguev2", season="2026-27"))


def test_the_newest_file_of_an_endpoint_is_found_across_its_date_folders(home: Path) -> None:
    paths, clock = repo_paths(home), FakeClock()
    archive = Archive(paths, clock)
    schedule = Pull("nba_live", "scheduleleaguev2", season="2025-26")
    assert newest(paths, "nba_live", "scheduleleaguev2", "2025-26") is None
    assert seasons(paths, "nba_live", "scheduleleaguev2") == []

    archive.save(schedule, json_reply({"games": 1}))
    clock.advance(60)
    same_day = archive.save(schedule, json_reply({"games": 2}))
    assert isinstance(same_day, Saved)
    assert newest(paths, "nba_live", "scheduleleaguev2", "2025-26") == same_day.companion

    clock.advance(2 * 86400)
    later = archive.save(schedule, json_reply({"games": 3}))
    archive.save(schedule, json_reply({"games": 0}), rejected="it lists no games")
    archive.save(replace(schedule, season="2024-25"), json_reply({"games": 4}))
    assert isinstance(later, Saved)
    assert newest(paths, "nba_live", "scheduleleaguev2", "2025-26") == later.companion
    assert later.companion.path.startswith(f"nba_live/scheduleleaguev2/2025-26/{date(2025, 11, 21)}/")
    assert seasons(paths, "nba_live", "scheduleleaguev2") == ["2024-25", "2025-26"]
    assert newest(paths, "nba_stats", "scheduleleaguev2", "2025-26") is None


def test_the_newest_file_is_the_last_one_fetched_that_is_still_there(home: Path) -> None:
    paths, clock = repo_paths(home), FakeClock()
    archive = Archive(paths, clock)

    def save(day: date) -> Saved:
        clock.advance(60)
        result = archive.save(game_pull(game_date=day), json_reply({"about": str(day)}))
        assert isinstance(result, Saved)
        return result

    # Fetched in another order than the dates the files are about.
    first, second, third = save(date(2025, 11, 20)), save(date(2025, 11, 18)), save(date(2025, 11, 19))
    # Two in one second, of which the later has the higher file ID.
    clock.advance(-60)
    fourth = save(date(2025, 11, 17))

    for expected in (fourth, third, second, first):
        assert newest(paths, "nba_stats", "boxscoretraditionalv3", "2025-26") == expected.companion
        expected.file.unlink()
    assert newest(paths, "nba_stats", "boxscoretraditionalv3", "2025-26") is None


def test_every_good_file_of_a_season_is_listed_whichever_day_it_was_fetched_on(home: Path) -> None:
    paths, clock = repo_paths(home), FakeClock()
    archive = Archive(paths, clock)

    def roster(team: str, season: str = "2025-26") -> Pull:
        return Pull("nba_stats", "commonteamroster", params={"TeamID": team}, season=season, label=team)

    assert saved_in_season(paths, "nba_stats", "commonteamroster", "2025-26") == []
    first = archive.save(roster("BOS"), json_reply({"players": 15}))
    clock.advance(86400)
    second = archive.save(roster("LAL"), json_reply({"players": 16}))
    again = archive.save(roster("BOS"), json_reply({"players": 14}))
    archive.save(roster("NYK"), json_reply({"players": 0}), rejected="it lists no players")
    archive.save(roster("BOS", "2024-25"), json_reply({"players": 13}))
    assert isinstance(first, Saved) and isinstance(second, Saved) and isinstance(again, Saved)

    # Oldest first, from both date folders, without the rejected file or the other season's.
    found = saved_in_season(paths, "nba_stats", "commonteamroster", "2025-26")
    assert found == [first.companion, second.companion, again.companion]
    assert len(saved_in_season(paths, "nba_stats", "commonteamroster", "2024-25")) == 1
    assert saved_in_season(paths, "nba_stats", "commonteamroster", None) == []

    # A companion whose file is gone doesn't count.
    file_of(paths, second.companion).unlink()
    assert saved_in_season(paths, "nba_stats", "commonteamroster", "2025-26") == [
        first.companion,
        again.companion,
    ]
