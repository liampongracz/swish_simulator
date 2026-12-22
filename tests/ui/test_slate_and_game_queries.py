"""The queries of the Slate and Game pages on a full game day: which run and which odds a page shows, and
that every number it is given is one the database holds, to the last digit."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest

from swish.db import run_queue, visit
from swish.simulator import files
from swish.ui import queries
from swish.ui.queries import ListingChange, PricedBet, SlateGame
from tests.features.helpers import add_injury_row
from tests.ui.game_day import (
    AFTERNOON_RUN,
    DOUBTFUL,
    FAILED_RUN,
    FINISHED,
    FINISHED_RUN,
    LATER,
    MORNING_RUN,
    NEWS_RUN,
    NO_RUN,
    OUT,
    SHADOW_RUN,
    STALE_RUN,
    STAR,
    STARTED,
    STARTED_RUN,
    TONIGHT,
    YESTERDAY,
    at,
    game_day,
)
from tests.ui.helpers import CELTICS, DAY, KNICKS
from tests.ui.test_queries_readonly import DAY_END, DAY_START, reading


@pytest.fixture
def db(home: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    with reading(game_day(home)) as found:
        yield found


def slate(db: duckdb.DuckDBPyConnection, run_mode: str = queries.NEWEST) -> dict[str, SlateGame]:
    return {game.game_id: game for game in queries.slate_games(db, DAY, run_mode)}


def one(db: duckdb.DuckDBPyConnection, statement: str, *values: Any) -> Any:
    [(value,)] = db.execute(statement, list(values)).fetchall()
    return value


# The Slate page.


def test_the_slate_shows_each_games_newest_run_that_passed_its_checks(db: duckdb.DuckDBPyConnection) -> None:
    games = slate(db)
    assert list(games) == [STARTED, TONIGHT, LATER, NO_RUN]
    assert {game_id: game.run_id for game_id, game in games.items()} == {
        STARTED: STARTED_RUN, TONIGHT: NEWS_RUN, LATER: STALE_RUN, NO_RUN: None,
    }  # fmt: skip
    later = games[LATER]
    assert later.failed_at == at(17, 3) and later.cutoff_label == "morning"
    assert list(later.stale_inputs) == ["features"]
    assert games[TONIGHT].failed_at is None and games[TONIGHT].stale_inputs == {}


@pytest.mark.parametrize(
    ("run_mode", "run_id"),
    [("morning", MORNING_RUN), ("afternoon", AFTERNOON_RUN), ("pre_tip", None)],
)
def test_the_switch_shows_the_run_of_one_scored_time_and_never_its_shadow(
    db: duckdb.DuckDBPyConnection, run_mode: str, run_id: str | None
) -> None:
    game = slate(db, run_mode)[TONIGHT]
    assert game.run_id == run_id
    # A game with no such run yet still has its market.
    assert game.market_spread is not None and (game.model_spread is None) is (run_id is None)


def test_the_switch_has_no_other_settings(db: duckdb.DuckDBPyConnection) -> None:
    with pytest.raises(ValueError, match="no noon run"):
        queries.slate_games(db, DAY, "noon")


def test_the_slates_numbers_are_the_stored_ones(db: duckdb.DuckDBPyConnection) -> None:
    stored = (
        "SELECT mean FROM output.projections WHERE run_id = ? AND period = 'full_game' AND entity_type = ? "
        "AND entity_id = ? AND stat_name = ?"
    )
    for run_mode, run_id in ((queries.NEWEST, NEWS_RUN), ("morning", MORNING_RUN)):
        game = slate(db, run_mode)[TONIGHT]
        assert game.model_spread == one(db, stored, run_id, "game", TONIGHT, "fair_spread")
        assert game.model_total == one(db, stored, run_id, "game", TONIGHT, "fair_total")
        assert game.model_win == one(db, stored, run_id, "team", str(KNICKS), "win")
        # The odds the run was last priced against, which for the morning's run are the morning's.
        snapshot = one(
            db,
            "SELECT max(snapshot_id) FROM output.market_edges WHERE run_id = ? AND market_key = 'spreads'",
            run_id,
        )
        read = "SELECT {} FROM market.consensus WHERE snapshot_id = ? AND market_key = ? AND outcome = ?"
        assert game.market_spread == one(db, read.format("line"), snapshot, "spreads", "home")
        assert game.market_total == one(db, read.format("line"), snapshot, "totals", "over")
        assert game.market_win == one(db, read.format("market_prob"), snapshot, "h2h", "home")
    assert slate(db)[TONIGHT].market_spread != slate(db, "morning")[TONIGHT].market_spread


def test_the_flags_counted_are_those_of_the_newest_odds_a_flag_can_stand_on(
    db: duckdb.DuckDBPyConnection,
) -> None:
    found = queries.edges_for_day(db, DAY, statuses=["flagged"])
    games = slate(db)
    for game_id in (TONIGHT, LATER):
        bets = [bet for bet in found if bet.game_id == game_id]
        assert len(bets) == games[game_id].flagged > 0
        assert max(bet.blend_ev or 0 for bet in bets) == games[game_id].best_ev
    assert games[STARTED].flagged == 0 and games[STARTED].best_ev is None
    assert [bet.blend_ev for bet in found] == sorted((bet.blend_ev for bet in found), reverse=True)  # type: ignore[type-var]


def test_each_bets_best_price_is_among_what_the_books_post(db: duckdb.DuckDBPyConnection) -> None:
    """By the same line and price, which is how a page finds the best price at one of the user's books."""
    found, posted = queries.edges_for_day(db, DAY), queries.books_posting(db, DAY)
    assert set(posted) == {bet.key for bet in found} and len(posted) == len(found)
    for bet in found:
        assert (bet.book_key, bet.best_line, bet.best_price) in [
            (one.book_key, one.line, one.price) for one in posted[bet.key]
        ]
        # An alternate line is a market of its own.
        assert not bet.is_alternate or {one.line for one in posted[bet.key]} == {bet.line}
    flagged = queries.books_posting(db, DAY, statuses=["flagged"])
    assert flagged == {bet.key: posted[bet.key] for bet in found if bet.status == "flagged"}


