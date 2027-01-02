"""The games loader: each finished game's box scores and spells, from the newest copy of its files."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest

from swish.common import Paths
from swish.parsers import game_load, queries
from swish.parsers import load_games as load_games_module
from swish.parsers.builders import officials
from swish.parsers.errors import ParserError
from swish.parsers.load_games import GamesReport, Versions, load_games, read_corrections
from tests.helpers import FakeClock
from tests.parsers.helpers import (
    CELTICS_BUCKS,
    CELTICS_KNICKS,
    LIVE,
    MAVERICKS_HEAT,
    NOW,
    PLAY_BY_PLAY,
    ROCKETS,
    SECOND_PLAY_BY_PLAY,
    SPURS,
    SPURS_ROCKETS,
    SUNS_THUNDER,
    WARRIORS_HORNETS,
    WIZARDS_WOLVES,
    SavedGame,
    changed,
    correction,
    database,
    game_file,
    list_gap,
    rows,
    save_game,
    save_game_file,
    schedule_game,
    statuses,
    write_corrections,
)

FETCHED = datetime(2026, 1, 21, 9, tzinfo=UTC)
LATER = datetime(2026, 12, 3, 8, tzinfo=UTC)
ONE = Versions(box_scores=1, rotation=1, events=1)

TRADITIONAL, TRACKING, HUSTLE, MATCHUPS, SUMMARY, ROTATION = (
    "boxscoretraditionalv3",
    "boxscoreplayertrackv3",
    "boxscorehustlev2",
    "boxscorematchupsv3",
    "boxscoresummaryv3",
    "gamerotation",
)
BOX_AND_ROTATION = (TRADITIONAL, ROTATION)
EVENT_TABLES = ("core.events", "core.possessions", "core.chances", "core.stints", "core.stint_players")
# Why a game with no play-by-play in the archive is held at the events.
NO_PLAY_BY_PLAY = "The archive has no good copy of the live play-by-play."


def load(
    paths: Paths, versions: Versions = ONE, now: datetime = NOW, limit: int | None = None
) -> GamesReport:
    return load_games(paths, versions, now, limit)


def counts(paths: Paths, game: SavedGame) -> dict[str, int]:
    """How many rows each game table holds of one game."""
    tables = ("player_games", "player_game_stats", "player_matchups", "game_officials", "player_spells")
    return {
        table: rows(paths, f"SELECT count(*) FROM core.{table} WHERE game_id = ?", game.game_id)[0][0]
        for table in tables
    }


def loads(paths: Paths, game: SavedGame) -> list[tuple[Any, ...]]:
    """Every attempt to load a game, oldest first: its status, where it was held, and why."""
    return rows(
        paths,
        "SELECT status, held_at_step, message FROM ops.game_loads WHERE game_id = ? ORDER BY load_id",
        game.game_id,
    )


def failed_checks(paths: Paths, game: SavedGame) -> list[str]:
    [(written,)] = rows(
        paths,
        "SELECT checks FROM ops.game_loads WHERE game_id = ? ORDER BY load_id DESC LIMIT 1",
        game.game_id,
    )
    return [check["check"] for check in json.loads(written) if not check["ok"]]


def broken(endpoint: str, change: Any, game: SavedGame = SPURS_ROCKETS, source: str = "nba_stats") -> bytes:
    return changed(game_file(game, endpoint, source), change)


def one_assist_short(whole: Any) -> None:
    whole["boxScoreTraditional"]["homeTeam"]["players"][0]["statistics"]["assists"] -= 1


def test_a_game_is_loaded_whole_from_its_files(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    saved = save_game(paths, clock, SPURS_ROCKETS)

    report = load(paths)

    assert (report.loaded, report.with_spells, report.attempted) == (1, 1, 1)
    assert report.failed == {} and report.without_spells == {} and report.checks == {}
    assert report.failures == [] and report.not_scheduled == [] and report.left == 0
    assert (report.files_parsed, report.files_skipped, report.officials) == (6, 0, 3)
    assert report.rows == {
        "core.player_games": 35,
        "core.player_game_stats": 540,
        "core.player_matchups": 158,
        "core.game_officials": 3,
        "core.player_spells": 79,
        **dict.fromkeys(EVENT_TABLES, 0),
    }
    assert counts(paths, SPURS_ROCKETS) == {
        "player_games": 35,
        "player_game_stats": 540,
        "player_matchups": 158,
        "game_officials": 3,
        "player_spells": 79,
    }
    assert statuses(paths) == {
        **{saved[name]: ("parsed", "box_scores", 1, None) for name in saved if name != ROTATION},
        saved[ROTATION]: ("parsed", "rotation", 1, None),
    }

    # The game's own row, and each team's line.
    assert rows(
        paths,
        "SELECT periods, attendance, duration_minutes, load_status FROM core.games WHERE game_id = ?",
        SPURS_ROCKETS.game_id,
    ) == [(4, 18055, 141, "box_only")]
    line = (
        "SELECT team_id, points, fgm, fga, fg3m, fg3a, ftm, fta, oreb, dreb, ast, stl, blk, tov, pf, "
        "team_rebounds, team_turnovers, period_points, source, source_file_id, parser_version, loaded_at "
        "FROM core.team_games WHERE game_id = ? ORDER BY is_home"
    )
    stamp = ("nba_stats", saved[TRADITIONAL], 1, NOW)
    assert rows(paths, line, SPURS_ROCKETS.game_id) == [
        (SPURS, 106, 41, 105, 14, 50, 10, 10, 14, 31, 24, 7, 5, 9, 16, 12, 0, [39, 31, 22, 14], *stamp),
        (ROCKETS, 111, 43, 83, 10, 27, 15, 22, 6, 37, 29, 5, 9, 14, 11, 12, 0, [28, 32, 22, 29], *stamp),
    ]
    # With no play-by-play there are no possessions to count.
    assert rows(paths, "SELECT DISTINCT possessions FROM core.team_games") == [(None,)]

    # A player who played, one who sat, and one who wasn't in uniform.
    player = (
        "SELECT is_starter, status, status_reason, seconds, points, fgm, fga, ast, plus_minus, "
        "source_file_id FROM core.player_games WHERE game_id = ? AND player_id = ?"
    )
    assert rows(paths, player, SPURS_ROCKETS.game_id, 1630578) == [
        (True, "played", None, 2014, 20, 7, 13, 9, -2, saved[TRADITIONAL])
    ]
    assert rows(paths, player, SPURS_ROCKETS.game_id, 1631120) == [
        (False, "dnp_coach", "DNP - Coach's Decision", None, None, None, None, None, None, saved[TRADITIONAL])
    ]
    assert rows(paths, player, SPURS_ROCKETS.game_id, 1642357) == [
        (False, "inactive", None, None, None, None, None, None, None, saved[SUMMARY])
    ]

    # The other tables, each stamped with the file its rows came from.
    assert rows(
        paths,
        "SELECT stat_group, count(*), count(DISTINCT player_id), min(source_file_id), max(source_file_id) "
        "FROM core.player_game_stats GROUP BY ALL ORDER BY 1",
    ) == [
        ("hustle", 270, 18, saved[HUSTLE], saved[HUSTLE]),
        ("tracking", 270, 18, saved[TRACKING], saved[TRACKING]),
    ]
    assert rows(
        paths,
        "SELECT matchup_seconds, partial_possessions, points, fgm, fga, fg3m, fg3a, ast, tov, extra, "
        "source_file_id FROM core.player_matchups WHERE off_player_id = 1628368 AND def_player_id = 1641708",
    ) == [
        (
            434.0,
            33.7,
            2,
            1,
            5,
            0,
            2,
            1,
            0,
            '{"matchup_blocks": 1, "percentage_defender_total_time": 0.4977064, '
            '"percentage_offensive_total_time": 0.5969739, "percentage_total_time_both_on": 0.595, '
            '"team_points": 20}',
            saved[MATCHUPS],
        )
    ]
    assert rows(
        paths,
        "SELECT official_id, role, full_name, jersey_num, source_file_id FROM core.game_officials ORDER BY 1",
    ) == [
        (1151, None, "Sean Corbin", 33, saved[SUMMARY]),
        (202058, None, "James Williams", 60, saved[SUMMARY]),
        (1628954, None, "Jenna Schroeder", 20, saved[SUMMARY]),
    ]
    assert rows(
        paths,
        "SELECT player_id, team_id, in_seconds, out_seconds, points, point_diff, source, source_file_id, "
        "parser_version, loaded_at FROM core.player_spells "
        "ORDER BY team_id DESC, in_seconds, player_id LIMIT 1",
    ) == [(203084, SPURS, 0.0, 414.0, 3, 1, "nba_stats", saved[ROTATION], 1, NOW)]
    assert rows(paths, "SELECT team_id, sum(points) FROM core.player_spells GROUP BY ALL ORDER BY 1") == [
        (ROCKETS, 111),
        (SPURS, 106),
    ]

    # The attempt itself.
    assert rows(paths, "SELECT * FROM ops.game_loads") == [
        (
            1,
            "0022500615",
            NOW,
            "box_only",
            "events",
            '{"box_scores": 1, "rotation": 1, "events": 1}',
            sorted(saved.values()),
            '[{"check": "box_score", "ok": true}, {"check": "five_a_side", "ok": true}, '
            '{"check": "spell_seconds", "ok": true}, {"check": "running_score", "ok": false, '
            f'"detail": "{NO_PLAY_BY_PLAY}"}}]',
            "{}",
            None,
            NO_PLAY_BY_PLAY,
        )
    ]


def test_a_second_run_finds_nothing_to_do(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS)
    load(paths)
    before = statuses(paths)

    report = load(paths, now=LATER)

    assert (report.attempted, report.files_parsed, report.officials) == (0, 0, 0)
    assert statuses(paths) == before
    assert len(loads(paths, SPURS_ROCKETS)) == 1
    assert rows(paths, "SELECT DISTINCT loaded_at FROM core.player_games") == [(NOW,)]


def test_a_game_that_went_to_overtime_has_its_extra_periods(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, CELTICS_KNICKS)

    report = load(paths)

    assert (report.loaded, report.with_spells, report.checks) == (1, 1, {})
    assert rows(paths, "SELECT periods, duration_minutes FROM core.games WHERE periods IS NOT NULL") == [
        (6, 174)
    ]
    assert rows(paths, "SELECT period_points FROM core.team_games WHERE is_home AND points = 138") == [
        ([29, 25, 32, 30, 12, 10],)
    ]
    assert rows(paths, "SELECT max(out_seconds) FROM core.player_spells") == [(3480.0,)]
    # The 2021-22 hustle box score has one player fewer than played.
    assert rows(
        paths,
        "SELECT stat_group, count(DISTINCT player_id) FROM core.player_game_stats GROUP BY ALL ORDER BY 1",
    ) == [("hustle", 19), ("tracking", 20)]


def test_the_live_box_score_stands_in_for_a_summary_the_nba_never_filled_in(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    schedule_game(paths, WIZARDS_WOLVES)
    box = save_game_file(paths, clock, WIZARDS_WOLVES, TRADITIONAL)
    # The list of known gaps, from the seed file, says this game's summary is unavailable. The copy the
    # archive has of it is not read.
    hollow = save_game_file(paths, clock, WIZARDS_WOLVES, SUMMARY, game_file(SPURS_ROCKETS, SUMMARY))
    live = save_game_file(paths, clock, WIZARDS_WOLVES, "boxscore", source="nba_live")

    report = load(paths)

    assert (report.loaded, report.with_spells, report.files_parsed, report.files_skipped) == (1, 0, 2, 1)
    assert report.without_spells == {"0022500259": "The archive has no good copy of the rotation."}
    assert statuses(paths) == {
        box: ("parsed", "box_scores", 1, None),
        hollow: (
            "skipped",
            "box_scores",
            1,
            "The list of known gaps says the NBA has nothing usable here.",
        ),
        live: ("parsed", "box_scores", 1, None),
    }
    assert rows(
        paths, "SELECT attendance, duration_minutes FROM core.games WHERE game_id = '0022500259'"
    ) == [(16578, 140)]
    assert rows(paths, "SELECT team_rebounds, period_points FROM core.team_games WHERE NOT is_home") == [
        (6, [29, 17, 36, 27])
    ]
    assert rows(paths, "SELECT DISTINCT source, source_file_id FROM core.game_officials") == [
        ("nba_live", live)
    ]
    # The live box score says why each inactive player was out.
    assert rows(
        paths, "SELECT status, status_reason, source FROM core.player_games WHERE player_id = 1642259"
    ) == [("inactive", "INACTIVE_INJURY - Left Big toe; Soreness", "nba_live")]
    assert rows(paths, "SELECT gaps, held_at_step FROM ops.game_loads") == [
        ('{"nba_stats/boxscoresummaryv3": "unavailable"}', "rotation")
    ]


def test_a_rotation_that_does_not_fit_the_game_leaves_it_without_spells(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    saved = save_game(paths, clock, WARRIORS_HORNETS, BOX_AND_ROTATION)

    report = load(paths)

    assert (report.loaded, report.with_spells) == (1, 0)
    [why] = report.without_spells.values()
    assert why.startswith("The rotation doesn't fit the game: the away team doesn't have five players")
    assert counts(paths, WARRIORS_HORNETS)["player_games"] == 26
    assert counts(paths, WARRIORS_HORNETS)["player_spells"] == 0
    assert loads(paths, WARRIORS_HORNETS) == [("box_only", "rotation", why)]
    # The file was read, and found wanting: it isn't a file that failed.
    assert statuses(paths)[saved[ROTATION]] == ("parsed", "rotation", 1, None)
    assert report.failures == []
    # A game with no summary is reported as a check, and the missing spells only once, above.
    assert report.checks == {"summary": ["0022100194"]}


def test_a_rotation_with_good_times_and_wrong_points_gives_spells_without_points(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, SUNS_THUNDER, BOX_AND_ROTATION)

    report = load(paths)

    assert (report.loaded, report.with_spells) == (1, 1)
    assert report.checks == {"summary": ["0022100893"], "spell_points": ["0022100893"]}
    assert rows(paths, "SELECT count(*), count(points), count(point_diff) FROM core.player_spells") == [
        (68, 0, 0)
    ]
    assert loads(paths, SUNS_THUNDER) == [("box_only", "events", NO_PLAY_BY_PLAY)]


def test_the_second_pull_of_a_game_replaces_the_first(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    first = save_game(paths, clock, SPURS_ROCKETS)
    load(paths)

    def corrected(whole: Any) -> None:
        # Two days on, the NBA has moved an assist from one Rocket to another.
        players = whole["boxScoreTraditional"]["homeTeam"]["players"]
        players[0]["statistics"]["assists"] -= 1
        players[1]["statistics"]["assists"] += 1

    clock.advance(2 * 86400)
    again = {
        TRADITIONAL: save_game_file(paths, clock, SPURS_ROCKETS, TRADITIONAL, broken(TRADITIONAL, corrected)),
        TRACKING: save_game_file(paths, clock, SPURS_ROCKETS, TRACKING),
    }
    before = dict(rows(paths, "SELECT player_id, ast FROM core.player_games WHERE ast IS NOT NULL"))

    report = load(paths, now=LATER)

    assert (report.loaded, report.files_parsed, report.files_skipped) == (1, 2, 2)
    after = dict(rows(paths, "SELECT player_id, ast FROM core.player_games WHERE ast IS NOT NULL"))
    assert sorted(after[player] - before[player] for player in after if after[player] != before[player]) == [
        -1,
        1,
    ]
    # Every row of the game is written again, none twice.
    assert counts(paths, SPURS_ROCKETS)["player_games"] == 35
    assert counts(paths, SPURS_ROCKETS)["player_game_stats"] == 540
    assert rows(paths, "SELECT DISTINCT loaded_at FROM core.player_games") == [(LATER,)]
    assert rows(paths, "SELECT DISTINCT source_file_id FROM core.player_game_stats ORDER BY 1") == [
        (first[HUSTLE],),
        (again[TRACKING],),
    ]
    found = statuses(paths)
    assert found[again[TRADITIONAL]] == ("parsed", "box_scores", 1, None)
    assert found[first[TRADITIONAL]] == (
        "skipped",
        "box_scores",
        1,
        f"A newer copy was read: file {again[TRADITIONAL]}.",
    )
    assert found[first[TRACKING]][0] == "skipped"
    # A file with no newer copy is read again and stays as it was.
    assert found[first[HUSTLE]] == ("parsed", "box_scores", 1, None)
    assert found[first[ROTATION]] == ("parsed", "rotation", 1, None)
    assert loads(paths, SPURS_ROCKETS) == [("box_only", "events", NO_PLAY_BY_PLAY)] * 2
    assert rows(paths, "SELECT file_ids FROM ops.game_loads ORDER BY load_id DESC LIMIT 1") == [
        (
            sorted(
                [
                    again[TRADITIONAL],
                    again[TRACKING],
                    first[HUSTLE],
                    first[MATCHUPS],
                    first[SUMMARY],
                    first[ROTATION],
                ]
            ),
        )
    ]


def test_a_file_that_arrives_late_is_added_to_a_game_already_loaded(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS, BOX_AND_ROTATION)
    load(paths)
    assert counts(paths, SPURS_ROCKETS)["player_game_stats"] == 0
    assert failed_checks(paths, SPURS_ROCKETS) == ["summary", "running_score"]

    clock.advance(86400)
    save_game_file(paths, clock, SPURS_ROCKETS, TRACKING)
    save_game_file(paths, clock, SPURS_ROCKETS, SUMMARY)
    report = load(paths, now=LATER)

    assert (report.loaded, report.files_parsed, report.checks) == (1, 2, {})
    assert counts(paths, SPURS_ROCKETS) == {
        "player_games": 35,
        "player_game_stats": 270,
        "player_matchups": 0,
        "game_officials": 3,
        "player_spells": 79,
    }
    assert failed_checks(paths, SPURS_ROCKETS) == ["running_score"]


def test_a_change_in_the_list_of_known_gaps_loads_a_game_again(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS)
    load(paths)
    before = statuses(paths)

    list_gap(paths, SPURS_ROCKETS, TRACKING, "hollow")
    list_gap(paths, SPURS_ROCKETS, HUSTLE, "flawed")
    list_gap(paths, SPURS_ROCKETS, MATCHUPS, "partial")
    report = load(paths, now=LATER)

    assert (report.loaded, report.files_parsed, report.files_skipped) == (1, 0, 0)
    # The camera statistics and the matchups are gone, and are missing, not zero. The hustle box score
    # keeps all but the statistic nobody was credited with.
    assert rows(
        paths,
        "SELECT stat_group, count(*), count(DISTINCT stat_name) FROM core.player_game_stats GROUP BY ALL",
    ) == [("hustle", 252, 14)]
    assert rows(paths, "SELECT count(*) FROM core.player_game_stats WHERE stat_name = 'charges_drawn'") == [
        (0,)
    ]
    assert counts(paths, SPURS_ROCKETS)["player_matchups"] == 0
    assert counts(paths, SPURS_ROCKETS)["player_spells"] == 79
    # The files themselves were read, and stay read.
    assert statuses(paths) == before
    assert rows(paths, "SELECT gaps FROM ops.game_loads ORDER BY load_id DESC LIMIT 1") == [
        (
            '{"nba_stats/boxscorehustlev2": "flawed", "nba_stats/boxscorematchupsv3": "partial", '
            '"nba_stats/boxscoreplayertrackv3": "hollow"}',
        )
    ]

    assert load(paths, now=LATER).attempted == 0


def test_a_rotation_the_nba_has_nothing_usable_for_is_not_read(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    saved = save_game(paths, clock, SPURS_ROCKETS, BOX_AND_ROTATION)
    list_gap(paths, SPURS_ROCKETS, ROTATION, "unavailable")

    report = load(paths)

    assert report.without_spells == {"0022500615": "The NBA has no usable rotation for this game."}
    assert statuses(paths)[saved[ROTATION]] == (
        "skipped",
        "rotation",
        1,
        "The list of known gaps says the NBA has nothing usable here.",
    )
    assert counts(paths, SPURS_ROCKETS)["player_spells"] == 0


def test_a_game_can_be_loaded_again_by_name_though_nothing_of_it_has_changed(home: Path) -> None:
    """A game that was held stays held when only the parser has changed, unless every game is read again."""
    paths, clock = database(home), FakeClock(FETCHED)
    for game in (SPURS_ROCKETS, CELTICS_KNICKS):
        save_game(paths, clock, game, BOX_AND_ROTATION)
    assert load(paths).loaded == 2
    assert load(paths, now=LATER).attempted == 0

    report = load_games(paths, ONE, LATER, only=[SPURS_ROCKETS.game_id])

    assert (report.attempted, report.loaded) == (1, 1)
    assert (len(loads(paths, SPURS_ROCKETS)), len(loads(paths, CELTICS_KNICKS))) == (2, 1)
    with pytest.raises(ParserError, match="no file of game 0022699999"):
        load_games(paths, ONE, LATER, only=["0022699999"])


def test_a_higher_parser_version_loads_every_game_again(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    saved = save_game(paths, clock, SPURS_ROCKETS)
    load(paths)

    # Only the rotation parser changed: the game is loaded again whole, and each file carries the
    # version of the parser that reads it.
    report = load(paths, Versions(box_scores=1, rotation=2, events=1), now=LATER)

    assert (report.loaded, report.files_parsed) == (1, 1)
    assert statuses(paths)[saved[ROTATION]] == ("parsed", "rotation", 2, None)
    assert statuses(paths)[saved[TRADITIONAL]] == ("parsed", "box_scores", 1, None)
    assert rows(paths, "SELECT DISTINCT parser_version, loaded_at FROM core.player_spells") == [(2, LATER)]
    assert rows(paths, "SELECT DISTINCT parser_version, loaded_at FROM core.player_games") == [(1, LATER)]
    assert rows(paths, "SELECT parser_versions FROM ops.game_loads ORDER BY load_id") == [
        ('{"box_scores": 1, "rotation": 1, "events": 1}',),
        ('{"box_scores": 1, "rotation": 2, "events": 1}',),
    ]
    assert load(paths, Versions(box_scores=1, rotation=2, events=1), now=LATER).attempted == 0

    report = load(paths, Versions(box_scores=2, rotation=2, events=1), now=LATER)
    assert (report.loaded, report.files_parsed) == (1, 5)
    assert rows(paths, "SELECT DISTINCT parser_version FROM core.player_game_stats") == [(2,)]


def test_a_box_score_that_does_not_add_up_holds_the_game_and_keeps_what_it_had(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    first = save_game(paths, clock, SPURS_ROCKETS)
    load(paths)
    before = rows(paths, "SELECT * FROM core.player_games ORDER BY player_id")

    clock.advance(2 * 86400)
    bad = save_game_file(paths, clock, SPURS_ROCKETS, TRADITIONAL, broken(TRADITIONAL, one_assist_short))
    tracking = save_game_file(paths, clock, SPURS_ROCKETS, TRACKING)
    report = load(paths, now=LATER)

    why = (
        "The traditional box score doesn't add up: the home team's ast is 29, and its players' add up to 28."
    )
    assert (report.loaded, report.attempted) == (0, 1)
    assert report.failed == {"0022500615": why}
    assert report.rows == {} and report.officials == 0
    # Nothing of the game changed.
    assert rows(paths, "SELECT * FROM core.player_games ORDER BY player_id") == before
    assert counts(paths, SPURS_ROCKETS)["player_spells"] == 79
    assert rows(paths, "SELECT load_status FROM core.games WHERE game_id = '0022500615'") == [("box_only",)]
    assert loads(paths, SPURS_ROCKETS) == [
        ("box_only", "events", NO_PLAY_BY_PLAY),
        ("failed", "box_scores", why),
    ]
    assert rows(paths, "SELECT file_ids FROM ops.game_loads ORDER BY load_id DESC LIMIT 1") == [([bad],)]
    # No file is left waiting, so the next run doesn't try the game again.
    found = statuses(paths)
    assert found[bad] == ("parsed", "box_scores", 1, None)
    assert found[tracking] == ("skipped", "box_scores", 1, f"The game wasn't loaded. {why}")
    assert found[first[TRADITIONAL]][0] == "skipped"
    assert load(paths, now=LATER).attempted == 0


def test_a_game_that_never_had_a_good_box_score_has_no_rows(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    schedule_game(paths, SPURS_ROCKETS)
    save_game_file(paths, clock, SPURS_ROCKETS, TRADITIONAL, broken(TRADITIONAL, one_assist_short))
    rotation = save_game_file(paths, clock, SPURS_ROCKETS, ROTATION)

    report = load(paths)

    assert list(report.failed) == ["0022500615"]
    assert counts(paths, SPURS_ROCKETS) == dict.fromkeys(counts(paths, SPURS_ROCKETS), 0)
    assert rows(paths, "SELECT load_status, periods FROM core.games WHERE game_id = '0022500615'") == [
        ("none", None)
    ]
    assert statuses(paths)[rotation][:3] == ("skipped", "rotation", 1)
    assert rows(paths, "SELECT count(*) FROM ref.officials") == [(0,)]


def test_a_copy_that_cannot_be_read_is_marked_failed_and_the_one_before_it_is_used(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    first = save_game(paths, clock, SPURS_ROCKETS)
    clock.advance(86400)
    garbled = save_game_file(paths, clock, SPURS_ROCKETS, TRADITIONAL, b"<html>Access Denied</html>")
    misfiled = save_game_file(paths, clock, SPURS_ROCKETS, TRACKING, game_file(CELTICS_KNICKS, TRACKING))

    report = load(paths)

    assert (report.loaded, report.with_spells, report.files_parsed) == (1, 1, 6)
    assert len(report.failures) == 2
    assert report.failures[0].endswith(": The traditional box score is not valid JSON.")
    assert report.failures[1].endswith(": The file is filed under game 0022500615 and is of game 0022100005.")
    found = statuses(paths)
    assert found[garbled] == ("failed", "box_scores", 1, "The traditional box score is not valid JSON.")
    assert found[misfiled][0] == "failed"
    assert found[first[TRADITIONAL]] == found[first[TRACKING]] == ("parsed", "box_scores", 1, None)
    assert rows(paths, "SELECT DISTINCT source_file_id FROM core.player_games WHERE status = 'played'") == [
        (first[TRADITIONAL],)
    ]
    assert rows(paths, "SELECT count(*) FROM core.player_game_stats WHERE stat_group = 'tracking'") == [
        (270,)
    ]
    # A copy that failed isn't tried again until the parser's version is raised.
    assert load(paths, now=LATER).attempted == 0


def test_a_game_with_no_readable_box_score_is_held(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    schedule_game(paths, SPURS_ROCKETS)
    save_game_file(paths, clock, SPURS_ROCKETS, TRADITIONAL, b"{}")
    # A copy a collector's check turned down is never read.
    refused = save_game_file(
        paths, clock, SPURS_ROCKETS, TRADITIONAL, rejected="The box score has no players."
    )
    summary = save_game_file(paths, clock, SPURS_ROCKETS, SUMMARY)

    report = load(paths)

    why = "The archive has no traditional box score that can be read."
    assert report.failed == {"0022500615": why}
    assert loads(paths, SPURS_ROCKETS) == [("failed", "box_scores", why)]
    assert statuses(paths)[summary] == ("skipped", "box_scores", 1, f"The game wasn't loaded. {why}")
    assert statuses(paths)[refused][0] == "skipped" and statuses(paths)[refused][1] is None
    assert rows(paths, "SELECT file_ids FROM ops.game_loads") == [([],)]


def test_a_game_the_schedule_does_not_have_waits_for_it(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    box = save_game_file(paths, clock, SPURS_ROCKETS, TRADITIONAL)

    report = load(paths)

    assert (report.attempted, report.not_scheduled) == (0, ["0022500615"])
    assert statuses(paths)[box] == ("pending", None, None, None)
    assert rows(paths, "SELECT count(*) FROM ops.game_loads") == [(0,)]

    schedule_game(paths, SPURS_ROCKETS)
    report = load(paths)
    assert (report.loaded, report.not_scheduled) == (1, [])


def test_a_limit_loads_the_oldest_games_and_leaves_the_rest(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS, BOX_AND_ROTATION)
    save_game(paths, clock, MAVERICKS_HEAT, (TRADITIONAL,))
    save_game(paths, clock, CELTICS_KNICKS, BOX_AND_ROTATION)

    report = load(paths, limit=2)

    assert (report.loaded, report.left) == (2, 1)
    assert rows(paths, "SELECT game_id FROM ops.game_loads ORDER BY load_id") == [
        ("0022100005",),
        ("0022500615",),
    ]
    report = load(paths, limit=2)
    assert (report.loaded, report.left) == (1, 0)
    assert rows(paths, "SELECT load_id, game_id FROM ops.game_loads ORDER BY load_id DESC LIMIT 1") == [
        (3, "0022600122")
    ]


def test_a_box_score_that_lists_the_inactive_players_itself_gives_their_reasons(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, MAVERICKS_HEAT, (TRADITIONAL,))

    load(paths)

    assert rows(
        paths, "SELECT status, status_reason, count(*) FROM core.player_games GROUP BY ALL ORDER BY 3 DESC, 2"
    ) == [
        ("played", None, 19),
        ("dnp_coach", "DNP - Coach's Decision", 8),
        ("inactive", "Inactive - Injury/Illness", 5),
        ("inactive", "Inactive - G League - Two-Way", 3),
    ]


def test_a_status_the_parser_does_not_know_is_kept_and_counted(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    schedule_game(paths, SPURS_ROCKETS)

    def suspend(whole: Any) -> None:
        whole["boxScoreTraditional"]["awayTeam"]["players"][-1]["comment"] = "Suspended by the league"

    save_game_file(paths, clock, SPURS_ROCKETS, TRADITIONAL, broken(TRADITIONAL, suspend))

    report = load(paths)

    assert report.unknown_statuses == {"Suspended by the league": 1}
    assert report.checks["player_status"] == ["0022500615"]
    assert rows(paths, "SELECT count(*) FROM core.player_games WHERE status = 'Suspended by the league'") == [
        (1,)
    ]


def test_the_officials_table_is_made_from_every_loaded_game(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS, (TRADITIONAL, SUMMARY))
    schedule_game(paths, WIZARDS_WOLVES)
    save_game_file(paths, clock, WIZARDS_WOLVES, TRADITIONAL)
    live = save_game_file(paths, clock, WIZARDS_WOLVES, "boxscore", source="nba_live")

    def earlier(whole: Any) -> None:
        # Jenna Schroeder worked this 2021 game too, under another number.
        whole["boxScoreSummary"]["officials"][0].update(
            personId=1628954, name="Jenna Schroeder", jerseyNum="84"
        )

    schedule_game(paths, CELTICS_KNICKS)
    save_game_file(paths, clock, CELTICS_KNICKS, TRADITIONAL)
    old = save_game_file(paths, clock, CELTICS_KNICKS, SUMMARY, broken(SUMMARY, earlier, CELTICS_KNICKS))

    report = load(paths)

    assert (report.loaded, report.officials) == (3, 7)
    found = {row[0]: row[1:] for row in rows(paths, "SELECT * FROM ref.officials")}
    assert len(found) == 7
    # Her name and number are her newest game's, and her first season is the earliest one she is seen in.
    newest = rows(
        paths,
        "SELECT o.source_file_id FROM core.game_officials o JOIN core.games g USING (game_id) "
        "WHERE o.official_id = 1628954 ORDER BY g.game_date DESC LIMIT 1",
    )[0][0]
    assert found[1628954] == ("Jenna Schroeder", 20, 2021, "nba_stats", newest, 1, NOW)
    assert found[2004] == ("Courtney Kirkland", 61, 2025, "nba_live", live, 1, NOW)
    assert found[2530][:3] == ("Ed Malloy", 14, 2021)
    assert old != newest

    # The builder makes the same table again from what is loaded.
    assert officials.build(paths) == 7
    assert {row[0]: row[1:] for row in rows(paths, "SELECT * FROM ref.officials")} == found


def save_play_by_play(paths: Paths, clock: FakeClock, game: SavedGame) -> tuple[int, int]:
    """Save a game's two play-by-plays. Returns the live one's file ID and the second one's."""
    clock.advance(1)
    live = save_game_file(paths, clock, game, PLAY_BY_PLAY, source=LIVE)
    clock.advance(1)
    return live, save_game_file(paths, clock, game, SECOND_PLAY_BY_PLAY)


