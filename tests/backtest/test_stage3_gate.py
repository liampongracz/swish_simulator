"""The stage 3 gate: stage 3's simulated games against stage 2's on the totals, the fourth quarters of
close games and everything stage 2 was held to, and the walk that collects them."""

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from swish.backtest import simulator
from swish.backtest.cli import _gate, _switches_of
from swish.backtest.errors import BacktestError
from swish.backtest.fourth_quarter import (
    CLOSE,
    EVEN,
    EVERY_GAME,
    Fourth,
    Fourths,
    add_fourth,
    fourth_of,
    fourths_scored,
    join_fourths,
    simulated_fourth,
)
from swish.backtest.gate import AGAINST_BEFORE, FAILED, INCOMPLETE, GateRows
from swish.backtest.market import Closing
from swish.backtest.simulator import Simulated, event_words, gated_on_stage_2, joined
from swish.backtest.stage3_gate import Stage3Gate, better, stage3_gate_of
from swish.common.settings import load_settings
from swish.db import visit
from swish.features import Context
from swish.pricer.settle import Market
from swish.simulator import RunSettings, simulate
from swish.simulator.output import Simulations
from swish.simulator.rates import stand_in
from swish.simulator.record import FEATURE_SWITCHES, FLOW, MATCHUPS, SPACING, STAGE3_LAYERS, SWITCHES
from swish.simulator.rotation import AWAY, HOME
from tests.backtest.test_baseline import run
from tests.helpers import repo_paths, seeded_database
from tests.simulator.helpers import CONFIG, STAGE_3_VALUES, by_start, season, stage_2_context

DAY = date(2025, 1, 2)
STATS = ("points", "rebounds", "assists", "threes", "steals", "blocks", "turnovers")
POINTS = Market("player_points", "player", "full_game", "points", "player_over_under", "props_standard")


@pytest.fixture(scope="module")
def games() -> Simulations:
    """A hundred games of stage 3."""
    return simulate(
        stage_2_context(*STAGE_3_VALUES), RunSettings(stage=3, sims=100), CONFIG, league=stand_in()
    ).simulations


def quarters(sims: Simulations, home: list[int], away: list[int]) -> Simulations:
    """The same games with every one of them scored by quarter as given."""
    periods = np.zeros((sims.games, 2, 4), dtype=np.int64)
    periods[:, HOME], periods[:, AWAY] = home, away
    return replace(sims, periods=periods)


def test_a_real_fourth_quarter_is_read_from_the_points_by_period() -> None:
    fourth = fourth_of({True: [30, 25, 28, 31, 9], False: [28, 27, 20, 25, 12]}, -3.5, 0.25)
    # Overtime is left out of both.
    assert fourth == Fourth(8.0, 56.0, -3.5, 0.25)
    assert fourth_of({True: [30, 25, 28, 31]}, 1.0) is None
    assert fourth_of({True: [30, 25, 28, 31], False: [28, 27, 20]}, 1.0) is None
    assert fourth_of({}, None) is None


def test_the_simulated_fourth_quarters_add_up_with_the_rest_of_the_game(games: Simulations) -> None:
    found = simulated_fourth(games)
    assert found is not None and games.periods is not None
    after, points = found
    regulation = games.periods[:, :, :4].astype(int).sum(axis=2)
    home, away = regulation[:, 0], regulation[:, 1]
    fourths = games.periods[:, :, 3].astype(int)
    np.testing.assert_array_equal(after, (home - fourths[:, 0]) - (away - fourths[:, 1]))
    np.testing.assert_array_equal(points, fourths.sum(axis=1))
    assert simulated_fourth(replace(games, periods=None)) is None


