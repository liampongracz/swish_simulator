"""The Parlay page, run as the browser would run it: a side picked is a leg, the legs are in the address, and
what the page says is what is counted from the run's files."""

import math
import shutil
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from swish.common import Paths
from swish.db import visit
from swish.ui import address, bets, format, parlay, queries
from swish.ui.queries import LegKey, ParlaySide
from tests.helpers import seeded_database
from tests.ui.game_day import (
    IN_DOUBT,
    LATER,
    MORNING_RUN,
    NEWS_RUN,
    NO_RUN,
    STAR,
    STARTED,
    TONIGHT,
    TWO_CASES_RUN,
    game_day,
    two_cases_run,
)  # fmt: skip
from tests.ui.helpers import DAY, NOW, beat, open_app, rows, shown, words
from tests.ui.test_queries_readonly import reading

HOME_WINS = LegKey(TONIGHT, "h2h", None, "home", None)
LATER_WINS = LegKey(LATER, "h2h", None, "away", None)
STAR_SCORES = LegKey(TONIGHT, "player_points", STAR, "over", 18.5)


def page(*legs: LegKey, **more: str) -> AppTest:
    """The page with some legs in the address."""
    app = open_app("parlay", **more)
    if legs:
        app.query_params["leg"] = [address.leg_text(leg) for leg in legs]
    return shown(app)


def legs_of(app: AppTest) -> list[str]:
    # One value alone comes back by itself.
    found = app.query_params.get("leg", [])
    return [found] if isinstance(found, str) else list(found)


def text_of(*legs: LegKey) -> list[str]:
    return [address.leg_text(leg) for leg in legs]


def tiles(app: AppTest) -> dict[str, str]:
    return {one.label: str(one.value) for one in app.metric}


def counted(paths: Paths, *legs: ParlaySide, run_id: str = NEWS_RUN) -> parlay.GameLegs:
    players = [leg.player_id for leg in legs if leg.player_id is not None]
    return parlay.of_game(parlay.read_games(paths.run_folder(legs[0].game_id, run_id), players), legs)


def sides_of(paths: Paths, *legs: LegKey) -> list[ParlaySide]:
    with reading(paths) as db:
        return queries.parlay_legs(db, DAY, legs)


# Nothing to show.


def test_a_day_with_no_games_says_so(home: Path) -> None:
    beat(seeded_database(home), NOW)
    app = page()
    assert words(app.title) == ["Parlay"] and words(app.info) == ["No games are on the schedule."]
    assert not app.metric and not app.selectbox


def test_a_day_with_no_run_yet_has_nothing_to_pick_from(home: Path) -> None:
    paths = game_day(home)
    with visit(paths) as db:
        db.execute("UPDATE output.projection_runs SET checks_passed = false")
    app = page(HOME_WINS)
    assert not app.selectbox and not app.metric
    assert any(one.startswith("No run yet: MIA at CHI, BOS at NYK, ") for one in words(app.caption))
    assert "BOS at NYK:** it has no run yet" in " ".join(words(app.warning))


# Picking.


def test_a_side_that_is_picked_is_a_leg_and_goes_in_the_address(home: Path) -> None:
    paths = game_day(home)
    app = page()
    assert words(app.info)[0].startswith("Pick a side to start.")
    # The first game still to be played that has a run, and the others beside it but for the one with none.
    games = app.selectbox(key=f"parlay_game_{DAY}")
    assert games.value == TONIGHT and len(games.options) == 3
    assert "No run yet: GSW at LAL." in words(app.caption)
    market = app.selectbox(key=f"parlay_what_{TONIGHT}_0")
    assert list(market.options) == ["Winner", "Spread", "Total points"]
    market.set_value("Winner")
    app = shown(app)
    home_wins, away_wins = sides_of(paths, HOME_WINS, HOME_WINS._replace(outcome="away"))
    assert app.button(key="parlay_add_home").label == f"NYK to win · {format.percent(home_wins.model_prob)}"
    assert app.button(key="parlay_add_away").label == f"BOS to win · {format.percent(away_wins.model_prob)}"
    app.button(key="parlay_add_home").click()
    app = shown(app)
    assert legs_of(app) == [f"{TONIGHT}:h2h::home:"] and app.button(key="parlay_add_home").disabled
    assert tiles(app)["All of them win"] == format.percent(home_wins.model_prob)
    # A second leg goes after it, and the first can be taken out alone.
    app.selectbox(key=f"parlay_whom_{TONIGHT}").set_value(STAR)
    app = shown(app)
    app.button(key="parlay_add_over").click()
    app = shown(app)
    assert len(legs_of(app)) == 2 and legs_of(app)[1].startswith(f"{TONIGHT}:player_")
    app.button(key=f"parlay_drop_{TONIGHT}:h2h::home:").click()
    app = shown(app)
    assert len(legs_of(app)) == 1 and f":{STAR}:over:" in legs_of(app)[0]
    app.button(key="parlay_clear").click()
    app = shown(app)
    assert legs_of(app) == [] and not app.metric