def event_counts(paths: Paths, game: SavedGame) -> list[int]:
    """How many rows each event table holds of one game, in the order of ``EVENT_TABLES``."""
    return [
        rows(paths, f"SELECT count(*) FROM {table} WHERE game_id = ?", game.game_id)[0][0]
        for table in EVENT_TABLES
    ]


def load_status(paths: Paths, game: SavedGame) -> str:
    [(status,)] = rows(paths, "SELECT load_status FROM core.games WHERE game_id = ?", game.game_id)
    return str(status)


def test_a_game_that_passes_the_box_score_test_has_its_events_loaded(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    saved = save_game(paths, clock, SPURS_ROCKETS)
    live, second = save_play_by_play(paths, clock, SPURS_ROCKETS)

    report = load(paths)

    assert (report.loaded, report.with_events, report.fixes, report.full) == (1, 1, 0, 1)
    assert report.without_events == {} and report.checks == {} and report.unknown_actions == {}
    assert report.held == {} and report.spells_from_play_by_play == 0
    assert report.files_parsed == 8
    assert statuses(paths)[live] == ("parsed", "events", 1, None)
    assert statuses(paths)[second] == ("parsed", "events", 1, None)
    assert statuses(paths)[saved[ROTATION]] == ("parsed", "rotation", 1, None)
    assert loads(paths, SPURS_ROCKETS) == [("full", None, None)]
    assert failed_checks(paths, SPURS_ROCKETS) == []
    assert rows(paths, "SELECT file_ids, corrections FROM ops.game_loads") == [
        (sorted([*saved.values(), live, second]), None)
    ]
    assert load_status(paths, SPURS_ROCKETS) == "full"
    assert {table: report.rows[table] for table in EVENT_TABLES} == {
        "core.events": 576,
        "core.possessions": 196,
        "core.chances": 227,
        "core.stints": 35,
        "core.stint_players": 350,
    }
    assert event_counts(paths, SPURS_ROCKETS) == [576, 196, 227, 35, 350]
    # Each team's possessions are counted from the possessions just loaded.
    assert rows(paths, "SELECT team_id, possessions FROM core.team_games ORDER BY team_id") == [
        (ROCKETS, 98),
        (SPURS, 98),
    ]
    assert load(paths).attempted == 0


def test_the_event_tables_of_a_game_hold_together(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS)
    live, _ = save_play_by_play(paths, clock, SPURS_ROCKETS)
    load(paths)

    # Every row carries the live play-by-play's file and the events parser's version.
    for table in EVENT_TABLES:
        assert rows(
            paths, f"SELECT DISTINCT source, source_file_id, parser_version, loaded_at FROM {table}"
        ) == [("nba_live", live, 1, NOW)]
    # Every action, possession and chance is in a stint and a possession that exist.
    assert rows(
        paths,
        """
        SELECT (SELECT count(*) FROM core.events WHERE stint_id NOT IN (SELECT stint_id FROM core.stints)),
               (SELECT count(*) FROM core.events
                WHERE possession_id NOT IN (SELECT possession_id FROM core.possessions)),
               (SELECT count(*) FROM core.chances
                WHERE possession_id NOT IN (SELECT possession_id FROM core.possessions)),
               (SELECT count(*) FROM core.chances WHERE stint_id NOT IN (SELECT stint_id FROM core.stints)),
               (SELECT count(*) FROM core.possessions
                WHERE stint_id NOT IN (SELECT stint_id FROM core.stints)),
               (SELECT count(*) FROM core.stint_players
                WHERE stint_id NOT IN (SELECT stint_id FROM core.stints))
        """,
    ) == [(0, 0, 0, 0, 0, 0)]
    # The possessions' points and the stints' points are the final score, 111 to 106.
    by_team = "SELECT offense_team_id, sum(points), count(*) FROM core.possessions GROUP BY ALL ORDER BY 1"
    assert rows(paths, by_team) == [(ROCKETS, 111, 98), (SPURS, 106, 98)]
    assert rows(
        paths,
        "SELECT sum(home_points), sum(away_points), sum(home_possessions), sum(away_possessions), "
        "sum(end_seconds - start_seconds) FROM core.stints",
    ) == [(111, 106, 98, 98, 2880.0)]
    # Ten players in every stint, five a side, and each side's key is its five.
    assert rows(
        paths,
        "SELECT DISTINCT count(*), count(*) FILTER (WHERE is_home) FROM core.stint_players GROUP BY stint_id",
    ) == [(10, 5)]
    assert rows(
        paths,
        "SELECT stint_id, home_player_ids, home_lineup_key, start_margin FROM core.stints "
        "ORDER BY seq LIMIT 1",
    ) == [
        (
            "0022500615-001",
            [201142, 1629006, 1630578, 1631095, 1641708],
            "201142-1629006-1630578-1631095-1641708",
            0,
        )
    ]


def test_a_game_held_after_its_events_loaded_keeps_them(home: Path) -> None:
    def rename(whole: Any) -> None:
        whole["game"]["actions"][3]["actionType"] = "drone"

    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS)
    live, _ = save_play_by_play(paths, clock, SPURS_ROCKETS)
    load(paths)

    # A newer copy of the play-by-play is a rebound short of the box score.
    clock.advance(3600)
    newer = save_game_file(
        paths, clock, SPURS_ROCKETS, PLAY_BY_PLAY, broken(PLAY_BY_PLAY, rename, source=LIVE), source=LIVE
    )
    report = load(paths, now=LATER)

    why = "The box score test fails: event_counts."
    assert (report.loaded, report.full) == (1, 0)
    assert report.held == {"box_score_test": {"0022500615": why}}
    assert sorted(report.checks) == ["action_types", "event_counts", "rebound_rows"]
    assert loads(paths, SPURS_ROCKETS) == [("full", None, None), ("box_only", "box_score_test", why)]
    assert statuses(paths)[newer] == ("parsed", "events", 1, None)
    # The events are the first load's, and the game still counts as loaded in full. Its box scores and
    # spells are this load's.
    assert event_counts(paths, SPURS_ROCKETS) == [576, 196, 227, 35, 350]
    assert rows(paths, "SELECT DISTINCT source_file_id, loaded_at FROM core.events") == [(live, NOW)]
    assert rows(paths, "SELECT DISTINCT loaded_at FROM core.player_spells") == [(LATER,)]
    assert rows(paths, "SELECT DISTINCT possessions FROM core.team_games") == [(98,)]
    assert load_status(paths, SPURS_ROCKETS) == "full"


