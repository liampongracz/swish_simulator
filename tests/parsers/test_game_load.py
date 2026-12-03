"""One game's assembly: from what its files say to its rows, its checks and how far it got.

Nothing here opens a database. The files are the saved real ones, read by the real readers."""

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from swish.parsers import game_load
from swish.parsers.game_load import GameFiles, GameLoad, KnownGame, Read, assemble, box_score_problem
from swish.parsers.sources import box_scores, rotation
from swish.parsers.sources.box_scores import Inactive
from swish.parsers.worklist import ListedFile
from tests.parsers.helpers import (
    CELTICS_KNICKS,
    NOW,
    ROCKETS,
    SPURS,
    SPURS_ROCKETS,
    SUNS,
    SUNS_THUNDER,
    WARRIORS_HORNETS,
    WIZARDS_WOLVES,
    SavedGame,
    changed,
    game_file,
)

# The file IDs the stand-in manifest gives each kind of file.
IDS = {
    box_scores.TRADITIONAL: 1,
    box_scores.TRACKING: 2,
    box_scores.HUSTLE: 3,
    box_scores.MATCHUPS: 4,
    box_scores.SUMMARY: 5,
    rotation.ROTATION: 6,
    box_scores.LIVE_BOX_SCORE: 7,
}
ARENAS = {215: 215, 30: 30, 61: 61}
STAMP = ("nba_stats", 1, 3, NOW)


def listed(endpoint: str, source: str = "nba_stats") -> ListedFile:
    return ListedFile(
        file_id=IDS[endpoint],
        source=source,
        endpoint=endpoint,
        path=f"archive/{source}/{endpoint}.json.gz",
        fetched_at=datetime(2026, 1, 21, 9, tzinfo=UTC),
        status="pending",
        parser=None,
        parser_version=None,
    )


def known(game: SavedGame, **change: Any) -> KnownGame:
    whole = KnownGame(
        game.game_id,
        game.season,
        game.day,
        game.home,
        game.away,
        game.venue_id,
        game.home_score,
        game.away_score,
    )
    return replace(whole, **change)


def files(game: SavedGame, *endpoints: str) -> GameFiles:
    """What the readers find in a game's saved files: all six, or the ones named."""

    def read(endpoint: str, reader: Any) -> Any:
        if endpoints and endpoint not in endpoints:
            return None
        value = reader(game_file(game, endpoint))
        return Read(value[1] if isinstance(value, tuple) else value, listed(endpoint))

    return GameFiles(
        box=read(box_scores.TRADITIONAL, box_scores.read_box_score),
        tracking=read(box_scores.TRACKING, box_scores.read_tracking),
        hustle=read(box_scores.HUSTLE, box_scores.read_hustle),
        matchups=read(box_scores.MATCHUPS, box_scores.read_matchups),
        summary=read(box_scores.SUMMARY, box_scores.read_summary),
        rotation=read(rotation.ROTATION, rotation.read_rotation),
    )


def put_together(
    game: SavedGame,
    found: GameFiles | None = None,
    gaps: dict[str, str] | None = None,
    arenas: dict[int, int] | None = None,
    **change: Any,
) -> GameLoad:
    return assemble(
        known(game, **change),
        found or files(game),
        gaps or {},
        ARENAS if arenas is None else arenas,
        box_version=3,
        rotation_version=4,
        now=NOW,
    )


def checks(load: GameLoad) -> dict[str, bool]:
    return {check.name: check.ok for check in load.checks}


def detail(load: GameLoad, name: str) -> Any:
    [check] = [check for check in load.checks if check.name == name]
    return check.detail


