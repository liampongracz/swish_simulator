"""The Performance and Audit pages, run as the browser would run them: with nothing stored, with half of it,
on a night that is over, and with the database busy."""

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from swish.backtest import audit, drift
from swish.common import Paths
from swish.db import refresh_working_copy, visit
from swish.db.audit_notes import update_review_note
from swish.ui import confirmation, data, disk, score_charts
from swish.ui.views import audit as audit_page
from tests.helpers import seeded_database
from tests.ui.game_day import (
    DEVELOPMENT,
    FINISHED,
    LIVE_DAYS,
    NAMES,
    REFERENCE,
    STAR,
    TONIGHT,
    VISITING_STAR,
    YESTERDAY,
    at,
    game_day,
    past_days,
)
from tests.ui.helpers import DAY, NOW, beat, open_app, rows, shown, words
from tests.ui.test_data import busy
from tests.ui.test_slate_and_game_pages import charts, click


def empty(home: Path) -> Paths:
    paths = seeded_database(home)
    beat(paths, NOW)
    return paths


def flagged(paths: Paths) -> dict[tuple[str, str], tuple[bool, str | None]]:
    """What is stored of each miss a person might have looked at."""
    with visit(paths) as db:
        found = db.execute(
            "SELECT entity_id, stat_name, is_reviewed, note FROM output.residual_flags"
        ).fetchall()
    return {(entity, stat): (seen, note) for entity, stat, seen, note in found}


def missed(app: AppTest) -> list[str]:
    """The misses a page lists, as their lines name them."""
    return [one for one in words(app.main.markdown) if one.startswith("**") and " · " in one]


# Performance.


def test_where_no_working_copy_was_made_the_pages_read_the_live_database(home: Path) -> None:
    past_days(home).database_working_file.unlink()
    assert rows(shown(open_app("performance")).table, "Average miss")
    assert missed(shown(open_app("audit")))


def test_with_nothing_scored_the_performance_page_says_so(home: Path) -> None:
    refresh_working_copy(empty(home))
    app = shown(open_app("performance"))
    assert words(app.title) == ["Performance"]
    assert words(app.subheader) == ["Scorecard", "Closing line value, live"]
    assert "The drift alarm hasn't been worked out yet. The morning's scoring does it." in words(app.caption)
    assert words(app.info) == [
        "No live day has been scored yet. The morning after a day with live runs, `swish backtest live` "
        "scores them."
    ]
    # The test's banner is there from the first day.
    assert any(
        "Unconfirmed" in one or "unconfirmed" in one for one in [*words(app.warning), *words(app.markdown)]
    )


def test_with_bets_scored_and_nothing_else_the_page_leaves_out_what_there_is_none_of(home: Path) -> None:
    refresh_working_copy(game_day(home))
    app = shown(open_app("performance"))
    [flags, every, *past] = rows(app.table, "CLV")
    assert (flags[""], flags["Bets"], flags["CLV"], flags["Return"]) == (
        "Flagged props", "34", "+1.24%", "-3.10%",
    )  # fmt: skip
    assert every["Bets"] == "36" and [one["CLV"] for one in past] == ["+1.87%", "+1.86%"]
    assert "This backtest scored bets alone." in words(app.caption)
    assert "No live day's flagged props have been scored against the close yet." in words(app.caption)
    assert "No override has been scored yet. Each is scored the morning after its game." in words(app.caption)


def test_the_performance_page_shows_every_live_day_as_one(home: Path) -> None:
    past_days(home)
    app = shown(open_app("performance"))
    assert app.selectbox(key="picked_backtest").value == "live"
    assert [option.split(",")[0] for option in app.selectbox(key="picked_backtest").options] == [
        "Live", "Development", "Development",
    ]  # fmt: skip
    measured = {one.label: one.value for one in app.metric}
    assert measured["Scored"] == "34" and measured["Closer with it"] == "64.7%"
    assert measured["Average gain"] == "+1.6 min"
    figures = {one["Statistic"]: one for one in rows(app.table, "Average miss")}
    assert list(figures) == ["Margin", "Minutes", "Points"]
    assert (
        figures["Points"] | {"Results": "1,200", "Average miss": "5.30", "Bias": "-0.21"} == figures["Points"]
    )
    assert (figures["Points"]["In the middle 50%"], figures["Points"]["In the middle 80%"]) == (
        "51.0%", "79.0%",
    )  # fmt: skip
    app.segmented_control(key="performance_cutoff_projections").set_value("morning")
    figures = {one["Statistic"]: one for one in rows(shown(app).table, "Average miss")}
    assert figures["Points"]["Average miss"] == "5.60"


