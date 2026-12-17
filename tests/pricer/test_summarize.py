"""Part 1: projections and priced lines from stage 1's drawn lines and stage 2's played games."""

from functools import cache

import numpy as np
import pytest

from swish.common import PricerSettings
from swish.pricer.checks import check_projections, check_shares, failed
from swish.pricer.model import Model
from swish.pricer.stats import NOTHING_DRAWN, PLAYER_STATS, counted
from swish.pricer.summarize import LinePrice, Projection, priced_lines, projections, summary_of
from swish.simulator.output import Simulations
from tests.pricer.helpers import (
    AWAY_PLAYERS,
    CONFIG,
    HOME_PLAYERS,
    HOME_TEAM,
    MARKETS,
    built,
    played,
    stage_one,
)


@cache
def stage_2() -> Simulations:
    return played(400)


def rows_by(rows: list[Projection]) -> dict[tuple[str, str, str, str], Projection]:
    return {(row.entity_type, row.entity_id, row.stat_name, row.period): row for row in rows}


def test_a_players_summary_is_over_the_games_he_took_the_floor_in() -> None:
    sims = stage_one()
    found = rows_by(projections(Model(sims), MARKETS, CONFIG))
    seconds = sims.stat("seconds")[:, 0, 4]
    points = sims.stat("points")[:, 0, 4]
    row = found["player", str(HOME_PLAYERS[4]), "points", "full_game"]
    played_in = seconds > 0
    assert row.p_plays == pytest.approx(played_in.mean())
    assert row.summary.mean == pytest.approx(points[played_in].mean())
    assert row.summary.sd == pytest.approx(points[played_in].std())
    assert row.summary.p90 == pytest.approx(np.percentile(points[played_in], 90))
    minutes = found["player", str(HOME_PLAYERS[4]), "minutes", "full_game"]
    assert minutes.summary.mean == pytest.approx((seconds[played_in] / 60).mean())
    # Points plus rebounds plus assists, counted game by game.
    both = found["player", str(HOME_PLAYERS[4]), "points_rebounds_assists", "full_game"]
    added = (points + sims.stat("rebounds")[:, 0, 4] + sims.stat("assists")[:, 0, 4])[played_in]
    assert both.summary.mean == pytest.approx(added.mean())


def test_stage_1_reads_its_own_names_skips_what_nothing_was_drawn_for_and_has_no_double_doubles() -> None:
    sims = stage_one()
    found = rows_by(projections(Model(sims), MARKETS, CONFIG))
    last = str(AWAY_PLAYERS[-1])
    assert ("player", last, "points", "full_game") in found
    # Stage 1 had no rate of his steals: no steals, and no sum with them.
    assert ("player", last, "steals", "full_game") not in found
    assert ("player", last, "blocks_steals", "full_game") not in found
    assert not any(key[2] in ("double_double", "triple_double", "field_goals_made") for key in found)
    steals = counted(sims, "steals")
    assert steals is not None and not steals.known[sims.stat("seconds")[:, 1, -1] > 0, 1, -1].any()
    assert (sims.stat("steals")[:, 1, -1] == NOTHING_DRAWN).any()


def test_stage_2_is_read_from_the_box_scores_columns_and_adds_up() -> None:
    sims = stage_2()
    model = Model(sims)
    rows = projections(model, MARKETS, CONFIG)
    found = rows_by(rows)
    player = str(HOME_PLAYERS[0])
    rebounds = found["player", player, "rebounds", "full_game"]
    played_in = sims.stat("seconds")[:, 0, 0] > 0
    both = (sims.stat("oreb") + sims.stat("dreb"))[:, 0, 0][played_in]
    assert rebounds.summary.mean == pytest.approx(both.mean())
    for stat in ("double_double", "triple_double", "field_goals_made", "free_throws_attempted", "fouls"):
        assert ("player", player, stat, "full_game") in found
    team = str(HOME_TEAM)
    assert found["team", team, "points", "first_half"].summary.mean == pytest.approx(
        sims.periods[:, 0, :2].sum(axis=1).mean() if sims.periods is not None else 0
    )
    assert found["team", team, "win", "full_game"].summary.mean == pytest.approx(np.mean(sims.margin > 0))
    assert ("game", sims.game_id, "pace", "full_game") in found
    assert ("game", sims.game_id, "fair_spread", "full_game") in found
    assert failed(check_projections(model, rows)) == []