def test_a_close_fourth_is_scored_on_the_simulated_games_that_were_as_close(games: Simulations) -> None:
    periods = np.zeros((games.games, 2, 4), dtype=np.int64)
    # Half the games are level after three and score 50 in the fourth, and half are 30 apart and
    # score 70.
    periods[:50, :, 3], periods[50:, :, 3] = 25, 35
    periods[50:, HOME, 0] = 30
    split = replace(games, periods=periods)
    level = quarters(games, [0, 0, 0, 30], [0, 0, 0, 30])
    fourths = Fourths()
    add_fourth(fourths, DAY, split, level, Fourth(8.0, 52.0, 6.5))
    # Within 8 after the third: the 50 level games alone, 2 from the real 52, against 8 for the other.
    close = fourths.sets[CLOSE]
    assert close.miss.players[DAY] == pytest.approx(2.0) and close.miss.league[DAY] == pytest.approx(8.0)
    assert close.ranged.players[DAY] == pytest.approx(2.0)
    # Every game counts for the others: the average is 60, and stage 1 had it 6.5 apart.
    every = fourths.sets[EVERY_GAME]
    assert every.miss.players[DAY] == pytest.approx(8.0) and not fourths.sets[EVEN].games
    # One more point apart after the third and it isn't a close one; within 6 before the tip, an even one.
    add_fourth(fourths, DAY, split, level, Fourth(-9.0, 52.0, -6.0))
    assert [len(fourths.sets[name].games) for name in (CLOSE, EVEN, EVERY_GAME)] == [1, 1, 2]
    # A version with too few games as close can't be scored on it, and the game is counted out.
    apart = quarters(games, [30, 0, 0, 30], [0, 0, 0, 30])
    add_fourth(fourths, DAY, split, apart, Fourth(0.0, 52.0, None))
    assert fourths.left_out == {CLOSE: 1} and len(fourths.sets[CLOSE].games) == 1
    scored = fourths_scored(fourths)
    assert scored[CLOSE].real == 52.0 and (scored[CLOSE].new, scored[CLOSE].old) == (50.0, 60.0)
    assert scored[EVERY_GAME].games == 3


def test_the_fourth_quarters_of_dates_apart_are_joined(games: Simulations) -> None:
    whole, parts = Fourths(), (Fourths(), Fourths())
    other = quarters(games, [25, 25, 25, 25], [25, 25, 25, 25])
    for at, part in enumerate(parts):
        real = Fourth(2.0, 50.0 + at, 1.0, 0.4)
        for kept in (whole, part):
            add_fourth(kept, DAY + timedelta(days=at), games, other, real)
    together = Fourths()
    for part in parts:
        join_fourths(together, part)
    assert together == whole


def rows_with(
    total: tuple[float, float], close: tuple[float, float], minutes: tuple[float, float]
) -> GateRows:
    """Forty dates of a game each, with stage 3's loss and stage 2's of the total's CRPS, the close
    fourth quarter's miss and CRPS, and everything else a gate holds, a little apart by the date."""
    rows = GateRows()
    for at in range(40):
        day, more = DAY + timedelta(days=at), 0.001 * (at % 2)
        for name in ("minutes", *STATS):
            rows.lines[name].add_losses(day, minutes[0] + more, minutes[1])
            rows.ranged[name].add_losses(day, minutes[0] + more, minutes[1])
        for name in ("margin", "total"):
            rows.games[name].add_losses(day, 10.0 + more, 10.0)
        rows.ranged["margin"].add_losses(day, 7.0 + more, 7.0)
        rows.ranged["total"].add_losses(day, total[0] + more, total[1])
        rows.props[AGAINST_BEFORE].add_losses(day, 0.69 + more, 0.69)
        kept = rows.fourths.sets[CLOSE]
        kept.miss.add_losses(day, close[0] + more, close[1])
        kept.ranged.add_losses(day, close[0] + more, close[1])
        kept.games.append((56.0, 55.0, 53.0, 0.5, 0.7))
    return rows


COVERED = dict.fromkeys(("minutes", *STATS, "margin", "total"), (50, 80, 100))


def test_stage_3_has_to_beat_stage_2_on_totals_and_close_fourths_and_lose_nowhere() -> None:
    gate = stage3_gate_of(rows_with((9.9, 10.0), (5.9, 6.0), (4.0, 4.0)), COVERED)
    assert gate.passed and isinstance(gate, Stage3Gate)
    # Better on three scores; no worse on 8 by two scores each, the margin's two, the total's miss
    # and the props; and ten ranges.
    assert len(gate.verdicts) == 3 + 16 + 3 + 1 + 10
    assert gate.fourths[CLOSE].games == 40 and gate.fourths[CLOSE].new_inside == (1.0, 1.0)

    def failed(rows: GateRows) -> list[str]:
        found = stage3_gate_of(rows, COVERED)
        assert found.status == FAILED
        return [one.what for one in found.verdicts if one.passed is False]

    # As good as stage 2 isn't better: the totals and the close fourths each have to be shown lower.
    assert failed(rows_with((10.0, 10.0), (5.9, 6.0), (4.0, 4.0))) == ["total: CRPS better than stage 2"]
    assert failed(rows_with((9.9, 10.0), (6.0, 6.0), (4.0, 4.0))) == [
        "close 4th quarters: CRPS better",
        "close 4th quarters: miss better",
    ]
    # A player score worse by more than a hundredth of stage 2's loses the gate.
    worse = failed(rows_with((9.9, 10.0), (5.9, 6.0), (4.1, 4.0)))
    assert len(worse) == 16 and all("no worse than stage 2" in what for what in worse)
    # A gate with no close fourth quarter to score is incomplete, never passed.
    without = rows_with((9.9, 10.0), (5.9, 6.0), (4.0, 4.0))
    without.fourths = Fourths()
    assert stage3_gate_of(without, COVERED).status == INCOMPLETE