def test_a_whole_game_becomes_its_rows_with_every_check_passing() -> None:
    load = put_together(SPURS_ROCKETS)

    assert (load.status, load.held_at_step, load.message) == ("box_only", "events", None)
    assert load.loaded and load.failed_checks == []
    assert checks(load) == {"box_score": True, "five_a_side": True, "spell_seconds": True}
    assert (load.periods, load.attendance, load.duration_minutes) == (4, 18055, 141)
    assert load.file_ids == [1, 2, 3, 4, 5, 6]
    assert (len(load.player_games), len(load.stats), len(load.matchups)) == (35, 540, 158)
    assert (len(load.officials), len(load.spells)) == (3, 79)

    # A player who played: his line, stamped with the traditional box score's file.
    [sengun] = [row for row in load.player_games if row[1] == 1630578]
    assert sengun == (
        "0022500615",
        1630578,
        ROCKETS,
        True,
        "played",
        None,
        2014,
        *(20, 7, 13, 1, 3, 5, 5, 0, 13, 9, 0, 2, 4, 0),
        -2,
        *STAMP,
    )
    # One who sat: a status, a reason and no numbers.
    [sat] = [row for row in load.player_games if row[1] == 1631120]
    assert sat[3:7] == (False, "dnp_coach", "DNP - Coach's Decision", None)
    assert sat[7:22] == (None,) * 15

    # A team's line is the box score's counts, then what only the summary has.
    assert load.team_lines[SPURS] == (
        *(106, 41, 105, 14, 50, 10, 10, 14, 31, 24, 7, 5, 9, 16),
        12,
        0,
        [39, 31, 22, 14],
        *STAMP,
    )
    assert load.officials[0] == ("0022500615", 1151, "Sean Corbin", 33, "nba_stats", 5, 3, NOW)
    # A spell carries the rotation parser's version, not the box score parser's.
    assert load.spells[0] == ("0022500615", 203084, SPURS, 0.0, 414.0, 3, 1, "nba_stats", 6, 4, NOW)
    assert ("0022500615", 1630577, "hustle", "contested_shots_3pt", 2.0, "nba_stats", 3, 3, NOW) in load.stats


def test_a_double_overtime_game_has_six_periods() -> None:
    load = put_together(CELTICS_KNICKS)

    assert (load.periods, load.failed_checks) == (6, [])
    assert load.team_lines[CELTICS_KNICKS.home][16] == [29, 25, 32, 30, 12, 10]


def test_the_players_who_were_not_in_uniform_come_from_the_summary() -> None:
    load = put_together(SPURS_ROCKETS)

    inactive = [row for row in load.player_games if row[4] == "inactive"]
    assert len(inactive) == 8
    # No numbers and no reason, and the summary's file as where the row came from.
    assert inactive[0] == (
        "0022500615",
        1642357,
        SPURS,
        False,
        "inactive",
        None,
        *(None,) * 16,
        "nba_stats",
        5,
        3,
        NOW,
    )


def test_the_live_box_scores_word_on_an_inactive_player_comes_first() -> None:
    found = files(SPURS_ROCKETS)
    assert found.summary is not None
    said = found.summary.value
    live = replace(
        said,
        inactives=(
            Inactive(1642357, SPURS, "INACTIVE_INJURY - Left Ankle; Sprain"),
            # A player the box score has a line for stays as the box score has him.
            Inactive(1631120, ROCKETS, "INACTIVE_COACH"),
            # One of neither team is not this game's.
            Inactive(999, 1610612737, "INACTIVE_INJURY"),
        ),
    )
    found = replace(found, live=Read(live, listed(box_scores.LIVE_BOX_SCORE, "nba_live")))

    load = put_together(SPURS_ROCKETS, found)

    by_player = {row[1]: row for row in load.player_games}
    assert by_player[1642357][4:6] == ("inactive", "INACTIVE_INJURY - Left Ankle; Sprain")
    assert by_player[1642357][-4:] == ("nba_live", 7, 3, NOW)
    assert by_player[1631120][4] == "dnp_coach"
    assert 999 not in by_player
    assert len(load.player_games) == 35


def test_a_live_box_score_stands_in_for_a_summary_the_nba_never_filled_in() -> None:
    box = Read(
        box_scores.read_box_score(game_file(WIZARDS_WOLVES, box_scores.TRADITIONAL)),
        listed(box_scores.TRADITIONAL),
    )
    live = Read(
        box_scores.read_live_box_score(game_file(WIZARDS_WOLVES, box_scores.LIVE_BOX_SCORE, "nba_live")),
        listed(box_scores.LIVE_BOX_SCORE, "nba_live"),
    )

    load = put_together(WIZARDS_WOLVES, GameFiles(box=box, live=live))

    assert (load.attendance, load.duration_minutes) == (16578, 140)
    assert [row[2] for row in load.officials] == ["Courtney Kirkland", "Karl Lane", "Jenna Schroeder"]
    assert load.team_lines[WIZARDS_WOLVES.away][14:17] == (6, 0, [29, 17, 36, 27])
    assert sum(row[4] == "inactive" for row in load.player_games) == 7
    # Without a rotation the game stops a step earlier.
    assert (load.held_at_step, load.message) == ("rotation", "The archive has no good copy of the rotation.")
    assert checks(load) == {"box_score": True, "five_a_side": False}


