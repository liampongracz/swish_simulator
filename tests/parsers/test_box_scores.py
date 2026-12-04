"""The box score readers: what each of a game's box score files says, on saved real files."""

from collections import Counter
from typing import Any

import pytest

from swish.parsers.errors import ParserError
from swish.parsers.sources import box_scores
from swish.parsers.sources.box_scores import (
    Inactive,
    Official,
    PlayerLine,
    TeamFacts,
    clock_seconds,
    read_box_score,
    read_hustle,
    read_live_box_score,
    read_matchups,
    read_summary,
    read_tracking,
    stat_name,
)
from tests.parsers.helpers import (
    CELTICS,
    CELTICS_KNICKS,
    KNICKS,
    MAVERICKS_HEAT,
    ROCKETS,
    SPURS,
    SPURS_ROCKETS,
    WIZARDS,
    WIZARDS_WOLVES,
    WOLVES,
    SavedGame,
    changed,
    game_file,
)

BROWN, CHAMPAGNIE, FOX, THOMPSON = 1627759, 1630577, 1628368, 1641708


def traditional(game: SavedGame) -> bytes:
    return game_file(game, box_scores.TRADITIONAL)


def players(whole: Any, side: str = "awayTeam") -> list[dict[str, Any]]:
    """One team's players in a traditional box score, to alter."""
    found: list[dict[str, Any]] = whole["boxScoreTraditional"][side]["players"]
    return found


def test_a_time_is_read_however_the_nba_writes_it() -> None:
    assert clock_seconds("39:21") == 2361
    assert clock_seconds("PT39M21.50S") == 2361.5
    assert clock_seconds("0:00") == 0
    assert clock_seconds("2:21") == 141
    assert clock_seconds("") is None and clock_seconds(None) is None


def test_a_field_name_becomes_a_statistic_name() -> None:
    assert stat_name("contestedShots3pt") == "contested_shots_3pt"
    assert stat_name("reboundChancesOffensive") == "rebound_chances_offensive"
    assert stat_name("speed") == "speed"


def test_a_box_score_has_each_teams_line_and_each_players() -> None:
    box = read_box_score(traditional(CELTICS_KNICKS))

    assert (box.game_id, box.away.team_id, box.home.team_id) == ("0022100005", CELTICS, KNICKS)
    assert (box.away.side, box.home.side) == ("away", "home")
    assert box.away.counts == {
        "points": 134,
        "fgm": 48,
        "fga": 117,
        "fg3m": 21,
        "fg3a": 57,
        "ftm": 17,
        "fta": 23,
        "oreb": 15,
        "dreb": 41,
        "ast": 34,
        "stl": 13,
        "blk": 9,
        "tov": 18,
        "pf": 24,
    }
    assert box.home.counts["points"] == 138
    [brown] = [player for player in box.players if player.player_id == BROWN]
    assert brown == PlayerLine(
        player_id=BROWN,
        team_id=CELTICS,
        is_starter=True,
        status="played",
        status_reason=None,
        seconds=2757,
        counts={
            "points": 46,
            "fgm": 16,
            "fga": 30,
            "fg3m": 8,
            "fg3a": 14,
            "ftm": 6,
            "fta": 8,
            "oreb": 0,
            "dreb": 9,
            "ast": 6,
            "stl": 3,
            "blk": 1,
            "tov": 4,
            "pf": 5,
        },
        plus_minus=16,
    )
    assert box.problems() == [] and box.unknown == ()


def test_the_players_minutes_say_how_many_periods_a_game_had() -> None:
    # Two overtimes: each team's players add up to five times 58 minutes.
    overtime = read_box_score(traditional(CELTICS_KNICKS))
    assert (overtime.away.player_seconds, overtime.periods, overtime.game_seconds) == (17400, 6, 3480)

    regulation = read_box_score(traditional(SPURS_ROCKETS))
    assert (regulation.periods, regulation.game_seconds) == (4, 2880)


def test_a_player_who_did_not_play_has_a_status_and_no_numbers() -> None:
    box = read_box_score(traditional(MAVERICKS_HEAT))

    assert Counter((player.status, player.status_reason) for player in box.players) == {
        ("played", None): 19,
        ("dnp_coach", "DNP - Coach's Decision"): 8,
        ("inactive", "Inactive - Injury/Illness"): 5,
        ("inactive", "Inactive - G League - Two-Way"): 3,
    }
    for player in box.players:
        if not player.played:
            assert (player.seconds, player.counts, player.plus_minus) == (None, None, None)
            assert not player.is_starter
    assert sum(player.is_starter for player in box.players) == 10


