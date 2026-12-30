"""The reader: only what was known at the cutoff gets through."""

import inspect
import re
from collections.abc import Hashable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import FeatureError, queries
from swish.features.known import VIEWS, Known, results_through, views_named
from swish.parsers.builders import schedule_context
from swish.parsers.builders.schedule_context import miles_between
from swish.parsers.seeds import venues
from swish.parsers.sources import events
from tests.features.helpers import (
    CELTICS,
    HEAT,
    HOME_OF,
    KNICKS,
    LAKERS,
    NUGGETS,
    add_chance,
    add_foul,
    add_game,
    add_injury_row,
    add_lineup_row,
    add_matchup,
    add_override,
    add_player_game,
    add_player_stat,
    add_referee,
    add_roster_spell,
    add_stint,
    database,
    eastern,
)
from tests.helpers import REPO_ROOT

GAME_DAY = date(2026, 1, 20)
SECOND = timedelta(seconds=1)


@pytest.fixture
def paths(home: Path) -> Paths:
    return database(home)


def known_rows(paths: Paths, cutoff: datetime, sql: str) -> list[tuple[object, ...]]:
    with visit(paths) as db, Known(db, cutoff) as known:
        return known.rows(sql)


def test_results_count_from_six_in_the_morning_eastern_on_the_day_after() -> None:
    assert results_through(eastern(date(2026, 1, 21), 5, 59, 59)) == date(2026, 1, 19)
    assert results_through(eastern(date(2026, 1, 21), 6)) == date(2026, 1, 20)
    assert results_through(eastern(date(2026, 1, 21), 23, 59, 59)) == date(2026, 1, 20)
    # The cutoff is one moment, whatever zone it is written in: 11:00 UTC is 6:00 AM Eastern in winter.
    assert results_through(datetime(2026, 1, 21, 11, tzinfo=UTC)) == date(2026, 1, 20)
    assert results_through(datetime(2026, 1, 21, 10, 59, 59, tzinfo=UTC)) == date(2026, 1, 19)
    # In summer time 6:00 AM Eastern is 10:00 UTC.
    assert results_through(datetime(2026, 4, 2, 10, tzinfo=UTC)) == date(2026, 4, 1)


def test_a_games_result_is_read_from_the_morning_after_and_not_a_second_before(paths: Paths) -> None:
    add_game(paths, "0022500615", GAME_DAY, LAKERS, NUGGETS, score=(106, 111))
    add_player_game(paths, "0022500615", 2544, LAKERS)
    morning_after = eastern(GAME_DAY + timedelta(days=1), 6)

    for view in ("known_games", "known_team_games", "known_player_games"):
        assert known_rows(paths, morning_after - SECOND, f"SELECT game_id FROM {view}") == []
    # The evening of the game itself, long after its tip, is still too soon.
    assert known_rows(paths, eastern(GAME_DAY, 23, 59), "SELECT game_id FROM known_games") == []

    assert known_rows(paths, morning_after, "SELECT game_id, away_score, home_score FROM known_games") == [
        ("0022500615", 106, 111)
    ]
    assert known_rows(
        paths, morning_after, "SELECT team_id, points FROM known_team_games ORDER BY points"
    ) == [(LAKERS, 106), (NUGGETS, 111)]
    assert known_rows(paths, morning_after, "SELECT player_id, seconds FROM known_player_games") == [
        (2544, 1800)
    ]


def test_a_game_that_is_not_final_has_no_result_to_read(paths: Paths) -> None:
    add_game(paths, "0022500615", GAME_DAY, LAKERS, NUGGETS, status="postponed")
    add_game(paths, "0022500616", GAME_DAY, KNICKS, CELTICS, status="scheduled")
    assert known_rows(paths, eastern(date(2026, 3, 1), 10), "SELECT game_id FROM known_games") == []


