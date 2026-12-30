"""The Overrides page, run as the browser would run it: entering, warning, saving and withdrawing, with the
database busy, and with a game that has tipped."""

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from swish.common import Paths
from swish.db import visit
from swish.overrides import VALID_SOURCES
from swish.ui import data
from swish.ui.views import overrides
from tests.features.helpers import CELTICS, add_injury_row, add_lineup_row
from tests.helpers import seeded_database
from tests.ui.game_day import DOUBTFUL, LATER, STAR, STARTED, TONIGHT, at, game_day, past_days
from tests.ui.helpers import DAY, KNICKS, NOW, beat, open_app, rows, shown, words
from tests.ui.test_data import busy


def stored(paths: Paths, columns: str = "player_id, override_type, value, withdrawn_at") -> list[Any]:
    with visit(paths) as db:
        return db.execute(f"SELECT {columns} FROM model.overrides ORDER BY override_id").fetchall()


def asked(paths: Paths) -> list[tuple[Any, ...]]:
    with visit(paths) as db:
        return db.execute(
            "SELECT game_id, kind, reason, requested_by FROM ops.run_requests WHERE status = 'waiting' "
            "ORDER BY game_id"
        ).fetchall()


def rule_out(app: AppTest, chance: int = 0) -> AppTest:
    """Fill in the rest of a form that has its game and player."""
    app.number_input(key="entry_chance").set_value(chance)
    app.text_input(key="entry_reason").set_value("Seen in a walking boot")
    return shown(app)


def save(app: AppTest) -> AppTest:
    app.button(key="entry_save").click()
    return shown(app)


def cards(app: AppTest) -> list[str]:
    """The overrides in force, as their cards name them."""
    return [one for one in words(app.main.markdown) if " · " in one and one.startswith("**")]


def test_with_nothing_stored_the_page_says_so(home: Path) -> None:
    beat(seeded_database(home), NOW)
    app = shown(open_app("overrides"))
    assert words(app.title) == ["Overrides"]
    assert words(app.subheader) == [
        "Enter an override", "In force", "Recent overrides, with and without", "Do they help?",
        "Entered again and again",
    ]  # fmt: skip
    said = words(app.caption)
    assert "Nothing is entered for a game still to come." in said
    assert "No override has been entered yet." in said
    assert app.selectbox(key="entry_game").options == []
    assert words(save(app).error) == ["Choose a game."]


def test_the_page_shows_what_is_in_force_and_what_it_changed(home: Path) -> None:
    game_day(home)
    app = shown(open_app("overrides"))
    assert cards(app) == [
        "**BOS** · Note: **Boston flew in this morning.**",
        "**Jalen Brunson** (NYK) · Minutes cap: **at most 24 min**",
    ]
    assert "BOS at NYK · A beat writer said so (news report) · Entered 4:45 PM · Ends 7:30 PM" in words(
        app.caption
    )
    cap, note = rows(app.dataframe, "Override")
    assert (cap["Who"], cap["For"], cap["State"], cap["Run"]) == (
        "Jalen Brunson", "BOS at NYK", "In force", "BOS at NYK, afternoon",
    )  # fmt: skip
    mine, was = cap["Minutes"].split(", was ")
    assert mine == was and float(mine) > 20
    assert (note["Who"], note["Minutes"]) == ("BOS", "")


def test_a_type_is_scored_once_there_are_thirty_of_it(home: Path) -> None:
    past_days(home)
    app = shown(open_app("overrides"))
    out, capped = rows(app.table, "By type")
    assert out == {
        "By type": "Availability", "Scored": "31", "Closer with it": "64.7%", "Average gain": "+1.90",
        "Middle 90%": "+1.10 to +2.70",
    }  # fmt: skip
    # Three caps say nothing yet, so only their count is there.
    assert (capped["Scored"], capped["Closer with it"], capped["Average gain"]) == ("3", "27 more to say", "")
    [source] = rows(app.table, "By source")
    assert (source["By source"], source["Average gain"]) == ("News report", "+1.60")
    app.segmented_control(key="scored_on").set_value("points")
    assert rows(shown(app).table, "By type")[0]["Average gain"] == "+0.76"
    app.segmented_control(key="scored_on").set_value("assists")
    assert words(shown(app).caption).count("None has been scored on this.") == 2


def test_a_player_entered_three_times_is_listed_for_the_model_to_learn(home: Path) -> None:
    past_days(home)
    [one] = rows(shown(open_app("overrides")).table, "Times")
    assert one == {
        "Who": "Jaylen Brown (BOS)", "Type": "Availability", "Times": "3", "First": "Nov 10, 2025",
        "Last": "Nov 16, 2025", "The last one": "out", "Reason": "A beat writer said so.",
    }  # fmt: skip