def test_a_player_whose_minutes_turn_on_an_uncertain_teammate_has_two_peaks() -> None:
    games = 2000
    random = np.random.default_rng(5)
    shape = (games, 2, len(HOME_PLAYERS))
    seconds = np.full(shape, 1200)
    # The home team's second player is in uniform in half the games. Its third plays 31 minutes
    # when he sits and 24 when he plays, and its fourth 20 either way.
    sitting = random.random(games) < 0.5
    active = np.ones(shape, dtype=bool)
    active[:, 0, 1] = ~sitting
    seconds[:, 0, 1] = np.where(sitting, 0, 1800)
    seconds[:, 0, 2] = np.where(sitting, 31, 24) * 60 + random.integers(-120, 120, games)
    seconds[:, 0, 3] = 1200 + random.integers(-120, 120, games)
    sims = built({"seconds": seconds}, np.tile([110, 100], (games, 1)), active=active)
    found = rows_by(projections(Model(sims), MARKETS, CONFIG))
    assert found["player", str(HOME_PLAYERS[2]), "minutes", "full_game"].is_bimodal
    assert not found["player", str(HOME_PLAYERS[3]), "minutes", "full_game"].is_bimodal
    # The threshold is a setting.
    strict = PricerSettings(bimodal_shift=5.0)
    assert not rows_by(projections(Model(sims), MARKETS, strict))[
        "player", str(HOME_PLAYERS[2]), "minutes", "full_game"
    ].is_bimodal


def test_game_lines_are_priced_around_the_market_and_props_at_every_posted_line() -> None:
    model = Model(stage_2())
    posted = {
        ("spreads", None): [-4.5, -4.5, -5.0],
        ("totals", None): [221.5],
        ("player_points", HOME_PLAYERS[0]): [18.5, 19.5],
        ("player_points_alternate", HOME_PLAYERS[0]): [24.5, 29.5],
    }
    lines = priced_lines(model, MARKETS.values(), posted, CONFIG)
    spreads = sorted(
        {one.line or 0.0 for one in lines if one.market_key == "spreads" and one.outcome == "home"}
    )
    assert spreads[0] == -10.5 and spreads[-1] == 1.5 and -5.0 in spreads and len(spreads) == 25
    assert {one.line for one in lines if one.market_key == "spreads" and one.outcome == "away"} == {
        -line for line in spreads
    }
    points = {
        one.line for one in lines if one.market_key == "player_points" and one.player_id == HOME_PLAYERS[0]
    }
    fair = model.fair(MARKETS["player_points"], HOME_PLAYERS[0])
    assert points == {18.5, 19.5, fair}
    alternate = {one.line for one in lines if one.market_key == "player_points_alternate"}
    assert alternate == {24.5, 29.5}
    # Every player has a fair line on each standard prop without odds, and the first-quarter
    # markets aren't priced.
    assert any(one.market_key == "player_steals" and one.player_id == AWAY_PLAYERS[0] for one in lines)
    assert not any(one.market_key.endswith("_q1") for one in lines)
    assert any(one.market_key == "player_double_double" and one.outcome == "yes" for one in lines)
    assert failed(check_shares(lines, MARKETS)) == []
    # A backtest keeps the posted lines alone.
    posted_only = priced_lines(model, MARKETS.values(), posted, CONFIG, only_posted=True)
    assert {(one.market_key, one.line) for one in posted_only if one.outcome in ("home", "over")} == {
        ("spreads", -5.0), ("spreads", -4.5), ("totals", 221.5), ("player_points", 18.5),
        ("player_points", 19.5), ("player_points_alternate", 24.5), ("player_points_alternate", 29.5),
    }  # fmt: skip


def test_without_odds_the_game_lines_are_priced_around_the_models_fair_line() -> None:
    model = Model(stage_2())
    lines = priced_lines(model, [MARKETS["totals"]], {}, CONFIG)
    fair = model.fair(MARKETS["totals"])
    assert fair is not None
    assert {one.line for one in lines} == {fair + step / 2 for step in range(-12, 13)}


def test_the_checks_catch_shares_out_of_order_or_out_of_step() -> None:
    model = Model(stage_2())
    lines = priced_lines(model, [MARKETS["totals"]], {("totals", None): [220.5]}, CONFIG, only_posted=True)
    over = next(one for one in lines if one.outcome == "over")
    broken = [*lines, LinePrice("totals", None, "over", 230.5, over.shares)]
    assert failed(check_shares(broken, MARKETS)) == []
    harder = LinePrice(
        "totals", None, "over", 230.5, type(over.shares)(over.shares.wins + 1, 0, over.shares.losses)
    )
    names = {one.name for one in failed(check_shares([*lines, harder], MARKETS))}
    assert names == {"order"}
    lopsided = LinePrice("totals", None, "under", 220.5, over.shares)
    names = {one.name for one in failed(check_shares([over, lopsided], MARKETS))}
    assert names == {"sides mirror"}


def test_every_statistic_has_its_summary_in_order() -> None:
    values = np.array([0, 1, 1, 2, 3, 5, 8, 13])
    summary = summary_of(values)
    assert summary.p10 is not None and summary.p90 is not None
    assert summary.p10 <= summary.p25 <= summary.p50 <= summary.p75 <= summary.p90  # type: ignore[operator]
    assert set(PLAYER_STATS) >= {"minutes", "points", "threes_made", "blocks_steals"}