def test_a_box_score_of_another_game_or_other_teams_cannot_be_loaded() -> None:
    box = files(SPURS_ROCKETS, box_scores.TRADITIONAL).box.value

    assert box_score_problem(known(SPURS_ROCKETS), box) is None
    assert box_score_problem(known(SPURS_ROCKETS, game_id="0022500616"), box) == (
        "The traditional box score is of game 0022500615."
    )
    assert box_score_problem(known(SPURS_ROCKETS, home_team_id=SPURS, away_team_id=ROCKETS), box) == (
        f"The traditional box score has team {SPURS} at team {ROCKETS}, and the schedule has team "
        f"{ROCKETS} at team {SPURS}."
    )


def test_a_box_score_that_does_not_add_up_cannot_be_loaded() -> None:
    def alter(whole: Any) -> None:
        whole["boxScoreTraditional"]["homeTeam"]["players"][0]["statistics"]["assists"] -= 1

    box = box_scores.read_box_score(changed(game_file(SPURS_ROCKETS, box_scores.TRADITIONAL), alter))
    why = box_score_problem(known(SPURS_ROCKETS), box)

    assert why == (
        "The traditional box score doesn't add up: the home team's ast is 29, and its players' add up to 28."
    )
    load = game_load.held("0022500615", why, {}, [1])
    assert (load.status, load.held_at_step, load.message) == ("failed", "box_scores", why)
    assert not load.loaded and load.failed_checks == ["box_score"]
    assert load.player_games == [] and load.team_lines == {}


def test_a_file_the_gaps_list_calls_hollow_or_partial_gives_no_statistics() -> None:
    whole = put_together(SPURS_ROCKETS)
    load = put_together(
        SPURS_ROCKETS,
        gaps={
            "nba_stats/boxscoreplayertrackv3": "hollow",
            "nba_stats/boxscorehustlev2": "partial",
            "nba_stats/boxscorematchupsv3": "hollow",
        },
    )

    assert (len(whole.stats), len(whole.matchups)) == (540, 158)
    assert load.stats == [] and load.matchups == []
    # The rest of the game is as it was, and the files still count as read.
    assert load.player_games == whole.player_games and load.spells == whole.spells
    assert load.file_ids == [1, 2, 3, 4, 5, 6] and load.failed_checks == []
    assert load.gaps["nba_stats/boxscorehustlev2"] == "partial"


def test_a_flawed_file_loses_only_the_statistics_that_are_zero_for_everyone() -> None:
    whole = put_together(SPURS_ROCKETS)
    load = put_together(SPURS_ROCKETS, gaps={"nba_stats/boxscorehustlev2": "flawed"})

    # Nobody was credited with a charge drawn, so in a flawed file that statistic wasn't measured.
    assert {row[3] for row in whole.stats} - {row[3] for row in load.stats} == {"charges_drawn"}
    assert len(load.stats) == 540 - 18
    assert sum(row[2] == "tracking" for row in load.stats) == 270


def test_a_statistic_of_a_player_the_box_score_says_did_not_play_is_left_out() -> None:
    found = files(SPURS_ROCKETS)
    assert found.tracking is not None
    extra = replace(found.tracking.value, players={**found.tracking.value.players, 1631120: {"touches": 3.0}})

    load = put_together(SPURS_ROCKETS, replace(found, tracking=Read(extra, listed(box_scores.TRACKING))))

    assert len(load.stats) == 540
    assert all(row[1] != 1631120 for row in load.stats)


def test_a_matchup_that_names_a_player_who_did_not_play_is_loaded_and_reported() -> None:
    found = files(SPURS_ROCKETS)
    assert found.matchups is not None
    stranger = replace(found.matchups.value[0], def_player_id=1631120)

    load = put_together(
        SPURS_ROCKETS,
        replace(found, matchups=Read([stranger, *found.matchups.value[1:]], listed(box_scores.MATCHUPS))),
    )

    assert len(load.matchups) == 158
    assert load.failed_checks == ["matchup_players"]
    assert detail(load, "matchup_players") == "1 matchups name a player who didn't play."