def test_better_is_lower_in_95_percent_of_the_resamples() -> None:
    compared = rows_with((9.9, 10.0), (5.9, 6.0), (4.0, 4.0)).ranged["total"].compared()
    assert compared is not None
    assert better(replace(compared, wins=0.95)) and not better(replace(compared, wins=0.949))


def test_stage_2_keeps_what_it_was_signed_off_with(home: Path) -> None:
    settings = load_settings(repo_paths(home))
    second = settings.simulator.at_stage(2)
    assert (second.rate_weight, second.pace_weight, second.team_night_spread) == (0.7, 0.8, 0.0)
    assert (second.reconcile_points_per_log_odds, second.reconcile_possessions_per_log_odds) == (0.44, 5.0)
    assert (second.game_pace_spread, second.game_night_spread) == (0.022, 4.85)
    assert settings.simulator.at_stage(3) == settings.simulator != second
    # The rest is the run's own, its pilots and its seed among them.
    moved = settings.simulator.model_copy(update={"rate_weight": 0.2, "base_seed": 7, "reconcile_sims": 40})
    third = moved.at_stage(2)
    assert (third.rate_weight, third.base_seed, third.reconcile_sims) == (0.7, 7, 40)

    third_blend, second_blend = settings.pricer.blend, settings.pricer.at_stage(2).blend
    assert settings.pricer.at_stage(3) == settings.pricer and set(second_blend) == set(third_blend)
    # Stage 1 never had weights of its own. Its runs were priced with these.
    assert settings.pricer.at_stage(1).blend == second_blend
    assert (second_blend["player_points"], second_blend["player_steals"]) == (0.16, 0.30)
    assert (third_blend["player_points"], third_blend["player_steals"]) == (0.13, 0.34)


def test_a_game_is_collected_with_stage_3_in_the_new_ones_place(games: Simulations) -> None:
    context = stage_2_context(*STAGE_3_VALUES)
    second = simulate(context, RunSettings(stage=2, sims=100), CONFIG, league=stand_in()).simulations
    rows = GateRows()
    team, player = int(games.roster.team_ids[HOME]), int(games.roster.player_ids[HOME][0])
    results = [("g", team, player, 1800, 20.0, 5.0, 5.0, 2.0, 1.0, 0.0, 2.0)]
    box = [("g", team, True, 4, 110.0), ("g", 2, False, 4, 104.0)]
    closing = [Closing(POINTS, player, "over", 17.5, 0.5)]
    fourth = Fourth(3.0, 55.0, 2.0)
    gated_on_stage_2(rows, DAY, 2024, games, second, results, box, closing, fourth)
    assert rows.games["total"].players[DAY] == pytest.approx(abs(float(games.total.mean()) - 214))
    assert rows.games["total"].league[DAY] == pytest.approx(abs(float(second.total.mean()) - 214))
    assert rows.lines["points"].rows[DAY] == rows.props[AGAINST_BEFORE].rows[DAY] == 1
    assert len(rows.milestones["double_double"]) == 1
    assert len(rows.fourths.sets[EVERY_GAME].games) == 1
    # Walks of dates apart are joined with their stage and their fourth quarters.
    parts = [Simulated("afternoon", stage=3, sims=100, games=1) for _ in range(2)]
    for at, part in enumerate(parts):
        gated_on_stage_2(
            part.gate, DAY + timedelta(days=at), 2024, games, second, results, box, closing, fourth
        )
    whole = joined(parts)
    assert whole.stage == 3 and len(whole.gate.fourths.sets[EVERY_GAME].games) == 2


