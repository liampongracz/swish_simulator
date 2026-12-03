"""The schedule parser: which listed games become games, and what is read of each."""

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from swish.parsers.errors import ParserError
from swish.parsers.names import TeamNames
from swish.parsers.sources import schedule
from swish.parsers.sources.schedule import ScheduledGame, read_schedule
from tests.parsers.helpers import SCHEDULE_2023, SCHEDULE_2026, changed, database, raw, team_names

LAKERS, PACERS, RAPTORS, HEAT, MAGIC, HAWKS = (
    1610612747,
    1610612754,
    1610612761,
    1610612748,
    1610612753,
    1610612737,
)


@pytest.fixture
def names(home: Path) -> TeamNames:
    return team_names(database(home))


def game(found: schedule.Schedule, game_id: str) -> ScheduledGame:
    [one] = [game for game in found.games if game.game_id == game_id]
    return one


def altered(game_id: str, change: dict[str, Any], name: str = SCHEDULE_2026) -> bytes:
    """A saved schedule with some fields of one game changed."""

    def alter(whole: Any) -> None:
        for day in whole["leagueSchedule"]["gameDates"]:
            for listed in day["games"]:
                if listed["gameId"] == game_id:
                    listed.update(change)

    return changed(raw(name), alter)


def test_a_past_season_gives_every_kind_of_game_but_the_all_star_game(names: TeamNames) -> None:
    found = read_schedule(raw(SCHEDULE_2023), names)
    assert found.season == 2023
    kinds = [game.season_type for game in found.games]
    assert {kind: kinds.count(kind) for kind in set(kinds)} == {
        "preseason": 8,
        "regular": 40,
        "cup_final": 1,
        "play_in": 2,
        "playoffs": 4,
    }
    # The file lists 59 games. Three are preseason games against teams from outside the NBA.
    assert found.left_out == {schedule.OUTSIDE_TEAM: 3, schedule.ALL_STAR: 1}
    assert found.unknown == []
    assert all(game.status == "final" and game.home_score and game.away_score for game in found.games)

    # The Cup: eleven group and knockout games that count as regular season games, and the final.
    assert sum(game.is_cup for game in found.games) == 12
    final = game(found, "0062300001")
    assert (final.season_type, final.is_cup, final.game_date) == ("cup_final", True, date(2023, 12, 9))
    assert (final.home_team_id, final.away_team_id) == (LAKERS, PACERS)
    assert (final.home_score, final.away_score) == (123, 109)
    assert (final.arena_name, final.arena_city) == ("T-Mobile Arena", "Las Vegas")
    assert final.tip_at == datetime(2023, 12, 10, 1, 30, tzinfo=UTC)

    # A game played late in the evening is on the Eastern date, a day before its date in UTC.
    late = game(found, "0022300172")
    assert (late.home_team_id, late.away_team_id) == (MAGIC, HAWKS)
    assert late.game_date == date(2023, 11, 9) and late.tip_at == datetime(2023, 11, 10, 2, 30, tzinfo=UTC)
    assert (late.arena_name, late.arena_city) == ("Arena CDMX", "Mexico City")
    # The schedule's own flag for a neutral site is empty before 2024-25.
    assert not late.listed_neutral


def test_the_season_being_played_gives_finished_games_games_to_come_and_one_in_play(names: TeamNames) -> None:
    found = read_schedule(raw(SCHEDULE_2026), names)
    assert found.season == 2026 and len(found.games) == 69
    # The Cup final is listed with a date and an arena before its two teams are known.
    assert found.left_out == {schedule.TEAMS_NOT_SET: 1}
    statuses = [game.status for game in found.games]
    assert {status: statuses.count(status) for status in set(statuses)} == {
        "final": 55,
        "scheduled": 13,
        "in_progress": 1,
    }

    played = game(found, "0012600009")
    assert played.season_type == "preseason" and not played.is_cup
    assert (played.home_team_id, played.away_team_id) == (RAPTORS, HEAT)
    assert (played.home_score, played.away_score) == (105, 129)
    assert played.extra == {
        "gameCode": "20261003/MIATOR",
        "gameStatusText": "Final",
        "gameSequence": 1,
        "weekNumber": 0,
        "gameLabel": "Preseason",
        "gameSubLabel": "NBA Canada Game",
        "ifNecessary": "false",
        "postponedStatus": "N",
        "arenaName": "Videotron Centre",
        "arenaCity": "Quebec City",
        "arenaState": "QC",
        "homeTeam": {"wins": 0, "losses": 1, "seed": 0},
        "awayTeam": {"wins": 1, "losses": 0, "seed": 0},
    }

    # A game that hasn't ended has no score, whatever the file shows of it so far.
    to_come, in_play = game(found, "0022600256"), game(found, "0022600257")
    assert to_come.status == "scheduled" and to_come.tip_at == datetime(2026, 11, 18, 4, 0, tzinfo=UTC)
    assert in_play.status == "in_progress"
    assert (to_come.home_score, in_play.home_score, in_play.away_score) == (None, None, None)