def test_a_higher_event_parser_version_replaces_the_event_tables(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS)
    save_play_by_play(paths, clock, SPURS_ROCKETS)
    load(paths)

    report = load(paths, Versions(box_scores=1, rotation=1, events=2), now=LATER)

    assert report.full == 1
    assert event_counts(paths, SPURS_ROCKETS) == [576, 196, 227, 35, 350]
    for table in EVENT_TABLES:
        assert rows(paths, f"SELECT DISTINCT parser_version, loaded_at FROM {table}") == [(2, LATER)]


def test_a_game_with_no_rotation_gets_its_spells_from_the_play_by_play(home: Path) -> None:
    def rename(whole: Any) -> None:
        whole["game"]["actions"][3]["actionType"] = "drone"

    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, CELTICS_BUCKS, (TRADITIONAL,))
    live, _ = save_play_by_play(paths, clock, CELTICS_BUCKS)

    report = load(paths)

    assert (report.loaded, report.with_spells, report.full) == (1, 1, 1)
    assert report.spells_from_play_by_play == 1 and report.without_spells == {}
    assert loads(paths, CELTICS_BUCKS) == [("full", None, None)]
    spells = "SELECT DISTINCT source, source_file_id, parser_version, points FROM core.player_spells"
    assert rows(paths, spells) == [("nba_live", live, 1, None)]
    assert counts(paths, CELTICS_BUCKS)["player_spells"] == 62

    # A newer play-by-play can't be used at all. The game keeps its events and the spells they were
    # built on.
    clock.advance(3600)
    save_game_file(
        paths,
        clock,
        CELTICS_BUCKS,
        PLAY_BY_PLAY,
        broken(PLAY_BY_PLAY, rename, CELTICS_BUCKS, LIVE),
        source=LIVE,
    )
    report = load(paths, now=LATER)

    assert (report.loaded, report.with_spells, report.full) == (1, 0, 0)
    assert (report.kept_spells, report.without_spells) == (1, {})
    assert loads(paths, CELTICS_BUCKS)[-1][:2] == ("box_only", "rotation")
    assert rows(paths, spells) == [("nba_live", live, 1, None)]
    assert event_counts(paths, CELTICS_BUCKS)[0] == 562 and load_status(paths, CELTICS_BUCKS) == "full"


