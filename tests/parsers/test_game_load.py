"""One game's assembly: from what its files say to its rows, its checks and how far it got.

Nothing here opens a database. The files are the saved real ones, read by the real readers."""

import copy
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from swish.parsers import game_load
from swish.parsers.checks import Check
from swish.parsers.corrections import read_corrections
from swish.parsers.game_load import GameFiles, GameLoad, KnownGame, Read, assemble, box_score_problem
from swish.parsers.sources import box_scores, events, rotation, stats_events
from swish.parsers.sources.box_scores import Inactive
from swish.parsers.worklist import ListedFile
from tests.parsers.helpers import (
    CELTICS_BUCKS,
    CELTICS_KNICKS,
    MAVERICKS_HEAT,
    NOW,
    NUGGETS_WOLVES,
    ROCKETS,
    SPURS,
    SPURS_ROCKETS,
    SUNS,
    SUNS_THUNDER,
    WARRIORS_HORNETS,
    WIZARDS_WOLVES,
    SavedGame,
    changed,
    correction,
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
    events.PLAY_BY_PLAY: 8,
    stats_events.PLAY_BY_PLAY: 9,
}
# The saved games that have their two play-by-plays among the fixtures.
WITH_PLAY_BY_PLAY = (SPURS_ROCKETS, CELTICS_KNICKS, MAVERICKS_HEAT, CELTICS_BUCKS, NUGGETS_WOLVES)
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
    """What the readers find in a game's saved files: all six box score and rotation files, or the
    ones named, and the two play-by-plays where the fixtures have them."""

    def read(endpoint: str, reader: Any) -> Any:
        if endpoints and endpoint not in endpoints:
            return None
        value = reader(game_file(game, endpoint))
        return Read(value[1] if isinstance(value, tuple) else value, listed(endpoint))

    def play_by_play(endpoint: str, source: str, reader: Any) -> Any:
        if game not in WITH_PLAY_BY_PLAY:
            return None
        return Read(reader(game_file(game, endpoint, source)), listed(endpoint, source))

    return GameFiles(
        events=play_by_play(events.PLAY_BY_PLAY, events.SOURCE, events.read_events),
        stats_events=play_by_play(
            stats_events.PLAY_BY_PLAY, stats_events.SOURCE, stats_events.read_stats_events
        ),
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
    lines: tuple[str, ...] = (),
    **change: Any,
) -> GameLoad:
    """``lines`` is the game's lines of the corrections file, as they are written there."""
    return assemble(
        known(game, **change),
        found or files(game),
        gaps or {},
        ARENAS if arenas is None else arenas,
        box_version=3,
        rotation_version=4,
        events_version=5,
        now=NOW,
        lines=read_corrections("\n".join(lines).encode()).of(game.game_id),
    )


def checks(load: GameLoad) -> dict[str, bool]:
    return {check.name: check.ok for check in load.checks}


def detail(load: GameLoad, name: str) -> Any:
    [check] = [check for check in load.checks if check.name == name]
    return check.detail


def test_a_whole_game_becomes_its_rows_with_every_check_passing() -> None:
    load = put_together(SPURS_ROCKETS)

    # Every step passed, so the game has its events, possessions, chances and stints.
    assert (load.status, load.held_at_step, load.message) == ("full", None, None)
    assert load.loaded and load.failed_checks == []
    assert checks(load) == dict.fromkeys(
        (
            "box_score",
            "five_a_side",
            "spell_seconds",
            "running_score",
            "second_play_by_play",
            "event_counts",
            "spells_source",
            "spells_agree",
            "on_floor",
            "alternation",
            "stints",
            "team_points",
            "team_rebounds",
            "team_turnovers",
            "possession_points",
            "chance_coverage",
            "feed_view",
            "scoring_plays",
        ),
        True,
    )
    assert detail(load, "spells_source") == "rotation" and not load.spells_from_play_by_play
    assert (load.events_follow, load.fixes, load.unknown_actions) == (True, [], ())
    assert (load.periods, load.attendance, load.duration_minutes) == (4, 18055, 141)
    assert load.file_ids == [1, 2, 3, 4, 5, 6, 8, 9]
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

    # The event tables carry the live play-by-play's file and the events parser's version.
    counted = (load.events, load.possessions, load.chances, load.stints, load.stint_players)
    assert [len(rows) for rows in counted] == [576, 196, 227, 35, 350]
    assert all(row[-4:] == ("nba_live", 8, 5, NOW) for rows in counted for row in rows)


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
    assert checks(load) == {"box_score": True, "five_a_side": False, "running_score": False}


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
    assert load.file_ids == [1, 2, 3, 4, 5, 6, 8, 9] and load.failed_checks == []
    assert load.gaps["nba_stats/boxscorehustlev2"] == "partial"