def test_a_link_fills_in_the_game_and_the_player(home: Path) -> None:
    game_day(home)
    app = shown(open_app("overrides", game=TONIGHT, player=str(DOUBTFUL)))
    assert app.selectbox(key="entry_game").value == TONIGHT
    assert app.selectbox(key="entry_player").value == DOUBTFUL
    # Only the two teams' players are offered.
    assert len(app.selectbox(key="entry_player").options) == 21
    app.selectbox(key="entry_game").set_value(LATER)
    app = shown(app)
    assert app.selectbox(key="entry_player").value is None and app.selectbox(key="entry_player").options == []


def test_a_game_that_has_tipped_is_not_offered(home: Path) -> None:
    game_day(home)
    app = shown(open_app("overrides", game=STARTED))
    assert "MIA at CHI" not in " ".join(app.selectbox(key="entry_game").options)
    assert app.selectbox(key="entry_game").value is None
    assert words(app.error) == ["That game has tipped or isn't coming, so nothing can be entered for it."]


def test_saving_writes_the_row_asks_for_that_games_run_and_shows_it_at_once(home: Path) -> None:
    paths = game_day(home)
    app = save(rule_out(shown(open_app("overrides", game=TONIGHT, player=str(DOUBTFUL)))))
    assert stored(paths)[-1] == (DOUBTFUL, "availability", 0.0, None)
    [row] = stored(paths, "game_id, reason, source, entered_at, expires_at, is_draft")[-1:]
    assert row == (TONIGHT, "Seen in a walking boot", "news_report", NOW, at(19, 30), False)
    # A run of that game and of no other.
    assert asked(paths) == [(TONIGHT, "news", "override", "ui")]
    assert words(app.success) == ["Saved. A run was asked for of BOS at NYK. It starts within a minute."]
    assert cards(app)[0] == "**Sam Hauser** (BOS) · Availability: **out**"
    # The form is ready for the next one of the same game.
    assert app.selectbox(key="entry_game").value == TONIGHT
    assert app.selectbox(key="entry_player").value is None and app.text_input(key="entry_reason").value == ""


def test_an_entry_that_can_not_be_saved_says_why_and_keeps_what_was_typed(home: Path) -> None:
    paths = game_day(home)
    app = save(shown(open_app("overrides", game=TONIGHT)))
    assert words(app.error) == ["Choose a player."]
    app.selectbox(key="entry_player").set_value(DOUBTFUL)
    app = save(app)
    assert words(app.error) == ["An override needs a reason."]
    app.text_input(key="entry_reason").set_value("Went through shootaround")
    app = save(app)
    # A chance left empty isn't a chance of nothing.
    assert words(app.error) == ["An override of this type needs a chance of playing."]
    assert app.text_input(key="entry_reason").value == "Went through shootaround"
    assert app.selectbox(key="entry_player").value == DOUBTFUL and len(stored(paths)) == 2
    app.number_input(key="entry_chance").set_value(25)
    app = save(app)
    assert words(app.error) == [] and stored(paths)[-1] == (DOUBTFUL, "availability", 0.25, None)


def test_a_game_that_tips_while_the_form_is_open_is_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = game_day(home)
    app = rule_out(shown(open_app("overrides", game=TONIGHT, player=str(DOUBTFUL))))
    monkeypatch.setattr(data, "now", lambda: at(19, 30))
    app = save(app)
    assert words(app.error) == [f"Game {TONIGHT} has tipped. An override counts only if entered before."]
    assert len(stored(paths)) == 2 and asked(paths) == []