def test_a_held_game_never_gets_the_spells_of_the_play_by_play_it_is_held_for(home: Path) -> None:
    """Its substitutions give spells, and a later check holds the game. The events of its last full load
    were built on other spells, which stay with them."""

    def rename(whole: Any) -> None:
        # B. Lopez's first rebound.
        whole["game"]["actions"][6]["actionType"] = "drone"

    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, CELTICS_BUCKS, (TRADITIONAL,))
    first, _ = save_play_by_play(paths, clock, CELTICS_BUCKS)
    newer = broken(PLAY_BY_PLAY, rename, CELTICS_BUCKS, LIVE)
    load(paths)
    kept = rows(paths, "SELECT * FROM core.player_spells ORDER BY ALL")

    clock.advance(3600)
    save_game_file(paths, clock, CELTICS_BUCKS, PLAY_BY_PLAY, newer, source=LIVE)
    report = load(paths, now=LATER)

    assert report.held == {
        "box_score_test": {CELTICS_BUCKS.game_id: "The box score test fails: event_counts."}
    }
    assert (report.kept_spells, report.with_spells, report.spells_from_play_by_play) == (1, 0, 0)
    assert report.rows["core.player_spells"] == 0
    assert rows(paths, "SELECT * FROM core.player_spells ORDER BY ALL") == kept
    assert rows(paths, "SELECT DISTINCT source_file_id FROM core.events") == [(first,)]

    # A game that was never loaded in full has the spells its newest load gives.
    other = database(home / "other")
    save_game(other, clock, CELTICS_BUCKS, (TRADITIONAL,))
    save_game_file(other, clock, CELTICS_BUCKS, PLAY_BY_PLAY, newer, source=LIVE)
    held = load(other)
    assert (held.kept_spells, held.with_spells, held.spells_from_play_by_play, held.full) == (0, 1, 1, 0)