def test_a_report_printed_at_the_cutoff_is_read_and_one_a_second_later_is_not(paths: Paths) -> None:
    add_game(paths, "0022500615", GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    cutoff = eastern(GAME_DAY, 17)
    add_injury_row(paths, cutoff - timedelta(hours=1), "0022500615", LAKERS, "James, LeBron", "questionable")
    add_injury_row(paths, cutoff, "0022500615", LAKERS, "James, LeBron", "doubtful")
    add_injury_row(paths, cutoff + SECOND, "0022500615", LAKERS, "James, LeBron", "out")

    sql = "SELECT status FROM known_injury_reports ORDER BY report_at"
    assert known_rows(paths, cutoff, sql) == [("questionable",), ("doubtful",)]
    assert known_rows(paths, cutoff + SECOND, sql) == [("questionable",), ("doubtful",), ("out",)]
    assert known_rows(paths, cutoff - SECOND, sql) == [("questionable",)]


def test_a_lineup_known_at_the_cutoff_is_read_and_one_a_second_later_is_not(paths: Paths) -> None:
    add_game(paths, "0022500615", GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    cutoff = eastern(GAME_DAY, 19, 10)
    add_lineup_row(paths, cutoff, "0022500615", LAKERS, 2544, "expected")
    add_lineup_row(paths, cutoff + SECOND, "0022500615", LAKERS, 2544, "confirmed")

    sql = "SELECT lineup_type FROM known_lineups ORDER BY known_at"
    assert known_rows(paths, cutoff, sql) == [("expected",)]
    assert known_rows(paths, cutoff + SECOND, sql) == [("expected",), ("confirmed",)]
    assert known_rows(paths, cutoff - SECOND, sql) == []


def test_a_crew_known_at_the_cutoff_is_read_and_one_a_second_later_is_not(paths: Paths) -> None:
    add_game(paths, "0022500615", GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    cutoff = eastern(GAME_DAY, 9)
    add_referee(paths, cutoff, "0022500615", 48, "crew_chief")
    add_referee(paths, cutoff + SECOND, "0022500615", 23, "crew_chief")

    sql = "SELECT official_id, role, is_backfill FROM known_referees ORDER BY known_at"
    assert known_rows(paths, cutoff, sql) == [(48, "crew_chief", False)]
    assert known_rows(paths, cutoff + SECOND, sql) == [(48, "crew_chief", False), (23, "crew_chief", False)]
    assert known_rows(paths, cutoff - SECOND, sql) == []


def test_a_tracking_number_is_read_once_its_games_result_is_known(paths: Paths) -> None:
    add_game(paths, "0022500610", date(2026, 1, 19), LAKERS, CELTICS)
    add_game(paths, "0022500620", GAME_DAY, KNICKS, CELTICS, tip_hour=13)
    add_player_stat(paths, "0022500610", 2544, "touches", 81.0)
    add_player_stat(paths, "0022500610", 2544, "deflections", 3.0, group="hustle")
    add_player_stat(paths, "0022500620", 1628369, "touches", 70.0)
    sql = """
        SELECT game_id, season, game_date, player_id, stat_group, stat_name, value
        FROM known_player_stats ORDER BY game_id, stat_name
    """
    night_before = [
        ("0022500610", 2025, date(2026, 1, 19), 2544, "hustle", "deflections", 3.0),
        ("0022500610", 2025, date(2026, 1, 19), 2544, "tracking", "touches", 81.0),
    ]
    # At 5:00 PM on the 20th the afternoon's game is played, and its result isn't known until the
    # day after.
    assert known_rows(paths, eastern(GAME_DAY, 17), sql) == night_before
    assert len(known_rows(paths, eastern(date(2026, 1, 21), 9), sql)) == 3


def test_a_stint_is_read_once_its_games_result_is_known(paths: Paths) -> None:
    add_game(paths, "0022500610", date(2026, 1, 19), LAKERS, CELTICS)
    add_game(paths, "0022500620", GAME_DAY, KNICKS, CELTICS, tip_hour=13)
    add_stint(paths, "0022500610", 1, (1, 2, 3, 4, 5), (11, 12, 13, 14, 15), (20, 24), (19, 18))
    add_stint(paths, "0022500620", 1, (21, 22, 23, 24, 25), (11, 12, 13, 14, 15))
    sql = """
        SELECT game_id, season, seq, home_player_ids, away_player_ids, home_possessions, home_points,
            away_possessions, away_points
        FROM known_stints ORDER BY game_id
    """
    # At 5:00 PM on the 20th the afternoon game has been played and its result isn't known yet.
    yesterdays = ("0022500610", 2025, 1, [1, 2, 3, 4, 5], [11, 12, 13, 14, 15], 20, 24, 19, 18)
    assert known_rows(paths, eastern(GAME_DAY, 17), sql) == [yesterdays]
    [_, todays] = known_rows(paths, eastern(date(2026, 1, 21), 17), sql)
    assert todays[0] == "0022500620"


def test_a_chance_is_read_once_its_games_result_is_known_with_the_fives_on_the_floor(paths: Paths) -> None:
    add_game(paths, "0022500610", date(2026, 1, 19), LAKERS, CELTICS)
    add_game(paths, "0022500620", GAME_DAY, KNICKS, CELTICS, tip_hour=13)
    # Boston is at home in both, with its five first.
    add_stint(paths, "0022500610", 1, (11, 12, 13, 14, 15), (1, 2, 3, 4, 5))
    add_stint(paths, "0022500620", 1, (11, 12, 13, 14, 15), (21, 22, 23, 24, 25))
    add_chance(
        paths, "0022500610", 1, LAKERS, CELTICS, 3, "made_fg", zone="corner_three", start_seconds=30.0,
        start_margin=-4,
    )  # fmt: skip
    add_chance(paths, "0022500610", 2, CELTICS, LAKERS, None, "turnover", turnover_type="dead")
    add_chance(paths, "0022500620", 1, KNICKS, CELTICS, 21, "missed_fg", zone="paint")
    sql = """
        SELECT game_id, season, offense_team_id, is_home_offense, offense_player_ids, defense_player_ids,
            possession_start_seconds, start_margin, end_type, player_id, zone, shot_value, is_made,
            turnover_type
        FROM known_chances ORDER BY chance_id
    """
    game, lakers, celtics = "0022500610", [1, 2, 3, 4, 5], [11, 12, 13, 14, 15]
    # At 5:00 PM on the 20th the afternoon game has been played and its result isn't known yet.
    assert known_rows(paths, eastern(GAME_DAY, 17), sql) == [
        (game, 2025, LAKERS, False, lakers, celtics, 30.0, -4, "made_fg", 3, "corner_three", 3, True, None),
        (game, 2025, CELTICS, True, celtics, lakers, 0.0, 0, "turnover", None, None, None, None, "dead"),
    ]  # fmt: skip
    assert len(known_rows(paths, eastern(date(2026, 1, 21), 17), sql)) == 3


def test_a_chance_carries_its_period_the_penalty_flag_and_its_fouls_not_on_a_shot(paths: Paths) -> None:
    add_game(paths, "0022500610", date(2026, 1, 19), LAKERS, CELTICS)
    add_stint(paths, "0022500610", 1, (11, 12, 13, 14, 15), (1, 2, 3, 4, 5))
    add_chance(paths, "0022500610", 1, LAKERS, CELTICS, 3, "made_fg", zone="paint")
    add_chance(
        paths, "0022500610", 2, CELTICS, LAKERS, None, "free_throws", period=5, in_bonus=True,
        other_fouls=(41, 43),
    )  # fmt: skip
    sql = "SELECT period, is_defense_in_bonus, other_foul_actions FROM known_chances ORDER BY chance_id"
    assert known_rows(paths, eastern(GAME_DAY, 17), sql) == [(1, False, []), (5, True, [41, 43])]


def test_a_matchup_is_read_once_its_games_result_is_known(paths: Paths) -> None:
    add_game(paths, "0022500610", date(2026, 1, 19), LAKERS, CELTICS)
    add_game(paths, "0022500620", GAME_DAY, KNICKS, CELTICS, tip_hour=13)
    add_matchup(paths, "0022500610", 3, 13, 12.5, seconds=140.0)
    add_matchup(paths, "0022500620", 21, 13, 8.0)
    sql = """
        SELECT game_id, season, season_type, game_date, off_player_id, def_player_id, matchup_seconds,
            partial_possessions
        FROM known_matchups ORDER BY ALL
    """
    # At 5:00 PM on the 20th the afternoon game has been played and its result isn't known yet.
    assert known_rows(paths, eastern(GAME_DAY, 17), sql) == [
        ("0022500610", 2025, "regular", date(2026, 1, 19), 3, 13, 140.0, 12.5)
    ]
    # A second before six the next morning it still isn't, and at six it is.
    assert len(known_rows(paths, eastern(date(2026, 1, 21), 6) - SECOND, sql)) == 1
    assert len(known_rows(paths, eastern(date(2026, 1, 21), 6), sql)) == 2


def test_an_override_is_read_from_the_second_it_is_entered_until_it_is_withdrawn_or_expires(
    paths: Paths,
) -> None:
    entered = eastern(GAME_DAY, 16)
    hour = SECOND * 3600
    # One stands until it expires at 7 PM, one is withdrawn at 5 PM, and one is a what-if's draft.
    stands = add_override(paths, entered, 2544, 0.0, expires_at=entered + 3 * hour)
    withdrawn = add_override(paths, entered, 2545, 1.0, withdrawn_at=entered + hour)
    add_override(paths, entered, 2546, 0.5, draft=True)

    sql = "SELECT override_id FROM known_overrides ORDER BY override_id"
    assert known_rows(paths, entered - SECOND, sql) == []
    assert known_rows(paths, entered, sql) == [(stands,), (withdrawn,)]
    # A run with a cutoff before the withdrawal still applies it, and one at it or after doesn't.
    assert known_rows(paths, entered + hour - SECOND, sql) == [(stands,), (withdrawn,)]
    assert known_rows(paths, entered + hour, sql) == [(stands,)]
    assert known_rows(paths, entered + 3 * hour - SECOND, sql) == [(stands,)]
    assert known_rows(paths, entered + 3 * hour, sql) == []


def test_a_player_is_on_the_roster_from_the_second_his_arrival_is_known_until_his_leaving_is(
    paths: Paths,
) -> None:
    cutoff = eastern(GAME_DAY, 17)
    # Traded from the Knicks to the Lakers, and the trade becomes known at the cutoff exactly.
    add_roster_spell(paths, 2544, KNICKS, eastern(date(2025, 7, 8), 6), end_known_at=cutoff)
    add_roster_spell(paths, 2544, LAKERS, cutoff, contract_type="two_way")
    # Signed by the Nuggets, known a second after the cutoff.
    add_roster_spell(paths, 203999, NUGGETS, cutoff + SECOND)

    sql = "SELECT team_id, player_id, contract_type FROM known_rosters ORDER BY team_id, player_id"
    # A second before the trade is known he is still a Knick, and the run doesn't have the Nugget.
    assert known_rows(paths, cutoff - SECOND, sql) == [(KNICKS, 2544, "standard")]
    assert known_rows(paths, cutoff, sql) == [(LAKERS, 2544, "two_way")]
    assert known_rows(paths, cutoff + SECOND, sql) == [
        (NUGGETS, 203999, "standard"),
        (LAKERS, 2544, "two_way"),
    ]

    # No column says when a spell ends: a run mustn't know that a player is about to leave.
    with visit(paths) as db, Known(db, cutoff):
        columns = {name for name, *_ in db.execute("DESCRIBE known_rosters").fetchall()}
    assert columns == {"player_id", "team_id", "start_date", "joined_date", "contract_type", "known_at"}


def test_the_schedule_is_known_ahead_and_holds_no_result(paths: Paths) -> None:
    add_game(paths, "0022500615", GAME_DAY, LAKERS, NUGGETS, score=(106, 111))
    add_game(paths, "0022500700", date(2026, 2, 1), NUGGETS, LAKERS, status="scheduled")
    long_before = eastern(date(2025, 10, 1), 10)

    assert known_rows(paths, long_before, "SELECT game_id FROM known_schedule ORDER BY game_id") == [
        ("0022500615",),
        ("0022500700",),
    ]
    assert known_rows(
        paths,
        long_before,
        "SELECT game_id, is_home, rest_days FROM known_team_schedule WHERE team_id = ?".replace(
            "?", str(LAKERS)
        )
        + " ORDER BY game_date",
    ) == [("0022500615", False, None), ("0022500700", True, 12)]

    with visit(paths) as db, Known(db, long_before):
        for view in ("known_schedule", "known_team_schedule"):
            columns = {name for name, *_ in db.execute(f"DESCRIBE {view}").fetchall()}
            assert not columns & {"status", "home_score", "away_score", "points", "periods", "load_status"}


def test_a_game_counts_as_postponed_only_once_its_day_has_passed(paths: Paths) -> None:
    add_game(paths, "0022500615", GAME_DAY, LAKERS, NUGGETS, status="postponed")
    sql = "SELECT is_postponed FROM known_schedule"
    team_sql = "SELECT DISTINCT is_postponed FROM known_team_schedule"

    for cutoff, postponed in (
        (eastern(GAME_DAY, 17), False),
        (eastern(GAME_DAY + timedelta(days=1), 6), True),
    ):
        assert known_rows(paths, cutoff, sql) == [(postponed,)]
        assert known_rows(paths, cutoff, team_sql) == [(postponed,)]


def test_a_teams_rest_and_travel_count_a_postponed_game_until_its_day_has_passed(paths: Paths) -> None:
    add_game(paths, "0022500590", date(2026, 1, 17), LAKERS, KNICKS)
    add_game(paths, "0022500610", date(2026, 1, 19), LAKERS, CELTICS, status="postponed")
    add_game(paths, "0022500615", GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    columns = "rest_days, is_back_to_back, travel_miles, tz_shift_hours"
    sql = f"SELECT {columns} FROM known_team_schedule WHERE game_id = '0022500615' AND team_id = {LAKERS}"
    with visit(paths) as db:
        arenas = venues(db)
        stored = db.execute(
            f"SELECT {columns} FROM core.team_games WHERE game_id = '0022500615' AND team_id = ?", [LAKERS]
        ).fetchall()
    boston, new_york, denver = (arenas.get(HOME_OF[team]) for team in (CELTICS, KNICKS, NUGGETS))
    assert boston is not None and new_york is not None and denver is not None

    # Until 6:00 AM on the 20th nobody knew that the game of the 19th wasn't played: the Lakers come
    # from Boston on the second night of a back-to-back.
    assert known_rows(paths, eastern(GAME_DAY, 5, 59, 59), sql) == [
        (1, True, miles_between(boston, denver), -2)
    ]
    # From then on they come from New York, where they played on the 17th.
    from_new_york = [(3, False, miles_between(new_york, denver), -2)]
    assert known_rows(paths, eastern(GAME_DAY, 6), sql) == from_new_york
    # The table's own columns only ever say the second, which is why the view doesn't read them.
    assert stored == from_new_york


def test_the_views_rest_and_travel_are_the_tables_once_every_postponement_is_known(paths: Paths) -> None:
    # Five teams over three weeks: games at one o'clock and at night, two postponed, one with no tip
    # time yet, a preseason game, and a second season.
    days = [date(2026, 1, 1) + timedelta(days=day) for day in range(21)]
    teams = (LAKERS, NUGGETS, KNICKS, CELTICS, HEAT)
    add_game(paths, "0012500001", date(2025, 10, 10), LAKERS, HEAT, season_type="preseason")
    add_game(paths, "0022400001", date(2025, 1, 5), KNICKS, LAKERS, season=2024)
    for number, day in enumerate(days):
        away, home = teams[number % 5], teams[(number * 2 + 1) % 5]
        if away != home:
            status = "postponed" if number in (4, 11) else "final" if number < 15 else "scheduled"
            add_game(paths, f"00225{number:05d}", day, away, home, status=status, tip_hour=13 + number % 9)
    with visit(paths) as db:
        db.execute("UPDATE core.games SET tip_at = NULL WHERE game_id = '0022500018'")
    schedule_context.build(paths)

    columns = "game_id, team_id, rest_days, is_back_to_back, travel_miles, tz_shift_hours"
    with visit(paths) as db:
        stored = db.execute(f"SELECT {columns} FROM core.team_games ORDER BY game_id, team_id").fetchall()
    seen = known_rows(
        paths,
        eastern(date(2026, 3, 1), 12),
        f"SELECT {columns} FROM known_team_schedule ORDER BY game_id, team_id",
    )
    assert seen == stored
    miles = [row[4] for row in stored if row[4] is not None]
    assert sum(one > 0 for one in miles) > 10
    assert {row[5] for row in stored} >= {-3, -2, 0, 2, 3}


def test_no_view_carries_when_or_from_where_a_row_was_loaded(paths: Paths) -> None:
    # A rebuilt database has the same rows with new load times. A context must not change with them.
    with visit(paths) as db, Known(db, eastern(GAME_DAY, 17)):
        for view in sorted(VIEWS):
            columns = {name for name, *_ in db.execute(f"DESCRIBE {view}").fetchall()}
            assert not columns & {"loaded_at", "source", "source_file_id", "parser_version"}, view


def test_a_statement_may_name_the_readers_views_and_nothing_else_of_the_database() -> None:
    assert views_named("SELECT * FROM known_games JOIN known_team_games USING (game_id)") == {
        "known_games",
        "known_team_games",
    }
    assert views_named("SELECT 1") == set()
    for reaching in (
        "SELECT * FROM core.games",
        'SELECT * FROM "pregame" . injury_reports',
        "FROM Api.game_context",
    ):
        with pytest.raises(FeatureError, match="reads history only through the reader's views"):
            views_named(reaching)
    with pytest.raises(FeatureError, match="known_odds, which the reader doesn't have"):
        views_named("SELECT * FROM known_odds")


def test_a_statement_that_reaches_past_the_reader_is_refused_before_it_runs(paths: Paths) -> None:
    with visit(paths) as db, Known(db, eastern(GAME_DAY, 17)) as known:
        with pytest.raises(FeatureError, match=r"names core\.games"):
            known.rows("SELECT game_id FROM core.games")
        assert known.read == set()
        known.rows("SELECT game_id FROM known_games")
        assert known.read == {"known_games"}


def test_every_statement_a_feature_runs_names_only_the_readers_views() -> None:
    # The statements of the frame itself: the reader's variables and views, the feature sets and the cache.
    frame = {"SET_UTC", "SET_CUTOFF", "SET_RESULTS_THROUGH", "CLEAR_CUTOFF", "CLEAR_RESULTS_THROUGH"}
    frame |= {"OPEN_CUTOFF", "RECORD_FEATURE_SET", "READ_VALUES", "READ_TABLES_NAMED"}
    # And the drafts of a what-if run: the variable that lists them, and the view that has them in it.
    frame |= {"SET_DRAFTS", "CLEAR_DRAFTS", "DRAFTED_OVERRIDES"}
    # The leak check's statements, which run on a scratch copy and say the cutoff's rule a second time.
    leak_check = {"SET_FORGET_AFTER", "SET_FORGET_RESULTS_AFTER", "VIEWS_AND_THEIR_STATEMENTS"}
    leak_check |= {"COLUMNS_OF", "ODDS_TABLES", "_LEARNED_LATER", "_RESULT_NOT_KNOWN", "_OF_A_LATER_GAME"}
    leak_check |= {"_SEASON_NOT_OVER", "_CUTOFF_DAY"}
    # A part of other statements that names no table: how the levels behind a share are added up.
    # And what a chance is ended by, what a shot, a fouled miss and a rebounded miss are and what
    # transition is, which name columns, and the name of the zone at the rim.
    parts = {"_EXACT_LEVELS", "A_FOULED_MISS", "A_REBOUND", "A_SHOT", "ENDED_BY_SOMEBODY", "IN_TRANSITION"}
    parts |= {"RIM", "A_FIRST_CHANCE", "WON_IN_PLAY", "A_TRY", "A_FOUL_CHARGED", "AN_OTHER_FOUL"}
    parts |= {"AN_OFFENSIVE_FOUL", "A_DEAD_TURNOVER"}
    parts |= {"_A_SLOW_SHOT", "_ZONES_IN"}
    # Stage 3's: the seconds left in the period as a chance starts and ends, a chance's seconds and
    # its shot clock, an exact sum of seconds, a chance the horn didn't end and one whose start type
    # says how its clock began. And which seasons and days a statement of the penalty takes in.
    parts |= {"LEFT_AT_START", "LEFT_AT_END", "CHANCE_SECONDS", "SHOT_CLOCK", "EXACT_SECONDS"}
    parts |= {"NOT_AT_THE_HORN", "A_FRESH_START", "_NOT_PRESEASON_BEFORE"}
    # And how much of the seconds left a chance used, which reads the chances its statement lists.
    parts |= {"SPENT", "_USED", "_USED_COUNTS", "_IN_PLAY"}
    statements = {
        name: value
        for name, value in vars(queries).items()
        if isinstance(value, str) and not name.startswith("__") and name not in frame | leak_check | parts
    }
    assert "REST" in statements and "GAME" in statements
    for name, sql in statements.items():
        assert views_named(sql), f"queries.{name} reads none of the reader's views."


def test_only_the_leak_check_runs_the_statements_that_delete() -> None:
    # They are for a scratch copy. No other module of the feature builder has a reason to name them.
    theirs = re.compile(
        r"queries\.(FORGET|forget_rows|empty_columns|empty_table|ODDS_TABLES|SET_FORGET\w*)\b"
    )
    folder = REPO_ROOT / "src" / "swish" / "features"
    assert {file.name for file in folder.glob("*.py") if theirs.search(file.read_text())} == {"leaks.py"}


def test_only_the_frame_opens_the_database() -> None:
    # A feature's module is handed a reader. It has no connection of its own to read past the cutoff with.
    frame = {"builder.py", "cache.py", "cli.py", "known.py", "leaks.py", "registry.py", "update.py"}
    opens = re.compile(r"^\s*(import duckdb|from duckdb|from swish\.db|import swish\.db)", re.MULTILINE)
    folder = REPO_ROOT / "src" / "swish" / "features"
    assert {file.name for file in folder.glob("*.py") if opens.search(file.read_text())} <= frame
    assert "duckdb" not in inspect.getsource(queries)


def test_one_reader_is_open_on_a_connection_at_a_time(paths: Paths) -> None:
    add_game(paths, "0022500615", GAME_DAY, LAKERS, NUGGETS)
    later = eastern(date(2026, 3, 1), 10)
    with visit(paths) as db:
        with Known(db, later) as known:
            with pytest.raises(FeatureError, match="already open on this connection"), Known(db, later):
                pass
            assert known.rows("SELECT count(*) FROM known_games") == [(1,)]
        # Closed, the reader reads nothing, and neither do the views it left on the connection.
        with pytest.raises(FeatureError, match="This reader is closed"):
            known.rows("SELECT count(*) FROM known_games")
        assert db.execute("SELECT count(*) FROM known_games").fetchall() == [(0,)]
        assert db.execute("SELECT count(*) FROM known_injury_reports").fetchall() == [(0,)]
        with Known(db, later) as again:
            assert again.rows("SELECT count(*) FROM known_games") == [(1,)]


def test_a_reader_remembers_work_until_it_closes_and_what_the_work_read(paths: Paths) -> None:
    add_game(paths, "0022500615", GAME_DAY, LAKERS, NUGGETS)
    later = eastern(date(2026, 3, 1), 10)
    worked: list[str] = []

    def count_games(known: Known) -> int:
        worked.append("once")
        [(games,)] = known.rows("SELECT count(*) FROM known_games")
        return int(games)

    with visit(paths) as db:
        with Known(db, later) as known:
            known.rows("SELECT count(*) FROM known_lineups")
            assert known.once("games", lambda: count_games(known)) == 1
            assert known.read == {"known_lineups", "known_games"}
            # The second time the work isn't done again, and the views it read are still counted
            # as read: the builder clears them before each feature.
            known.read.clear()
            assert known.once("games", lambda: count_games(known)) == 1
            assert worked == ["once"] and known.read == {"known_games"}
            # Another key is other work.
            assert known.once("more", lambda: count_games(known) + 1) == 2
        with pytest.raises(FeatureError, match="This reader is closed"):
            known.once("games", lambda: 0)
        # Nothing is remembered from one reader to the next.
        with Known(db, later) as again:
            assert again.once("games", lambda: count_games(again)) == 1
    assert worked == ["once", "once", "once"]


def test_readers_of_one_week_share_a_mondays_fit_only_when_handed_a_place_to_keep_it(paths: Paths) -> None:
    worked: list[datetime] = []

    def fit(known: Known) -> int:
        worked.append(known.cutoff)
        [(games,)] = known.rows("SELECT count(*) FROM known_games")
        return int(games)

    def ask(db: duckdb.DuckDBPyConnection, cutoff: datetime, fits: dict[Hashable, Any] | None) -> set[str]:
        with Known(db, cutoff, fits) as known:
            known.weekly("a fit", lambda: fit(known))
            known.weekly("a fit", lambda: fit(known))
            return set(known.read)

    # 19 January 2026 is a Monday.
    monday, thursday, next_monday = date(2026, 1, 19), date(2026, 1, 22), date(2026, 1, 26)
    with visit(paths) as db:
        # With nowhere to keep it, a fit is worked out once for each reader.
        ask(db, eastern(monday, 10), None)
        ask(db, eastern(thursday, 17), None)
        assert len(worked) == 2
        # With a place to keep it, once for the week, and a later reader still counts what it read.
        fits: dict[Hashable, Any] = {}
        ask(db, eastern(monday, 10), fits)
        assert ask(db, eastern(thursday, 17), fits) == {"known_games"}
        assert len(worked) == 3
        # The next Monday's fit is another,
        ask(db, eastern(next_monday, 10), fits)
        assert len(worked) == 4
        # and so is one from before six on a Monday morning, when Sunday's results aren't known yet.
        ask(db, eastern(monday, 5), fits)
        assert len(worked) == 5 and len(fits) == 3


def test_a_cutoff_with_no_time_zone_is_refused(paths: Paths) -> None:
    with visit(paths) as db, pytest.raises(FeatureError, match="has no time zone"):
        Known(db, datetime(2026, 1, 20, 17))


def test_the_reader_works_on_a_copy_opened_only_for_reading(paths: Paths) -> None:
    from swish.db import read_copy, refresh_working_copy

    add_game(paths, "0022500615", GAME_DAY, LAKERS, NUGGETS)
    refresh_working_copy(paths)
    with read_copy(paths) as db, Known(db, eastern(date(2026, 3, 1), 10)) as known:
        assert known.rows("SELECT game_id FROM known_games") == [("0022500615",)]
        assert known.game("0022500615").home_team_id == NUGGETS
    with read_copy(paths) as db, Known(db, eastern(GAME_DAY, 10)) as known, pytest.raises(FeatureError):
        known.game("0029999999")


def test_a_personal_foul_is_read_once_its_games_result_is_known(paths: Paths) -> None:
    add_game(paths, "0022500610", date(2026, 1, 19), LAKERS, CELTICS)
    add_game(paths, "0022500620", GAME_DAY, KNICKS, CELTICS, tip_hour=13)
    add_foul(paths, "0022500610", 7, LAKERS, 3, 95.0)
    add_foul(paths, "0022500610", 9, CELTICS, 11, 720.0, kind="charge")
    # A technical foul isn't a personal foul, and a foul charged to the bench has no player.
    add_foul(paths, "0022500610", 12, LAKERS, 3, 800.0, kind="technical")
    add_foul(paths, "0022500610", 14, LAKERS, None, 900.0)
    add_foul(paths, "0022500620", 5, KNICKS, 21, 60.0, kind="shooting")
    sql = """
        SELECT game_id, season, period, elapsed_seconds, team_id, player_id, sub_type
        FROM known_fouls ORDER BY game_id, order_number
    """
    # At 5:00 PM on the 20th the afternoon game has been played and its result isn't known yet.
    assert known_rows(paths, eastern(GAME_DAY, 17), sql) == [
        ("0022500610", 2025, 1, 95.0, LAKERS, 3, "personal"),
        ("0022500610", 2025, 1, 720.0, CELTICS, 11, "charge"),
    ]
    assert len(known_rows(paths, eastern(date(2026, 1, 21), 17), sql)) == 3


def test_the_readers_personal_fouls_are_the_parsers() -> None:
    assert set(queries.PERSONAL_FOULS) == events.PERSONAL_FOULS