@pytest.mark.parametrize(
    ("comment", "minutes", "status"),
    [
        ("", "12:00", "played"),
        # A player sent on for a moment the clock didn't move in.
        ("", "0:00", "played"),
        # One who dressed and never came on, with nothing said of him.
        ("", "", "dnp_coach"),
        ("DNP - Coach's Decision", "", "dnp_coach"),
        ("DND - Injury/Illness", "", "inactive"),
        ("Inactive - Injury/Illness", "", "inactive"),
        ("NWT - Personal", "", "not_with_team"),
        # A comment on a player with minutes is kept as the reason, and he played.
        ("DNP - Coach's Decision", "3:00", "played"),
    ],
)
def test_the_comment_and_the_minutes_give_a_players_status(comment: str, minutes: str, status: str) -> None:
    def alter(whole: Any) -> None:
        bench = players(whole)[-1]
        bench["comment"], bench["statistics"]["minutes"] = comment, minutes

    box = read_box_score(changed(traditional(SPURS_ROCKETS), alter))

    last = box.away.players[-1]
    assert (last.status, last.status_reason) == (status, comment or None)
    assert box.unknown == ()


def test_a_comment_the_parser_does_not_know_is_kept_and_reported() -> None:
    def alter(whole: Any) -> None:
        players(whole)[-1]["comment"] = "Suspended by the league"

    box = read_box_score(changed(traditional(SPURS_ROCKETS), alter))

    assert box.away.players[-1].status == "Suspended by the league"
    assert not box.away.players[-1].played
    assert box.unknown == ("Suspended by the league",)


def test_a_box_score_whose_players_do_not_add_up_to_their_team_says_so() -> None:
    def alter(whole: Any) -> None:
        players(whole)[0]["statistics"]["points"] += 2

    [problem] = read_box_score(changed(traditional(SPURS_ROCKETS), alter)).problems()

    assert problem == "the away team's points is 106, and its players' add up to 108"


def test_a_box_score_without_five_starters_or_a_whole_games_minutes_says_so() -> None:
    def alter(whole: Any) -> None:
        players(whole, "homeTeam")[0]["position"] = ""
        players(whole, "homeTeam")[1]["statistics"]["minutes"] = "5:00"

    problems = read_box_score(changed(traditional(SPURS_ROCKETS), alter)).problems()

    assert problems == [
        "the home team doesn't have five starters",
        "the home team's players' minutes add up to 209.8, which isn't five players for a whole game",
    ]


def test_a_box_score_that_is_not_one_is_turned_down() -> None:
    with pytest.raises(ParserError, match="not valid JSON"):
        read_box_score(b"<html>Access Denied</html>")
    with pytest.raises(ParserError, match='no "boxScoreTraditional" part'):
        read_box_score(b'{"message": "no data"}')
    with pytest.raises(ParserError, match="doesn't say which game"):
        read_box_score(b'{"boxScoreTraditional": {"gameId": ""}}')

    def alter(whole: Any) -> None:
        del players(whole)[0]["statistics"]["assists"]

    with pytest.raises(ParserError, match="isn't laid out as expected: KeyError: 'assists'"):
        read_box_score(changed(traditional(SPURS_ROCKETS), alter))


def test_the_tracking_box_score_gives_each_player_who_played_his_statistics() -> None:
    tracking = read_tracking(game_file(SPURS_ROCKETS, box_scores.TRACKING))

    assert (tracking.game_id, tracking.group, len(tracking.players)) == ("0022500615", "tracking", 18)
    # No minutes, no percentages, and no assists, which the traditional box score has.
    assert tracking.players[CHAMPAGNIE] == {
        "speed": 4.13,
        "distance": 2.34,
        "rebound_chances_offensive": 2.0,
        "rebound_chances_defensive": 7.0,
        "rebound_chances_total": 9.0,
        "touches": 56.0,
        "secondary_assists": 0.0,
        "free_throw_assists": 1.0,
        "passes": 39.0,
        "contested_field_goals_made": 0.0,
        "contested_field_goals_attempted": 5.0,
        "uncontested_field_goals_made": 8.0,
        "uncontested_field_goals_attempted": 12.0,
        "defended_at_rim_field_goals_made": 1.0,
        "defended_at_rim_field_goals_attempted": 1.0,
    }
    assert tracking.always_zero() == set()


def test_the_hustle_box_score_gives_each_player_it_charted_his_statistics() -> None:
    hustle = read_hustle(game_file(SPURS_ROCKETS, box_scores.HUSTLE))

    assert (hustle.game_id, hustle.group, len(hustle.players)) == ("0022500615", "hustle", 18)
    assert hustle.players[CHAMPAGNIE]["contested_shots_3pt"] == 2.0
    assert hustle.players[CHAMPAGNIE]["screen_assist_points"] == 7.0
    assert "points" not in hustle.players[CHAMPAGNIE] and "minutes" not in hustle.players[CHAMPAGNIE]
    # Nobody drew a charge that night.
    assert hustle.always_zero() == {"charges_drawn"}

    # In 2021-22 the hustle box score left out a player who played: 19 of the game's 20.
    assert len(read_hustle(game_file(CELTICS_KNICKS, box_scores.HUSTLE)).players) == 19
    assert len(read_tracking(game_file(CELTICS_KNICKS, box_scores.TRACKING)).players) == 20


