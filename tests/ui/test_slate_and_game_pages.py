"""The Slate and Game pages, run as the browser would run them: with nothing stored, on a full game day, on
a day that is over, and with the database busy."""

import json
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from swish.common import Paths
from swish.db import run_queue, visit
from swish.ui import address, bets, data, format, queries, sim_charts
from swish.ui.views import game
from tests.helpers import seeded_database
from tests.ui.game_day import (
    AFTERNOON_RUN,
    DOUBTFUL,
    FAILED_RUN,
    FINISHED,
    LATER,
    MORNING_RUN,
    NEWS_RUN,
    NO_RUN,
    SHADOW_RUN,
    STAR,
    STARTED,
    TONIGHT,
    TWO_CASES_RUN,
    VISITING_STAR,
    YESTERDAY,
    at,
    game_day,
    two_cases_run,
)
from tests.ui.helpers import CELTICS, DAY, NOW, beat, open_app, quiet_evening, rows, shown, words
from tests.ui.test_data import busy

GAME_BLOCKS = ["Game markets", "Simulated box score", "Odds through the day", "Availability"]
# A game with a run that hasn't tipped has a change to try as well.
COMING_BLOCKS = [*GAME_BLOCKS[:2], "What if", *GAME_BLOCKS[2:]]


def click(app: AppTest, table: str, row: int, column: str) -> AppTest:
    """A click on a cell of a table, which AppTest has no way of its own to make."""
    app.session_state[table] = {"selection": {"rows": [], "columns": [], "cells": [[row, column]]}}
    return shown(app)


def charts(app: AppTest) -> list[dict[str, Any]]:
    """The charts of a page, as they are sent to the browser."""
    return [json.loads(one.proto.spec) for one in app.get("vega_lite_chart")]


def titles(app: AppTest) -> list[str]:
    """What the x axis of each chart counts."""
    return [
        str(layer["encoding"]["x"].get("title"))
        for chart in charts(app)
        for layer in [chart["layer"][0]]
        if chart["layer"][0]["mark"]["type"] == "bar"
    ]


def tables(app: AppTest) -> list[list[dict[str, Any]]]:
    """Every table of a page, each as its rows."""
    return [one.value.to_dict("records") for one in app.table]


def links(app: AppTest) -> list[str]:
    """Where the links to a game go."""
    found = [one.proto.query_string for one in app.main.get("page_link")]
    return [one for one in found if one]


# Slate.


def test_a_day_with_no_games_says_so(home: Path) -> None:
    beat(seeded_database(home), NOW)
    app = shown(open_app())
    assert words(app.title) == ["Slate"] and words(app.subheader) == []
    assert words(app.info) == ["No games are on the schedule for Wednesday, November 19."]


def test_the_app_opens_on_the_days_slate(home: Path) -> None:
    game_day(home)
    app = shown(open_app())
    assert words(app.title) == ["Slate"]
    assert words(app.subheader) == ["Flagged bets", "Games", "Today's changes"]
    [line] = [one for one in words(app.main.markdown) if "Next scored run" in one]
    assert line == (
        "**4 games** · Odds from 6:30 PM (10 min ago) · Injury report of 6:00 PM · "
        "Next scored run: pre-tip at 7:15 PM, 1 game"
    )

    found = {row["Game"]: row for row in rows(app.dataframe, "Model spread")}
    assert list(found) == ["MIA at CHI", "BOS at NYK", "DEN at HOU", "GSW at LAL"]
    tonight, later, no_run = found["BOS at NYK"], found["DEN at HOU"], found["GSW at LAL"]
    assert tonight["Run"] == "News, 6:05 PM" and tonight["Flagged"] > 0
    assert tonight["News"] == "1 out, 1 D, 1 Q · 2 overrides · starters in · refs in"
    assert later["Run"] == "Morning, 10:03 AM · Stale · Checks failed" and later["News"] == ""
    assert no_run["Run"] == "Pre-tip run at 9:45 PM" and no_run["Flagged"] == 0
    assert "Result" not in tonight
    stale = f":orange[Stale:] DEN at HOU. The morning update of {DAY} hadn't finished."
    assert stale in words(app.caption)


