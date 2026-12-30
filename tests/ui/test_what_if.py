"""The What-if section of the Game page, run as the browser would run it: trying a change on a run, waiting
for it, and saving or dropping what was tried."""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from swish.common import Paths
from swish.db import DatabaseBusyError, visit
from swish.overrides import save_override
from swish.ui import comparison, data, queries
from swish.ui.comparison import Figure
from swish.ui.queries import PlayerLine, RunFigures, StatSummary
from swish.ui.views import what_if
from tests.pricer.helpers import HOME_PLAYERS
from tests.ui.game_day import (
    AFTERNOON_RUN,
    CAPPED,
    IN_DOUBT,
    LATER,
    NEWS_RUN,
    RULED_OUT,
    SHADOW_RUN,
    STAR,
    STARTED,
    TONIGHT,
    answer,
    at,
    game_day,
    set_standing,
    try_out,
)
from tests.ui.helpers import NOW, beat, open_app, rows, shown, words
from tests.ui.test_data import busy

WAITING = "Waiting for the run lane, which starts every minute."
# What stands over the figures of a comparison.
COMPARED = ("**Players it moves the most**", "**Bets it judges otherwise**")


def tonight(home: Path) -> Paths:
    """The game day, with every lane started this minute."""
    paths = game_day(home)
    beat(paths, NOW)
    return paths


def opened(**address: str) -> AppTest:
    return shown(open_app("game", **{"game": TONIGHT, **address}))


def drafts(paths: Paths) -> list[tuple[Any, ...]]:
    with visit(paths) as db:
        return db.execute(
            "SELECT player_id, override_type, value, is_draft, is_active FROM model.overrides "
            "WHERE entered_at >= ? ORDER BY override_id",
            [NOW],
        ).fetchall()


def requests(paths: Paths) -> list[tuple[Any, ...]]:
    with visit(paths) as db:
        return db.execute(
            "SELECT kind, reason, base_run_id, cutoff_at, len(override_ids) FROM ops.run_requests "
            "WHERE status = 'waiting' ORDER BY request_id"
        ).fetchall()


def fill_in(app: AppTest, player_id: int, kind: str, value: float) -> AppTest:
    app.pills(key="try_kind").set_value(kind)
    shown(app)
    app.selectbox(key="try_player").set_value(player_id)
    field = "try_chance" if kind == "availability" else "try_minutes"
    app.number_input(key=field).set_value(value)
    return shown(app)


def press(app: AppTest, key: str) -> AppTest:
    app.button(key=key).click()
    return shown(app)


def has(app: AppTest, key: str) -> bool:
    return any(one.key == key for one in app.button)


def test_a_change_is_tried_on_the_run_on_screen(home: Path) -> None:
    paths = tonight(home)
    app = opened()
    said = next(one for one in words(app.caption) if one.startswith("Try a change"))
    assert "news run, 6:05 PM, injury report, made 35 min ago" in said and "newer run" not in said
    assert not has(app, "try_drop")

    press(fill_in(app, IN_DOUBT, "availability", 0), "try_run")

    assert drafts(paths) == [(IN_DOUBT, "availability", 0.0, True, True)]
    assert requests(paths) == [("what_if", None, NEWS_RUN, at(18, 2), 1)]
    assert "**What if: Karl-Anthony Towns out**" in words(app.main.markdown)
    assert WAITING in words(app.info)
    # The form is ready for the next one.
    assert app.selectbox(key="try_player").value is None and app.number_input(key="try_chance").value is None


def test_several_changes_are_tried_at_once(home: Path) -> None:
    paths = tonight(home)
    app = press(fill_in(opened(run=AFTERNOON_RUN), STAR, "availability", 50), "try_add")
    press(fill_in(app, IN_DOUBT, "availability", 100), "try_add")
    # Said again of the same player, it stands in place of what was said before.
    press(fill_in(app, STAR, "availability", 0), "try_add")
    listed = [one for one in words(app.main.markdown) if "Towns" in one or "Brunson" in one]
    assert listed[-2:] == ["**Karl-Anthony Towns (NYK)** plays", "**Jalen Brunson (NYK)** out"]
    assert drafts(paths) == []
    press(app, "try_take_out_0")
    # What the form still holds goes with them.
    press(fill_in(app, IN_DOUBT, "minutes_target", 30), "try_run")
    assert drafts(paths) == [
        (STAR, "availability", 0.0, True, True), (IN_DOUBT, "minutes_target", 30.0, True, True),
    ]  # fmt: skip
    assert requests(paths) == [("what_if", None, AFTERNOON_RUN, at(17), 2)]


