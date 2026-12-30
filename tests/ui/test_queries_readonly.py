"""The query module: every query runs on a connection that can only read, on a database with nothing in
it and on one with something of everything."""

import inspect
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest

from swish.common import Paths
from swish.db.connection import config
from swish.ui import queries
from swish.ui.format import eastern_day
from tests.helpers import seeded_database
from tests.ui import game_day
from tests.ui.helpers import DAY, LAST_NIGHT, LATER_TONIGHT, NOW, TONIGHT, ago, busy_evening, summary

DAY_START, DAY_END = eastern_day(DAY)
# Every query of the Health page, of the pages of a game day, and of those of the days before it, with
# arguments to call it by.
OF_HEALTH: dict[Callable[..., Any], tuple[Any, ...]] = {
    queries.health_checks: (DAY,),
    queries.open_alerts: (),
    queries.todays_job_runs: (DAY_START, DAY_END),
    queries.run_queue_status: (DAY_START, DAY_END),
    queries.held_games: (),
    queries.unmatched_names: (),
    queries.pulls_summary: (DAY_START, DAY_END),
    queries.health_page: (DAY, DAY_START, DAY_END),
}
OF_A_GAME_DAY: dict[Callable[..., Any], tuple[Any, ...]] = {
    queries.games_on: (DAY,),
    queries.slate_games: (DAY,),
    queries.slate_status_line: (DAY,),
    queries.edges_for_day: (DAY,),
    queries.todays_changes: (DAY_START, DAY_END),
    queries.slate_page: (DAY, queries.NEWEST, DAY_START, DAY_END),
    queries.game_header_and_runs: (game_day.TONIGHT,),
    queries.game_markets: (game_day.NEWS_RUN,),
    queries.game_odds_timeline: (game_day.TONIGHT,),
    queries.game_availability: (game_day.TONIGHT,),
    queries.game_player_box_score: (game_day.NEWS_RUN,),
    queries.game_view: (game_day.TONIGHT,),
    queries.game_page: (DAY, game_day.TONIGHT, None),
    queries.overrides_in_force_view: (NOW,),
    queries.scheduled_games_and_rosters: (NOW,),
    queries.recent_overrides_and_shadow_deltas: (),
    queries.overrides_page: (NOW, 3),
    queries.books_posting: (DAY,),
    queries.snapshot_quotes_for_bet: (1, "spreads", None, "home"),
    queries.bettable_books: (),
    queries.edge_confirmation_progress: (None,),
    queries.edges_page: (DAY, queries.NEWEST, (queries.FLAGGED,), None),
}
OF_THE_DAYS_BEFORE: dict[Callable[..., Any], tuple[Any, ...]] = {
    queries.override_scores: (),
    queries.repeated_overrides: (3,),
    queries.recorded_backtests: (),
    queries.backtest_scores: (queries.LIVE,),
    queries.live_days: (None,),
    queries.performance_page: (queries.LIVE, None),
    queries.audited_day: (game_day.YESTERDAY,),
    queries.flagged_misses: (game_day.YESTERDAY, NOW),
}
OF_A_WHAT_IF: dict[Callable[..., Any], tuple[Any, ...]] = {
    queries.what_ifs_of: (game_day.TONIGHT,),
    queries.what_if_standing: (5,),
    queries.what_if_comparison: ("what-if-5", game_day.NEWS_RUN),
}
A_LEG = queries.LegKey(game_day.TONIGHT, "h2h", None, "home", None)
OF_A_PARLAY: dict[Callable[..., Any], tuple[Any, ...]] = {
    queries.parlay_games: (DAY,),
    queries.priced_sides: (game_day.NEWS_RUN,),
    queries.parlay_legs: (DAY, (A_LEG,)),
    queries.parlay_page: (DAY, NOW, game_day.TONIGHT, (A_LEG,)),
}
QUERIES = {**OF_HEALTH, **OF_A_GAME_DAY, **OF_THE_DAYS_BEFORE, **OF_A_WHAT_IF, **OF_A_PARLAY}


@contextmanager
def reading(paths: Paths) -> Iterator[duckdb.DuckDBPyConnection]:
    with duckdb.connect(str(paths.database_file), read_only=True, config=config()) as db:
        yield db


def test_every_query_of_the_module_is_tried_here() -> None:
    public = {
        found
        for name, found in inspect.getmembers(queries, inspect.isfunction)
        if found.__module__ == queries.__name__ and not name.startswith("_")
    }
    assert public == set(QUERIES)


@pytest.mark.parametrize("query", QUERIES, ids=lambda query: query.__name__)
def test_a_query_reads_and_never_writes(home: Path, query: Callable[..., Any]) -> None:
    if query in OF_THE_DAYS_BEFORE:
        filled = game_day.past_days(home)
    else:
        filled = busy_evening(home) if query in OF_HEALTH else game_day.game_day(home)
    if query in OF_A_WHAT_IF:
        assert game_day.answer(filled, game_day.try_out(filled)).run_id == "what-if-5"
    with reading(filled) as db:
        found = query(db, *QUERIES[query])
    assert found