def test_a_close_priced_for_scoring_does_not_take_the_flags_away(home: Path) -> None:
    """Once a game has started its run is priced against the close too, and every row of that is for
    scoring alone. The page goes on showing the odds a bet could have been made at."""
    paths = game_day(home)
    with visit(paths) as db:
        before = queries.edges_for_day(db, DAY, statuses=["flagged"])
        [(props,)] = db.execute(
            "SELECT max(snapshot_id) FROM market.odds_snapshots WHERE game_id = ? AND market_set = 'props'",
            [TONIGHT],
        ).fetchall()
        db.execute(
            "INSERT INTO market.odds_snapshots BY NAME SELECT * REPLACE (900 AS snapshot_id, "
            "snapshot_at + INTERVAL 1 HOUR AS snapshot_at, 'closing' AS snapshot_label) "
            "FROM market.odds_snapshots WHERE snapshot_id = ?",
            [props],
        )
        db.execute(
            "INSERT INTO output.market_edges BY NAME SELECT * REPLACE (900 AS snapshot_id, "
            "'scoring_only' AS status) FROM output.market_edges WHERE run_id = ? AND snapshot_id = ?",
            [NEWS_RUN, props],
        )
        assert queries.edges_for_day(db, DAY, statuses=["flagged"]) == before
        box = queries.game_player_box_score(db, NEWS_RUN)
    assert {bet.snapshot_id for line in box for found in line.bets.values() for bet in found} == {props}


def test_every_bet_is_its_stored_row(db: duckdb.DuckDBPyConnection) -> None:
    columns = (
        "line", "model_prob", "market_prob", "edge", "blend_prob", "best_line", "best_price_decimal",
        "best_model_prob", "best_blend_prob", "prob_se", "ev", "blend_ev", "is_off_market", "status",
    )  # fmt: skip
    found = queries.edges_for_day(db, DAY)
    # 90 sides in the newest odds of each of the three games with a run.
    assert len(found) == 3 * 90
    for bet in found:
        shown = (
            bet.line, bet.model_prob, bet.market_prob, bet.edge, bet.blend_prob, bet.best_line,
            bet.best_price, bet.best_model_prob, bet.best_blend_prob, bet.prob_se, bet.ev, bet.blend_ev,
            bet.is_off_market, bet.status,
        )  # fmt: skip
        assert [shown] == db.execute(
            f"SELECT {', '.join(columns)} FROM output.market_edges WHERE run_id = ? AND snapshot_id = ? AND "
            "market_key = ? AND player_id IS NOT DISTINCT FROM ? AND outcome = ? "
            "AND line IS NOT DISTINCT FROM ?",
            [bet.run_id, bet.snapshot_id, bet.market_key, bet.player_id, bet.outcome, bet.line],
        ).fetchall()