def test_nothing_is_asked_for_without_a_change(home: Path) -> None:
    paths = tonight(home)
    app = press(opened(), "try_run")
    assert words(app.error) == ["Choose a player and say what changes."]
    assert requests(paths) == []


def test_while_the_database_is_busy_nothing_is_asked_for_and_the_changes_stay(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = tonight(home)
    app = press(fill_in(opened(), IN_DOUBT, "availability", 0), "try_add")
    with busy(paths, monkeypatch):
        press(app, "try_run")
    assert any("Nothing was asked for, and your changes are still here." in one for one in words(app.error))
    assert "**Karl-Anthony Towns (NYK)** out" in words(app.main.markdown)
    assert requests(paths) == []


@pytest.mark.parametrize(
    ("address", "base"),
    [({}, NEWS_RUN), ({"run": AFTERNOON_RUN}, AFTERNOON_RUN), ({"run": "what-if-5"}, NEWS_RUN),
     ({"run": SHADOW_RUN}, None)],
)  # fmt: skip
def test_the_run_a_change_is_tried_on(home: Path, address: dict[str, str], base: str | None) -> None:
    paths = tonight(home)
    answer(paths, try_out(paths))
    with visit(paths) as db:
        view = queries.game_view(db, TONIGHT, address.get("run"))
    assert view is not None
    found = what_if.base_run(view)
    assert (None if found is None else found.run_id) == base
    app = opened(**address)
    assert ("What if" in words(app.subheader)) == (base is not None)
    newer = any("There is a newer run of this game." in one for one in words(app.caption))
    assert newer == (base == AFTERNOON_RUN)


def test_a_game_that_has_tipped_has_nothing_to_try(home: Path) -> None:
    tonight(home)
    app = opened(game=STARTED)
    assert "Game markets" in words(app.subheader) and "What if" not in words(app.subheader)
    assert "What if" in words(opened(game=LATER).subheader)


def test_a_request_that_waits_says_what_the_run_lane_is_doing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = tonight(home)
    asked = try_out(paths)
    late = NOW + timedelta(seconds=what_if.PATIENCE_SECONDS)

    def said(now: Any = late) -> str:
        monkeypatch.setattr(data, "now", lambda: now)
        [found] = [one for one in words(opened().info) if "lane" in one]
        return found

    assert said(late - timedelta(seconds=1)) == WAITING
    assert said() == (
        "The run lane is busy with another of its jobs. This run is the first it will make after it."
    )
    set_standing(paths, replace(asked, request_id=1), "running")
    assert said() == "The run lane is busy with the morning run of BOS at NYK. This run is next."
    paths.lane_pause_file("run").touch()
    assert said().startswith("The run lane is paused, so nothing is run.")
    paths.lane_pause_file("run").unlink()
    beat(paths, late - timedelta(minutes=8), "run")
    assert said() == "The run lane has stopped: it last started 8 min ago. The request stays in the queue."


def test_the_first_look_is_shown_until_the_whole_run_takes_its_place(home: Path) -> None:
    paths = tonight(home)
    asked = try_out(paths)
    set_standing(paths, asked, "running")
    app = opened()
    assert "Playing the first 2,000 games." in words(app.info) and not has(app, "try_open")

    look = answer(paths, asked, first_look=True)
    # The page kept its answer of a moment ago, and its look at the request finds that things have moved.
    shown(app)
    assert any(one.startswith("This is the first look.") for one in words(app.info))
    assert any("Preliminary: 2,000 games" in one for one in words(app.main.markdown))
    assert app.selectbox(key="picked_run").options == [
        "What-if run, 6:40 PM, Karl-Anthony Towns out, first look",
        "Newest: news run, 6:05 PM, injury report", "Afternoon run, 5:03 PM", "Morning run, 10:03 AM",
    ]  # fmt: skip
    first = rows(app.table, "Plays")

    whole = answer(paths, asked)
    shown(app)
    assert not any("first look" in one for one in words(app.info))
    assert not any("Preliminary" in one for one in words(app.main.markdown))
    assert any(
        one.startswith("10,000 simulated games beside the run of 6:05 PM") for one in words(app.caption)
    )
    assert rows(app.table, "Plays") == first
    # The first look is gone from the picker, and its address still shows it for what it is.
    assert "What-if run, 6:40 PM, Karl-Anthony Towns out" in app.selectbox(key="picked_run").options
    assert not any("first look" in one for one in app.selectbox(key="picked_run").options)
    app = opened(run=look.run_id)
    assert any("It is a first look, of 2,000 games." in one for one in words(app.info))
    app = opened(run=whole.run_id)
    assert "This is a what-if run and not the game's projection. It tries: Karl-Anthony Towns out." in words(
        app.info
    )
    assert app.selectbox(key="picked_run").value == whole.run_id and not has(app, "try_open")


def test_what_changed_is_shown_the_largest_first(home: Path) -> None:
    paths = tonight(home)
    made = answer(paths, try_out(paths))
    app = opened()
    with visit(paths) as db:
        found = queries.what_if_comparison(db, made.run_id, NEWS_RUN)

    moved = next(table for table in (one.value for one in app.table) if "Team" in table and "Plays" in table)
    first, second = moved.to_dict("records")[:2]
    assert (first["Player"], first["Team"]) == ("Karl-Anthony Towns", "NYK")
    assert first["Plays"].startswith("0.0% (-") and first["MIN"].startswith("was ")
    assert second["Player"] == "Jalen Brunson" and "(+8.0)" in second["MIN"]
    # Nobody else's figures moved, and nobody without a move is listed.
    assert len(moved) == 2

    home_win = found.tried.markets.win[1610612752]
    tiles = {one.label: (one.value, one.delta) for one in app.metric}
    assert tiles["NYK to win"][0] == f"{100 * home_win:.1f}%"
    assert set(tiles) >= {"NYK spread", "Total", "NYK to win"}

    assert found.changed_bets
    listed = rows(app.table, "Was")
    assert len(listed) == len(found.changed_bets)
    assert all(row["Was"] != row["Now"] for row in listed)
    assert "Flagged" in (listed[0]["Was"], listed[0]["Now"])


def test_the_bets_compared_are_of_the_same_odds(home: Path) -> None:
    paths = tonight(home)
    made = answer(paths, try_out(paths))
    with visit(paths) as db:
        found = queries.what_if_comparison(db, made.run_id, NEWS_RUN)
        for one in found.changed_bets:
            bet = one.bet
            stored = dict(
                db.execute(
                    """
                    SELECT run_id, status FROM output.market_edges
                    WHERE snapshot_id = ? AND market_key = ? AND outcome = ?
                      AND player_id IS NOT DISTINCT FROM ? AND line IS NOT DISTINCT FROM ?
                      AND run_id IN (?, ?)
                    """,
                    [bet.snapshot_id, bet.market_key, bet.outcome, bet.player_id, bet.line, made.run_id,
                     NEWS_RUN],
                ).fetchall()
            )  # fmt: skip
            assert stored == {made.run_id: bet.status, NEWS_RUN: one.was} and bet.status != one.was


def test_saving_puts_the_changes_in_force_and_asks_for_a_run(home: Path) -> None:
    paths = tonight(home)
    answer(paths, try_out(paths, RULED_OUT, CAPPED))
    app = opened()
    press(app, "try_save")
    assert words(app.toast) == ["Say why first: an override needs a reason."]
    app.text_input(key="try_reason").set_value("Seen in a walking boot")
    app.pills(key="try_source").set_value("team")
    press(app, "try_save")
    assert words(app.toast)[0] == "Saved 2 overrides. A run was asked for, and starts within a minute."
    assert drafts(paths) == [
        (IN_DOUBT, "availability", 0.0, True, False), (STAR, "minutes_cap", 28.0, True, False),
        (IN_DOUBT, "availability", 0.0, False, True), (STAR, "minutes_cap", 28.0, False, True),
    ]  # fmt: skip
    assert requests(paths) == [("news", "override", None, NOW, None)]
    with visit(paths) as db:
        [(reason, source)] = db.execute(
            "SELECT DISTINCT reason, source FROM model.overrides WHERE entered_at >= ? AND NOT is_draft",
            [NOW],
        ).fetchall()
    assert (reason, source) == ("Seen in a walking boot", "team")
    # It has been dealt with, so the section is ready for another. The run stays in the picker.
    assert not has(app, "try_drop") and not any("What if:" in one for one in words(app.main.markdown))
    assert any("What-if run" in one for one in app.selectbox(key="picked_run").options)


def test_saving_says_what_is_to_be_known_of_every_change(home: Path) -> None:
    paths = tonight(home)
    with visit(paths) as db:
        for older in (replace(RULED_OUT, value=0.5), replace(CAPPED, value=20)):
            save_override(db, older, NOW - timedelta(minutes=2), enqueue_rerun=False)
    over = replace(CAPPED, override_type="minutes_target", value=30)
    answer(paths, try_out(paths, RULED_OUT, CAPPED, over))
    app = opened()
    app.text_input(key="try_reason").set_value("Seen in a walking boot")
    press(app, "try_save")
    place = "It takes the place of the {} entered before, which is withdrawn."
    assert words(app.toast) == [
        "Saved 3 overrides. A run was asked for, and starts within a minute.",
        f"Karl-Anthony Towns: {place.format('availability of 0.5')}",
        f"Jalen Brunson: {place.format('minutes cap of 20')}",
        # The cap and the target both say this, and it is said once.
        "Jalen Brunson: The minutes target of 30 is above the same player's cap of 28 in BOS @ NYK.",
    ]


def test_a_warning_of_the_whole_team_names_nobody(home: Path) -> None:
    paths = tonight(home)
    targets = [
        replace(CAPPED, override_type="minutes_target", player_id=player_id, value=48)
        for player_id in HOME_PLAYERS[1:7]
    ]
    answer(paths, try_out(paths, *targets))
    app = opened()
    app.text_input(key="try_reason").set_value("A short bench")
    press(app, "try_save")
    # Said once, of all six, and not of the five there were before the last.
    assert words(app.toast)[1:] == [
        "The team's minutes targets add up to 288 in BOS @ NYK, and a game holds 240."
    ]


def test_dropping_leaves_nothing_in_force(home: Path) -> None:
    paths = tonight(home)
    try_out(paths)
    app = press(opened(), "try_drop")
    assert words(app.toast) == ["Dropped. Nothing was saved."]
    assert drafts(paths) == [(IN_DOUBT, "availability", 0.0, True, False)]
    assert not has(app, "try_drop")


def test_a_what_if_that_was_not_run_says_why(home: Path) -> None:
    paths = tonight(home)
    set_standing(paths, try_out(paths), "failed", message="Its features couldn't be built: no roster.")
    app = opened()
    assert "It wasn't run. Its features couldn't be built: no roster." in words(app.warning)
    assert has(app, "try_drop")


def test_a_first_look_whose_whole_run_broke_says_that_the_rest_is_missing(home: Path) -> None:
    paths = tonight(home)
    asked = try_out(paths)
    answer(paths, asked, first_look=True)
    set_standing(paths, asked, "failed", message="The run lane stopped twice while it ran.")
    app = opened()
    assert words(app.warning) == ["The full run didn't finish. The run lane stopped twice while it ran."]
    said = words(app.main.markdown)
    assert any("Preliminary: 2,000 games" in one for one in said) and all(one in said for one in COMPARED)


@pytest.mark.parametrize("of_the_run", [True, False], ids=["run checks", "pricing checks"])
def test_a_what_if_that_failed_its_checks_is_compared_with_nothing(home: Path, of_the_run: bool) -> None:
    """One whose prices failed theirs has a row that says the run passed, and no figures."""
    paths = tonight(home)
    answer(paths, try_out(paths))
    answer(paths, try_out(paths, CAPPED))
    asked = try_out(paths, CAPPED, RULED_OUT)
    broken = answer(paths, asked)
    if of_the_run:
        with visit(paths) as db:
            db.execute(
                "UPDATE output.projection_runs SET checks_passed = false WHERE run_id = ?", [broken.run_id]
            )
    set_standing(paths, asked, "failed", message="Run x fails the checks: scoring")
    app = opened()
    assert app.selectbox(key="try_shown").value == asked.request_id
    assert words(app.warning) == ["Its figures aren't shown. Run x fails the checks: scoring"]
    assert not any(one in words(app.main.markdown) for one in COMPARED)
    assert [row["What if"] for row in rows(app.table, "What if")] == [
        "Jalen Brunson at most 28 min", "Karl-Anthony Towns out",
    ]  # fmt: skip


def test_several_what_ifs_are_kept_side_by_side(home: Path) -> None:
    paths = tonight(home)
    answer(paths, try_out(paths))
    answer(paths, try_out(paths, CAPPED))
    waits = try_out(paths, CAPPED, RULED_OUT)
    app = opened()
    # The newest is shown, and the table has those there are figures of.
    assert app.selectbox(key="try_shown").value == waits.request_id
    assert app.selectbox(key="try_shown").options[-1] == "Karl-Anthony Towns out, 6:40 PM"
    assert [row["What if"] for row in rows(app.table, "What if")] == [
        "Jalen Brunson at most 28 min", "Karl-Anthony Towns out",
    ]  # fmt: skip
    app.selectbox(key="try_shown").set_value(waits.request_id - 2)
    shown(app)
    assert "**What if: Karl-Anthony Towns out**" in words(app.main.markdown)


def test_a_look_at_a_busy_database_waits_for_the_next(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = tonight(home)
    try_out(paths)

    def held(*_: Any) -> None:
        raise DatabaseBusyError(0.05, "another program")

    monkeypatch.setattr(data, "look", held)
    assert "The database is busy. Looking again in a moment." in words(opened().info)


# The comparison itself.


def line(player_id: int, plays: float | None, **means: float) -> PlayerLine:
    stats = {
        stat: StatSummary(mean, None, None, None, None, None, None, False) for stat, mean in means.items()
    }
    return PlayerLine(player_id, f"Player {player_id}", 1, plays, stats, {})


def figures(*lines: PlayerLine) -> RunFigures:
    return RunFigures(queries.GameMarkets({}, {}, []), list(lines))


def test_players_are_ordered_by_how_far_their_minutes_moved_over_every_game() -> None:
    base = figures(
        line(1, 0.5, minutes=30, points=20), line(2, 1.0, minutes=20, points=8),
        line(3, 1.0, minutes=10, points=4), line(4, 1.0, minutes=12.0, points=5.0),
    )  # fmt: skip
    tried = figures(
        line(1, 0.8, minutes=30, points=20), line(2, 1.0, minutes=25, points=10),
        line(4, 1.0, minutes=12.04, points=5.0), line(5, 0.1, minutes=5, points=1),
    )  # fmt: skip
    moves = comparison.player_moves(base, tried)
    # The third sits out every game now, the first plays in more of them, and the fourth didn't move.
    assert [(one.player_id, round(one.minutes_moved, 2)) for one in moves] == [
        (3, -10.0), (1, 9.0), (2, 5.0), (5, 0.5),
    ]  # fmt: skip
    gone, first, second, new = moves
    assert (comparison.cell(gone.stats["points"]), comparison.chance_cell(gone.plays)) == (
        "was 4.0", "0.0% (-100.0%)",
    )  # fmt: skip
    assert comparison.chance_cell(first.plays) == "80.0% (+30.0%)"
    assert comparison.cell(first.stats["minutes"]) == "30.0"
    assert comparison.cell(second.stats["points"]) == "10.0 (+2.0)"
    assert comparison.cell(new.stats["minutes"]) == "5.0" and comparison.cell(new.stats["assists"]) == ""


def test_a_figure_that_one_run_lacks_has_not_moved_by_any_number() -> None:
    assert Figure(None, 3.0).moved is None and Figure(None, 3.0).shows()
    assert Figure(None, None).moved is None and not Figure(None, None).shows()
    assert Figure(3.0, 3.04).shows() is False and comparison.cell(Figure(3.0, 3.04)) == "3.0"