def test_the_pickers_start_at_the_markets_line_and_offer_every_line_priced(home: Path) -> None:
    paths = game_day(home)
    with reading(paths) as db:
        stored = queries.priced_sides(db, NEWS_RUN)
        markets = {
            (bet.market_key, bet.player_id): bet.line
            for bet in queries.edges_for_day(db, DAY)
            if bet.run_id == NEWS_RUN and bet.outcome in ("home", "over") and not bet.is_alternate
        }
    app = page()
    app.selectbox(key=f"parlay_what_{TONIGHT}_0").set_value("Spread")
    app = shown(app)
    line = app.selectbox(key=f"parlay_line_{TONIGHT}_0_Spread")
    assert isinstance(line.value, float) and line.value == markets["spreads", None]
    spreads = [one for one in stored if one.market_key == "spreads"]
    assert len(line.options) == len(spreads) / 2 and str(line.options[line.index or 0]).endswith("(market)")
    # The away side is offered at the same line from its own side.
    home_side, away_side = app.button(key="parlay_add_home").label, app.button(key="parlay_add_away").label
    assert home_side.startswith(f"NYK {format.line(line.value, signed=True)} ·")
    assert away_side.startswith(f"BOS {format.line(-line.value, signed=True)} ·")
    app.selectbox(key=f"parlay_whom_{TONIGHT}").set_value(STAR)
    app = shown(app)
    app.selectbox(key=f"parlay_what_{TONIGHT}_{STAR}").set_value("Points")
    app = shown(app)
    assert app.selectbox(key=f"parlay_line_{TONIGHT}_{STAR}_Points").value == markets["player_points", STAR]


def test_another_game_is_picked_from_and_the_legs_stay(home: Path) -> None:
    game_day(home)
    app = page(HOME_WINS)
    app.selectbox(key=f"parlay_game_{DAY}").set_value(LATER)
    app = shown(app)
    app.selectbox(key=f"parlay_what_{LATER}_0").set_value("Winner")
    app = shown(app)
    app.button(key="parlay_add_away").click()
    app = shown(app)
    assert legs_of(app) == text_of(HOME_WINS, LATER_WINS)


def test_a_parlay_takes_no_more_legs_than_it_can_hold(home: Path) -> None:
    paths = game_day(home)
    with reading(paths) as db:
        sides = [one.key for one in queries.priced_sides(db, NEWS_RUN) if one.outcome == "over"]
    app = page(*sides[: parlay.MOST_LEGS + 3])
    assert legs_of(app) == text_of(*sides[: parlay.MOST_LEGS])
    app.selectbox(key=f"parlay_what_{TONIGHT}_0").set_value("Winner")
    assert shown(app).button(key="parlay_add_home").disabled


# What it says.


def test_the_legs_of_one_game_are_counted_together_beside_their_product(home: Path) -> None:
    paths = game_day(home)
    legs = sides_of(paths, HOME_WINS, STAR_SCORES)
    found = counted(paths, *legs)
    both = found.together
    assert both is not None and found.apart is not None and both.wins >= parlay.SMALL_COUNT
    app = page(HOME_WINS, STAR_SCORES)
    assert tiles(app) == {
        "All of them win": format.percent(both.chance),
        "If they were independent": format.percent(found.apart),
        "Correlation lift": f"{both.chance / found.apart:.2f}x",
        "Fair price": format.american(both.fair_decimal),
    }
    said = " ".join(words(app.caption))
    assert (
        f"{both.wins:,} of 400 simulated games, sampling error {format.percent(both.sampling_error)}" in said
    )
    assert f"{both.fair_decimal:.2f} in decimal" in said and not app.warning
    shown_legs = " ".join(words(app.markdown))
    for leg, alone in zip(legs, found.alone, strict=True):
        assert alone is not None
        assert f"**{bets.name(leg)}**" in shown_legs and f"{alone.wins:,} of {alone.games:,}" in shown_legs
        assert f"**{format.percent(alone.chance)}**" in shown_legs
    assert "BOS at NYK · News run, 6:05 PM" in shown_legs


