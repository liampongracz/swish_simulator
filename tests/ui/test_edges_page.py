"""The Edges page, run as the browser would run it, and the test every edge is unconfirmed until. The
filters must leave out no bet they should show, since a bet that is hidden can't be missed by anyone."""

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from swish.backtest import bets_report
from swish.backtest.bets_report import confirmed
from swish.common import Paths
from swish.db import visit
from swish.ui import bets, confirmation, data, format, queries
from swish.ui.queries import BookQuote, LiveTest, LiveTests, PricedBet
from swish.ui.views import edges
from tests.helpers import seeded_database
from tests.ui.game_day import LATER, NEWS_RUN, SCORED_THROUGH, STAR, STARTED, TONIGHT, YESTERDAY, at, game_day
from tests.ui.helpers import DAY, NOW, beat, open_app, rows, shown, words
from tests.ui.test_data import busy

MINE = ("draftkings", "fanduel")
LIVE = LiveTest(34, 4, 0.0124, -0.0041, 0.0287, 0.89, -0.031, 0.052)


def stored(paths: Paths, *statuses: str) -> tuple[list[PricedBet], queries.Posted]:
    """The day's bets with some statuses, and what each book posts for them."""
    with visit(paths) as db:
        return queries.edges_for_day(db, DAY, statuses=statuses), queries.books_posting(db, DAY)


def table(app: AppTest) -> list[dict[str, Any]]:
    found = [one for one in app.dataframe if "Status" in one.value.columns]
    return [] if not found else rows(app.dataframe, "Status")


def names(found: list[PricedBet]) -> list[tuple[str, str]]:
    return [(bet.game, bets.name(bet)) for bet in found]


def listed(app: AppTest) -> list[tuple[str, str]]:
    return [(row["Game"], row["Bet"]) for row in table(app)]


def every_book(app: AppTest) -> AppTest:
    app.segmented_control(key="edge_mode").set_value(edges._ALL)
    return shown(app)


def live_scores(paths: Paths, **change: Any) -> None:
    """Change what the morning's scoring of the live bets found, each measure and how many bets it is of."""
    with visit(paths) as db:
        for metric, value in change.items():
            if metric == "bets":
                db.execute("UPDATE output.backtest_scores SET n = ?", [value])
            else:
                db.execute("UPDATE output.backtest_scores SET value = ? WHERE metric = ?", [value, metric])


# The list.


def test_a_day_with_no_games_says_so(home: Path) -> None:
    beat(seeded_database(home), NOW)
    app = shown(open_app("edges"))
    assert words(app.title) == ["Edges"] and words(app.info) == ["No games are on the schedule."]
    # The books come from the reference tables, which are there from the first day.
    assert table(app) == [] and app.multiselect(key="books").value == list(MINE)


def test_the_page_opens_on_exactly_what_is_flagged_at_my_books(home: Path) -> None:
    flagged, posted = stored(game_day(home), "flagged")
    app = shown(open_app("edges"))
    assert app.multiselect(key="edge_statuses").value == ["flagged"]
    assert app.multiselect(key="books").value == list(MINE)
    mine = [
        bet for bet in flagged
        if {(one.line, one.price) for one in posted[bet.key] if one.book_key in MINE}
        & {(bet.best_line, bet.best_price)}
    ]  # fmt: skip
    assert 0 < len(mine) < len(flagged) and listed(app) == names(mine)
    # With every book it is every flag there is, and none that isn't.
    app = every_book(app)
    assert listed(app) == names(flagged)
    assert {row["Status"] for row in table(app)} == {"Flagged, unconfirmed"}
    assert f"{len(flagged)} bets, the most valuable first." in " ".join(words(app.caption))


def test_the_numbers_are_the_stored_ones_and_the_most_valuable_is_first(home: Path) -> None:
    flagged, _ = stored(game_day(home), "flagged")
    found = table(every_book(shown(open_app("edges"))))
    columns = {
        "Model": "model_prob", "Market": "market_prob", "Edge": "edge", "Blend": "best_blend_prob",
        "Value": "blend_ev", "By model": "ev",
    }  # fmt: skip
    for row, bet in zip(found, flagged, strict=True):
        assert [row[column] for column in columns] == [getattr(bet, name) for name in columns.values()]
        assert format.american(bet.best_price) in row["Best price"]
    values = [row["Value"] for row in found]
    assert values == sorted(values, reverse=True) and "At my books" not in found[0]