def test_a_flawed_file_loses_only_the_statistics_that_are_zero_for_everyone() -> None:
    whole = put_together(SPURS_ROCKETS)
    load = put_together(SPURS_ROCKETS, gaps={"nba_stats/boxscorehustlev2": "flawed"})

    # Nobody was credited with a charge drawn, so in a flawed file that statistic wasn't measured.
    assert {row[3] for row in whole.stats} - {row[3] for row in load.stats} == {"charges_drawn"}
    assert len(load.stats) == 540 - 18
    assert sum(row[2] == "tracking" for row in load.stats) == 270


def test_a_flawed_tracking_file_loses_the_shots_that_were_hardly_followed() -> None:
    def four_contested(whole: Any) -> None:
        players = [
            player["statistics"]
            for side in ("awayTeam", "homeTeam")
            for player in whole["boxScorePlayerTrack"][side]["players"]
        ]
        for number, player in enumerate(players):
            player["contestedFieldGoalsAttempted"] = 1 if number < 4 else 0

    found = files(SPURS_ROCKETS)
    assert found.tracking is not None
    content = changed(game_file(SPURS_ROCKETS, box_scores.TRACKING), four_contested)
    found = replace(found, tracking=replace(found.tracking, value=box_scores.read_tracking(content)))

    def names(load: GameLoad) -> set[str]:
        return {row[3] for row in load.stats if row[2] == "tracking"}

    whole = names(put_together(SPURS_ROCKETS, found))
    flawed = names(put_together(SPURS_ROCKETS, found, gaps={"nba_stats/boxscoreplayertrackv3": "flawed"}))
    # A shot nobody was seen to contest is counted as uncontested, so all four counts go. The rest stays.
    assert whole - flawed == {
        "contested_field_goals_made",
        "contested_field_goals_attempted",
        "uncontested_field_goals_made",
        "uncontested_field_goals_attempted",
    }
    assert len(whole) == 15 and flawed < whole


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

    assert load.failed_checks == ["summary_score", "periods", "team_points"]
    assert detail(load, "summary_score") == (
        "The away team has 106 points in the box score and 107 in the summary, [39, 31, 22, 14, 1] by period."
    )
    assert detail(load, "periods") == (
        "The away team's minutes make 4 periods and its points are given for 5."
    )
    # The box scores and the spells are still loaded. The events aren't: the box score test checks each
    # team's points by period, with the summary's numbers first and then the actions'.
    assert load.loaded and len(load.spells) == 79
    assert detail(load, "team_points") == {
        str(SPURS): {"by_period": [[39, 31, 22, 14, 1], [39, 31, 22, 14, 0]]}
    }
    assert (load.status, load.held_at_step, load.events) == ("box_only", "box_score_test", [])
    assert load.message == "The box score test fails: team_points."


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


def test_a_game_the_nba_has_no_rotation_for_gets_its_spells_from_the_play_by_play() -> None:
    found = replace(files(SPURS_ROCKETS), rotation=None)

    load = put_together(SPURS_ROCKETS, found, gaps={"nba_stats/gamerotation": "unavailable"})

    # The box score's starters and the play-by-play's substitutions give the same spells, without the
    # points, and they carry the play-by-play's file.
    assert (load.status, load.held_at_step, load.message) == ("full", None, None)
    assert load.failed_checks == ["five_a_side"]
    assert detail(load, "five_a_side") == "The NBA has no usable rotation for this game."
    assert detail(load, "spells_source") == "play_by_play" and load.spells_from_play_by_play
    assert "spells_agree" not in checks(load) and "spell_seconds" not in checks(load)
    assert len(load.spells) == 79 and len(load.stints) == 35
    assert load.spells[0] == ("0022500615", 203084, SPURS, 0.0, 414.0, None, None, "nba_live", 8, 5, NOW)