def test_the_news_column_counts_what_was_said_before_the_tip(home: Path) -> None:
    paths = game_day(home)
    with reading(paths) as db:
        game = slate(db)[TONIGHT]
        assert (game.players_out, game.players_doubtful, game.players_questionable) == (1, 1, 1)
        assert game.overrides_in_force == 2 and game.starters_confirmed and game.referees_posted
        other = slate(db)[LATER]
    assert not other.starters_confirmed and not other.referees_posted and other.players_out == 0
    with visit(paths) as writable:
        # Four starters aren't a five, and a lineup posted after the tip is no news of it.
        writable.execute(
            "UPDATE pregame.lineups SET is_starter = FALSE WHERE game_id = ? AND player_id = ?",
            [TONIGHT, STAR],
        )
        assert not slate(writable)[TONIGHT].starters_confirmed
        writable.execute("UPDATE pregame.lineups SET is_starter = TRUE, known_at = ?", [at(19, 45)])
        assert not slate(writable)[TONIGHT].starters_confirmed


def test_a_past_day_has_its_result_beside_its_projection(db: duckdb.DuckDBPyConnection) -> None:
    [game] = queries.slate_games(db, YESTERDAY)
    assert (game.game_id, game.game, game.status) == (FINISHED, "NYK at BOS", "final")
    assert (game.away_score, game.home_score) == (104, 113)
    assert game.run_id == FINISHED_RUN and game.model_spread is not None


def test_the_status_line_has_the_newest_odds_and_report_of_the_days_games(
    db: duckdb.DuckDBPyConnection,
) -> None:
    status = queries.slate_status_line(db, DAY)
    assert status.games == 4 and status.injury_report_at == at(18)
    assert status.odds_at == at(18, 30) + timedelta(seconds=30)


def test_the_changes_say_what_asked_for_each_run_and_whom_the_report_changed(
    db: duckdb.DuckDBPyConnection,
) -> None:
    changes = queries.todays_changes(db, DAY_START, DAY_END)
    assert [(one.request.kind, one.request.reason, one.request.status) for one in changes] == [
        ("news", "manual", "skipped"),
        ("news", "injury_report", "done"),
        ("afternoon", None, "done"),
        ("morning", None, "done"),
    ]
    assert changes[1].listings == (
        ListingChange("Josh Hart", "probable", None),
        ListingChange("Sam Hauser", "questionable", "doubtful"),
    )
    assert all(one.listings == () for one in changes if one.request.reason != "injury_report")


def test_the_days_first_report_changed_nobody(home: Path) -> None:
    """Everyone on it is new, and a list of all of them says nothing."""
    paths = game_day(home)
    with visit(paths) as db:
        run_queue.enqueue_news(db, TONIGHT, run_queue.INJURY_REPORT, at(16, 31))
        [change] = [
            one
            for one in queries.todays_changes(db, DAY_START, DAY_END)
            if one.request.requested_at == at(16, 31)
        ]
    assert change.listings == ()


# The Game page.


def test_a_games_runs_come_newest_first_and_the_picker_leaves_out_the_shadow(
    db: duckdb.DuckDBPyConnection,
) -> None:
    found = queries.game_header_and_runs(db, TONIGHT)
    assert found is not None
    header, made = found
    assert [(run.run_id, run.reason) for run in made] == [
        (NEWS_RUN, "injury_report"), (SHADOW_RUN, None), (AFTERNOON_RUN, None), (MORNING_RUN, None),
    ]  # fmt: skip
    assert [run.run_id for run in made if run.is_pickable] == [NEWS_RUN, AFTERNOON_RUN, MORNING_RUN]
    news = made[0]
    assert (
        news.checks == {"scoring": 0, "overtime_ties": 0} and news.model_versions["stage_2"] == "stage_2_w47"
    )
    assert len(news.override_ids) == 1 and made[1].override_ids == () and made[1].base_run_id == AFTERNOON_RUN
    assert news.sims_path is not None and made[3].sims_path is None
    assert header.game == "BOS at NYK" and header.home_name == "New York Knicks"
    assert header.referees == ("Scott Foster", "Ed Malloy", "Zach Zarba")
    assert header.home_is_back_to_back and header.away_is_back_to_back
    assert header.last_request is not None and header.last_request.status == "skipped"