def test_a_game_with_no_time_yet_has_a_date_and_no_tip(names: TeamNames) -> None:
    # As the NBA lists a game it hasn't given a time: midnight Eastern, and TBD.
    no_time = {
        "gameStatusText": "TBD",
        "gameTimeEst": "0001-01-01T00:00:00Z",
        "gameDateTimeEst": "2026-11-18T00:00:00Z",
        "gameDateTimeUTC": "2026-11-18T05:00:00Z",
    }
    found = read_schedule(altered("0022600268", no_time), names)
    one = game(found, "0022600268")
    assert one.game_date == date(2026, 11, 18) and one.tip_at is None and one.status == "scheduled"
    assert found.unknown == []


def test_a_postponed_game_is_marked_by_its_flag_or_by_its_text(names: TeamNames) -> None:
    by_flag = read_schedule(altered("0022600268", {"postponedStatus": "Y"}), names)
    by_text = read_schedule(altered("0022600268", {"gameStatusText": "PPD"}), names)
    assert game(by_flag, "0022600268").status == game(by_text, "0022600268").status == "postponed"
    assert by_flag.unknown == by_text.unknown == []
    # A past season's file has A where a newer one has N. Both mean the game is on.
    assert {game.extra["postponedStatus"] for game in read_schedule(raw(SCHEDULE_2023), names).games} == {"A"}


def test_a_value_not_seen_before_is_kept_as_it_arrived_and_reported(names: TeamNames) -> None:
    found = read_schedule(altered("0022600268", {"gameStatus": 4, "gameStatusText": "Suspended"}), names)
    assert game(found, "0022600268").status == "4"
    assert found.unknown == ["Game 0022600268 has a status not seen before: 4, 'Suspended'."]

    found = read_schedule(altered("0022600268", {"postponedStatus": "Q"}), names)
    assert game(found, "0022600268").status == "scheduled"
    assert found.unknown == ["Game 0022600268 has a postponed flag not seen before: 'Q'."]

    # A new kind of game, as the Cup final was in 2023.
    found = read_schedule(altered("0022600268", {"gameId": "0072600001"}), names)
    assert game(found, "0072600001").season_type == "7"
    assert found.unknown == ["Game 0072600001 is of a kind not seen before: the third digit of its ID is 7."]


def test_a_team_name_the_seed_file_lacks_fails_the_file(names: TeamNames) -> None:
    def rename(whole: Any) -> None:
        whole["leagueSchedule"]["gameDates"][1]["games"][0]["homeTeam"]["teamTricode"] = "SEA"

    with pytest.raises(ParserError, match=r'calls team \d+ "SEA", which isn\'t one of its names'):
        read_schedule(changed(raw(SCHEDULE_2026), rename), names)


def test_a_file_that_is_not_a_schedule_is_refused(names: TeamNames) -> None:
    with pytest.raises(ParserError, match="isn't a season's schedule"):
        read_schedule(b"<html>Access denied</html>", names)
    with pytest.raises(ParserError, match="isn't a season's schedule"):
        read_schedule(b'{"leagueSchedule": {"seasonYear": "2026-27"}}', names)
    with pytest.raises(ParserError, match="'2026' isn't a season"):
        read_schedule(
            changed(raw(SCHEDULE_2026), lambda whole: whole["leagueSchedule"].update(seasonYear="2026")),
            names,
        )

    def empty(whole: Any) -> None:
        whole["leagueSchedule"]["gameDates"] = whole["leagueSchedule"]["gameDates"][-1:]

    # Only the Cup final, whose teams aren't set.
    with pytest.raises(ParserError, match="lists no game between two NBA teams"):
        read_schedule(changed(raw(SCHEDULE_2026), empty), names)

    def twice(whole: Any) -> None:
        days = whole["leagueSchedule"]["gameDates"]
        days[2]["games"].append(days[1]["games"][0])

    with pytest.raises(ParserError, match=r"lists game \d{10} twice"):
        read_schedule(changed(raw(SCHEDULE_2026), twice), names)
    with pytest.raises(ParserError, match="'nonsense' as its tip time"):
        read_schedule(altered("0022600268", {"gameDateTimeUTC": "nonsense"}), names)