def test_the_numbers_in_the_table_are_the_stored_ones(home: Path) -> None:
    paths = game_day(home)
    app = shown(open_app())
    with visit(paths) as db:
        games = queries.slate_games(db, DAY)
    columns = {
        "Model spread": "model_spread", "Market spread": "market_spread", "Model total": "model_total",
        "Market total": "market_total", "Model win": "model_win", "Market win": "market_win",
        "Best value": "best_ev",
    }  # fmt: skip
    for row, stored in zip(rows(app.dataframe, "Model spread"), games, strict=True):
        for column, name in columns.items():
            kept = getattr(stored, name)
            assert row[column] == kept or (kept is None and row[column] != row[column])


def test_the_strip_has_the_flags_at_my_books_and_none_of_a_game_that_has_tipped(home: Path) -> None:
    paths = game_day(home)
    with visit(paths) as db:
        flagged = queries.edges_for_day(db, DAY, statuses=["flagged"])
        posted = queries.books_posting(db, DAY)
        # The game that has started has a flag too, which nobody can bet on.
        db.execute(
            "UPDATE output.market_edges SET status = 'flagged', best_book_key = 'draftkings' "
            "WHERE run_id = 'started' AND market_key = 'spreads' AND outcome = 'home'"
        )
    named = [bet for bet in flagged if bet.book_key in ("draftkings", "fanduel")]
    # A best price that several books post is at mine if one of them is, whichever the pricer names.
    mine = bets.best_at(flagged, posted, ("draftkings", "fanduel"))
    assert 0 < len(named) < len(mine) < len(flagged)
    app = shown(open_app())
    [said] = [one for one in words(app.caption) if one.startswith("The best ")]
    assert said == (
        f"The best {min(len(mine), 6)} of {len(mine)} at my sportsbooks, of {len(flagged)} in all, by "
        "expected profit on one unit. Edges are unconfirmed: 34 of 200 live flagged props are scored."
    )
    # A price is at the one of my books that has it.
    prices = [one.value for one in app.main.markdown if ":green[**" in one.value]
    assert len(prices) == len(mine[:6])
    assert all(one.startswith(("DraftKings ", "FanDuel ")) for one in prices)
    [every] = [one for one in app.main.get("page_link") if one.proto.label == "See every edge"]
    assert every.proto.page == "edges"
    cards = links(app)
    assert len(cards) == min(len(mine), 6)
    first = mine[0]
    assert cards[0] == f"game={first.game_id}&player={first.player_id}&stat={first.stat_name}"
    assert not any(STARTED in one for one in cards)


