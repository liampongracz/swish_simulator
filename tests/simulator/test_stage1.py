"""Stage 1: the baseline's scores and lines drawn into simulated games, held to the baseline."""

import numpy as np
import pytest

from swish.features import Value
from swish.features.box_rates import AT_A_TIME, in_of
from swish.models import player_ranges, team_scores
from swish.simulator import stage1
from swish.simulator.checks import DRAWN, all_passed, check
from swish.simulator.errors import SimulatorError
from swish.simulator.output import Simulations, join
from swish.simulator.rotation import AWAY, HOME
from tests.features.helpers import LAKERS, NUGGETS
from tests.models.test_baseline import ANCHORS, context, roster
from tests.simulator.helpers import CONFIG, SEED, STAR, stage_1_context

GAMES = 20_000


@pytest.fixture(scope="module")
def drawn() -> Simulations:
    return stage1.draw(stage1.prepare(stage_1_context(), CONFIG), GAMES, SEED, 0)


def test_a_context_is_read_once_into_what_the_draws_need() -> None:
    made = stage_1_context()
    prepared = stage1.prepare(made, CONFIG)
    scores = team_scores(made)
    assert scores is not None
    assert (prepared.margin, prepared.total) == (scores.margin, scores.total)
    assert (prepared.margin_spread, prepared.total_spread) == (12.5, CONFIG.total_spread)
    # Denver is at home, so its players have the first team's places.
    assert prepared.roster.team_ids == (NUGGETS, LAKERS)
    assert prepared.roster.player_ids.tolist() == [list(range(101, 109)), list(range(1, 9))]
    assert (prepared.playing == 1.0).all() and (prepared.entering == 1.0).all()
    assert prepared.minutes.shape == (2, 8, 100) and prepared.minutes.mean(axis=2) == pytest.approx(30.0)
    assert prepared.parts["points"][AWAY][0] is not None and prepared.parts["points"][AWAY][1] is None
    assert prepared.parts["steals"][HOME][0] is None
    expected = stage1.expected_lines(prepared)
    assert expected["points"][:, 0] == pytest.approx(STAR["points"] * 30.0)
    assert np.isnan(expected["points"][:, 1:]).all()


def test_the_contexts_own_spread_of_a_total_is_used_where_it_has_one() -> None:
    prepared = stage1.prepare(stage_1_context(Value("I1", "total_spread", number=21.0)), CONFIG)
    assert prepared.total_spread == 21.0


def test_a_context_without_the_anchors_or_five_players_a_team_is_refused() -> None:
    with pytest.raises(SimulatorError, match="lacks the team anchors"):
        stage1.prepare(context(*roster(full=30.0)), CONFIG)
    with pytest.raises(SimulatorError, match="lacks the team anchors"):
        stage1.prepare(context(*ANCHORS, *roster(full=30.0)), CONFIG)
    # The Lakers have their eight, and Denver nobody.
    with pytest.raises(SimulatorError, match=f"gives minutes to 0 players of team {NUGGETS}"):
        stage1.prepare(
            context(*ANCHORS, Value("I1", "margin_spread", number=12.5), *roster(full=30.0)), CONFIG
        )


def test_the_scores_are_drawn_around_the_baselines_and_never_level(drawn: Simulations) -> None:
    scores = team_scores(stage_1_context())
    assert scores is not None
    # Four standard errors either side: 12.5 and 18.5 over the root of 20,000 games.
    assert drawn.margin.mean() == pytest.approx(scores.margin, abs=0.36)
    assert drawn.total.mean() == pytest.approx(scores.total, abs=0.53)
    assert drawn.margin.std() == pytest.approx(12.5, abs=0.3) and drawn.total.std() == pytest.approx(
        18.5, abs=0.4
    )
    assert (drawn.margin != 0).all() and drawn.points.min() > 50
    # The two are drawn apart, and the total is the wider, so the two scores rise and fall together.
    assert np.corrcoef(drawn.points[:, HOME], drawn.points[:, AWAY])[0, 1] > 0.2
    assert drawn.overtimes.sum() == 0 and drawn.periods is None and drawn.possessions is None