def test_a_busy_database_saves_nothing_and_keeps_what_was_typed(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = game_day(home)
    app = rule_out(shown(open_app("overrides", game=TONIGHT, player=str(DOUBTFUL))))
    with busy(paths, monkeypatch):
        app = save(app)
        [said] = words(app.error)
        assert "Nothing was saved, and what you typed is still here. Try again in a moment." in said
        app.button(key="withdraw_1").click()
        assert "Nothing was withdrawn." in words(shown(app).toast)[0]
    assert app.text_input(key="entry_reason").value == "Seen in a walking boot"
    assert app.selectbox(key="entry_player").value == DOUBTFUL and len(stored(paths)) == 2
    assert words(save(app).error) == [] and len(stored(paths)) == 3


def test_withdrawing_stamps_the_time_asks_for_a_run_and_takes_it_off_the_list(home: Path) -> None:
    paths = game_day(home)
    app = shown(open_app("overrides"))
    app.button(key="withdraw_1").click()
    app = shown(app)
    assert stored(paths)[0] == (STAR, "minutes_cap", 24.0, NOW)
    assert asked(paths) == [(TONIGHT, "news", "override", "ui")]
    assert [one.split(" ")[0] for one in cards(app)] == ["**BOS**"]
    assert words(app.toast) == [
        "Withdrew the override of Jalen Brunson. A run was asked for of BOS at NYK. "
        "It starts within a minute."
    ]
    assert rows(app.dataframe, "Override")[0]["State"] == "Withdrawn 6:40 PM"


def test_the_form_warns_before_anything_is_saved(home: Path) -> None:
    paths = game_day(home)
    app = shown(open_app("overrides", game=TONIGHT, player=str(STAR)))
    app.button_group(key="entry_type").set_value("minutes_cap")
    app = shown(app)
    app.number_input(key="entry_minutes").set_value(20.0)
    assert words(shown(app).warning) == [
        "It takes the place of the minutes cap of 24 entered before, which is withdrawn."
    ]
    app.button_group(key="entry_type").set_value("minutes_target")
    app = shown(app)
    app.number_input(key="entry_minutes").set_value(30.0)
    assert words(shown(app).warning) == [
        "The minutes target of 30 is above the same player's cap of 24 in BOS at NYK."
    ]
    assert len(stored(paths)) == 2
    app.text_input(key="entry_reason").set_value("Coach said so")
    # Saved all the same, and said again of what was saved.
    app = save(app)
    assert words(app.success) and "above the same player's cap of 24" in words(app.warning)[0]
    assert stored(paths)[-1] == (STAR, "minutes_target", 30.0, None)


def test_a_note_is_for_a_team_and_asks_for_no_run(home: Path) -> None:
    paths = game_day(home)
    app = shown(open_app("overrides", game=TONIGHT))
    app.button_group(key="entry_type").set_value("note")
    app = shown(app)
    assert app.selectbox(key="entry_team").options == ["BOS", "NYK"]
    app.selectbox(key="entry_team").set_value(KNICKS)
    app.text_area(key="entry_words").set_value("Second night of a back-to-back.")
    app.text_input(key="entry_reason").set_value("Schedule")
    app = save(app)
    assert words(app.success) == ["Saved."] and asked(paths) == []
    assert stored(paths, "team_id, player_id, value_text")[-1] == (
        KNICKS, None, "Second night of a back-to-back.",
    )  # fmt: skip


def test_an_override_until_a_date_lasts_through_that_day(home: Path) -> None:
    paths = game_day(home)
    app = shown(open_app("overrides", player=str(STAR)))
    app.segmented_control(key="entry_scope").set_value("Until a date")
    app = shown(app)
    until = app.date_input(key="entry_until")
    assert until.min == DAY and until.max == DAY + timedelta(days=29)
    until.set_value(DAY + timedelta(days=29))
    app = save(rule_out(app, 100))
    assert words(app.error) == []
    [(game_id, expires_at)] = stored(paths, "game_id, expires_at")[-1:]
    assert game_id is None and expires_at == at(0) + timedelta(days=30)
    assert any("Until Dec 18, next BOS at NYK" in one for one in words(app.caption))


def test_what_the_news_did_to_an_override_is_marked(home: Path) -> None:
    paths = game_day(home)
    app = save(rule_out(shown(open_app("overrides", game=TONIGHT, player=str(DOUBTFUL)))))
    marks = [one.value for one in app.main.markdown if "-badge[" in one.value]
    assert marks == []
    add_injury_row(paths, at(18, 40), TONIGHT, CELTICS, "Hauser, Sam", "out", player_id=DOUBTFUL)
    add_lineup_row(paths, NOW + timedelta(seconds=20), TONIGHT, CELTICS, DOUBTFUL, "confirmed", active=False)
    data._visited.clear()
    marks = [one.value for one in shown(app).main.markdown if "-badge[" in one.value]
    assert ["Now in the report" in marks[0], "Overtaken by the lineup" in marks[1]] == [True, True]


def test_who_starts_is_entered_as_one_of_two_choices(home: Path) -> None:
    paths = game_day(home)
    app = shown(open_app("overrides", game=TONIGHT, player=str(DOUBTFUL)))
    app.button_group(key="entry_type").set_value("starter")
    app.text_input(key="entry_reason").set_value("Coach said so at shootaround")
    app = save(shown(app))
    assert len(stored(paths)) == 2 and "needs whether the player starts" in words(app.error)[0]
    app.button_group(key="entry_place").set_value(1.0)
    app = save(shown(app))
    assert stored(paths)[-1] == (DOUBTFUL, "starter", 1.0, None)
    assert [one[0] for one in asked(paths)] == [TONIGHT]
    assert cards(app)[0] == "**Sam Hauser** (BOS) · Starter: **starts**"
    # The next entry starts with nothing chosen.
    assert app.button_group(key="entry_place").value is None


def test_the_type_no_model_reads_is_shown_switched_off(home: Path) -> None:
    game_day(home)
    app = shown(open_app("overrides"))
    later = app.button_group(key="entry_later")
    assert later.disabled and later.options == ["Usage shift"] and "No model reads it" in later.help
    assert set(app.button_group(key="entry_type").options) == {
        "Availability", "Minutes cap", "Minutes target", "Starter", "Note",
    }  # fmt: skip
    assert set(overrides._SOURCES) == set(VALID_SOURCES)
