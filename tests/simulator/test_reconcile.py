"""The reconciliation pass (S5): a run's scoring and pace moved toward the team anchors."""

from typing import Any

import pytest

from swish.simulator import reconcile
from swish.simulator.output import Simulations
from swish.simulator.rates import stand_in
from swish.simulator.reconcile import FLAGGED_AT, Figures
from swish.simulator.record import PLAYERS, RECONCILIATION, RunSettings
from swish.simulator.run import simulate
from tests.models.test_baseline import context
from tests.simulator.helpers import CONFIG, stage_2_context

SMALL = CONFIG.model_copy(update={"block_size": 100, "sims": 300, "reconcile_sims": 300})


def run(config: Any = SMALL, **settings: Any) -> tuple[Simulations, dict[str, Any]]:
    made = simulate(stage_2_context(), RunSettings(stage=2, **settings), config, league=stand_in())
    assert made.record.checks_passed, made.record.checks
    return made.simulations, made.record.checks


def test_the_target_is_the_bottom_up_figure_moved_toward_the_top_down_by_the_weights() -> None:
    bottom, top = Figures(110.0, 106.0, 98.0), Figures(116.0, 104.0, 100.0)
    assert reconcile.blend(bottom, top, 0.0, 0.0) == bottom
    assert reconcile.blend(bottom, top, 1.0, 1.0) == top
    assert reconcile.blend(bottom, top, 0.5, 0.25) == Figures(113.0, 105.0, 98.5)
    # A forecast's margin and total are its rates over its possessions.
    assert top.margin == pytest.approx(12.0) and top.total == pytest.approx(220.0)


def test_the_levers_are_a_make_shift_for_each_team_and_one_scale_on_the_length_of_a_chance() -> None:
    bottom, target = Figures(110.0, 106.0, 98.0), Figures(112.0, 105.0, 100.0)
    more_makes, longer = reconcile.levers(bottom, target, 0.4)
    # Two points for each 100 possessions at 0.4 a possession for each 1 of log odds is 0.05.
    assert more_makes == pytest.approx([0.05, -0.025])
    # Two more possessions a team take chances 2% shorter.
    assert longer == pytest.approx([0.98, 0.98])
    still, same = reconcile.levers(bottom, bottom, 0.4)
    assert not still.any() and (same == 1.0).all()
    # Makes up by 0.0125 on average add a possession at 80 a log odds, which the length takes back.
    _, paced = reconcile.levers(bottom, target, 0.4, 80.0)
    assert paced == pytest.approx([99.0 / 100.0] * 2)


def test_the_bottom_up_figures_are_a_runs_points_over_its_possessions() -> None:
    sims, _ = run(layers_off=(RECONCILIATION,))
    figures = reconcile.bottom_up(sims)
    assert sims.possessions is not None
    possessions = sims.possessions.sum(axis=2)
    assert figures.home == pytest.approx(100 * sims.points[:, 0].sum() / possessions[:, 0].sum())
    assert figures.away == pytest.approx(100 * sims.points[:, 1].sum() / possessions[:, 1].sum())
    assert figures.pace == pytest.approx(possessions.mean())


def test_the_top_down_figures_are_stage_1s_and_a_context_without_the_anchors_has_none() -> None:
    top = reconcile.top_down(stage_2_context())
    assert top is not None
    # The test's anchors: Denver at home, 114 on offense and 109 on defense, the Lakers 108 and
    # 113, a league of 110, a home edge of 4 and paces of 102 and 97 around a league's 100.
    assert top.home == pytest.approx(114 + 113 - 110 + 2)
    assert top.away == pytest.approx(108 + 109 - 110 - 2)
    assert top.pace == pytest.approx(99.0)
    assert reconcile.top_down(context()) is None


def test_a_run_lands_its_scoring_and_pace_near_the_target_and_records_how_near() -> None:
    whole = SMALL.model_copy(
        update={"rate_weight": 1.0, "pace_weight": 1.0, "sims": 2000, "reconcile_sims": 1000}
    )
    _, checks = run(whole)
    written = checks["reconciliation"]
    bottom, top, landed = (Figures(**written[name]) for name in ("bottom_up", "top_down", "landed"))
    assert written["target"] == pytest.approx(written["top_down"]) and written["pilot"] == 1000
    # All the way to the anchors: each team's rate lands within the noise of a 1,000-game pilot and
    # a 2,000-game run (about 0.4 and 0.3 points for each 100 possessions) of them, from 4 to 8 away.
    for side in ("home", "away"):
        assert abs(getattr(bottom, side) - getattr(top, side)) > 4.0
        assert abs(getattr(landed, side) - getattr(top, side)) < 1.5
    assert abs(bottom.pace - top.pace) > 3.0 and abs(landed.pace - top.pace) < 0.5
    assert written["gap"] == pytest.approx(
        {key: getattr(landed, key) - getattr(top, key) for key in ("home", "away", "pace")}
    )
    assert written["flagged"] is (max(abs(landed.home - top.home), abs(landed.away - top.away)) > FLAGGED_AT)
    assert written["more_makes"][0] > 0 > written["more_makes"][1]


def test_with_no_weight_or_switched_off_a_run_plays_as_it_would_unreconciled() -> None:
    plain, checks = run(layers_off=(RECONCILIATION,))
    assert "reconciliation" not in checks
    nothing, still = run(SMALL.model_copy(update={"rate_weight": 0.0, "pace_weight": 0.0}))
    assert still["reconciliation"]["more_makes"] == [0.0, 0.0] and still["reconciliation"]["longer"] == 1.0
    assert nothing.digest() == plain.digest()
    moved, _ = run()
    assert moved.digest() != plain.digest()
    # A short run plays the first games of a long one: the pilot doesn't depend on the run's size.
    short, _ = run(sims=100)
    assert (short.points == moved.points[:100]).all()


def test_a_run_at_the_leagues_rates_is_not_reconciled() -> None:
    _, checks = run(layers_off=(PLAYERS,))
    assert "reconciliation" not in checks


def test_the_record_flags_a_run_that_lands_more_than_half_a_point_from_its_target() -> None:
    figures = reconcile.Reconciled(
        bottom_up=Figures(110.0, 106.0, 98.0),
        top_down=Figures(112.0, 104.0, 100.0),
        rate_weight=0.5,
        pace_weight=0.5,
        target=Figures(111.0, 105.0, 99.0),
        more_makes=(0.025, -0.025),
        longer=98.0 / 99.0,
        pilot=1000,
    )
    near = figures.written(Figures(111.3, 104.6, 99.2))
    assert near["flagged"] is False and near["gap"] == pytest.approx({"home": 0.3, "away": -0.4, "pace": 0.2})
    assert figures.written(Figures(111.0, 105.6, 99.0))["flagged"] is True
    assert "landed" not in figures.written() and figures.written()["longer"] == pytest.approx(98 / 99)