def test_the_chart_has_a_bar_a_day_and_the_line_of_every_day_so_far(home: Path) -> None:
    past_days(home)
    app = shown(open_app("performance"))
    [chart] = charts(app)
    marks = [layer["mark"]["type"] for layer in chart["layer"]]
    assert marks == ["rule", "bar", "line"]
    # One scale, and every mark says its numbers when pointed at.
    assert "resolve" not in chart and all(layer["encoding"]["tooltip"] for layer in chart["layer"])
    table = rows(app.table, "CLV so far")
    assert [(one["Bets"], one["CLV"]) for one in reversed(table)] == [
        (str(bets), confirmation.points(clv)) for bets, clv in LIVE_DAYS
    ]
    assert table[0]["Bets so far"] == "36" and table[0]["CLV so far"] == "+1.54%"


def test_another_backtest_is_shown_beside_the_one_it_was_compared_with(home: Path) -> None:
    past_days(home)
    app = shown(open_app("performance", backtest=DEVELOPMENT))
    assert app.selectbox(key="picked_backtest").value == DEVELOPMENT
    names = [one[""] for one in rows(app.table, "CLV")]
    assert names[:2] == ["Flagged props", f"Reference: {REFERENCE}"]
    figures = {one["Statistic"]: one for one in rows(app.table, "Average miss")}
    assert (figures["Margin"]["Average miss"], figures["Margin"]["Reference's miss"]) == ("11.00", "11.20")
    app.selectbox(key="picked_backtest").set_value(REFERENCE)
    app = shown(app)
    assert app.query_params["backtest"] == REFERENCE
    assert "Reference's miss" not in rows(app.table, "Average miss")[0]


def test_the_bets_are_split_by_market_by_status_and_by_rule(home: Path) -> None:
    past_days(home)
    app = shown(open_app("performance"))
    assert [one["Market"] for one in rows(app.table, "Market")] == ["Player points", "Player rebounds"]
    app.segmented_control(key="performance_breakdown").set_value("Status")
    app = shown(app)
    split = [one.value for one in app.table if "Status" in one.value.columns and "Won" in one.value.columns]
    assert dict(zip(split[0]["Status"], split[0]["CLV"], strict=True)) == {
        "Flagged": "+1.24%", "Large gap": "+0.50%", "No edge": "-1.86%",
    }  # fmt: skip
    app.segmented_control(key="performance_breakdown").set_value("Way of choosing")
    assert [one["Way of choosing"] for one in rows(shown(app).table, "Way of choosing")] == [
        "Best price", "Flagged",
    ]  # fmt: skip


def test_the_drift_card_says_what_drifted_and_lists_every_check(home: Path) -> None:
    paths = past_days(home)
    app = shown(open_app("performance"))
    assert "Gathering sample (0/30 bets)." in words(app.markdown)
    alarm = json.loads(paths.drift_file.read_text())
    wrong = {"status": "warn", "says": "Points run 0.9 high.", "n": 900, "value": 0.9, "gathering": False}
    alarm["checks"][-1] |= wrong
    alarm["status"] = "warn"
    paths.drift_file.write_text(json.dumps(alarm))
    app = shown(open_app("performance"))
    assert ":orange[Points run 0.9 high.]" in words(app.markdown)
    checks = rows(app.table, "Check")
    assert len(checks) == len(alarm["checks"]) == 12
    assert (checks[-1]["Status"], checks[-1]["Figure"], checks[-1]["Results"]) == ("warn", "+0.90", "900")
    assert checks[0]["Results"] == "0 of 30 needed"


def test_the_drift_file_is_read_as_the_backtest_writes_it(home: Path) -> None:
    paths = seeded_database(home)
    assert disk.read_drift(paths) is None
    made = drift.update(paths, DAY, at(7))
    found = disk.read_drift(paths)
    assert found is not None
    assert (found.day, found.first, found.last, found.status) == (DAY, made.first, made.last, made.status)
    for mine, theirs in zip(found.checks, made.checks, strict=True):
        assert all(getattr(mine, name) == getattr(theirs, name) for name in vars(mine))
    for broken in ("", "{}", '{"day": "2025-11-19"}', "[1]"):
        paths.drift_file.write_text(broken)
        assert disk.read_drift(paths) is None


def test_the_chart_names_each_past_season() -> None:
    made: Any = score_charts.clv_chart([], confirmation.PAST_SEASONS)
    [names] = [
        rows for rows in made.to_dict()["datasets"].values() if rows and "name" in rows[0]
    ]  # fmt: skip
    assert [one["name"] for one in names] == [
        "Development, 2024-25: +1.87%", "Season held back, 2025-26: +1.86%",
    ]  # fmt: skip