def test_the_matchup_box_score_gives_each_pairing_with_the_offensive_player_first() -> None:
    game_id, matchups = read_matchups(game_file(SPURS_ROCKETS, box_scores.MATCHUPS))

    assert (game_id, len(matchups)) == ("0022500615", 158)
    longest = max(matchups, key=lambda matchup: matchup.seconds or 0)
    # De'Aaron Fox with the ball, guarded by Amen Thompson.
    assert (longest.off_player_id, longest.def_player_id) == (FOX, THOMPSON)
    assert (longest.seconds, longest.partial_possessions) == (434.0, 33.7)
    assert longest.counts == {"points": 2, "fgm": 1, "fga": 5, "fg3m": 0, "fg3a": 2, "ast": 1, "tov": 0}
    # Only what isn't zero, with whole numbers whole.
    assert longest.extra == {
        "percentage_defender_total_time": 0.4977064,
        "percentage_offensive_total_time": 0.5969739,
        "percentage_total_time_both_on": 0.595,
        "team_points": 20,
        "matchup_blocks": 1,
    }
    assert len({(matchup.off_player_id, matchup.def_player_id) for matchup in matchups}) == 158


def test_the_summary_gives_the_game_its_officials_its_arena_and_who_was_inactive() -> None:
    summary = read_summary(game_file(CELTICS_KNICKS, box_scores.SUMMARY))

    assert summary.game_id == "0022100005"
    assert summary.away == TeamFacts(CELTICS, 134, (35, 23, 24, 34, 12, 6), 10, 0)
    assert summary.home == TeamFacts(KNICKS, 138, (29, 25, 32, 30, 12, 10), 16, 2)
    assert (summary.arena_id, summary.arena_name) == (30, "Madison Square Garden")
    # "2:54" on the summary is two hours and 54 minutes.
    assert (summary.attendance, summary.duration_minutes) == (19812, 174)
    assert summary.officials == (
        Official(1162, "Scott Foster", 48),
        Official(2530, "Ed Malloy", 14),
        Official(203177, "Lauren Holtkamp", 7),
    )
    assert summary.inactives == (
        Inactive(1626196, CELTICS),
        Inactive(201143, CELTICS),
        Inactive(203457, KNICKS),
        Inactive(1629677, KNICKS),
        Inactive(201959, KNICKS),
    )


def test_a_summary_with_no_crowd_counted_has_no_attendance() -> None:
    def alter(whole: Any) -> None:
        whole["boxScoreSummary"]["attendance"] = 0

    assert read_summary(changed(game_file(SPURS_ROCKETS, box_scores.SUMMARY), alter)).attendance is None


def test_the_live_box_score_gives_what_a_summary_does_and_why_a_player_was_inactive() -> None:
    live = read_live_box_score(game_file(WIZARDS_WOLVES, box_scores.LIVE_BOX_SCORE, "nba_live"))

    assert live.game_id == "0022500259"
    assert live.away == TeamFacts(WIZARDS, 109, (29, 17, 36, 27), 6, 0)
    assert live.home == TeamFacts(WOLVES, 120, (34, 37, 23, 26), 11, 1)
    assert (live.arena_id, live.arena_name, live.attendance, live.duration_minutes) == (
        61,
        "Target Center",
        16578,
        140,
    )
    assert [official.full_name for official in live.officials] == [
        "Courtney Kirkland",
        "Karl Lane",
        "Jenna Schroeder",
    ]
    assert len(live.inactives) == 7
    assert live.inactives[1] == Inactive(1642259, WIZARDS, "INACTIVE_INJURY - Left Big toe; Soreness")
    assert live.inactives[0] == Inactive(1630536, WIZARDS, "INACTIVE_GLEAGUE_TWOWAY")


@pytest.mark.parametrize(
    ("reader", "what"),
    [
        (read_tracking, "tracking box score"),
        (read_hustle, "hustle box score"),
        (read_matchups, "matchup box score"),
        (read_summary, "summary box score"),
        (read_live_box_score, "live box score"),
    ],
)
def test_every_reader_turns_down_a_file_that_is_not_its_own(reader: Any, what: str) -> None:
    with pytest.raises(ParserError, match=f"The {what} is not valid JSON"):
        reader(b"not json")
    with pytest.raises(ParserError, match=f"The {what} has no "):
        reader(traditional(SPURS_ROCKETS))


def test_the_saved_teams_are_the_ones_the_tests_name() -> None:
    box = read_box_score(traditional(SPURS_ROCKETS))
    assert (box.away.team_id, box.home.team_id) == (SPURS, ROCKETS)