def test_the_books_of_the_settings_file_are_the_strips(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    game_day(home)
    monkeypatch.setattr("swish.ui.bets.my_books", lambda settings: ("caesars",))
    said = " ".join(words(shown(open_app()).caption))
    assert "Nothing is flagged with its best price at my sportsbooks." in said and "at other books." in said


def test_a_click_on_a_game_opens_its_page(home: Path) -> None:
    game_day(home)
    app = click(shown(open_app()), "slate_games", 1, "Model total")
    assert words(app.title) == ["BOS at NYK"] and app.query_params["game"] == TONIGHT


def test_the_switch_shows_the_morning_runs_and_is_in_the_address(home: Path) -> None:
    game_day(home)
    app = shown(open_app(show="Morning"))
    found = {row["Game"]: row for row in rows(app.dataframe, "Model spread")}
    assert found["BOS at NYK"]["Run"] == "Morning, 10:03 AM"
    # Tonight's started game was run before its tip alone.
    assert found["MIA at CHI"]["Run"] == "No run"
    app.segmented_control(key="show").set_value("pre_tip")
    found = {row["Game"]: row for row in rows(shown(app).dataframe, "Model spread")}
    assert found["MIA at CHI"]["Run"] == "Pre-tip, 5:48 PM"


def test_a_day_that_is_over_has_the_results_and_what_was_flagged(home: Path) -> None:
    with visit(game_day(home)) as db:
        db.execute(
            "UPDATE output.market_edges SET status = 'flagged' WHERE run_id = 'finished' "
            "AND status = 'starters_unconfirmed'"
        )
    app = shown(open_app(date=YESTERDAY.isoformat()))
    [row] = rows(app.dataframe, "Result")
    assert (row["Game"], row["Result"], row["Run"]) == (
        "NYK at BOS", "NYK 104, BOS 113", "Pre-tip, 7:18 PM",
    )  # fmt: skip
    assert words(app.subheader) == ["Flagged bets", "Games", "The day's changes"]
    assert "Nothing asked for a run on Tuesday, November 18." in words(app.caption)
    assert links(app) and all(FINISHED in one for one in links(app))


def test_the_changes_say_who_and_what_came_of_it(home: Path) -> None:
    game_day(home)
    found = [
        (row["Time"], row["What changed"], row["What came of it"])
        for row in rows(shown(open_app()).table, "What changed")
    ]
    assert found == [
        ("6:20 PM", "A run was asked for by hand",
         f"Skipped: Nothing the game depends on has changed since run {NEWS_RUN}."),
        ("6:02 PM",
         "Josh Hart: no longer listed (was probable). Sam Hauser: doubtful (was questionable)",
         "Run made at 6:06 PM"),
        ("5:00 PM", "Afternoon run came due", "Run made at 5:04 PM"),
        ("10:00 AM", "Morning run came due", "Run made at 10:04 AM"),
    ]  # fmt: skip


# Game.


def test_the_game_page_with_no_games_says_so(home: Path) -> None:
    beat(seeded_database(home), NOW)
    app = shown(open_app("game"))
    assert words(app.title) == ["Game"]
    assert words(app.info) == ["No games are on the schedule for Wednesday, November 19."]
    app = shown(open_app("game", game="0022599999"))
    assert words(app.info) == ["There is no game 0022599999."]


def test_a_game_with_no_run_says_when_its_next_one_is_and_has_the_market(home: Path) -> None:
    game_day(home)
    app = shown(open_app("game", game=NO_RUN))
    assert words(app.title) == ["GSW at LAL"] and words(app.subheader) == GAME_BLOCKS
    assert words(app.info) == ["This game has no run yet. The next is the pre-tip run at 9:45 PM."]
    assert [one.value for one in app.metric] == ["no run"] * 3
    assert "There is no run to show players from." in words(app.caption)
    assert ":orange[LAL hasn't filed its report.]" in words(app.caption)
    # Nothing but the odds is drawn.
    assert titles(app) == [] and len(charts(app)) == 3


def test_a_game_whose_newer_run_failed_shows_the_older_one_and_says_so(home: Path) -> None:
    game_day(home)
    app = shown(open_app("game", game=LATER))
    assert words(app.warning) == [
        "A newer run, at 5:03 PM, failed its checks. This one is older.",
        f"This run is stale. The morning update of {DAY} hadn't finished.",
    ]
    app = shown(open_app("game", game=LATER, run=FAILED_RUN))
    assert words(app.error) == ["This run failed its checks, so don't rely on its numbers."]
    assert app.selectbox(key="picked_run").value == FAILED_RUN


def test_a_game_whose_every_run_failed_has_no_numbers(home: Path) -> None:
    paths = game_day(home)
    with visit(paths) as db:
        db.execute("UPDATE output.projection_runs SET checks_passed = FALSE WHERE game_id = ?", [LATER])
    app = shown(open_app("game", game=LATER))
    assert words(app.error) == [
        "Every run of this game has failed its checks, the last at 5:03 PM. So there are no numbers to show."
    ]


def test_a_full_game_shows_the_newest_run_with_all_there_is(home: Path) -> None:
    paths = game_day(home)
    app = shown(open_app("game", game=TONIGHT))
    assert words(app.title) == ["BOS at NYK"] and words(app.subheader) == COMING_BLOCKS
    picker = app.selectbox(key="picked_run")
    assert picker.value == NEWS_RUN and picker.options == [
        "Newest: news run, 6:05 PM, injury report", "Afternoon run, 5:03 PM", "Morning run, 10:03 AM",
    ]  # fmt: skip
    said = " ".join(words(app.caption))
    assert "Referees: Scott Foster, Ed Malloy, Zach Zarba" in said and "Last asked for by hand" in said

    with visit(paths) as db:
        view = queries.game_view(db, TONIGHT)
    assert view is not None and view.markets is not None
    fair = view.markets.projected["fair_spread"].mean
    assert app.metric[0].value == format.line(fair, signed=True)
    assert [row["Bet"] for row in rows(app.table, "Bet")] == [
        "NYK " + format.line(view.markets.bets[0].line, signed=True),
        "BOS " + format.line(view.markets.bets[1].line, signed=True),
        "Over " + format.line(view.markets.bets[2].line),
        "Under " + format.line(view.markets.bets[3].line),
        "NYK to win",
        "BOS to win",
    ]
    box = {row["Player"]: row for row in rows(app.dataframe, "PTS")}
    assert len(box) == 10 and "Jaylen Brown" in box
    [stored] = [line for line in view.box_score if line.player_id == VISITING_STAR]
    assert box["Jaylen Brown"]["PTS"] == stored.stats["points"].mean
    assert "over" in box["Jaylen Brown"]["Flagged"]

    news = {row["Player"]: row for row in rows(app.table, "Report")}
    assert news["Jayson Tatum"]["Report"] == "out" and news["Jayson Tatum"]["Plays"] == ""
    assert news["Sam Hauser"]["Lineup"] == "starts (confirmed)"
    # An override is entered, or changed, from a player's row: the link opens the form with him in it.
    assert news["Jalen Brunson"]["Override"] == (
        f"at most 24 min [Change](/overrides?game={TONIGHT}&player={STAR})"
    )
    assert news["Sam Hauser"]["Override"] == f"[Enter](/overrides?game={TONIGHT}&player={DOUBTFUL})"
    # The page asks for the news of the next minute, so that it can keep the answer, and says the time now.
    assert any(one.startswith("As of 6:40 PM. The injury report is of 6:00 PM") for one in words(app.caption))
    assert "**BOS:** Boston flew in this morning." in words(app.info)
    assert titles(app) == ["NYK margin", "Total points", "Points"]


def test_a_click_on_a_number_puts_the_player_and_the_statistic_in_the_address(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AppTest can't click a cell, so what the click calls is called here."""
    with visit(game_day(home)) as db:
        celtics = [line for line in queries.game_player_box_score(db, NEWS_RUN) if line.team_id == CELTICS]

    def cells(*found: tuple[int, str]) -> Any:
        return SimpleNamespace(selection=SimpleNamespace(cells=list(found)))

    state: dict[str, Any] = {game._TABLES: ["box_BOS", "box_NYK"], "box_NYK": cells((0, "PTS"))}
    written: list[dict[str, str | None]] = []
    monkeypatch.setattr("streamlit.session_state", state)
    monkeypatch.setattr(address, "write", lambda **values: written.append(values))
    for clicked in ((2, "REB"), (2, "Player"), (2, "Flagged")):
        state["box_BOS"] = cells(clicked)
        game._follow_cell("box_BOS", celtics)
    player = str(celtics[2].player_id)
    # A click on a name leaves the statistic as it was.
    assert written == [{"player": player, "stat": "rebounds"}, {"player": player}, {"player": player}]
    # The other table lets go of its cell, so a second click on it is heard.
    assert state["box_NYK"] == {"selection": {"rows": [], "columns": [], "cells": []}}
    # Taking a click back changes nothing, and neither does one on a row that is gone.
    for nothing in (cells(), cells((40, "PTS"))):
        state["box_BOS"] = nothing
        game._follow_cell("box_BOS", celtics)
    assert len(written) == 3


def test_a_cell_clicked_in_one_game_is_not_marked_in_the_teams_next_one(home: Path) -> None:
    """New York and Boston meet on both days, so only the game tells their tables apart."""
    game_day(home)
    app = shown(open_app("game", game=TONIGHT))
    tonight = list(app.session_state[game._TABLES])
    app.query_params["game"] = FINISHED
    app = shown(app)
    assert words(app.title) == ["NYK at BOS"] and rows(app.dataframe, "PTS")
    before = list(app.session_state[game._TABLES])
    assert len(before) == len(tonight) == 3 and not set(before) & set(tonight)


def test_the_best_price_drawn_is_of_the_bet_at_break_even_and_not_of_the_one_that_loses(home: Path) -> None:
    paths = game_day(home)
    with visit(paths) as db:
        for outcome, value, line in (("over", 0.0, 20.5), ("under", -0.05, 29.5)):
            db.execute(
                "UPDATE output.market_edges SET blend_ev = ?, best_line = ? WHERE run_id = ? "
                "AND player_id = ? AND market_key = 'player_points' AND outcome = ?",
                [value, line, NEWS_RUN, STAR, outcome],
            )
    app = shown(open_app("game", game=TONIGHT, player=str(STAR), stat="points"))
    # A line's name goes to the browser with the chart's data and not in its description.
    drawn = b"".join(one.data.data for one in app.get("vega_lite_chart")[2].proto.datasets)
    assert b"Best price 20.5" in drawn and b"Best price 29.5" not in drawn


def test_the_player_and_the_statistic_of_the_address_are_the_ones_drawn(home: Path) -> None:
    game_day(home)
    app = shown(open_app("game", game=TONIGHT, player=str(VISITING_STAR), stat="rebounds"))
    assert titles(app)[-1] == "Rebounds" and app.selectbox(key="picked_player").value == VISITING_STAR
    app.selectbox(key="picked_player").set_value(STAR)
    app = shown(app)
    assert app.query_params["player"] == str(STAR) and titles(app)[-1] == "Rebounds"
    assert rows(app.table, "Jalen Brunson")


@pytest.mark.parametrize("stat", game._CHARTED)
def test_every_statistic_can_be_drawn(home: Path, stat: str) -> None:
    game_day(home)
    app = shown(open_app("game", game=TONIGHT, player=str(STAR), stat=stat))
    assert titles(app)[-1] == format.stat(stat)
    summary = {row["Jalen Brunson"]: row[""] for row in rows(app.table, "Jalen Brunson")}
    assert list(summary)[:2] == ["Average", "Median"]


def test_a_double_double_is_a_chance_and_can_be_picked_where_it_is_posted(home: Path) -> None:
    paths = game_day(home)
    asked = {"game": TONIGHT, "player": str(STAR), "stat": "double_double"}
    # Nobody has posted it, so the page falls back on his points.
    assert titles(shown(open_app("game", **asked)))[-1] == "Points"
    with visit(paths) as db:
        db.execute(
            "INSERT INTO output.market_edges BY NAME SELECT * REPLACE ('player_double_double' AS market_key, "
            "'yes' AS outcome, NULL AS line, NULL AS best_line) FROM output.market_edges WHERE run_id = ? "
            "AND player_id = ? AND market_key = 'player_points' AND outcome = 'over'",
            [NEWS_RUN, STAR],
        )
    data._visited.clear()
    app = shown(open_app("game", **asked))
    assert any("Jalen Brunson has a double-double in **" in one for one in words(app.main.markdown))
    assert titles(app) == ["NYK margin", "Total points"]
    assert ["Yes"] in [[row["Bet"] for row in one.value.to_dict("records")] for one in app.table
                       if "Bet" in one.value.columns]  # fmt: skip


def test_a_run_whose_files_are_gone_has_its_percentiles(home: Path) -> None:
    game_day(home)
    app = shown(open_app("game", game=TONIGHT, run=MORNING_RUN, player=str(STAR)))
    said = words(app.caption)
    assert "This run's simulated games have been dropped, so there is nothing to draw." in said
    assert "This run's simulated games have been dropped. These are the percentiles that were kept." in said
    # Both teams' news is as it was at the cutoff, before the day's first report.
    assert any(one.startswith("As of 10:00 AM. Neither team is on an injury report yet") for one in said)
    # The three charts of the odds and the player's percentiles.
    assert titles(app).count("Points") == 1 and len(charts(app)) == 4


def test_a_projection_that_turns_on_a_teammate_names_him_and_both_cases(home: Path) -> None:
    paths = game_day(home)
    two_cases_run(paths)
    app = shown(open_app("game", game=TONIGHT, run=TWO_CASES_RUN, player=str(STAR), stat="points"))
    assert "**Two cases.** This projection depends on **Karl-Anthony Towns**." in words(app.markdown)
    folder, settings = paths.run_folder(TONIGHT, TWO_CASES_RUN), data.runtime().settings.pricer
    [case] = sim_charts.read_bimodal_split(folder, STAR, "points", settings)
    assert rows(app.table, "Case") == [
        {
            "Case": f"If Karl-Anthony Towns {word}", "Chance": chance,
            "Minutes": format.average(float(minutes.mean())), "Points": format.average(float(points.mean())),
        }
        for word, chance, minutes, points in (
            ("plays", "60.0%", case.minutes_with, case.with_him),
            ("sits", "40.0%", case.minutes_without, case.without_him),
        )
    ]  # fmt: skip
    # Both cases are drawn on request.
    assert titles(app).count("Points") == 1
    app.toggle(key="two_cases").set_value(True)
    app = shown(app)
    assert titles(app).count("Points") == 3
    assert {"**If Karl-Anthony Towns plays**", "**If Karl-Anthony Towns sits**"} <= set(words(app.markdown))
    # Of minutes there is one number to a case.
    app = shown(open_app("game", game=TONIGHT, run=TWO_CASES_RUN, player=str(STAR), stat="minutes"))
    assert set(rows(app.table, "Case")[0]) == {"Case", "Chance", "Minutes"}
    # A player it doesn't move has none.
    app = shown(open_app("game", game=TONIGHT, run=TWO_CASES_RUN, player=str(VISITING_STAR), stat="points"))
    assert not any("Case" in found[0] for found in tables(app))


def test_a_run_says_why_a_projection_moved(home: Path) -> None:
    paths = game_day(home)
    two_cases_run(paths)
    app = shown(open_app("game", game=TONIGHT, run=TWO_CASES_RUN, player=str(STAR)))
    assert "Why this projection moved" in [one.label for one in app.expander]
    [minutes] = [found for found in tables(app) if "Minutes" in found[0] and len(found[0]) == 2]
    assert minutes[0] == {
        "Jalen Brunson's minutes": "Usual minutes, with everyone available", "Minutes": "34.1",
    }  # fmt: skip
    assert minutes[1]["Jalen Brunson's minutes"] == (
        "Teammates who may sit (Karl-Anthony Towns +2.1, Josh Hart +0.5)"
    )
    assert minutes[-1]["Minutes"] == "33.2"
    assert rows(app.table, "Points per 100")[0] == {"NYK's scoring": "NYK offense", "Points per 100": "117.3"}
    assert rows(app.table, "Possessions")[-1] == {"Pace": "Simulated average", "Possessions": "96.9"}
    assert "Your overrides in this run: Jalen Brunson at most 24 min." in words(app.caption)
    # A run from before there was such a file, and one whose files are gone, say so.
    app = shown(open_app("game", game=TONIGHT, run=NEWS_RUN))
    assert any(one.startswith("This run was made before runs kept what moved") for one in words(app.caption))
    app = shown(open_app("game", game=TONIGHT, run=MORNING_RUN))
    assert "This run's files have been dropped, and this went with them." in words(app.caption)


def test_the_rotation_of_both_teams_is_drawn_while_the_files_are_there(home: Path) -> None:
    game_day(home)
    app = shown(open_app("game", game=TONIGHT))
    drawn = [chart for chart in charts(app) if chart["layer"][0]["mark"]["type"] == "rect"]
    names = [chart["layer"][0]["encoding"]["y"]["sort"] for chart in drawn]
    assert "Jaylen Brown" in names[0] and "Jalen Brunson" in names[1] and len(names) == 2
    app = shown(open_app("game", game=TONIGHT, run=MORNING_RUN))
    assert "This run's simulated games have been dropped, so there is no rotation to draw." in words(
        app.caption
    )


def test_a_shadow_run_is_said_to_be_one(home: Path) -> None:
    game_day(home)
    app = shown(open_app("game", game=TONIGHT, run=SHADOW_RUN))
    assert words(app.warning) == ["This is a run without its overrides, not a projection."]


def test_another_run_and_another_game_are_put_in_the_address(home: Path) -> None:
    game_day(home)
    app = shown(open_app("game", game=TONIGHT, player=str(STAR)))
    app.selectbox(key="picked_run").set_value(AFTERNOON_RUN)
    assert shown(app).query_params["run"] == AFTERNOON_RUN
    # The newest run has no name in the address, so that the page goes on to the next one.
    app.selectbox(key="picked_run").set_value(NEWS_RUN)
    assert "run" not in shown(app).query_params
    app.selectbox(key="picked_game").set_value(STARTED)
    app = shown(app)
    assert words(app.title) == ["MIA at CHI"]
    assert app.query_params["game"] == STARTED and "player" not in app.query_params


def test_a_game_of_another_day_says_so(home: Path) -> None:
    game_day(home)
    app = shown(open_app("game", game=FINISHED))
    assert words(app.title) == ["NYK at BOS"] and "**NYK 104, BOS 113**" in words(app.main.markdown)
    assert words(app.info) == [
        "This game is on Tuesday, November 18, and the day picked is Wednesday, November 19."
    ]


def test_another_day_leaves_the_game_behind(home: Path) -> None:
    game_day(home)
    app = shown(open_app("game", game=TONIGHT))
    app.date_input[0].set_value(YESTERDAY)
    app = shown(app)
    assert words(app.title) == ["NYK at BOS"] and "game" not in app.query_params


# Asking for a run.


def asked_for(paths: Paths, game_id: str) -> list[tuple[Any, ...]]:
    with visit(paths) as db:
        return db.execute(
            "SELECT kind, reason, status, requested_by FROM ops.run_requests WHERE game_id = ? AND "
            "status = 'waiting'",
            [game_id],
        ).fetchall()


def test_run_again_asks_for_a_run_and_the_page_waits_for_it(home: Path) -> None:
    paths = game_day(home)
    app = shown(open_app("game", game=TONIGHT))
    app.button(key="run_again").click()
    app = shown(app)
    assert asked_for(paths, TONIGHT) == [("news", "manual", "waiting", "ui")]
    assert words(app.toast) == ["Asked for a run. It starts within a minute."]
    assert "Last asked for by hand at 6:40 PM, waiting." in words(app.caption)


def test_no_override_can_be_entered_from_a_game_that_has_tipped(home: Path) -> None:
    game_day(home)
    for game_id in (STARTED, FINISHED):
        app = shown(open_app("game", game=game_id))
        assert words(app.title) and not [
            one for one in app.table if "/overrides" in one.value.to_csv(index=False)
        ]


def test_no_override_can_be_entered_from_a_game_with_no_tip_time_yet(home: Path) -> None:
    """The form has no such game to choose, so a link to it would end in an error."""
    paths = game_day(home)
    with visit(paths) as db:
        db.execute("UPDATE core.games SET tip_at = NULL WHERE game_id = ?", [TONIGHT])
    app = shown(open_app("game", game=TONIGHT))
    assert {"Sam Hauser", "Jayson Tatum"} <= {row["Player"] for row in rows(app.table, "Report")}
    assert not [one for one in app.table if "/overrides" in one.value.to_csv(index=False)]


def test_a_game_that_has_tipped_is_not_run_again(home: Path) -> None:
    paths = game_day(home)
    app = shown(open_app("game", game=STARTED))
    assert app.button(key="run_again").disabled
    assert app.button(key="run_again").help == "The game has tipped."
    assert asked_for(paths, STARTED) == []


def test_a_button_drawn_before_the_tip_and_clicked_after_it_asks_for_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = game_day(home)
    app = shown(open_app("game", game=TONIGHT))
    monkeypatch.setattr(data, "now", lambda: at(19, 30))
    app.button(key="run_again").click()
    app = shown(app)
    assert words(app.toast) == ["The game has tipped, so no run was asked for."]
    assert asked_for(paths, TONIGHT) == [] and app.button(key="run_again").disabled


def test_a_busy_database_takes_no_request_and_the_page_keeps_its_answer(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = game_day(home)
    app = shown(open_app("game", game=TONIGHT))
    with busy(paths, monkeypatch):
        app.button(key="run_again").click()
        app = shown(app)
        assert "Nothing was asked for. Try again in a moment." in words(app.toast)[0]
        data._visited.clear()
        app = shown(app)
        assert words(app.warning) == ["Database busy. Showing data from 6:40:12 PM ET."]
        assert words(app.title) == ["BOS at NYK"]
    assert asked_for(paths, TONIGHT) == []


@pytest.mark.parametrize("page", [None, "game"])
def test_a_page_that_can_not_be_read_says_who_has_the_database(
    home: Path, monkeypatch: pytest.MonkeyPatch, page: str | None
) -> None:
    paths = game_day(home)
    with busy(paths, monkeypatch):
        app = shown(open_app(page))
    assert "The database is busy" in words(app.warning)[0] and words(app.subheader) == []


@pytest.mark.parametrize("page", [None, "game"])
def test_the_pages_write_nothing(home: Path, page: str | None) -> None:
    paths = game_day(home)

    def kept() -> tuple[Any, set[Path]]:
        with visit(paths) as db:
            sizes = db.execute(
                "SELECT table_name, estimated_size FROM duckdb_tables() ORDER BY ALL"
            ).fetchall()
        return sizes, {one for one in paths.data.rglob("*") if one.is_file()}

    before = kept()
    shown(open_app(page))
    assert kept() == before


# What both pages share.


def test_a_change_is_seen_at_once(home: Path) -> None:
    """An answer is kept for 30 seconds, but not past a change made here."""
    paths = quiet_evening(home)

    def waiting(db: Any) -> int:
        return len(db.execute("SELECT 1 FROM ops.run_requests").fetchall())

    assert data.live_query(paths, waiting).value == 0
    data.change(paths, run_queue.enqueue_news, TONIGHT, run_queue.MANUAL, NOW, requested_by=run_queue.UI)
    assert data.live_query(paths, waiting).value == 1


def test_a_link_to_a_game_has_what_is_known_and_no_day() -> None:
    assert address.of_game(TONIGHT) == {"game": TONIGHT}
    assert address.of_game(TONIGHT, run_id="r", player_id=101, stat="points") == {
        "game": TONIGHT, "run": "r", "player": "101", "stat": "points",
    }  # fmt: skip


def test_a_link_to_the_override_form_has_the_game_and_the_player() -> None:
    assert address.of_override(TONIGHT) == {"game": TONIGHT}
    assert address.of_override(TONIGHT, STAR) == {"game": TONIGHT, "player": str(STAR)}


def test_an_answer_of_how_things_stand_now_is_asked_for_by_the_minute() -> None:
    """The app's clock stands at 6:40:12 PM here. What was saved a second ago is before the next minute."""
    assert data.next_minute() == at(18, 41) > data.now()


def test_a_moment_has_its_day_only_where_it_is_another() -> None:
    assert format.moment(at(17, 5), DAY) == "5:05 PM"
    assert "Nov" in format.moment(at(17, 5) - timedelta(days=1), DAY)
    assert (
        format.stat("points_rebounds") == "Points and rebounds"
        and format.stat("first_basket") == "First basket"
    )
    assert date.fromisoformat("2025-11-19") == DAY