def test_the_page_shows_the_newest_run_that_passed_unless_another_is_named(
    db: duckdb.DuckDBPyConnection,
) -> None:
    def shown(game_id: str, run_id: str | None = None) -> str | None:
        view = queries.game_view(db, game_id, run_id)
        assert view is not None
        return None if view.run is None else view.run.run_id

    assert shown(TONIGHT) == NEWS_RUN and shown(TONIGHT, AFTERNOON_RUN) == AFTERNOON_RUN
    # The address can name a shadow run or a failed one, and one that isn't there gives the newest.
    assert shown(TONIGHT, SHADOW_RUN) == SHADOW_RUN and shown(LATER, FAILED_RUN) == FAILED_RUN
    assert shown(TONIGHT, "gone") == NEWS_RUN and shown(LATER) == STALE_RUN and shown(NO_RUN) is None
    assert queries.game_view(db, "0022509999") is None


def test_the_page_opens_on_the_days_first_game_still_to_be_played(home: Path) -> None:
    paths = game_day(home)
    with visit(paths) as db:

        def opened(day: Any, game_id: str | None = None) -> str | None:
            view = queries.game_page(db, day, game_id, None).view
            return None if view is None else view.header.game_id

        assert opened(DAY) == STARTED and opened(DAY, TONIGHT) == TONIGHT
        db.execute("UPDATE core.games SET status = 'in_progress' WHERE game_id = ?", [STARTED])
        assert opened(DAY) == TONIGHT
        # A day that is over opens on its first game, and a game of another day can be named.
        assert opened(YESTERDAY) == FINISHED and opened(DAY, FINISHED) == FINISHED
        assert opened(DAY + timedelta(days=1)) is None


def test_the_box_scores_numbers_are_the_stored_ones(db: duckdb.DuckDBPyConnection) -> None:
    lines = queries.game_player_box_score(db, NEWS_RUN)
    assert len(lines) == 20 and {line.team_id for line in lines} == {KNICKS, CELTICS}
    assert [line.stats["minutes"].mean for line in lines] == sorted(
        (line.stats["minutes"].mean for line in lines), reverse=True
    )
    seen = 0
    for line in lines:
        for stat, summary in line.stats.items():
            stored = db.execute(
                "SELECT mean, sd, p10, p25, p50, p75, p90, is_bimodal, p_plays FROM output.projections "
                "WHERE run_id = ? AND entity_type = 'player' AND entity_id = ? AND stat_name = ? AND "
                "period = 'full_game'",
                [NEWS_RUN, str(line.player_id), stat],
            ).fetchall()
            assert stored == [
                (
                    summary.mean, summary.sd, summary.p10, summary.p25, summary.p50, summary.p75, summary.p90,
                    summary.is_bimodal, line.p_plays,
                )
            ]  # fmt: skip
            seen += 1
    [(stored_rows,)] = db.execute(
        "SELECT count(*) FROM output.projections WHERE run_id = ? AND entity_type = 'player'", [NEWS_RUN]
    ).fetchall()
    assert seen == stored_rows


def test_a_players_bets_are_under_their_statistic_the_markets_own_line_first(
    db: duckdb.DuckDBPyConnection,
) -> None:
    [star] = [line for line in queries.game_player_box_score(db, NEWS_RUN) if line.player_id == STAR]
    points = star.bets["points"]
    assert [(bet.collect_group, bet.outcome) for bet in points[:2]] == [
        ("props_standard", "over"), ("props_standard", "under"),
    ]  # fmt: skip
    assert [(bet.line, bet.outcome) for bet in points[2:]] == [
        (line, side) for line in (14.5, 19.5, 24.5) for side in ("over", "under")
    ]
    assert set(star.bets) == {"points", "rebounds", "points_rebounds_assists"}


def test_the_game_markets_are_the_spread_the_total_and_the_winner_in_that_order(
    db: duckdb.DuckDBPyConnection,
) -> None:
    markets = queries.game_markets(db, NEWS_RUN)
    assert [(bet.market_key, bet.outcome) for bet in markets.bets] == [
        ("spreads", "home"), ("spreads", "away"), ("totals", "over"), ("totals", "under"), ("h2h", "home"),
        ("h2h", "away"),
    ]  # fmt: skip
    assert markets.win[KNICKS] + markets.win[CELTICS] == pytest.approx(1)
    assert {"margin", "total", "fair_spread", "fair_total"} <= set(markets.projected)