def test_a_full_game_that_loses_its_rotation_keeps_its_spells(home: Path) -> None:
    def rename(whole: Any) -> None:
        whole["game"]["actions"][3]["actionType"] = "drone"

    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS)
    save_play_by_play(paths, clock, SPURS_ROCKETS)
    assert load(paths).full == 1
    kept = rows(paths, "SELECT * FROM core.player_spells ORDER BY ALL")
    assert {row[-4] for row in kept} == {"nba_stats"}

    # The NBA takes the rotation back, and the newer play-by-play can't give the spells either.
    clock.advance(3600)
    list_gap(paths, SPURS_ROCKETS, ROTATION, "unavailable")
    save_game_file(
        paths, clock, SPURS_ROCKETS, PLAY_BY_PLAY, broken(PLAY_BY_PLAY, rename, source=LIVE), source=LIVE
    )
    report = load(paths, now=LATER)

    assert (report.loaded, report.full, report.kept_spells) == (1, 0, 1)
    assert rows(paths, "SELECT * FROM core.player_spells ORDER BY ALL") == kept
    assert load_status(paths, SPURS_ROCKETS) == "full"
    # Its box score is this load's.
    assert rows(paths, "SELECT DISTINCT loaded_at FROM core.player_games") == [(LATER,)]


# An error nobody expected stops one game and no other.