@pytest.mark.parametrize("query", QUERIES, ids=lambda query: query.__name__)
def test_a_query_of_a_database_with_nothing_in_it_finds_nothing(
    home: Path, query: Callable[..., Any]
) -> None:
    with reading(seeded_database(home)) as db:
        found = query(db, *QUERIES[query])
    # The books come with the migrations.
    if isinstance(found, list) and query is not queries.bettable_books:
        assert found == []


@pytest.fixture
def page(home: Path) -> queries.HealthPage:
    with reading(busy_evening(home)) as db:
        return queries.health_page(db, DAY, DAY_START, DAY_END)


def test_the_health_summary_is_the_days_or_the_newest_before_it(home: Path) -> None:
    paths = seeded_database(home)
    from swish.scheduler.health import Item

    summary(paths, Item("disk", "ok", {"free_gb": 250}), at=ago(3 * 24 * 60))
    summary(paths, Item("disk", "ok", {}), Item("pulls", "fail", {}, "No pull was made."), at=ago(24 * 60))
    with reading(paths) as db:
        # The morning chain hasn't run today, so yesterday's is shown, and what failed comes first.
        found = queries.health_checks(db, DAY)
        older = queries.health_checks(db, DAY - timedelta(days=2))
        assert queries.health_checks(db, DAY - timedelta(days=9)) == []
    assert [(one.check_date, one.item, one.status) for one in found] == [
        (DAY - timedelta(days=1), "pulls", "fail"),
        (DAY - timedelta(days=1), "disk", "ok"),
    ]
    assert [(one.item, one.value) for one in older] == [("disk", {"free_gb": 250})]


def test_the_open_alerts_have_their_level_and_what_to_do(page: queries.HealthPage) -> None:
    [alert] = page.alerts
    assert (alert.level, alert.message) == ("morning", "The backup is 3 days old. Plug in the drive.")
    assert alert.opened_at == ago(700) and alert.sent_at is None


def test_the_jobs_are_those_that_started_on_the_day_newest_first(page: queries.HealthPage) -> None:
    assert [(run.job_name, run.status) for run in page.jobs] == [
        ("run_projections", "running"),
        ("price_odds", "success"),
        ("price_odds", "success"),
        ("archive_audit", "failed"),
    ]
    assert page.jobs[0].finished_at is None and page.jobs[1].message == "6 runs priced"


def test_the_run_queue_has_what_waits_first_and_then_how_the_days_requests_ended(
    page: queries.HealthPage,
) -> None:
    assert [(one.game_id, one.game, one.kind, one.reason, one.status) for one in page.queue] == [
        (TONIGHT, "BOS at NYK", "news", "injury_report", "waiting"),
        (TONIGHT, "BOS at NYK", "news", "lineups", "replaced"),
        (LATER_TONIGHT, "BOS at NYK", "news", "manual", "failed"),
        (LATER_TONIGHT, "BOS at NYK", "afternoon", None, "done"),
    ]


def test_yesterdays_requests_are_left_out_unless_they_still_wait(home: Path) -> None:
    paths = busy_evening(home)
    tomorrow = eastern_day(DAY + timedelta(days=1))
    with reading(paths) as db:
        found = queries.run_queue_status(db, *tomorrow)
    assert [(one.game_id, one.status) for one in found] == [(TONIGHT, "waiting")]


def test_a_held_game_is_shown_by_its_newest_load_with_the_checks_that_failed(
    page: queries.HealthPage,
) -> None:
    [game] = page.held
    assert (game.game_id, game.game, game.step) == (LAST_NIGHT, "DEN at HOU", "box_score_test")
    assert game.failed_checks == (("team_points", {"HOU": {"events": 108, "box": 110}}),)


def test_a_game_let_through_by_a_later_load_is_no_longer_held(home: Path) -> None:
    from swish.db import visit

    paths = busy_evening(home)
    with visit(paths) as db:
        db.execute(
            """
            INSERT INTO ops.game_loads BY NAME
            SELECT * REPLACE (3 AS load_id, 'full' AS status, NULL AS held_at_step) FROM ops.game_loads
            WHERE load_id = 2
            """
        )
    with reading(paths) as db:
        assert queries.held_games(db) == []


def test_the_names_to_match_leave_out_the_matched_and_the_shared(page: queries.HealthPage) -> None:
    assert [(one.source, one.printed, one.name, one.suggested_name) for one in page.names] == [
        ("nba_injury", "Claxton, Nicolas", "Nicolas Claxton", "Nic Claxton"),
        ("odds_api", "Nicolas Claxton", "Nicolas Claxton", "Nic Claxton"),
        ("odds_api", "Somebody, Jr.", "Somebody, Jr.", None),
    ]
    assert page.names[0].suggested_id == 1629651


def test_the_pulls_are_counted_by_source_and_how_they_ended(page: queries.HealthPage) -> None:
    assert [(one.source, one.status, one.pulls, one.credits_used, one.last_error) for one in page.pulls] == [
        ("nba_injury", "unchanged", 1, 0, None),
        ("odds_api", "done", 2, 12, None),
        ("odds_api", "failed", 1, 0, "The host answered 503."),
    ]