def test_legs_of_different_games_are_multiplied(home: Path) -> None:
    paths = game_day(home)
    tonight = counted(paths, *sides_of(paths, HOME_WINS, STAR_SCORES)).together
    later = counted(paths, *sides_of(paths, LATER_WINS), run_id="later-am").together
    assert tonight is not None and later is not None
    app = page(HOME_WINS, LATER_WINS, STAR_SCORES)
    assert tiles(app)["All of them win"] == format.percent(tonight.chance * later.chance)
    assert tiles(app)["Fair price"] == format.american(1 / (tonight.chance * later.chance))
    found = rows(app.table, "All win")
    assert [(row["Game"], row["Legs"], row["All win"]) for row in found] == [
        ("BOS at NYK", 2, format.percent(tonight.chance)), ("DEN at HOU", 1, format.percent(later.chance)),
    ]  # fmt: skip
    assert any(one.startswith("Games are simulated separately") for one in words(app.caption))


def test_a_combination_that_wins_in_few_games_is_warned_of_with_its_sampling_error(home: Path) -> None:
    paths = game_day(home)
    tries = [(HOME_WINS, STAR_SCORES._replace(line=line)) for line in (22.5, 25.5, 28.5, 31.5, 34.5, 37.5)]
    counts = [(counted(paths, *sides_of(paths, *legs)).together, legs) for legs in tries]
    found, legs = next(
        (one, legs) for one, legs in counts if one is not None and 0 < one.wins < parlay.SMALL_COUNT
    )
    (said,) = words(page(*legs).warning)
    assert "a small count" in said and f"only {found.wins} of 400 simulated games" in said
    error = math.sqrt(found.chance * (1 - found.chance) / 400)
    assert f"a sampling error of {format.small_percent(error)}" in said
    # Two sides that can't both win have no price.
    app = page(HOME_WINS, HOME_WINS._replace(outcome="away"))
    assert tiles(app)["Fair price"] == "none" and tiles(app)["Correlation lift"] == "0.00x"
    assert "never all win" in words(app.warning)[0]


def test_a_push_is_allowed_for_in_the_price_and_said(home: Path) -> None:
    paths = game_day(home)
    pushes = STAR_SCORES._replace(line=19.0)
    found = counted(paths, *sides_of(paths, HOME_WINS, pushes)).together
    assert found is not None and found.pushes > 0 and found.fair_decimal is not None
    app = page(HOME_WINS, pushes)
    assert tiles(app)["Fair price"] == format.american(found.fair_decimal)
    (said,) = [one for one in words(app.caption) if one.startswith("A push takes its leg out")]
    assert said.endswith(f"the fair price is {format.american(1 / found.chance)}.")
    assert not any("A push takes" in one for one in words(page(HOME_WINS, STAR_SCORES).caption))