def three_games(home: Path) -> Paths:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, CELTICS_KNICKS, (TRADITIONAL, SUMMARY))
    save_game(paths, clock, SPURS_ROCKETS, (TRADITIONAL, SUMMARY))
    save_game(paths, clock, WIZARDS_WOLVES, (TRADITIONAL,))
    return paths


def test_a_player_on_both_teams_holds_the_game_and_no_other(home: Path) -> None:
    paths, clock = three_games(home), FakeClock(FETCHED + timedelta(hours=1))

    def twice(whole: Any) -> None:
        box = whole["boxScoreTraditional"]
        box["homeTeam"]["players"][-1]["personId"] = box["awayTeam"]["players"][-1]["personId"]
        both.append(box["awayTeam"]["players"][-1]["personId"])

    both: list[int] = []
    save_game_file(paths, clock, CELTICS_KNICKS, TRADITIONAL, broken(TRADITIONAL, twice, CELTICS_KNICKS))

    report = load(paths)

    why = f"The traditional box score doesn't add up: player {both[0]} is on both teams."
    assert (report.failed, report.broke) == ({CELTICS_KNICKS.game_id: why}, {})
    assert report.loaded == 2 and report.officials > 0


@pytest.mark.parametrize("where", ["assemble", "write"])
def test_an_error_nobody_expected_leaves_one_game_for_the_next_run(
    home: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    paths = three_games(home)
    assemble = game_load.assemble

    def breaks(game: game_load.KnownGame, *rest: Any) -> game_load.GameLoad:
        load = assemble(game, *rest)
        if game.game_id == SPURS_ROCKETS.game_id:
            if where == "assemble":
                raise LookupError("a hole in the parser")
            # The same player twice, which the table's key doesn't allow.
            load.player_games.append(load.player_games[0])
        return load

    monkeypatch.setattr(game_load, "assemble", breaks)
    report = load(paths)

    [(game_id, why)] = report.broke.items()
    assert game_id == SPURS_ROCKETS.game_id
    assert why.startswith("LookupError: a hole" if where == "assemble" else "ConstraintException: ")
    assert (report.loaded, report.attempted) == (2, 3)
    assert report.officials == rows(paths, "SELECT count(*) FROM ref.officials")[0][0] > 0
    # Nothing of it is written, and its files wait.
    assert loads(paths, SPURS_ROCKETS) == [] and sum(counts(paths, SPURS_ROCKETS).values()) == 0
    assert {status for status, *_ in statuses(paths).values()} == {"parsed", "pending"}

    monkeypatch.undo()
    again = load(paths, now=LATER)

    assert (again.loaded, again.broke) == (1, {})
    assert counts(paths, SPURS_ROCKETS)["player_games"] > 0


def test_a_run_the_database_ends_still_makes_the_officials_of_the_games_it_loaded(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = three_games(home)
    insert = load_games_module._insert

    def full(db: duckdb.DuckDBPyConnection, statement: str, lines: list[tuple[Any, ...]]) -> None:
        if statement == queries.INSERT_PLAYER_GAMES and lines[0][0] == SPURS_ROCKETS.game_id:
            raise duckdb.IOException("No space left on device")
        insert(db, statement, lines)

    monkeypatch.setattr(load_games_module, "_insert", full)
    with pytest.raises(duckdb.IOException, match="No space left"):
        load(paths)

    # The games before it are loaded, and their officials are in the table.
    missing = (
        "SELECT count(*) FROM core.game_officials WHERE official_id NOT IN "
        "(SELECT official_id FROM ref.officials)"
    )
    assert counts(paths, CELTICS_KNICKS)["game_officials"] > 0 and rows(paths, missing) == [(0,)]


def test_a_run_makes_the_officials_an_earlier_one_was_cut_short_of(home: Path) -> None:
    paths = three_games(home)
    made = load(paths).officials
    rows(paths, "DELETE FROM ref.officials RETURNING official_id")

    report = load(paths, now=LATER)

    assert (report.loaded, report.officials) == (0, made)
    assert rows(paths, "SELECT count(*) FROM ref.officials") == [(made,)]


def test_a_file_that_breaks_its_reader_is_marked_failed_and_the_copy_before_it_is_used(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS, (TRADITIONAL, SUMMARY))
    clock.advance(3600)
    newer = save_game_file(paths, clock, SPURS_ROCKETS, SUMMARY, game_file(SPURS_ROCKETS, SUMMARY) + b"\n")
    kind = ("nba_stats", SUMMARY)
    read = load_games_module._READERS[kind]

    def breaks(content: bytes) -> Any:
        if content.endswith(b"\n"):
            raise RecursionError("too deep")
        return read(content)

    monkeypatch.setitem(load_games_module._READERS, kind, breaks)
    report = load(paths)

    assert report.loaded == 1 and report.officials > 0
    assert statuses(paths)[newer][0] == "failed"
    [failure] = report.failures
    assert failure.endswith("The file couldn't be read: RecursionError: too deep")


def test_the_later_fixes_put_on_a_game_are_logged(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, CELTICS_BUCKS, (TRADITIONAL,))
    save_play_by_play(paths, clock, CELTICS_BUCKS)

    report = load(paths)

    assert (report.with_events, report.fixes) == (1, 5)
    assert "event_counts" not in report.checks
    [(written,)] = rows(paths, "SELECT corrections FROM ops.game_loads")
    assert json.loads(written)[3] == {
        "from": "playbyplayv3",
        "action": 575,
        "fix": "steal",
        "was": 1628436,
        "now": 1630202,
    }
    assert [fix["fix"] for fix in json.loads(written)] == ["player", "team", "rebound_kind", "steal", "added"]


def test_without_the_second_play_by_play_a_changed_game_does_not_equal_its_box_score(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, CELTICS_BUCKS, (TRADITIONAL,))
    clock.advance(1)
    save_game_file(paths, clock, CELTICS_BUCKS, PLAY_BY_PLAY, source=LIVE)

    report = load(paths)

    assert (report.with_events, report.fixes) == (1, 0)
    assert report.checks["event_counts"] == ["0022101198"]
    assert report.checks["second_play_by_play"] == ["0022101198"]
    assert rows(paths, "SELECT corrections FROM ops.game_loads") == [(None,)]

    # The second file arrives, and the game is loaded again with its fixes.
    clock.advance(3600)
    save_game_file(paths, clock, CELTICS_BUCKS, SECOND_PLAY_BY_PLAY)
    report = load(paths, now=LATER)

    assert (report.loaded, report.fixes) == (1, 5)
    assert "event_counts" not in report.checks


def test_a_live_play_by_play_the_nba_has_nothing_usable_for_is_not_read(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS)
    live, second = save_play_by_play(paths, clock, SPURS_ROCKETS)
    list_gap(paths, SPURS_ROCKETS, PLAY_BY_PLAY, "unavailable", LIVE)

    report = load(paths)

    why = "The NBA has no usable live play-by-play for this game."
    assert (report.loaded, report.with_events) == (1, 0)
    assert report.without_events == {"0022500615": why}
    assert loads(paths, SPURS_ROCKETS) == [("box_only", "events", why)]
    assert statuses(paths)[live] == (
        "skipped",
        "events",
        1,
        "The list of known gaps says the NBA has nothing usable here.",
    )
    assert statuses(paths)[second] == ("parsed", "events", 1, None)


def test_a_play_by_play_that_cannot_be_read_holds_the_game_at_the_events(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS)
    clock.advance(1)
    live = save_game_file(paths, clock, SPURS_ROCKETS, PLAY_BY_PLAY, b"not JSON", source=LIVE)

    report = load(paths)

    assert (report.loaded, report.with_spells, report.with_events) == (1, 1, 0)
    assert report.without_events == {"0022500615": NO_PLAY_BY_PLAY}
    assert len(report.failures) == 1 and report.failures[0].endswith("The play-by-play is not valid JSON.")
    assert statuses(paths)[live] == ("failed", "events", 1, "The play-by-play is not valid JSON.")
    assert loads(paths, SPURS_ROCKETS) == [("box_only", "events", NO_PLAY_BY_PLAY)]


def test_a_higher_event_parser_version_reads_the_play_by_play_again(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    saved = save_game(paths, clock, SPURS_ROCKETS)
    live, second = save_play_by_play(paths, clock, SPURS_ROCKETS)
    load(paths)

    report = load(paths, Versions(box_scores=1, rotation=1, events=2), now=LATER)

    assert (report.loaded, report.files_parsed) == (1, 2)
    assert statuses(paths)[live] == ("parsed", "events", 2, None)
    assert statuses(paths)[second] == ("parsed", "events", 2, None)
    assert statuses(paths)[saved[TRADITIONAL]] == ("parsed", "box_scores", 1, None)
    assert rows(paths, "SELECT parser_versions FROM ops.game_loads ORDER BY load_id DESC LIMIT 1") == [
        ('{"box_scores": 1, "rotation": 1, "events": 2}',)
    ]


# --- the corrections file

DUNK = "A. Thompson cutting DUNK (2 PTS) (A. Sengun 1 AST)"


def dunk_too_early(whole: Any) -> None:
    """San Antonio at Houston with Thompson's dunk, action 12, listed before the miss that led to it."""
    next(one for one in whole["game"]["actions"] if one["actionNumber"] == 12)["orderNumber"] = 95000


def last_corrections(paths: Paths) -> Any:
    """What the newest load logged in the corrections column."""
    [(written,)] = rows(paths, "SELECT corrections FROM ops.game_loads ORDER BY load_id DESC LIMIT 1")
    return json.loads(written) if written is not None else None


def test_a_line_written_for_a_held_game_loads_it_again_and_is_logged(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    write_corrections(monkeypatch, home)
    save_game(paths, clock, SPURS_ROCKETS)
    clock.advance(1)
    feed = broken(PLAY_BY_PLAY, dunk_too_early, source=LIVE)
    save_game_file(paths, clock, SPURS_ROCKETS, PLAY_BY_PLAY, feed, source=LIVE)
    clock.advance(1)
    save_game_file(paths, clock, SPURS_ROCKETS, SECOND_PLAY_BY_PLAY)

    report = load(paths)

    assert (report.loaded, report.full, report.corrected) == (1, 0, {})
    assert [load[:2] for load in loads(paths, SPURS_ROCKETS)] == [("box_only", "events")]
    assert last_corrections(paths) is None
    assert load(paths).attempted == 0

    # The line changes what the file says of the game, so the game is due.
    line = correction(
        SPURS_ROCKETS, "reorder", "The dunk came after the miss.", action=12, says=DUNK, after=11
    )
    write_corrections(monkeypatch, home, line)
    report = load(paths, now=LATER)

    assert (report.loaded, report.full, report.corrected) == (1, 1, {"0022500615": 1})
    assert report.held == {} and report.checks == {}
    assert loads(paths, SPURS_ROCKETS)[-1] == ("full", None, None)
    assert event_counts(paths, SPURS_ROCKETS) == [576, 196, 227, 35, 350]
    assert rows(paths, "SELECT order_number FROM core.events WHERE action_number = 12") == [(125000,)]
    assert last_corrections(paths) == [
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
    # The file and the game's last load agree, so nothing is due.
    assert load(paths, now=LATER).attempted == 0

    # The line is taken out again: the game is loaded once more, is held as before, and then waits.
    write_corrections(monkeypatch, home)
    report = load(paths, now=LATER)

    assert (report.loaded, report.full, report.corrected) == (1, 0, {})
    assert loads(paths, SPURS_ROCKETS)[-1][:2] == ("box_only", "events")
    assert last_corrections(paths) is None
    assert load(paths, now=LATER).attempted == 0


def test_a_line_that_no_longer_fits_holds_a_game_until_the_line_is_removed(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    write_corrections(monkeypatch, home)
    save_game(paths, clock, CELTICS_BUCKS, (TRADITIONAL,))
    save_play_by_play(paths, clock, CELTICS_BUCKS)
    assert load(paths).full == 1

    # A line for another game leaves this one alone.
    other = correction(SPURS_ROCKETS, "waive", check="alternation", action=5)
    write_corrections(monkeypatch, home, other)
    assert load(paths, now=LATER).attempted == 0

    write_corrections(
        monkeypatch, home, other, correction(CELTICS_BUCKS, "waive", check="alternation", action=5)
    )
    report = load(paths, now=LATER)

    why = (
        "1 of the game's 1 lines in the corrections file no longer fit it. Remove or rewrite: the waive "
        "line for alternation, action 5: the test no longer finds that difference."
    )
    assert (report.loaded, report.full, report.corrected) == (1, 0, {})
    assert report.held == {"corrections": {"0022101198": why}}
    assert "corrections" not in report.checks
    assert loads(paths, CELTICS_BUCKS)[-1] == ("box_only", "corrections", why)
    # The fixture has no summary and no rotation, which hold nothing.
    assert failed_checks(paths, CELTICS_BUCKS) == ["summary", "five_a_side", "corrections"]
    # The NBA's own fixes are logged first, then the line and why it wasn't used.
    logged = last_corrections(paths)
    assert [entry["from"] for entry in logged] == ["playbyplayv3"] * 5 + ["corrections"]
    assert logged[-1] == {
        "from": "corrections",
        "action": 5,
        "fix": "waive",
        "used": False,
        "problem": "the test no longer finds that difference",
        "line": {"kind": "waive", "check": "alternation", "action": 5, "why": "A reason."},
    }
    # The game keeps the events of the load before, and still counts as loaded in full.
    assert event_counts(paths, CELTICS_BUCKS)[0] == 562 and load_status(paths, CELTICS_BUCKS) == "full"
    assert rows(paths, "SELECT DISTINCT loaded_at FROM core.events") == [(NOW,)]
    assert load(paths, now=LATER).attempted == 0

    write_corrections(monkeypatch, home, other)
    report = load(paths, now=LATER)

    assert (report.loaded, report.full, report.held) == (1, 1, {})
    assert [entry["from"] for entry in last_corrections(paths)] == ["playbyplayv3"] * 5


def test_a_checkout_without_a_corrections_file_has_no_corrections(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = database(home)
    assert len(read_corrections(paths)) > 0

    write_corrections(monkeypatch, home).unlink()

    assert len(read_corrections(paths)) == 0


def test_a_corrections_file_that_is_not_written_right_stops_the_run_before_any_game(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS)
    write_corrections(monkeypatch, home, correction(SPURS_ROCKETS, "waive", check="alternation"))

    with pytest.raises(ParserError, match=r"^Line 1 of the corrections file: a waiver for alternation takes"):
        load(paths)

    assert rows(paths, "SELECT count(*) FROM ops.game_loads") == [(0,)]
    assert rows(paths, "SELECT count(*) FROM core.player_games") == [(0,)]