@pytest.mark.parametrize("status", list(bets.STATUS))
def test_every_judgment_can_be_asked_for_and_is_said_in_words(home: Path, status: str) -> None:
    paths = game_day(home)
    with visit(paths) as db:
        db.execute(
            "UPDATE output.market_edges SET status = ? WHERE run_id = ? AND market_key = 'spreads'",
            [status, NEWS_RUN],
        )
    found, _ = stored(paths, status)
    app = shown(open_app("edges"))
    app.multiselect(key="edge_statuses").set_value([status])
    app = every_book(app)
    assert len(found) >= 2 and listed(app) == names(found)
    label = bets.STATUS[status]
    assert {row["Status"] for row in table(app)} == {"Flagged, unconfirmed" if status == "flagged" else label}


def test_no_status_is_every_status(home: Path) -> None:
    every, _ = stored(game_day(home))
    app = shown(open_app("edges"))
    app.multiselect(key="edge_statuses").set_value([])
    assert listed(every_book(app)) == names(every)


def test_the_button_shows_what_was_held_back_and_the_flagged_again(home: Path) -> None:
    game_day(home)
    app = shown(open_app("edges"))
    app.button(key="show_held_back").click()
    app = shown(app)
    assert app.multiselect(key="edge_statuses").value == list(edges.HELD_BACK)
    assert app.button(key="show_held_back").label == "Show flagged"
    app.button(key="show_held_back").click()
    assert shown(app).multiselect(key="edge_statuses").value == ["flagged"]


# My books.


def test_my_books_are_in_the_address_and_change_the_list(home: Path) -> None:
    paths = game_day(home)
    flagged, posted = stored(paths, "flagged")
    app = shown(open_app("edges", books="FanDuel"))
    assert app.multiselect(key="books").value == ["fanduel"]
    assert listed(app) == names(bets.best_at(flagged, posted, ["fanduel"]))
    app.multiselect(key="books").set_value(["betmgm"])
    assert listed(shown(app)) == names(bets.best_at(flagged, posted, ["betmgm"]))
    # None at all is every bettable book.
    app.multiselect(key="books").set_value([])
    assert listed(shown(app)) == names(flagged)