def test_the_gate_is_printed_for_the_stage_walked(capsys: pytest.CaptureFixture[str]) -> None:
    walked = Simulated("afternoon", stage=3, sims=100, games=40)
    walked.gate = rows_with((9.9, 10.0), (5.9, 6.0), (4.0, 4.0))
    _gate(walked)
    shown = capsys.readouterr().out
    assert "The stage 3 gate: stage 3 beats stage 2" in shown and "incomplete" in shown
    assert "within 8 after the third: 40 games, 56.0 points real" in shown
    assert "5.901 against 6.000" in shown


def test_stage_3_offers_its_layers_and_stage_2s_features_to_the_backward_pass() -> None:
    two, three = event_words(CONFIG), event_words(CONFIG, 3)
    assert set(three) - set(two) >= {FLOW, MATCHUPS, *FEATURE_SWITCHES}
    assert set(two) < set(three) <= set(SWITCHES)
    # What was dropped before the loop had it has nothing to switch.
    assert set(STAGE3_LAYERS) - set(three) == {"mismatch", "familiarity"}
    assert _switches_of("spacing,flow", True, CONFIG, 3) == [FLOW, SPACING]
    with pytest.raises(BacktestError, match=r"names some of .* at stage 2"):
        _switches_of("flow", True, CONFIG)
    with pytest.raises(BacktestError, match="names mismatch, which the settings or the loop leave off"):
        _switches_of("mismatch,flow", True, CONFIG, 3)


@pytest.mark.slow
def test_the_command_plays_a_season_at_stage_3_and_prints_the_gate_and_the_backward_pass(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Five made-up games walked as the sign-off walks a season's, from the command to the file it
    writes. Only the feature builder and the league's rates are stand-ins."""
    paths = seeded_database(home)
    real = season(paths, 5)
    points = real.periods
    assert points is not None
    with visit(paths) as db:
        # They were written as games of the season held back.
        db.execute(
            "UPDATE core.games SET season = 2024, game_date = DATE '2024-11-04', "
            "tip_at = TIMESTAMPTZ '2024-11-04 19:30-05:00'"
        )
        for game, (game_id,) in enumerate(
            db.execute("SELECT game_id FROM core.games ORDER BY game_id").fetchall()
        ):
            for team in (HOME, AWAY):
                db.execute(
                    "UPDATE core.team_games SET period_points = ? WHERE game_id = ? AND is_home = ?",
                    [points[game, team, : 4 + real.overtimes[game]].tolist(), game_id, team == HOME],
                )
    made = stage_2_context(*STAGE_3_VALUES)

    def context_from(known: Any, registry: Any, game_id: str, *, stage: int) -> Context:
        assert stage == 3
        return replace(made, stage=3, game=replace(made.game, game_id=game_id))

    monkeypatch.setattr(simulator, "context_from", context_from)
    monkeypatch.setattr(simulator, "count_rates", lambda db, season: by_start())
    run("db", "copy")
    asked = ("--stage", "3", "--from", "2024-11-04", "--to", "2024-11-04", "--sims", "40", "--pilot", "40")
    shown = run("backtest", "simulator", *asked, "--switch", "flow,held_subs")
    lines = [line.strip() for line in shown.splitlines()]
    assert "Played 5 games on 1 dates, 2024-11-04 to 2024-11-04, 40 times each at stage 3" in shown
    assert "Every run check passed." in lines
    # The switches played are the only ones with a column.
    heads = [line.split() for line in lines if line.startswith("All in")]
    assert heads == [["All", "in", "No", "held", "subs", "No", "flow"]] * 2
    assert "The stage 3 gate: stage 3 beats stage 2" in shown
    [total] = [line for line in lines if "total: CRPS better than stage 2" in line]
    [close] = [line for line in lines if "close 4th quarters: CRPS better" in line]
    after_three = points[:, :, :3].sum(axis=2)
    assert (np.abs(after_three[:, HOME] - after_three[:, AWAY]) <= 8).any()
    assert "against" in total and "against" in close
    for switch in ("No held subs (held_subs)", "No flow (flow)"):
        assert switch in lines
    assert sum(line.startswith("every 4th") for line in lines) == 2
    assert "team-games-stage-3-2024-11-04-to-2024-11-04-pre_tip.csv" in shown