def test_a_game_with_no_rotation_and_no_play_by_play_is_held_at_the_rotation() -> None:
    found = replace(files(SPURS_ROCKETS), rotation=None, events=None)

    load = put_together(SPURS_ROCKETS, found, gaps={"nba_stats/gamerotation": "unavailable"})

    assert (load.status, load.held_at_step) == ("box_only", "rotation")
    assert load.message == "The NBA has no usable rotation for this game."
    assert load.spells == [] and len(load.player_games) == 35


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


def test_a_rotation_of_another_game_is_not_used() -> None:
    found = files(SPURS_ROCKETS)
    other = Read(rotation.read_rotation(game_file(CELTICS_KNICKS, "gamerotation")), listed("gamerotation"))

    load = put_together(SPURS_ROCKETS, replace(found, rotation=other))

    assert detail(load, "five_a_side") == ["the rotation is of another game or of other teams"]
    # The play-by-play's spells are used in its place.
    assert (load.status, detail(load, "spells_source"), len(load.spells)) == ("full", "play_by_play", 79)

    # With no play-by-play there are no spells at all.
    load = put_together(SPURS_ROCKETS, replace(found, rotation=other, events=None))

    assert (load.held_at_step, load.spells) == ("rotation", [])


def test_a_rotation_whose_points_do_not_add_up_to_the_score_loses_its_points() -> None:
    load = put_together(SUNS_THUNDER, files(SUNS_THUNDER, box_scores.TRADITIONAL, rotation.ROTATION))

    assert (load.held_at_step, len(load.spells)) == ("events", 68)
    assert load.message == "The archive has no good copy of the live play-by-play."
    assert checks(load) == {
        "box_score": True,
        "summary": False,
        "five_a_side": True,
        "spell_seconds": True,
        "spell_points": False,
        "running_score": False,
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
    assert Check("box_score", True).as_json() == {"check": "box_score", "ok": True}
    assert Check("summary", False, "Nothing.").as_json() == {
        "check": "summary",
        "ok": False,
        "detail": "Nothing.",
    }
    assert game_load.gap_key("nba_stats", "gamerotation") == "nba_stats/gamerotation"
    assert SUNS in put_together(SUNS_THUNDER, files(SUNS_THUNDER, "boxscoretraditionalv3")).team_lines


def traditional_and_play_by_play(game: SavedGame) -> GameFiles:
    return files(game, box_scores.TRADITIONAL)


def test_a_game_the_nba_changed_afterward_gets_the_later_fixes_and_equals_its_box_score() -> None:
    load = put_together(CELTICS_BUCKS, traditional_and_play_by_play(CELTICS_BUCKS), arenas={})

    assert checks(load)["running_score"] and checks(load)["second_play_by_play"]
    assert checks(load)["event_counts"]
    assert load.fixes == [
        {"from": "playbyplayv3", "action": 288, "fix": "player", "was": 1626192, "now": 1628401},
        {"from": "playbyplayv3", "action": 288, "fix": "team", "was": 1610612749, "now": 1610612738},
        {
            "from": "playbyplayv3",
            "action": 288,
            "fix": "rebound_kind",
            "was": "offensive",
            "now": "defensive",
        },
        {"from": "playbyplayv3", "action": 575, "fix": "steal", "was": 1628436, "now": 1630202},
        {
            "from": "playbyplayv3",
            "action": 672,
            "fix": "added",
            "was": None,
            "now": "White Lost Ball Turnover (P3.T8)",
        },
    ]
    assert load.file_ids == [1, 8, 9]


def test_without_the_second_play_by_play_the_live_feed_is_compared_as_it_is() -> None:
    found = replace(traditional_and_play_by_play(CELTICS_BUCKS), stats_events=None)

    load = put_together(CELTICS_BUCKS, found, arenas={})

    assert load.events_follow and load.fixes == []
    assert detail(load, "second_play_by_play") == "The archive has no good copy of the second play-by-play."
    # Each count that differs, as the box score's number and then the actions'.
    assert detail(load, "event_counts") == {
        "1626192": {"oreb": [1, 2], "stl": [2, 1]},
        "1628401": {"dreb": [7, 6], "tov": [3, 2]},
        "1628436": {"stl": [0, 1]},
        "1630202": {"stl": [2, 1]},
    }
    # The fixture has no rotation, and the play-by-play's spells are used. The counts hold the game.
    assert (load.status, load.held_at_step) == ("box_only", "box_score_test")
    assert load.message is not None and load.message.startswith("The box score test fails: event_counts")
    assert load.events == []


def test_a_second_play_by_play_that_does_not_end_on_the_final_score_is_not_used() -> None:
    def lose_a_basket(whole: Any) -> None:
        made = next(one for one in whole["game"]["actions"] if one["actionType"] == "Made Shot")
        made["actionType"], made["shotResult"] = "Missed Shot", "Missed"

    found = traditional_and_play_by_play(CELTICS_BUCKS)
    short = stats_events.read_stats_events(changed(game_file(CELTICS_BUCKS, "playbyplayv3"), lose_a_basket))
    assert found.stats_events is not None

    load = put_together(
        CELTICS_BUCKS, replace(found, stats_events=replace(found.stats_events, value=short)), arenas={}
    )

    assert load.fixes == [] and not checks(load)["event_counts"]
    assert detail(load, "second_play_by_play") == (
        "The second play-by-play has 4 periods and ends 121 to 125, away team first, which isn't the box "
        "score. Its fixes aren't used."
    )


def test_a_running_score_that_does_not_follow_holds_the_game_at_the_events() -> None:
    def lose_two_baskets(whole: Any) -> None:
        made = [one for one in whole["game"]["actions"] if one.get("shotResult") == "Made"]
        made[0]["shotResult"] = made[40]["shotResult"] = "Missed"

    found = files(SPURS_ROCKETS)
    broken = events.read_events(changed(game_file(SPURS_ROCKETS, "playbyplay", "nba_live"), lose_two_baskets))
    assert found.events is not None

    load = put_together(SPURS_ROCKETS, replace(found, events=replace(found.events, value=broken)))

    assert (load.status, load.held_at_step, load.events_follow) == ("box_only", "events", False)
    assert load.message == (
        "The play-by-play's running score doesn't follow its actions: after action 12 the feed has 2 to "
        "0, home team first, and the actions add up to 0 to 0; after action 214 the feed has 38 to 47, "
        "home team first, and the actions add up to 35 to 47."
    )
    assert len(detail(load, "running_score")) == 2
    assert "event_counts" not in checks(load) and "second_play_by_play" not in checks(load)
    # The box scores and the spells load as they would have.
    assert len(load.player_games) == 35 and len(load.spells) == 79


def test_a_game_the_nba_has_no_live_play_by_play_for_is_held_at_the_events() -> None:
    found = replace(files(SPURS_ROCKETS), events=None)

    load = put_together(SPURS_ROCKETS, found, gaps={"nba_live/playbyplay": "unavailable"})

    assert (load.held_at_step, load.events_follow) == ("events", False)
    assert load.message == "The NBA has no usable live play-by-play for this game."
    assert detail(load, "running_score") == load.message


def test_an_action_the_parser_does_not_know_is_reported() -> None:
    def rename(whole: Any) -> None:
        whole["game"]["actions"][3]["actionType"] = "drone"

    found = files(SPURS_ROCKETS)
    odd = events.read_events(changed(game_file(SPURS_ROCKETS, "playbyplay", "nba_live"), rename))
    assert found.events is not None

    load = put_together(SPURS_ROCKETS, replace(found, events=replace(found.events, value=odd)))

    assert load.unknown_actions == ("drone",)
    assert detail(load, "action_types") == ["drone"]
    # The action is kept as it came, and holds nothing by itself. This one was a rebound, so the
    # player's rebounds are one short of his box score, and that holds the game.
    assert detail(load, "event_counts") == {"1630578": {"dreb": [13, 12]}}
    assert (load.held_at_step, load.message) == ("box_score_test", "The box score test fails: event_counts.")


# --- the corrections kept by hand

# The first minute of San Antonio at Houston in the live feed: Sengun's rebound is action 8, his bad
# pass out of bounds action 9, a San Antonio miss action 10, its rebound action 11 and Thompson's dunk
# action 12. Castle's offensive rebound is action 20.
SENGUN, CASTLE = 1630578, 1642264
BAD_PASS = "A. Sengun bad pass out-of-bounds TURNOVER (1 TO)"
DUNK = "A. Thompson cutting DUNK (2 PTS) (A. Sengun 1 AST)"


def action(actions: list[dict[str, Any]], number: int) -> dict[str, Any]:
    return next(one for one in actions if one["actionNumber"] == number)


def with_feed(change: Callable[[list[dict[str, Any]]], None], second: bool = False) -> GameFiles:
    """San Antonio at Houston with something in its live feed altered. The second play-by-play is left
    out unless asked for, since its fixes would put most alterations right."""

    def on_actions(whole: Any) -> None:
        change(whole["game"]["actions"])

    found = files(SPURS_ROCKETS)
    assert found.events is not None
    altered = events.read_events(changed(game_file(SPURS_ROCKETS, "playbyplay", "nba_live"), on_actions))
    found = replace(found, events=replace(found.events, value=altered))
    return found if second else replace(found, stats_events=None)


def dunk_too_early(actions: list[dict[str, Any]]) -> None:
    """The dunk is listed before the miss that led to it."""
    action(actions, 12)["orderNumber"] = 95000


def bad_pass_twice(actions: list[dict[str, Any]]) -> None:
    """The bad pass is in the feed a second time, as action 900."""
    again = copy.deepcopy(action(actions, 9)) | {"actionNumber": 900, "orderNumber": 95000}
    actions.insert(actions.index(action(actions, 9)) + 1, again)


def no_bad_pass(actions: list[dict[str, Any]]) -> None:
    actions.remove(action(actions, 9))


def wrong_rebound_kind(actions: list[dict[str, Any]]) -> None:
    action(actions, 20)["subType"] = "defensive"


def rows_but_order(load: GameLoad) -> list[tuple[Any, ...]]:
    """The game's events without their order numbers."""
    return [(*row[:2], *row[3:]) for row in load.events]


def test_a_game_with_no_lines_logs_no_corrections() -> None:
    load = put_together(SPURS_ROCKETS)

    assert (load.corrections, load.lines_used) == ([], 0)
    assert "corrections" not in checks(load)


def test_a_reorder_line_is_made_before_the_running_score_is_checked() -> None:
    found = with_feed(dunk_too_early, second=True)
    held = put_together(SPURS_ROCKETS, found)
    assert (held.held_at_step, held.events_follow) == ("events", False)
    assert held.message is not None and held.message.startswith(
        "The play-by-play's running score doesn't follow its actions: after action 10 the feed has 0 to 0"
    )

    line = correction(
        SPURS_ROCKETS, "reorder", "The dunk came after the miss.", action=12, says=DUNK, after=11
    )
    load = put_together(SPURS_ROCKETS, found, lines=(line,))

    assert (load.status, load.held_at_step, load.message) == ("full", None, None)
    assert load.failed_checks == [] and checks(load)["corrections"]
    # The game is the one the feed gives as it came, but for the order number the dunk now has.
    assert rows_but_order(load) == rows_but_order(put_together(SPURS_ROCKETS))
    assert [row[1:3] for row in load.events[6:9]] == [(11, 110000), (12, 125000), (14, 140000)]
    assert load.lines_used == 1
    assert load.corrections == [
        {
            "from": "corrections",
            "action": 12,
            "fix": "reorder",
            "used": True,
            "was": 95000,
            "now": 125000,
            "line": {
                "kind": "reorder",
                "action": 12,
                "says": DUNK,
                "after": 11,
                "why": "The dunk came after the miss.",
            },
        }
    ]


def test_a_drop_line_removes_an_action_the_feed_has_twice() -> None:
    found = with_feed(bad_pass_twice)
    held = put_together(SPURS_ROCKETS, found)
    assert (held.status, held.held_at_step) == ("box_only", "possessions")
    assert detail(held, "event_counts") == {str(SENGUN): {"tov": [4, 5]}}
    assert detail(held, "alternation") == {"breaks_at_actions": [900], "breaks": 1, "same_team_twice": 0}

    load = put_together(
        SPURS_ROCKETS, found, lines=(correction(SPURS_ROCKETS, "drop", action=900, says=BAD_PASS),)
    )

    assert (load.status, load.held_at_step) == ("full", None)
    assert load.failed_checks == ["second_play_by_play"]
    assert [row[1] for row in load.events] == [row[1] for row in put_together(SPURS_ROCKETS).events]
    [entry] = load.corrections
    assert (entry["fix"], entry["used"], entry["was"], entry["now"]) == ("drop", True, BAD_PASS, None)


def test_waivers_accept_the_differences_they_name_and_the_game_loads_with_them() -> None:
    found = with_feed(bad_pass_twice)
    lines = (
        correction(
            SPURS_ROCKETS, "waive", check="event_counts", player=SENGUN, count="tov", box=4, actions=5
        ),
        correction(SPURS_ROCKETS, "waive", check="alternation", action=900),
    )

    load = put_together(SPURS_ROCKETS, found, lines=lines)

    assert (load.status, load.held_at_step, load.lines_used) == ("full", None, 2)
    # A check whose every difference is accepted passes, and says what was accepted.
    assert checks(load)["event_counts"] and checks(load)["alternation"] and checks(load)["corrections"]
    assert detail(load, "event_counts") == {"waived": {str(SENGUN): {"tov": [4, 5]}}}
    assert detail(load, "alternation") == {"waived": [900]}
    assert [(entry["fix"], entry["used"]) for entry in load.corrections] == [("waive", True)] * 2
    # The action stays. Houston loses the ball twice, so San Antonio has it in between for no time,
    # and nothing says how it lost it.
    assert len(load.events) == 577
    assert [row[6:10] for row in load.possessions[1:4]] == [
        (ROCKETS, SPURS, "defensive_rebound", "turnover"),
        (SPURS, ROCKETS, "dead_ball", "unlogged"),
        (ROCKETS, SPURS, "dead_ball", "turnover"),
    ]
    assert [row[4:6] for row in load.possessions[2:4]] == [(40.0, 40.0), (40.0, 40.0)]


def test_a_waiver_for_one_of_two_differences_leaves_the_game_held_at_the_other() -> None:
    found = with_feed(bad_pass_twice)

    load = put_together(
        SPURS_ROCKETS, found, lines=(correction(SPURS_ROCKETS, "waive", check="alternation", action=900),)
    )

    assert (load.status, load.held_at_step) == ("box_only", "box_score_test")
    assert load.message == "The box score test fails: event_counts."
    assert checks(load)["alternation"] and checks(load)["corrections"]
    assert load.events == []


def test_an_add_line_puts_in_an_action_the_feed_lacks() -> None:
    found = with_feed(no_bad_pass)
    held = put_together(SPURS_ROCKETS, found)
    assert held.held_at_step == "possessions"
    assert detail(held, "event_counts") == {str(SENGUN): {"tov": [4, 3]}}
    new = {
        "action_type": "turnover",
        "sub_type": "out_of_bounds",
        "team_id": ROCKETS,
        "player_id": SENGUN,
        "description": BAD_PASS,
    }

    load = put_together(
        SPURS_ROCKETS, found, lines=(correction(SPURS_ROCKETS, "add", action=9, after=8, new=new),)
    )

    assert (load.status, load.held_at_step) == ("full", None)
    rebound, added = load.events[3], load.events[4]
    assert (added[1], added[7:10], added[11]) == (9, (ROCKETS, "turnover", "out_of_bounds"), SENGUN)
    # It has the period and the clock of the action it is placed by, and says where it is from.
    assert added[3:6] == rebound[3:6] == (1, 697.0, 23.0)
    assert (added[-6], added[-5]) == (BAD_PASS, '{"added_from": "corrections"}')
    assert len(load.events) == 576 and len(load.possessions) == len(put_together(SPURS_ROCKETS).possessions)
    [entry] = load.corrections
    assert (entry["action"], entry["fix"], entry["was"], entry["now"]) == (9, "add", None, BAD_PASS)


def test_a_set_line_changes_a_field_the_feed_has_wrong() -> None:
    found = with_feed(wrong_rebound_kind)
    held = put_together(SPURS_ROCKETS, found)
    assert held.held_at_step == "box_score_test"
    assert detail(held, "event_counts") == {str(CASTLE): {"oreb": [4, 3], "dreb": [3, 4]}}
    line = correction(
        SPURS_ROCKETS,
        "set",
        action=20,
        says="S. Castle REBOUND (Off:1 Def:0)",
        field="sub_type",
        to="offensive",
    )

    load = put_together(SPURS_ROCKETS, found, lines=(line,))

    assert (load.status, load.held_at_step) == ("full", None)
    assert rows_but_order(load) == rows_but_order(put_together(SPURS_ROCKETS, with_feed(lambda _: None)))
    [entry] = load.corrections
    assert (entry["fix"], entry["was"], entry["now"]) == ("set", "defensive", "offensive")


def test_the_nbas_own_later_fixes_come_first_and_a_line_they_leave_nothing_for_holds_the_game() -> None:
    # The second play-by-play doesn't have the action the feed has twice, so its fixes drop it.
    found = with_feed(bad_pass_twice, second=True)
    assert put_together(SPURS_ROCKETS, found).status == "full"

    load = put_together(
        SPURS_ROCKETS, found, lines=(correction(SPURS_ROCKETS, "drop", action=900, says=BAD_PASS),)
    )

    assert (load.status, load.held_at_step, load.lines_used) == ("box_only", "corrections", 0)
    assert load.message == (
        "1 of the game's 1 lines in the corrections file no longer fit it. Remove or rewrite: the drop "
        "line for action 900: action 900 is not in the play-by-play."
    )
    assert load.failed_checks == ["corrections"]
    assert load.events == [] and load.possessions == []
    # The box scores load as they would have.
    assert len(load.player_games) == 35


def test_lines_that_no_longer_fit_a_game_hold_it_and_say_why() -> None:
    lines = (
        correction(SPURS_ROCKETS, "reorder", action=12, says="A. Thompson DUNK", after=11),
        correction(SPURS_ROCKETS, "waive", check="alternation", action=9),
        correction(SPURS_ROCKETS, "waive", check="team_turnovers", team=SPURS, box=0, actions=1),
    )

    load = put_together(SPURS_ROCKETS, lines=lines)

    assert (load.status, load.held_at_step, load.lines_used) == ("box_only", "corrections", 0)
    assert load.message == (
        "3 of the game's 3 lines in the corrections file no longer fit it. Remove or rewrite: the reorder "
        f'line for action 12: action 12 now reads "{DUNK}"; the waive line for alternation, action 9: the '
        "test no longer finds that difference; the waive line for team_turnovers, team 1610612759: the test "
        "no longer finds that difference."
    )
    assert detail(load, "corrections") == [
        f'the reorder line for action 12: action 12 now reads "{DUNK}"',
        "the waive line for alternation, action 9: the test no longer finds that difference",
        "the waive line for team_turnovers, team 1610612759: the test no longer finds that difference",
    ]
    assert [(entry["used"], entry["problem"]) for entry in load.corrections] == [
        (False, f'action 12 now reads "{DUNK}"'),
        (False, "the test no longer finds that difference"),
        (False, "the test no longer finds that difference"),
    ]


def test_a_game_held_before_its_events_logs_its_lines_as_unused() -> None:
    found = replace(files(SPURS_ROCKETS), events=None)
    line = correction(SPURS_ROCKETS, "waive", check="alternation", action=9)

    load = put_together(SPURS_ROCKETS, found, lines=(line,))

    # Nothing looked at the line, so nothing says it no longer fits.
    assert load.held_at_step == "events" and "corrections" not in checks(load)
    assert load.corrections == [
        {
            "from": "corrections",
            "action": 9,
            "fix": "waive",
            "used": False,
            "line": {"kind": "waive", "check": "alternation", "action": 9, "why": "A reason."},
        }
    ]