def test_the_odds_come_in_the_order_they_were_read(db: duckdb.DuckDBPyConnection) -> None:
    points = queries.game_odds_timeline(db, TONIGHT)
    assert {one.market_key for one in points} == {"spreads", "totals", "h2h"}
    spreads = [one for one in points if one.market_key == "spreads"]
    assert len(spreads) == 6 and [one.snapshot_at for one in spreads] == sorted(
        one.snapshot_at for one in spreads
    )
    assert spreads[0].snapshot_at == at(10) + timedelta(seconds=30)


def test_the_availability_is_what_was_known_at_the_cutoff(db: duckdb.DuckDBPyConnection) -> None:
    now = queries.game_availability(db, TONIGHT, None, NEWS_RUN)
    assert now.as_of == at(19, 30) - timedelta(microseconds=1) and now.injury_report_at == at(18)
    by_name = {player.player: player for player in now.players}
    assert len(by_name) == 22
    hauser, tatum = by_name["Sam Hauser"], by_name["Jayson Tatum"]
    assert (hauser.status, hauser.lineup, hauser.is_starter) == ("doubtful", "confirmed", True)
    assert hauser.player_id == DOUBTFUL and hauser.p_plays is not None and hauser.minutes is not None
    assert (tatum.player_id, tatum.status, tatum.p_plays) == (OUT, "out", None)
    # A name on the report with no player yet is here under the name, first name first.
    assert by_name["New Somebody"].player_id is None and by_name["New Somebody"].team_id == KNICKS
    assert {one.override_type for one in now.overrides} == {"minutes_cap", "note"}

    then = queries.game_availability(db, TONIGHT, at(16, 40), None)
    assert {player.player: player.status for player in then.players if player.status} == {
        "Sam Hauser": "questionable", "Jayson Tatum": "out", "Josh Hart": "probable",
        "New Somebody": "questionable",
    }  # fmt: skip
    # Neither the lineups nor the minutes cap were there yet.
    assert all(player.lineup is None for player in then.players)
    assert [one.override_type for one in then.overrides] == ["note"]
    assert queries.game_availability(db, NO_RUN).not_submitted == (1610612747,)


def test_an_old_run_is_shown_with_the_news_of_its_cutoff(db: duckdb.DuckDBPyConnection) -> None:
    newest, old = queries.game_view(db, TONIGHT), queries.game_view(db, TONIGHT, AFTERNOON_RUN)
    assert newest is not None and old is not None
    assert old.availability.as_of == at(17) and old.availability.injury_report_at == at(16, 30)
    assert newest.availability.as_of > at(19)


def test_a_player_signed_after_the_cutoff_is_shown_with_no_team(home: Path) -> None:
    paths = game_day(home)
    with visit(paths) as db:
        db.execute("UPDATE ref.rosters SET known_at = ? WHERE player_id = ?", [at(18, 30), STAR])
        [star] = [line for line in queries.game_player_box_score(db, NEWS_RUN) if line.player_id == STAR]
    assert star.team_id is None and star.player == "Jalen Brunson"


def test_the_report_is_the_newest_that_lists_any_game_of_the_day(home: Path) -> None:
    """A game nobody is hurt for is in no row of the report, and it is still that report's word."""
    paths = game_day(home)
    add_injury_row(paths, at(18, 15), LATER, 1610612743, "Jokic, Nikola", "available")
    with reading(paths) as db:
        news = queries.game_availability(db, TONIGHT)
    assert news.injury_report_at == at(18, 15)
    assert all(player.status is None for player in news.players)


def test_a_bet_is_made_of_plain_values_that_can_be_kept() -> None:
    """The answers are kept by Streamlit, which pickles them."""
    import pickle

    bet = PricedBet(
        "r", "g", "A at B", "B", "A", None, 1, at(18), "h2h", "game", "margin", "game_lines", "Moneyline",
        None, None, "home", None, 0.5, 0.5, 0.0, None, None, None, None, None, None, None, None, None, None,
        False, "no_edge", 4,
    )  # fmt: skip
    assert pickle.loads(pickle.dumps(bet)) == replace(bet)


def test_a_runs_folder_is_stored_below_the_data_folder(home: Path) -> None:
    paths = game_day(home)
    with reading(paths) as db:
        found = queries.game_header_and_runs(db, TONIGHT)
    assert found is not None and found[1][0].sims_path is not None
    assert files.read_record(paths.data / found[1][0].sims_path).run_id == NEWS_RUN