# Audit.


def test_with_no_finished_game_the_audit_says_so(home: Path) -> None:
    refresh_working_copy(empty(home))
    app = shown(open_app("audit"))
    assert words(app.title) == ["Audit"] and words(app.info) == ["No finished game has been loaded yet."]


def test_a_night_that_was_not_audited_shows_its_games_alone(home: Path) -> None:
    refresh_working_copy(game_day(home))
    app = shown(open_app("audit"))
    [game] = rows(app.table, "Projected margin")
    assert (game["Game"], game["Result"], game["Run"], game["Flagged misses"]) == (
        "NYK at BOS", "NYK 104, BOS 113", "Pre-tip", "0",
    )  # fmt: skip
    assert missed(app) == [] and any("haven't been audited yet" in one for one in words(app.caption))


def test_the_audit_opens_on_the_last_night_that_is_over(home: Path) -> None:
    past_days(home)
    app = shown(open_app("audit"))
    assert words(app.info) == [
        "No game of Wednesday, November 19 is over and loaded yet. This is the last day with one."
    ]
    assert "Tuesday, November 18" in words(app.caption)
    [game] = rows(app.table, "Projected margin")
    assert (game["Margin"], game["Total"]) == ("+9", "217")
    lines = missed(app)
    assert game["Flagged misses"] == str(len(lines)) and len(lines) > 3
    assert any(one.startswith(f"**{NAMES[STAR]}** (NYK)") for one in lines)
    # A day with a game nobody has a run of has nothing to audit.
    app = shown(open_app("audit", date=str(YESTERDAY - timedelta(days=1))))
    assert words(app.info) == [] and rows(app.table, "Run")[0]["Run"] == "No run to audit"
    assert "None of these games has a run to audit." in words(app.caption)


def test_the_misses_are_filtered_by_kind_game_statistic_and_what_is_left_to_review(home: Path) -> None:
    paths = past_days(home)
    app = shown(open_app("audit", date=str(YESTERDAY)))
    every = missed(app)
    app.segmented_control(key="audit_kind").set_value(audit.SHOOTING)
    shooting = missed(shown(app))
    app.segmented_control(key="audit_kind").set_value(audit.STRUCTURAL)
    structural = missed(shown(app))
    assert sorted(shooting + structural) == sorted(every) and all(
        NAMES[VISITING_STAR] in one for one in shooting
    )
    app.segmented_control(key="audit_kind").set_value("All")
    app.selectbox(key="audit_stat").set_value("points")
    app = shown(app)
    assert len(missed(app)) == 2 and all(one.endswith("· Points") for one in missed(app))
    for entity, stat in flagged(paths):
        if entity == str(STAR):
            data.change(paths, update_review_note, "finished", entity, stat, True, None)
    app = shown(open_app("audit", date=str(YESTERDAY)))
    app.toggle(key="audit_unreviewed").set_value(True)
    left = missed(shown(app))
    assert left and not any(NAMES[STAR] in one for one in left)


def test_what_is_said_of_a_miss_is_saved_and_shows_at_once(home: Path) -> None:
    paths = past_days(home)
    app = shown(open_app("audit", date=str(YESTERDAY)))
    key = f"finished_{STAR}_points"
    app.checkbox(key=f"reviewed_{key}").set_value(True)
    app.text_input(key=f"note_{key}").set_value("  Two starters fouled out  ")
    app.button(key=f"save_{key}").click()
    app = shown(app)
    assert words(app.error) == [] and words(app.toast) == ["Saved what you said of Jalen Brunson's points."]
    stored = flagged(paths)
    assert stored[str(STAR), "points"] == (True, "Two starters fouled out")
    assert [one for one in stored.values() if one[0]] == [(True, "Two starters fouled out")]
    assert "1 reviewed." in " ".join(words(app.caption))
    # Another tab has it too, and a blank note is no note.
    other = shown(open_app("audit", date=str(YESTERDAY)))
    assert other.checkbox(key=f"reviewed_{key}").value is True
    assert other.text_input(key=f"note_{key}").value == "Two starters fouled out"
    other.text_input(key=f"note_{key}").set_value(" ")
    other.button(key=f"save_{key}").click()
    shown(other)
    assert flagged(paths)[str(STAR), "points"] == (True, None)