def test_a_players_counts_fall_as_the_baselines_ranges_say(drawn: Simulations) -> None:
    star = next(one for one in player_ranges(stage_1_context()) if one.player_id == 1)
    for stat in STAR:
        counts = drawn.stat(stat)[:, AWAY, 0]
        chances = np.asarray(star.chances[stat])
        seen = np.bincount(counts, minlength=len(chances))[: len(chances)] / GAMES
        assert np.abs(seen - chances).max() < 0.012, stat
        assert counts.mean() == pytest.approx(STAR[stat] * 30.0, rel=0.03)
    # His minutes are one of the hundred the ranges are worked out over, to the second.
    seconds = drawn.stat("seconds")[:, AWAY, 0]
    assert seconds.mean() / 60 == pytest.approx(30.0, abs=0.15) and seconds.min() >= 20 * 60
    assert len(np.unique(seconds)) <= 100


def test_points_are_made_one_two_and_three_at_a_time_where_the_league_says_so() -> None:
    sizes = [
        Value("C12", in_of("points", size), number=share)
        for size, share in zip(AT_A_TIME, (0.2, 0.5, 0.3), strict=True)
    ]
    made = stage_1_context(*sizes)
    star = next(one for one in player_ranges(made) if one.player_id == 1)
    points = stage1.draw(stage1.prepare(made, CONFIG), GAMES, SEED, 0).stat("points")[:, AWAY, 0]
    chances = np.asarray(star.chances["points"])
    seen = np.bincount(points, minlength=len(chances))[: len(chances)] / GAMES
    assert np.abs(seen - chances).max() < 0.012 and points.mean() == pytest.approx(22.5, rel=0.03)


def test_a_statistic_with_no_rate_is_marked_and_not_drawn_as_nothing(drawn: Simulations) -> None:
    assert (drawn.stat("steals") == stage1.NOTHING_DRAWN).all()
    assert (drawn.stat("points")[:, :, 1:] == stage1.NOTHING_DRAWN).all()
    assert (drawn.stat("points")[:, :, 0] >= 0).all()
    assert [one.name for one in check(drawn)] == list(DRAWN) and all_passed(check(drawn))


def test_a_player_in_doubt_is_in_uniform_as_often_as_his_chance() -> None:
    prepared = stage1.prepare(stage_1_context(chances={1: 0.4}), CONFIG)
    assert prepared.playing[AWAY, 0] == 0.4 and prepared.entering[AWAY, 0] == 1.0
    sims = stage1.draw(prepared, GAMES, SEED, 0)
    active = sims.active[:, AWAY, 0]
    assert active.mean() == pytest.approx(0.4, abs=0.014) and sims.active[:, AWAY, 1:].all()
    # A game he sits has an empty line, and the others his usual one.
    assert (sims.lines[~active, AWAY, 0] == 0).all()
    assert sims.stat("points")[active, AWAY, 0].mean() == pytest.approx(22.5, rel=0.03)
    assert (sims.stat("seconds")[active, AWAY, 0] > 0).all() and all_passed(check(sims))


def test_the_projected_starters_start_the_games_they_enter() -> None:
    # The first five Lakers have started every game, and the other three none.
    shares = [
        Value("B2", "started_share", team_id=LAKERS, player_id=player, number=float(player <= 5))
        for player in range(1, 9)
    ]
    with_starters = stage_1_context(*shares)
    sims = stage1.draw(stage1.prepare(with_starters, CONFIG), 500, SEED, 0)
    assert sims.started[:, AWAY, :5].all() and not sims.started[:, AWAY, 5:].any()


def test_the_same_seed_repeats_and_a_2000_run_is_the_first_block_of_10000() -> None:
    prepared = stage1.prepare(stage_1_context(), CONFIG)
    first = stage1.draw(prepared, 2_000, SEED, 0)
    assert first.digest() == stage1.draw(prepared, 2_000, SEED, 0).digest()
    assert first.digest() != stage1.draw(prepared, 2_000, SEED, 1).digest()
    assert first.digest() != stage1.draw(prepared, 2_000, SEED + 1, 0).digest()
    whole = join([stage1.draw(prepared, 2_000, SEED, block) for block in range(5)])
    assert whole.games == 10_000
    assert (whole.lines[:2_000] == first.lines).all() and (whole.points[:2_000] == first.points).all()