def test_legs_with_no_price_that_do_win_are_not_said_never_to(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_day(home)
    monkeypatch.setattr(parlay, "_break_even", lambda _: None)
    app = page(HOME_WINS, STAR_SCORES._replace(line=19.0))
    assert tiles(app)["Fair price"] == "none"
    said = words(app.caption)
    assert "What the pushes pay back covers the stake" in said
    assert "Never wins in a simulated game" not in said
    # The price at a book where a push loses is there all the same.
    assert any(one.startswith("A push takes its leg out") for one in said)


def test_a_player_who_may_sit_is_counted_where_he_plays(home: Path) -> None:
    two_cases_run(game_day(home))
    app = page(STAR_SCORES, LegKey(TONIGHT, "player_points", IN_DOUBT, "over", 8.5))
    (said,) = [one for one in words(app.caption) if "is void" in one]
    assert "over the 240 of 400 simulated games in which everyone named takes the floor" in said


# Files that are gone, and what an old address can hold.


def test_a_game_whose_simulated_games_are_gone_is_named_and_has_single_legs_alone(home: Path) -> None:
    paths = game_day(home)
    with visit(paths) as db:
        db.execute("UPDATE output.projection_runs SET sims_path = NULL WHERE run_id = ?", [NEWS_RUN])
    shutil.rmtree(paths.run_folder(TONIGHT, NEWS_RUN))
    sides = sides_of(paths, HOME_WINS)
    app = page(HOME_WINS, LATER_WINS)
    assert "Simulated games no longer kept: BOS at NYK." in words(app.caption)
    assert TONIGHT not in app.selectbox(key=f"parlay_game_{DAY}").options
    later = counted(paths, *sides_of(paths, LATER_WINS), run_id="later-am").together
    assert later is not None and sides[0].model_prob is not None
    assert tiles(app)["All of them win"] == format.percent(sides[0].model_prob * later.chance)
    # Two of its legs can't be counted together, and there is no chance to show.
    app = page(HOME_WINS, HOME_WINS._replace(market_key="totals", outcome="over", line=sides_line(paths)))
    assert not app.metric and "no longer kept, so its legs can't be counted together" in words(app.warning)[0]


def sides_line(paths: Paths) -> float:
    """A total the newest run of tonight's game was priced at."""
    with reading(paths) as db:
        return next(
            one.line for one in queries.priced_sides(db, NEWS_RUN)
            if one.market_key == "totals" and one.line is not None
        )  # fmt: skip


def test_files_that_are_gone_before_the_database_says_so_break_nothing(home: Path) -> None:
    paths = game_day(home)
    shutil.rmtree(paths.run_folder(TONIGHT, NEWS_RUN))
    app = page(HOME_WINS, STAR_SCORES)
    assert not app.metric and "can't be counted together" in words(app.warning)[0]


def test_an_address_that_makes_no_sense_leaves_the_rest_standing(home: Path) -> None:
    game_day(home)
    app = open_app("parlay")
    good = address.leg_text(HOME_WINS)
    app.query_params["leg"] = [
        "nonsense", f"{TONIGHT}:player_points:star:over:20.5", f"{TONIGHT}:h2h::home:nan", good, good,
        f"{TONIGHT}:player_first_basket:{STAR}:yes:", f"{TONIGHT}:no_such_market::home:",
        "0022500290:h2h::home:", f"{TONIGHT}:player_points::over:20.5",
    ]  # fmt: skip
    app = shown(app)
    assert list(tiles(app)) == ["All of them win", "Fair price"] and legs_of(app) == [good]
    # A player who isn't in the run is said to have nothing to be counted on.
    app = page(HOME_WINS, LegKey(TONIGHT, "player_points", 999, "over", 10.5))
    assert "Player 999 over 10.5 points" in " ".join(words(app.markdown))
    assert not app.metric and "has no simulated game to count one of the legs on" in words(app.warning)[0]


def test_the_legs_are_kept_while_another_page_is_shown_and_left_behind_with_the_day(home: Path) -> None:
    game_day(home)
    app = page(HOME_WINS, STAR_SCORES)
    app.switch_page("views/slate.py")
    app.query_params.pop("leg", None)
    app = shown(app)
    app.switch_page("views/parlay.py")
    app = shown(app)
    assert legs_of(app) == text_of(HOME_WINS, STAR_SCORES)
    app.date_input(key="date").set_value(DAY.replace(day=DAY.day - 1))
    app = shown(app)
    assert legs_of(app) == [] and not app.metric


# The queries.


def test_each_game_has_its_newest_run_that_passed(home: Path) -> None:
    paths = game_day(home)
    with reading(paths) as db:
        found = {one.game_id: one for one in queries.parlay_games(db, DAY)}
        first = queries.parlay_page(db, DAY, NOW, None, ())
    assert {key: one.run_id for key, one in found.items()} == {
        STARTED: "started", TONIGHT: NEWS_RUN, LATER: "later-am", NO_RUN: None,
    }  # fmt: skip
    # The game that has tipped comes first of the day, and is not the one to start from.
    assert first.legs == [] and first.picked == found[TONIGHT] and first.sides
    two_cases_run(paths)
    with reading(paths) as db:
        assert queries.parlay_page(db, DAY, NOW, TONIGHT, ()).picked == next(
            one for one in queries.parlay_games(db, DAY) if one.run_id == TWO_CASES_RUN
        )


def test_the_sides_are_each_line_once_with_the_markets_own_marked(home: Path) -> None:
    paths = game_day(home)
    with reading(paths) as db:
        sides = queries.priced_sides(db, NEWS_RUN)
        count = db.execute(
            "SELECT count(*) FROM output.market_projections WHERE run_id = ?", [NEWS_RUN]
        ).fetchone()
        legs = queries.parlay_legs(db, DAY, [one.key for one in sides[:40]])
        assert queries.priced_sides(db, MORNING_RUN) != sides
    assert len({one.key for one in sides}) == len(sides) == (count or (0,))[0]
    # A leg looked up by its parts is the side it was picked as.
    assert legs == sides[:40]
    marked = [one for one in sides if one.is_market_line]
    assert {one.market_key for one in marked} >= {"spreads", "totals", "player_points"}
    lines = [(one.market_key, one.player_id, one.outcome) for one in marked]
    assert len(lines) == len(set(lines))
    assert sides[0].player_id is None and sides[-1].player_id is not None
