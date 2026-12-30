"""What the Performance and Audit pages read: the recorded backtests, the live days one after another, the
finished games beside the run they are audited on, and the flagged misses."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import duckdb
import pytest

from swish.backtest import queries as backtest_queries
from swish.backtest.audit import PREFERRED
from swish.common import Paths, runs
from swish.db import visit
from swish.overrides import OverrideInput, save_override, withdraw_override
from swish.ui import queries
from tests.features.helpers import add_game, add_roster_spell
from tests.ui.game_day import (
    AFTERNOON_RUN,
    BULLS,
    DEVELOPMENT,
    FINISHED,
    FINISHED_RUN,
    LATER,
    LIVE_DAYS,
    MORNING_RUN,
    NAMES,
    NEWS_RUN,
    REFERENCE,
    SCORED_THROUGH,
    STAR,
    TONIGHT,
    UNRUN,
    VISITING_STAR,
    YESTERDAY,
    past_days,
)
from tests.ui.helpers import DAY, NOW, ROCKETS


@pytest.fixture
def paths(home: Path) -> Paths:
    return past_days(home)


@pytest.fixture
def db(paths: Paths) -> Iterator[duckdb.DuckDBPyConnection]:
    with visit(paths) as db:
        yield db


# Performance.


def test_the_live_days_are_one_backtest_and_come_before_the_recorded_ones(
    db: duckdb.DuckDBPyConnection,
) -> None:
    # Each live day has a row of its own, which isn't offered.
    [(rows,)] = db.execute("SELECT count(*) FROM output.backtest_runs").fetchall()
    assert rows == 3 + len(LIVE_DAYS)
    found = queries.recorded_backtests(db)
    assert [one.backtest_run_id for one in found] == ["live", DEVELOPMENT, REFERENCE]
    assert (found[0].end_date, found[1].split, found[1].reference_run_id) == (
        SCORED_THROUGH, "development", REFERENCE,
    )  # fmt: skip


def test_the_live_days_add_up_bet_by_bet_and_not_day_by_day(db: duckdb.DuckDBPyConnection) -> None:
    found = queries.live_days(db, None)
    assert [(one.bets, one.clv) for one in found] == list(LIVE_DAYS)
    bets = value = 0.0
    for one in found:
        bets, value = bets + one.bets, value + one.bets * one.clv
        assert (one.bets_so_far, one.clv_so_far) == pytest.approx((bets, value / bets))
    # The days before the flag rule there is now are no part of the test.
    later = queries.live_days(db, SCORED_THROUGH - timedelta(days=1))
    assert [(one.bets, one.bets_so_far) for one in later] == [(12, 12), (8, 20)]
    assert later[0].clv_so_far == later[0].clv


def test_a_backtest_comes_with_the_one_it_was_compared_with(db: duckdb.DuckDBPyConnection) -> None:
    page = queries.performance_page(db, DEVELOPMENT, None)
    assert page.record is not None and page.reference is not None
    assert (page.record.backtest_run_id, page.reference.backtest_run_id) == (DEVELOPMENT, REFERENCE)
    segments = {one.segment for one in page.scores}
    assert queries.FLAGGED_PROPS in segments and {one.segment for one in page.reference_scores} == segments
    # The live days, the test and the overrides are the same whichever is shown.
    live = queries.performance_page(db, queries.LIVE, None)
    assert live.reference is None and live.reference_scores == []
    assert (live.days, live.test, live.override_scores) == (page.days, page.test, page.override_scores)


def test_a_backtest_nobody_recorded_leaves_the_rest_of_the_page(db: duckdb.DuckDBPyConnection) -> None:
    page = queries.performance_page(db, "never-made", None)
    assert page.record is None and page.scores == [] and len(page.days) == len(LIVE_DAYS)


# Overrides.


def test_the_overrides_scores_are_those_of_the_live_days_alone(db: duckdb.DuckDBPyConnection) -> None:
    found = queries.override_scores(db)
    assert {one.segment.split("|")[0] for one in found} == {
        "override=all", "override_type=availability", "override_type=minutes_cap",
        "override_source=news_report",
    }  # fmt: skip
    db.execute("DELETE FROM output.backtest_scores WHERE backtest_run_id = 'live'")
    assert queries.override_scores(db) == []


def test_only_entries_that_stood_make_a_repeat(db: duckdb.DuckDBPyConnection) -> None:
    # Three nights out, and a fourth entry that was withdrawn.
    [one] = queries.repeated_overrides(db, 3)
    assert (one.who, one.team, one.override_type, one.times) == ("Jaylen Brown", "BOS", "availability", 3)
    assert (one.first_at, one.last_at) == (NOW - timedelta(days=9), NOW - timedelta(days=3))
    assert queries.repeated_overrides(db, 4) == []

    entry = OverrideInput(
        "availability", "Rest", "own_read", player_id=VISITING_STAR, game_id=TONIGHT, value=0
    )
    save_override(db, replace(entry, is_draft=True), NOW)
    assert queries.repeated_overrides(db, 4) == []
    saved = save_override(db, entry, NOW).override
    [one] = queries.repeated_overrides(db, 4)
    assert (one.times, one.reason) == (4, "Rest")
    withdraw_override(db, saved.override_id, NOW + timedelta(minutes=1))
    assert queries.repeated_overrides(db, 4) == []


# Audit.


def test_a_day_with_nothing_over_gives_the_last_one_that_has(db: duckdb.DuckDBPyConnection) -> None:
    found = queries.audited_day(db, DAY)
    assert found == queries.audited_day(db, YESTERDAY)
    [game] = found.games
    assert found.day == YESTERDAY and (game.game_id, game.run_id) == (FINISHED, FINISHED_RUN)
    assert (game.result, game.real_margin, game.real_total) == ("NYK 104, BOS 113", 9, 217)
    assert game.margin is not None and game.total is not None and 200 < game.total < 260
    # The day before has a result and no run, and there is nothing before that.
    before = queries.audited_day(db, YESTERDAY - timedelta(days=1))
    assert [(one.game_id, one.run_id, one.margin) for one in before.games] == [(UNRUN, None, None)]
    assert queries.audited_day(db, date(2020, 1, 1)) == queries.AuditDay(None, [])


def test_the_page_takes_the_same_run_of_a_game_as_the_audit(paths: Paths) -> None:
    """The page can't import the audit, so the two rules for which run a game is judged on are held together
    here, over games with every sort of run."""
    assert tuple(reversed(runs.RUNS)) == PREFERRED
    with visit(paths) as db:
        db.execute(
            "UPDATE core.games SET status = 'final', home_score = 101, away_score = 99 WHERE game_date = ?",
            [DAY],
        )

        def both() -> tuple[dict[str, str], dict[str, str]]:
            mine = {one.game_id: one.run_id for one in queries.audited_day(db, DAY).games if one.run_id}
            theirs = db.execute(backtest_queries.AUDITED_RUNS, [DAY, DAY, list(PREFERRED)]).fetchall()
            return mine, {str(game_id): str(run_id) for game_id, run_id in theirs}

        mine, theirs = both()
        # The run the news caused has no cutoff's name, and LATER has a stale run and one that failed.
        assert mine == theirs and mine[TONIGHT] == AFTERNOON_RUN and LATER not in mine
        db.execute("UPDATE output.projection_runs SET cutoff_label = 'pre_tip' WHERE run_id = ?", [NEWS_RUN])
        mine, theirs = both()
        assert mine == theirs and mine[TONIGHT] == NEWS_RUN
        db.execute(
            "UPDATE output.projection_runs SET stale_inputs = ? WHERE run_id IN (?, ?)",
            ['{"features": "Late."}', NEWS_RUN, AFTERNOON_RUN],
        )
        mine, theirs = both()
        assert mine == theirs and mine[TONIGHT] == MORNING_RUN


def test_the_misses_come_largest_first_with_the_next_game_of_each_player(
    db: duckdb.DuckDBPyConnection,
) -> None:
    found = queries.flagged_misses(db, YESTERDAY, NOW)
    assert [abs(one.z_score) for one in found] == sorted((abs(one.z_score) for one in found), reverse=True)
    assert {(one.player, one.kind) for one in found if one.stat_name == "points"} == {
        (NAMES[STAR], "structural"), (NAMES[VISITING_STAR], "shooting"),
    }  # fmt: skip
    assert {(one.next_game_id, one.next_game) for one in found} == {(TONIGHT, "BOS at NYK")}
    assert not any(one.is_reviewed for one in found) and queries.flagged_misses(db, DAY, NOW) == []


def test_a_player_whose_team_has_no_game_to_come_has_no_next_game(paths: Paths) -> None:
    tipped = NOW + timedelta(hours=1)
    with visit(paths) as db:
        assert {one.next_game_id for one in queries.flagged_misses(db, YESTERDAY, tipped)} == {None}
    # A trade since takes a player's next game to his new team's.
    add_game(paths, "0022500400", DAY + timedelta(days=2), ROCKETS, BULLS, status="scheduled", score=None)
    with visit(paths) as db:
        db.execute("UPDATE ref.rosters SET end_known_at = ? WHERE player_id = ?", [NOW, STAR])
    add_roster_spell(paths, STAR, BULLS, NOW)
    with visit(paths) as db:
        after = {one.player_id: one for one in queries.flagged_misses(db, YESTERDAY, tipped)}
    assert after[STAR].next_game == "HOU at CHI" and after[STAR].team == "NYK"
    assert after[VISITING_STAR].next_game is None


def test_a_miss_of_the_game_itself_has_no_player(db: duckdb.DuckDBPyConnection) -> None:
    db.execute(
        "INSERT INTO output.residual_flags BY NAME SELECT * REPLACE ('game' AS entity_id, "
        "'total' AS stat_name, 9.9 AS z_score) FROM output.residual_flags "
        "WHERE stat_name = 'points' AND entity_id = ?",
        [str(STAR)],
    )
    miss = queries.flagged_misses(db, YESTERDAY, NOW)[0]
    assert (miss.player_id, miss.player, miss.team, miss.next_game_id) == (None, None, None, None)