def test_the_books_of_the_settings_file_are_where_the_page_starts(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_day(home)
    # One that isn't offered is left out, and a sharp book never is.
    monkeypatch.setattr("swish.ui.bets.my_books", lambda settings: ("fanduel", "nowhere", "pinnacle"))
    app = shown(open_app("edges"))
    assert app.multiselect(key="books").value == ["fanduel"]
    assert "Pinnacle" not in app.multiselect(key="books").options


def test_a_best_price_two_books_post_is_shown_at_mine(home: Path) -> None:
    paths = game_day(home)
    flagged, _ = stored(paths, "flagged")
    bet = next(one for one in flagged if one.game_id == TONIGHT and one.market_key == "player_rebounds")
    with visit(paths) as db:
        db.execute(
            "UPDATE market.odds SET line = ?, price_decimal = ? WHERE snapshot_id = ? AND market_key = ? AND "
            "player_id = ? AND outcome = ? AND book_key = 'fanatics'",
            [bet.best_line, bet.best_price, bet.snapshot_id, bet.market_key, bet.player_id, bet.outcome],
        )
    assert bet.book_key != "fanatics"
    [row] = [row for row in table(shown(open_app("edges", books="Fanatics"))) if row["Bet"] == bets.name(bet)]
    assert row["Best price"].startswith("Fanatics ")


def test_a_bet_my_books_only_post_is_listed_with_their_price(home: Path) -> None:
    flagged, posted = stored(game_day(home), "flagged")
    app = shown(open_app("edges"))
    app.segmented_control(key="edge_mode").set_value(edges._POSTED)
    app = shown(app)
    found = {(bet.game, bets.name(bet)): bet for bet in flagged}
    assert set(listed(app)) == {
        key for key, bet in found.items() if {one.book_key for one in posted[bet.key]} & set(MINE)
    }
    for row in table(app):
        bet = found[row["Game"], row["Bet"]]
        theirs = [one for one in posted[bet.key] if one.book_key in MINE]
        easiest = (min if bet.outcome == "over" else max)(one.line or 0 for one in theirs)
        if bet.scope == "player":
            best = max(one.price for one in theirs if one.line == easiest)
            assert format.american(best) in row["At my books"]
            assert easiest == bet.line or row["At my books"].endswith(f" at {format.line(easiest)}")


# The other filters.


def test_the_filters_of_game_market_and_value(home: Path) -> None:
    flagged, _ = stored(game_day(home), "flagged")
    app = every_book(shown(open_app("edges")))

    def left(keep: Callable[[PricedBet], bool]) -> list[tuple[str, str]]:
        return names([bet for bet in flagged if keep(bet)])

    app.selectbox(key="edge_game").set_value(LATER)
    assert listed(shown(app)) == left(lambda bet: bet.game_id == LATER)
    app.selectbox(key="edge_game").set_value(None)
    app.button_group(key="edge_groups").set_value(["props_alternate", "game_lines"])
    assert listed(shown(app)) == left(lambda bet: bet.collect_group != "props_standard")
    app.button_group(key="edge_groups").set_value([])
    app.slider(key="edge_least").set_value(20)
    found = listed(shown(app))
    assert found == left(lambda bet: (bet.blend_ev or 0) >= 0.2) and 0 < len(found) < len(flagged)
    app.selectbox(key="edge_game").set_value(STARTED)
    assert words(shown(app).info) == [
        f"None of the {len(flagged)} bets with these statuses is left by the filters."
    ]


def test_an_old_price_and_one_off_the_market_are_marked_and_can_be_hidden(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = game_day(home)
    with visit(paths) as db:
        db.execute(
            "UPDATE output.market_edges SET is_off_market = TRUE WHERE run_id = ? AND status = 'flagged' "
            "AND player_id = ?",
            [NEWS_RUN, STAR],
        )
    flagged, _ = stored(paths, "flagged")
    monkeypatch.setattr(data, "now", lambda: NOW)
    app = every_book(shown(open_app("edges")))
    for row, bet in zip(table(app), flagged, strict=True):
        assert row["Best price"].endswith("(off market)") == bet.is_off_market
        assert row["Age"].endswith(", old") == (NOW - bet.snapshot_at > timedelta(minutes=20))
    off, old = (
        [bet for bet in flagged if bet.is_off_market],
        [bet for bet in flagged if NOW - bet.snapshot_at > edges.OLD_PRICE],
    )
    assert off and old and {bet.game_id for bet in old} == {LATER}
    app.toggle(key="edge_hide_off").set_value(True)
    assert listed(shown(app)) == names([bet for bet in flagged if bet not in off])
    app.toggle(key="edge_hide_old").set_value(True)
    assert listed(shown(app)) == names([bet for bet in flagged if bet not in off + old])


def test_a_price_is_old_past_twenty_minutes_and_a_bet_is_gone_at_the_tip() -> None:
    [bet] = [_bet()]
    read = bet.snapshot_at
    assert edges._age(bet, read + timedelta(minutes=20), True) == "20 min"
    assert edges._age(bet, read + timedelta(minutes=20, seconds=1), True).endswith(", old")
    assert edges._age(bet, at(19, 30), True) == "Tipped"
    assert edges._age(bet, at(23), False) == "6:30 PM"


def _bet() -> PricedBet:
    return PricedBet(
        run_id=NEWS_RUN, game_id=TONIGHT, game="BOS at NYK", home="NYK", away="BOS", tip_at=at(19, 30),
        snapshot_id=1, snapshot_at=at(18, 30), market_key="spreads", scope="game", stat_name="margin",
        collect_group="game_lines", market="Spread", player_id=None, player=None, outcome="home", line=-4.5,
        model_prob=0.55, market_prob=0.5, edge=0.05, blend_prob=0.53, best_line=-4.0, best_price=1.95,
        book_key="fanduel", book="FanDuel", best_model_prob=0.56, best_blend_prob=0.54, prob_se=0.01,
        ev=0.07, blend_ev=0.03, is_off_market=False, status="flagged", n_books=6,
    )  # fmt: skip


def test_the_bets_of_a_day_that_is_over_have_the_time_of_their_odds(home: Path) -> None:
    paths = game_day(home)
    app = shown(open_app("edges", date=YESTERDAY.isoformat()))
    app.multiselect(key="edge_statuses").set_value([])
    app = every_book(app)
    with visit(paths) as db:
        found = queries.edges_for_day(db, YESTERDAY)
    assert listed(app) == names(found)
    assert [row["Age"] for row in table(app)] == [format.clock(bet.snapshot_at) for bet in found]
    assert app.toggle(key="edge_hide_old").disabled


def test_the_morning_runs_bets_can_be_asked_for(home: Path) -> None:
    paths = game_day(home)
    with visit(paths) as db:
        found = queries.edges_for_day(db, DAY, "morning", ["flagged"])
    app = every_book(shown(open_app("edges", show="Morning")))
    assert found and listed(app) == names(found)


# One bet at every book.


def test_the_bet_that_is_clicked_is_shown_at_every_book(home: Path) -> None:
    paths = game_day(home)
    flagged, _ = stored(paths, "flagged")
    bet = next(one for one in flagged if one.game_id == TONIGHT and one.market_key == "player_rebounds")
    with visit(paths) as db:
        db.execute(
            "INSERT INTO market.odds BY NAME SELECT * REPLACE ('pinnacle' AS book_key) FROM market.odds "
            "WHERE snapshot_id = ? AND market_key = ? AND player_id = ? AND book_key = 'fanatics'",
            [bet.snapshot_id, bet.market_key, bet.player_id],
        )
        quotes = queries.snapshot_quotes_for_bet(
            db, bet.snapshot_id, bet.market_key, bet.player_id, bet.outcome
        )
    app = shown(open_app("edges", books="Fanatics"))
    app.session_state[edges._PICKED] = bet.key
    app = shown(app)
    assert f"**{bets.name(bet)}** · BOS at NYK" in words(app.main.markdown)
    found = rows(app.table, "Break-even")
    assert [(row["Book"], row["American"]) for row in found] == [
        (quote.book, format.american(quote.price)) for quote in quotes
    ]
    assert [row["Book"] for row in found if "best price" in row[""]] == [bet.book]
    assert [row["Book"] for row in found if "best of my books" in row[""]] == ["Fanatics"]
    assert "for reference" in {row["Book"]: row[""] for row in found}["Pinnacle"]
    figures = {one.label: one.value for one in app.metric}
    assert figures["Model"] == format.percent(bet.model_prob)
    assert figures["Value"] == format.gain(bet.blend_ev)
    # What the status means, in the words of the database's own list.
    [said] = [one for one in words(app.caption) if one.startswith("Flagged: ")]
    assert "Priced against the odds of" in said and "10 min ago" in said
    [link] = app.main.get("page_link")
    assert link.proto.query_string == (f"game={TONIGHT}&run={NEWS_RUN}&player={bet.player_id}&stat=rebounds")
    app.button(key="close_bet").click()
    assert not [one for one in shown(app).table if "Break-even" in one.value.columns]


def test_every_bettable_book_with_the_best_line_and_price_is_marked_so() -> None:
    def quote(key: str, line: float, price: float, *, is_bettable: bool = True) -> BookQuote:
        return BookQuote(key, key, line, price, None, None, is_bettable, not is_bettable)

    bet = _bet()
    quotes = [
        quote("betmgm", -4.0, 1.95), quote("fanduel", -4.0, 1.95),
        quote("pinnacle", -4.0, 1.95, is_bettable=False), quote("caesars", -4.0, 1.91),
        quote("draftkings", -4.5, 1.95),
    ]  # fmt: skip
    found = edges._quote_rows(quotes, bet, ["fanduel", "draftkings"], NOW, live=True)
    assert {row["Book"]: row[""] for row in found} == {
        "betmgm": "best price", "fanduel": "best price, best of my books", "pinnacle": "sharp, for reference",
        "caesars": "", "draftkings": "my book",
    }  # fmt: skip


def test_a_click_is_kept_by_the_bet_and_not_by_its_place(monkeypatch: pytest.MonkeyPatch) -> None:
    """AppTest can't click a cell, so what the click calls is called here."""
    keys = [("one",), ("two",)]
    state: dict[str, Any] = {}
    monkeypatch.setattr("streamlit.session_state", state)
    for cells, picked in (
        ([(1, "Bet")], ("two",)),
        ([], None),
        ([(0, "Age")], ("one",)),
        ([(5, "Bet")], None),
    ):
        state["bets"] = SimpleNamespace(selection=SimpleNamespace(cells=cells))
        edges._pick("bets", keys)
        assert state[edges._PICKED] == picked


# The test every edge is unconfirmed until.


def test_the_banner_counts_the_live_bets_and_says_what_they_show(home: Path) -> None:
    game_day(home)
    app = shown(open_app("edges"))
    said = " ".join(words(app.main.markdown))
    assert "These edges haven't been proven live yet." in said and "**Part 3, live" in said
    [progress] = app.main.get("progress")
    assert (progress.proto.value, progress.proto.text) == (17, "34 of 200 flagged props with a close")
    assert confirmation.live_said(LIVE) in words(app.caption)
    assert words(app.success) == []


def test_with_no_live_bet_scored_the_banner_stands_at_none(home: Path) -> None:
    beat(seeded_database(home), NOW)
    app = shown(open_app("edges"))
    [progress] = app.main.get("progress")
    assert progress.proto.text == "0 of 200 flagged props with a close"
    assert "None of them has been scored yet." in " ".join(words(app.caption))


def test_the_banner_goes_only_when_all_of_the_live_part_has_passed(home: Path) -> None:
    paths = game_day(home)

    def confirmed_now() -> bool:
        data._visited.clear()
        app = shown(open_app("edges"))
        status = {row["Status"] for row in table(app)}
        assert status == ({"Flagged"} if words(app.success) else {"Flagged, unconfirmed"})
        return bool(words(app.success))

    live_scores(paths, bets=199, clv_dates=30, clv_above_zero=1.0)
    assert not confirmed_now()
    live_scores(paths, bets=200, clv_above_zero=0.94)
    assert not confirmed_now()
    live_scores(paths, clv_above_zero=0.95)
    assert confirmed_now()


def test_the_rule_is_the_one_the_backtest_reads_each_morning() -> None:
    """The UI can't import the backtest, so it has the rule again. This holds the two together."""
    assert (confirmation.LIVE_BETS, confirmation.LEAST_DATES, confirmation.CONFIDENCE) == (
        bets_report.LIVE_BETS, bets_report.LEAST_DATES, bets_report.CONFIDENCE,
    )  # fmt: skip
    for bets_scored in (0, 199, 200, 5000):
        for dates in (0, 9, 10, 80):
            for above in (None, 0.0, 0.9499, 0.95, 1.0):
                one: Any = SimpleNamespace(clv_above=above, closes=bets_scored, clv_dates=dates)
                mine = replace(LIVE, bets=bets_scored, dates=dates, above_zero=above)
                assert confirmation.passes(mine) == confirmed(one, bets_report.LIVE_BETS)
    assert not confirmation.passes(None)


def test_the_state_of_the_test_in_one_sentence() -> None:
    done = replace(LIVE, bets=1234, dates=12, above_zero=0.97)
    assert confirmation.short(LiveTests(None, None, None)) == (
        "Edges are unconfirmed: 0 of 200 live flagged props are scored."
    )
    assert "34 of 200" in confirmation.short(LiveTests(LIVE, LIVE, SCORED_THROUGH))
    assert confirmation.short(LiveTests(done, done, SCORED_THROUGH)).startswith("Edges are confirmed")
    assert confirmation.live_said(LIVE) == (
        "Their closing line value is +1.24% (-0.41% to +2.87%) on 4 dates, above zero in 89% of resamples. "
        "Return: -3.10%."
    )
    assert "on 1 date." in confirmation.live_said(LiveTest(3, 1, 0.01, None, None, None, None, None))


# The database.


def test_a_busy_database_keeps_the_last_answer_and_says_how_old_it_is(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = game_day(home)
    app = shown(open_app("edges"))
    before = listed(app)
    with busy(paths, monkeypatch):
        data._visited.clear()
        app = shown(app)
        assert words(app.warning) == ["Database busy. Showing data from 6:40:12 PM ET."]
        assert listed(app) == before != []


@pytest.mark.parametrize("page", ["edges", "overrides"])
def test_the_pages_write_nothing_by_being_looked_at(home: Path, page: str) -> None:
    paths = game_day(home)

    def kept() -> Any:
        with visit(paths) as db:
            return db.execute(
                "SELECT table_name, estimated_size FROM duckdb_tables() ORDER BY ALL"
            ).fetchall()

    before = kept()
    shown(open_app(page))
    assert kept() == before