def test_a_summary_that_disagrees_with_the_box_score_is_reported() -> None:
    found = files(SPURS_ROCKETS)
    assert found.summary is not None
    said = found.summary.value
    other = replace(said, away=replace(said.away, score=107, period_points=(39, 31, 22, 14, 1)))

    load = put_together(SPURS_ROCKETS, replace(found, summary=Read(other, listed(box_scores.SUMMARY))))

    assert load.failed_checks == ["summary_score", "periods"]
    assert detail(load, "summary_score") == (
        "The away team has 106 points in the box score and 107 in the summary, [39, 31, 22, 14, 1] by period."
    )
    assert detail(load, "periods") == (
        "The away team's minutes make 4 periods and its points are given for 5."
    )
    # The game is still loaded: these are things to look at, not reasons to hold it.
    assert load.loaded and len(load.spells) == 79


def test_a_final_score_the_schedule_has_differently_is_reported() -> None:
    load = put_together(SPURS_ROCKETS, away_score=105)

    assert load.failed_checks == ["schedule_score"]
    assert detail(load, "schedule_score") == (
        "The box score ends 106 to 111, away team first, and the schedule has 105 to 111."
    )
    # A schedule that has no score yet has nothing to disagree with.
    assert put_together(SPURS_ROCKETS, home_score=None, away_score=None).failed_checks == []


def test_a_summary_played_in_another_building_than_the_schedule_has_is_reported() -> None:
    elsewhere = put_together(SPURS_ROCKETS, venue_id=30)
    assert elsewhere.failed_checks == ["arena"]
    assert detail(elsewhere, "arena") == (
        "The summary's arena, Toyota Center with ID 215, is building 215 in ref.venues, and the schedule "
        "has 30."
    )

    unknown = put_together(SPURS_ROCKETS, arenas={})
    assert detail(unknown, "arena") == (
        "The summary's arena, Toyota Center with ID 215, is not in ref.venue_names."
    )


def test_a_game_with_no_summary_and_no_live_box_score_says_so() -> None:
    load = put_together(SPURS_ROCKETS, files(SPURS_ROCKETS, box_scores.TRADITIONAL, rotation.ROTATION))

    assert load.failed_checks == ["summary"]
    assert (load.attendance, load.duration_minutes, load.officials) == (None, None, [])
    assert load.team_lines[SPURS][14:17] == (None, None, None)
    assert len(load.player_games) == 27 and len(load.spells) == 79


def test_a_summary_of_another_game_is_not_used() -> None:
    found = files(SPURS_ROCKETS)
    other = Read(
        box_scores.read_summary(game_file(CELTICS_KNICKS, box_scores.SUMMARY)), listed(box_scores.SUMMARY)
    )

    load = put_together(SPURS_ROCKETS, replace(found, summary=other))

    assert load.failed_checks == ["summary"]
    assert load.officials == [] and len(load.player_games) == 27


def test_a_summary_that_lists_no_officials_says_so() -> None:
    found = files(SPURS_ROCKETS)
    assert found.summary is not None
    bare = replace(found.summary.value, officials=())

    load = put_together(SPURS_ROCKETS, replace(found, summary=Read(bare, listed(box_scores.SUMMARY))))

    assert load.failed_checks == ["officials"] and load.officials == []
    assert load.attendance == 18055


def test_a_game_the_nba_has_no_rotation_for_is_loaded_without_spells() -> None:
    found = replace(files(SPURS_ROCKETS), rotation=None)

    load = put_together(SPURS_ROCKETS, found, gaps={"nba_stats/gamerotation": "unavailable"})

    assert (load.status, load.held_at_step) == ("box_only", "rotation")
    assert load.message == "The NBA has no usable rotation for this game."
    assert load.spells == [] and len(load.player_games) == 35
    assert checks(load) == {"box_score": True, "five_a_side": False}


def test_a_rotation_that_does_not_fit_the_game_gives_no_spells() -> None:
    load = put_together(
        WARRIORS_HORNETS,
        files(WARRIORS_HORNETS, box_scores.TRADITIONAL, rotation.ROTATION),
        gaps={"nba_stats/gamerotation": "flawed"},
    )

    assert (load.status, load.held_at_step, load.spells) == ("box_only", "rotation", [])
    assert load.message is not None
    assert load.message.startswith(
        "The rotation doesn't fit the game: the away team doesn't have five players on the floor for "
        "2,168.6 seconds; the away team has a spell that ends before it starts; "
    )
    assert len(detail(load, "five_a_side")) == 4
    assert len(load.player_games) == 26