def test_scoring_the_night_again_keeps_what_was_said(home: Path) -> None:
    paths = past_days(home)
    app = shown(open_app("audit", date=str(YESTERDAY)))
    key = f"finished_{STAR}_points"
    app.checkbox(key=f"reviewed_{key}").set_value(True)
    app.button(key=f"save_{key}").click()
    shown(app)
    audit.audit_days(paths, YESTERDAY, YESTERDAY)
    assert flagged(paths)[str(STAR), "points"] == (True, None)


def test_a_miss_that_is_not_flagged_any_more_says_so_and_saves_nothing(home: Path) -> None:
    paths = past_days(home)
    app = shown(open_app("audit", date=str(YESTERDAY)))
    with visit(paths) as db:
        db.execute(
            "DELETE FROM output.residual_flags WHERE entity_id = ? AND stat_name = 'points'", [str(STAR)]
        )
    app.button(key=f"save_finished_{STAR}_points").click()
    app = shown(app)
    assert "isn't flagged any more" in words(app.error)[0]
    assert (str(STAR), "points") not in flagged(paths)


def test_a_busy_database_keeps_what_was_typed_of_a_miss(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = past_days(home)
    app = shown(open_app("audit", date=str(YESTERDAY)))
    key = f"finished_{STAR}_points"
    app.text_input(key=f"note_{key}").set_value("Played hurt")
    app.button(key=f"save_{key}").click()
    with busy(paths, monkeypatch):
        app = shown(app)
        assert "Nothing was saved" in words(app.error)[0]
        assert app.text_input(key=f"note_{key}").value == "Played hurt"
    assert flagged(paths)[str(STAR), "points"] == (False, None)
    app.button(key=f"save_{key}").click()
    assert words(shown(app).error) == [] and flagged(paths)[str(STAR), "points"] == (False, "Played hurt")


def test_the_games_are_shown_while_the_live_database_is_busy(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = past_days(home)
    with busy(paths, monkeypatch):
        app = shown(open_app("audit", date=str(YESTERDAY)))
    [game] = rows(app.table, "Projected margin")
    assert game["Flagged misses"] == "" and "The database is busy" in words(app.warning)[0]


def test_a_miss_leads_to_an_override_for_the_players_next_game(home: Path) -> None:
    past_days(home)
    app = shown(open_app("audit", date=str(YESTERDAY), game=FINISHED))
    assert app.selectbox(key="audit_game").value == FINISHED
    links = {(one.proto.page, one.proto.query_string) for one in app.main.get("page_link")}
    assert ("overrides", f"game={TONIGHT}&player={STAR}") in links
    app.selectbox(key="audit_game").set_value(None)
    assert "game" not in shown(app).query_params


def test_the_result_on_the_slate_opens_that_games_audit(home: Path) -> None:
    past_days(home)
    app = shown(open_app("slate", date=str(YESTERDAY)))
    assert any("its result to see where the projections missed" in one for one in words(app.caption))
    app = click(app, "slate_games", 0, "Result")
    assert words(app.title) == ["Audit"] and app.query_params["game"] == FINISHED
    assert app.selectbox(key="audit_game").value == FINISHED
    app = click(shown(open_app("slate", date=str(YESTERDAY))), "slate_games", 0, "Game")
    assert words(app.title) == ["NYK at BOS"]


@pytest.mark.parametrize(("column", "page"), [("Result", "views/audit.py"), ("Game", "views/game.py")])
def test_a_click_on_the_slate_opens_one_page_and_no_other(
    home: Path, monkeypatch: pytest.MonkeyPatch, column: str, page: str
) -> None:
    """Leaving for a page ends the run, which would hide a second one asked for behind it."""
    past_days(home)
    app = shown(open_app("slate", date=str(YESTERDAY)))
    opened: list[str] = []
    monkeypatch.setattr("streamlit.switch_page", lambda to, query_params: opened.append(to))
    click(app, "slate_games", 0, column)
    assert opened == [page]


def test_a_game_from_the_address_that_is_not_of_the_day_is_no_filter(home: Path) -> None:
    past_days(home)
    app = shown(open_app("audit", date=str(YESTERDAY), game=TONIGHT))
    assert app.selectbox(key="audit_game").value is None and missed(app)


def test_the_page_and_the_audit_have_the_same_words_for_the_kinds() -> None:
    assert {audit.STRUCTURAL, audit.SHOOTING} == set(audit_page._KINDS) - {audit_page._ALL}


def test_the_season_held_back_is_the_one_the_banner_names() -> None:
    held_back = confirmation.PAST_SEASONS[1]
    for figure in (
        f"{held_back.bets:,}",
        confirmation.points(held_back.clv),
        confirmation.points(held_back.roi),
    ):
        assert figure in confirmation.HELD_BACK
