"""The queries of the Overrides and Edges pages on a full game day: every number is one the database holds,
each bet is set beside what the books post for it, and the live test counts from its own first day."""

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import duckdb
import pytest

from swish.db import visit
from swish.overrides import OverrideInput, save_override, withdraw_override
from swish.ui import queries
from tests.features.helpers import CELTICS, KNICKS, add_lineup_row
from tests.ui.game_day import (
    AFTERNOON_RUN,
    LATER,
    NEWS_RUN,
    NO_RUN,
    SCORED_THROUGH,
    SHADOW_RUN,
    STAR,
    STARTED,
    TONIGHT,
    at,
    game_day,
)
from tests.ui.helpers import DAY, NOW
from tests.ui.test_queries_readonly import reading


@pytest.fixture
def db(home: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    with reading(game_day(home)) as found:
        yield found


# Overrides.


def test_the_form_offers_the_games_still_to_come_and_the_players_of_now(
    db: duckdb.DuckDBPyConnection,
) -> None:
    choices = queries.scheduled_games_and_rosters(db, NOW)
    assert [(game.game_id, game.game) for game in choices.games] == [
        (TONIGHT, "BOS at NYK"), (LATER, "DEN at HOU"), (NO_RUN, "GSW at LAL"),
    ]  # fmt: skip
    # The one that has started isn't offered, and at its tip a game no longer is.
    assert STARTED not in {game.game_id for game in choices.games}
    later = queries.scheduled_games_and_rosters(db, at(19, 30))
    assert [game.game_id for game in later.games] == [LATER, NO_RUN]
    [star] = [one for one in choices.players if one.player_id == STAR]
    assert (star.player, star.team, star.team_id) == ("Jalen Brunson", "NYK", KNICKS)
    assert len(choices.players) == 21 and choices.teams[CELTICS] == "BOS"


def test_an_override_is_shown_with_what_both_runs_projected(home: Path) -> None:
    paths = game_day(home)
    with visit(paths) as db:
        # The made-up runs are the same games, so the shadow's are moved to tell the two apart.
        db.execute("UPDATE output.projections SET mean = mean + 7 WHERE run_id = ?", [SHADOW_RUN])
        recent, scored = queries.recent_overrides_and_shadow_deltas(db)
        stored = {
            (run_id, stat): mean
            for run_id, stat, mean in db.execute(
                "SELECT run_id, stat_name, mean FROM output.projections WHERE period = 'full_game' AND "
                "((entity_type = 'player' AND entity_id = ?) OR entity_type = 'game')",
                [str(STAR)],
            ).fetchall()
        }
    assert [(one.override_type, one.player, one.team, one.game) for one in recent] == [
        ("minutes_cap", "Jalen Brunson", None, "BOS at NYK"), ("note", None, "BOS", "BOS at NYK"),
    ]  # fmt: skip
    pair = recent[0].paired
    assert pair is not None and recent[1].paired is None and scored == 0
    # The news run has the cap too, and only a scored run has a shadow.
    assert (pair.with_overrides.run_id, pair.without.run_id) == (AFTERNOON_RUN, SHADOW_RUN)
    assert (pair.game, pair.cutoff_label, pair.cutoff_at) == ("BOS at NYK", "afternoon", at(17))
    for side in (pair.with_overrides, pair.without):
        for stat in ("minutes", "points", "margin", "total"):
            assert getattr(side, stat) == stored[side.run_id, stat]


def test_an_override_counts_as_scored_once_its_game_is_over_and_it_was_used(home: Path) -> None:
    paths = game_day(home)
    with visit(paths) as db:

        def scored() -> int:
            return queries.recent_overrides_and_shadow_deltas(db)[1]

        assert scored() == 0
        db.execute("UPDATE core.games SET status = 'final' WHERE game_id = ?", [TONIGHT])
        assert scored() == 1
        # The scoring leaves out a run whose inputs were out of date, and so does the count.
        stale = "UPDATE output.projection_runs SET stale_inputs = ? WHERE run_id = ?"
        db.execute(stale, ['{"features": "Late."}', AFTERNOON_RUN])
        assert scored() == 0
        db.execute(stale, [None, AFTERNOON_RUN])
        db.execute("UPDATE output.projection_runs SET checks_passed = FALSE WHERE run_id = ?", [SHADOW_RUN])
        assert scored() == 0


def test_an_override_the_lineups_had_overtaken_is_not_counted(home: Path) -> None:
    paths = game_day(home)
    with visit(paths) as db:
        db.execute(
            "UPDATE model.overrides SET override_type = 'availability', value = 0.5 WHERE player_id = ?",
            [STAR],
        )
        db.execute("UPDATE core.games SET status = 'final' WHERE game_id = ?", [TONIGHT])
        assert queries.recent_overrides_and_shadow_deltas(db)[1] == 1
    add_lineup_row(paths, at(16, 50), TONIGHT, KNICKS, STAR, "confirmed", starter=True)
    with visit(paths) as db:
        assert queries.recent_overrides_and_shadow_deltas(db)[1] == 0


def test_the_last_overrides_come_first_and_the_withdrawn_stay(home: Path) -> None:
    with visit(game_day(home)) as db:
        entry = OverrideInput("availability", "Seen", "own_read", player_id=STAR, game_id=TONIGHT, value=0)
        saved = save_override(db, entry, NOW).override
        withdraw_override(db, saved.override_id, NOW + timedelta(minutes=2))
        page = queries.overrides_page(db, NOW + timedelta(minutes=3), 3)
        assert len(queries.recent_overrides_and_shadow_deltas(db, limit=1)[0]) == 1
    assert page.recent[0].override_id == saved.override_id
    assert page.recent[0].withdrawn_at == NOW + timedelta(minutes=2)
    assert saved.override_id not in {one.override.override_id for one in page.in_force}
    assert {one.override_id for one in page.standing[TONIGHT]} == {
        one.override.override_id for one in page.in_force
    }


# Edges.


def test_the_bets_of_some_statuses_are_those_and_no_others(db: duckdb.DuckDBPyConnection) -> None:
    every = queries.edges_for_day(db, DAY)
    for statuses in (("flagged",), ("large_gap", "starters_unconfirmed"), ("no_edge",)):
        assert queries.edges_for_day(db, DAY, statuses=statuses) == [
            bet for bet in every if bet.status in statuses
        ]
    assert queries.edges_for_day(db, DAY, statuses=("market_moved",)) == []
    assert len({bet.key for bet in every}) == len(every)


def test_the_page_has_what_the_books_post_for_every_bet_it_lists(db: duckdb.DuckDBPyConnection) -> None:
    page = queries.edges_page(db, DAY, queries.NEWEST, (), None)
    assert len(page.bets) == 270 and {bet.market_key for bet in page.bets} >= {"spreads", "totals", "h2h"}
    assert set(page.posted) == {bet.key for bet in page.bets}
    assert list(page.statuses)[:2] == ["flagged", "no_edge"] and len(page.games) == 4
    # The books that can be bet at come first.
    assert [book.is_bettable for book in page.books] == sorted(
        (book.is_bettable for book in page.books), reverse=True
    )


def test_a_bets_quotes_are_every_book_of_that_snapshot_the_easiest_line_first(home: Path) -> None:
    paths = game_day(home)
    with visit(paths) as db:
        [bet] = [
            one for one in queries.edges_for_day(db, DAY)
            if one.run_id == NEWS_RUN and one.market_key == "player_points" and one.player_id == STAR
            and one.outcome == "over"
        ]  # fmt: skip
        assert bet.line is not None
        db.execute(
            "INSERT INTO market.odds BY NAME SELECT * REPLACE ('pinnacle' AS book_key, line + 1 AS line, "
            "2.2 AS price_decimal) FROM market.odds WHERE snapshot_id = ? AND player_id = ? AND "
            "market_key = 'player_points' AND book_key = 'fanatics'",
            [bet.snapshot_id, STAR],
        )
        asked = (bet.snapshot_id, bet.market_key, bet.player_id)
        over, under = (queries.snapshot_quotes_for_bet(db, *asked, side) for side in ("over", "under"))
        stored = db.execute(
            "SELECT count(*) FROM market.odds WHERE snapshot_id = ? AND market_key = ? AND player_id = ? AND "
            "outcome = 'over'",
            list(asked),
        ).fetchall()
        posted = queries.books_posting(db, DAY)[bet.key]
        alternate = queries.snapshot_quotes_for_bet(
            db, bet.snapshot_id, "player_points_alternate", STAR, "over", 19.5
        )
    assert [(len(over),)] == stored
    assert [quote.line for quote in over] == sorted(quote.line or 0 for quote in over)
    assert [quote.line for quote in under] == sorted((quote.line or 0 for quote in under), reverse=True)
    # The sharp book is shown and can't be bet at.
    assert (over[-1].book_key, over[-1].is_sharp, over[-1].is_bettable) == ("pinnacle", True, False)
    assert under[0].book_key == "pinnacle" and "pinnacle" not in {one.book_key for one in posted}
    same = [quote.price for quote in over if quote.line == over[0].line]
    assert same == sorted(same, reverse=True)
    assert {quote.line for quote in alternate} == {19.5} and len(alternate) == 3


def test_the_live_test_is_read_from_its_first_day_on(db: duckdb.DuckDBPyConnection) -> None:
    found = queries.edge_confirmation_progress(db, SCORED_THROUGH)
    assert found.props == queries.LiveTest(34, 4, 0.0124, -0.0041, 0.0287, 0.89, -0.031, 0.052)
    assert found.every is not None and found.every.bets == 36 and found.through == SCORED_THROUGH
    # Scores of the days before the rule there is now say nothing of it.
    before = queries.edge_confirmation_progress(db, SCORED_THROUGH + timedelta(days=1))
    assert before == queries.LiveTests(None, None, None)