def test_a_rotation_of_another_game_gives_no_spells() -> None:
    found = files(SPURS_ROCKETS)
    other = Read(rotation.read_rotation(game_file(CELTICS_KNICKS, "gamerotation")), listed("gamerotation"))

    load = put_together(SPURS_ROCKETS, replace(found, rotation=other))

    assert (load.held_at_step, load.spells) == ("rotation", [])
    assert detail(load, "five_a_side") == ["the rotation is of another game or of other teams"]


def test_a_rotation_whose_points_do_not_add_up_to_the_score_loses_its_points() -> None:
    load = put_together(SUNS_THUNDER, files(SUNS_THUNDER, box_scores.TRADITIONAL, rotation.ROTATION))

    assert (load.held_at_step, len(load.spells)) == ("events", 68)
    assert checks(load) == {
        "box_score": True,
        "summary": False,
        "five_a_side": True,
        "spell_seconds": True,
        "spell_points": False,
    }
    assert detail(load, "spell_points") == (
        "The away team's spells credit 127 points and the box score has 124."
    )
    # The times are good and are kept. The points and the margin are empty, for both teams.
    assert all(row[5:7] == (None, None) for row in load.spells)
    assert load.spells[0][:5] == ("0022100893", 201580, SUNS, 499.0, 707.7)


def test_a_rotation_the_gaps_list_calls_flawed_loses_its_points_even_where_they_add_up() -> None:
    load = put_together(SPURS_ROCKETS, gaps={"nba_stats/gamerotation": "flawed"})

    assert len(load.spells) == 79 and all(row[5:7] == (None, None) for row in load.spells)
    assert detail(load, "spell_points") == "The list of known gaps says the rotation's points are wrong."


def test_a_player_whose_spells_are_not_his_box_score_minutes_is_reported() -> None:
    found = files(SPURS_ROCKETS)
    box = found.box.value
    first = box.away.players[0]
    assert first.seconds is not None
    shifted = replace(first, seconds=first.seconds - 30)
    other = replace(box.away.players[1], seconds=(box.away.players[1].seconds or 0) + 30)
    away = replace(box.away, players=(shifted, other, *box.away.players[2:]))

    load = put_together(
        SPURS_ROCKETS, replace(found, box=Read(replace(box, away=away), listed(box_scores.TRADITIONAL)))
    )

    assert load.failed_checks == ["spell_seconds"]
    # Each is his box score seconds, then his seconds on the floor.
    assert detail(load, "spell_seconds") == {203084: [1507, 1476.5], 1630577: [2020, 2050.0]}
    assert len(load.spells) == 79


def test_a_status_the_parser_does_not_know_is_loaded_as_it_came_and_reported() -> None:
    def alter(whole: Any) -> None:
        whole["boxScoreTraditional"]["awayTeam"]["players"][-1]["comment"] = "Suspended by the league"

    box = box_scores.read_box_score(changed(game_file(SPURS_ROCKETS, box_scores.TRADITIONAL), alter))
    found = replace(files(SPURS_ROCKETS), box=Read(box, listed(box_scores.TRADITIONAL)))

    load = put_together(SPURS_ROCKETS, found)

    assert load.unknown_statuses == ("Suspended by the league",)
    assert load.failed_checks == ["player_status"]
    assert detail(load, "player_status") == ["Suspended by the league"]
    assert sum(row[4] == "Suspended by the league" for row in load.player_games) == 1


def test_a_check_is_written_with_its_detail_only_when_it_has_one() -> None:
    assert game_load.Check("box_score", True).as_json() == {"check": "box_score", "ok": True}
    assert game_load.Check("summary", False, "Nothing.").as_json() == {
        "check": "summary",
        "ok": False,
        "detail": "Nothing.",
    }
    assert game_load.gap_key("nba_stats", "gamerotation") == "nba_stats/gamerotation"
    assert SUNS in put_together(SUNS_THUNDER, files(SUNS_THUNDER, "boxscoretraditionalv3")).team_lines
