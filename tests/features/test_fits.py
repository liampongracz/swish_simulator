"""What the fitted features share: the refit day, the games a fit reads, their weights and the
penalized regression. Worked examples that match by hand."""

import math
import random
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import FeatureError
from swish.features.arithmetic import shrink, tally
from swish.features.fits import (
    Column,
    Played,
    Term,
    chance_of,
    games_before,
    left_out,
    linear_wide,
    log_odds,
    logistic,
    own_effects,
    ridge,
    sample,
    tilt,
    weights_by_game,
)
from swish.features.known import Known, refit_day
from tests.features.helpers import CELTICS, KNICKS, LAKERS, NUGGETS, add_game, batch, database, eastern

LEAGUE: Column = ("league",)
# Both teams' possessions, for a game whose events are loaded.
COUNTED = (100, 100)
Rows = list[dict[Column, float]]


def played(season: int, home: int, away: int, number: int = 0) -> Played:
    """A game with nothing in it but its season and its two teams."""
    return Played(
        f"{number:010d}", season, "regular", date(season, 11, 1), home, away, False, 1, 4, 110, 100, 100, 100
    )


# The refit day.


def test_a_fit_is_as_of_the_latest_monday_on_or_before_the_cutoff() -> None:
    # 19 January 2026 is a Monday.
    assert refit_day(eastern(date(2026, 1, 19), 10)) == date(2026, 1, 19)
    assert refit_day(eastern(date(2026, 1, 22), 17)) == date(2026, 1, 19)
    assert refit_day(eastern(date(2026, 1, 25), 23, 59)) == date(2026, 1, 19)
    assert refit_day(eastern(date(2026, 1, 26), 0)) == date(2026, 1, 26)


# The games a fit reads.


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    with batch(paths):
        # Three seasons back, two back, last season and this one, all with possessions counted.
        add_game(paths, "0022200001", date(2022, 11, 1), LAKERS, NUGGETS, season=2022, possessions=COUNTED)
        add_game(paths, "0022300001", date(2023, 11, 1), LAKERS, NUGGETS, season=2023, possessions=COUNTED)
        add_game(paths, "0022400001", date(2024, 11, 1), LAKERS, NUGGETS, season=2024, possessions=COUNTED)
        add_game(paths, "0022500001", date(2026, 1, 14), LAKERS, NUGGETS, possessions=COUNTED)
        # A preseason game, a game whose possessions weren't counted, and one that isn't final.
        add_game(
            paths,
            "0012500001",
            date(2025, 10, 10),
            KNICKS,
            CELTICS,
            season_type="preseason",
            possessions=COUNTED,
        )
        add_game(paths, "0022500002", date(2026, 1, 15), KNICKS, CELTICS)
        add_game(
            paths, "0022500003", date(2026, 1, 16), KNICKS, CELTICS, status="postponed", possessions=COUNTED
        )
        # Sunday the 18th, and Monday the 19th.
        add_game(paths, "0022500004", date(2026, 1, 18), KNICKS, CELTICS, periods=5, possessions=COUNTED)
        add_game(paths, "0022500005", date(2026, 1, 19), KNICKS, CELTICS, possessions=COUNTED)
    return paths


def read(paths: Paths, day: date, hour: int, seasons: int) -> list[str]:
    with visit(paths) as db, Known(db, eastern(day, hour)) as known:
        return [game.game_id for game in games_before(known, 2025, seasons)]


def test_a_fit_reads_the_finished_games_of_its_seasons_with_possessions_counted(paths: Paths) -> None:
    thursday = date(2026, 1, 22)
    assert read(paths, thursday, 17, 1) == ["0022500001", "0022500004"]
    assert read(paths, thursday, 17, 2) == ["0022400001", "0022500001", "0022500004"]
    assert read(paths, thursday, 17, 3) == ["0022300001", "0022400001", "0022500001", "0022500004"]
    with visit(paths) as db, Known(db, eastern(thursday, 17)) as known:
        with pytest.raises(FeatureError, match="reads 1 to 3 seasons"):
            games_before(known, 2025, 4)
        [*_, sunday] = games_before(known, 2025, 1)
    assert (sunday.minutes, sunday.possessions, sunday.is_playoff) == (53, 100, False)


def test_a_fit_reads_only_games_before_the_monday_of_the_cutoffs_week(paths: Paths) -> None:
    # Monday's game is known by Tuesday morning, and no fit uses it until the next Monday.
    for day in (date(2026, 1, 19), date(2026, 1, 20), date(2026, 1, 25)):
        assert read(paths, day, 17, 1) == ["0022500001", "0022500004"]
    assert read(paths, date(2026, 1, 26), 10, 1) == ["0022500001", "0022500004", "0022500005"]
    # Before six on Monday morning Sunday's result isn't known yet, whatever the refit day.
    assert read(paths, date(2026, 1, 19), 5, 1) == ["0022500001"]


# The weights.


def test_a_game_is_as_old_as_the_average_of_its_two_teams_ages() -> None:
    games = [
        played(2024, LAKERS, NUGGETS, 1),
        played(2025, LAKERS, KNICKS, 2),
        played(2025, NUGGETS, KNICKS, 3),
    ]
    # With a summer worth 10 games, the first game is 11 games old for both of its teams. The second
    # is the Lakers' newest and one back for the Knicks, so half a game old. The third is the newest
    # for both.
    assert weights_by_game(games, 2025, 10, 10) == [0.5**1.1, 0.5**0.05, 1.0]
    assert weights_by_game(games, 2025, None, 10) == [1.0, 1.0, 1.0]
    assert weights_by_game([], 2025, 10, 10) == []


# The regression.


def test_with_no_penalty_the_regression_is_plain_least_squares() -> None:
    rows: Rows = [{LEAGUE: 1.0, ("team", 1): 1.0}, {LEAGUE: 1.0, ("team", 2): 1.0}, {LEAGUE: 1.0}]
    assert ridge(rows, [13.0, 8.0, 10.0], [1.0, 1.0, 1.0], {}) == {
        LEAGUE: 10.0,
        ("team", 1): 3.0,
        ("team", 2): -2.0,
    }
    # A weighted average: 10 three times over and 20 once.
    assert ridge([{LEAGUE: 1.0}, {LEAGUE: 1.0}], [10.0, 20.0], [3.0, 1.0], {}) == {LEAGUE: 12.5}
    assert ridge([], [], [], {}) == {}


def test_a_penalty_of_k_pulls_an_effect_toward_zero_as_k_games_at_zero_would() -> None:
    # Four games at 10 and a penalty of 4: (40 + 4 x 0) / (4 + 4).
    rows: Rows = [{("team", 1): 1.0}] * 4
    assert ridge(rows, [10.0] * 4, [1.0] * 4, {"team": 4.0}) == {("team", 1): 5.0}
    # It is the shrinkage every rate uses, with the prior at zero.
    shrunk = shrink(tally([10.0] * 4, [1.0] * 4), 0.0, 4.0)
    assert shrunk is not None and shrunk.rate == 5.0
    # A kind with no penalty isn't pulled.
    assert ridge(rows, [10.0] * 4, [1.0] * 4, {"venue": 4.0}) == {("team", 1): 10.0}


def test_effects_the_rows_cannot_tell_apart_come_out_as_the_smallest_that_fit() -> None:
    rows: Rows = [{("team", 1): 1.0, ("team", 2): 1.0}] * 2
    assert ridge(rows, [10.0, 10.0], [1.0, 1.0], {}) == {("team", 1): 5.0, ("team", 2): 5.0}


def test_the_regression_gives_the_same_numbers_whatever_order_the_games_come_in() -> None:
    chance = random.Random(11)
    rows: Rows = []
    outcomes: list[float] = []
    for _ in range(300):
        home, away = chance.sample(range(30), 2)
        rows.append({LEAGUE: 1.0, ("offense", home): 1.0, ("defense", away): 1.0})
        outcomes.append(chance.gauss(110, 12))
    weights = [chance.random() for _ in rows]
    penalties = {"offense": 15.0, "defense": 15.0}
    first = ridge(rows, outcomes, weights, penalties)
    order = list(range(300))
    chance.shuffle(order)
    again = ridge(
        [rows[i] for i in order], [outcomes[i] for i in order], [weights[i] for i in order], penalties
    )
    assert first == again and len(first) == 61


@pytest.mark.parametrize("together", [1, 2])
def test_the_misses_with_an_observation_left_out_are_those_of_the_fit_made_without_it(together: int) -> None:
    chance = random.Random(7)
    rows: Rows = []
    outcomes: list[float] = []
    for _ in range(40):
        home, away = chance.sample(range(6), 2)
        # A game's two teams, one after the other, as team offense and defense has them.
        rows.append({LEAGUE: 1.0, ("offense", home): 1.0, ("defense", away): 1.0})
        rows.append({LEAGUE: 1.0, ("offense", away): 1.0, ("defense", home): 1.0})
        outcomes += [chance.gauss(110, 12), chance.gauss(110, 12)]
    weights = [chance.random() for _ in rows]
    penalties = {"offense": 3.0, "defense": 3.0}
    found = left_out(rows, outcomes, weights, penalties, together)
    for first in range(0, len(rows), together):
        kept = [place for place in range(len(rows)) if not first <= place < first + together]
        without = ridge(
            [rows[place] for place in kept],
            [outcomes[place] for place in kept],
            [weights[place] for place in kept],
            penalties,
        )
        for place in range(first, first + together):
            said = math.fsum(without[column] * value for column, value in rows[place].items())
            assert found[place] == pytest.approx(outcomes[place] - said, abs=1e-4)
    # They are larger than the misses of the fit made with every observation in it.
    with_all = ridge(rows, outcomes, weights, penalties)
    inside = [
        outcome - math.fsum(with_all[column] * value for column, value in row.items())
        for row, outcome in zip(rows, outcomes, strict=True)
    ]
    assert math.fsum(one * one for one in found) > math.fsum(one * one for one in inside)


def test_an_observation_nothing_else_speaks_for_keeps_its_miss() -> None:
    # A team with one game and no penalty is fitted exactly, and left out it has nothing to be
    # fitted from. An observation of no weight was never in the fit, and its miss is as it was.
    rows: Rows = [{("team", 1): 1.0}, {("team", 2): 1.0}, {("team", 2): 1.0}, {("team", 2): 1.0}]
    found = left_out(rows, [10.0, 20.0, 30.0, 40.0], [1.0, 1.0, 1.0, 0.0], {})
    assert found == pytest.approx([0.0, -10.0, 10.0, 15.0])
    assert left_out([], [], [], {}) == []
    with pytest.raises(FeatureError, match="a whole number of sets"):
        left_out(rows[:3], [1.0, 2.0, 3.0], [1.0, 1.0, 1.0], {}, together=2)
    # A set of none, or of fewer, is no set.
    for together in (0, -1):
        with pytest.raises(FeatureError, match="a whole number of sets"):
            left_out(rows[:3], [1.0, 2.0, 3.0], [1.0, 1.0, 1.0], {}, together=together)


def test_the_regression_refuses_what_cannot_be_a_fit() -> None:
    with pytest.raises(FeatureError, match="one of each for each observation"):
        ridge([{LEAGUE: 1.0}], [1.0, 2.0], [1.0], {})
    with pytest.raises(FeatureError, match="below 0"):
        ridge([{LEAGUE: 1.0}], [1.0], [-1.0], {})
    with pytest.raises(FeatureError, match="below 0"):
        ridge([{LEAGUE: 1.0}], [1.0], [1.0], {"league": -1.0})


def test_the_sample_behind_an_effect_counts_the_penalty_as_k_games() -> None:
    assert sample([1.0] * 10, 5.0) == 15.0
    assert sample([], 5.0) == 5.0
    # Uneven weights say less than even ones, as for every rate.
    weights = [1.0, 0.5, 0.25]
    shrunk = shrink(tally([0.0] * 3, [1.0] * 3, weights), 0.0, 5.0)
    assert shrunk is not None and sample(weights, 5.0) == round(shrunk.sample, 6) < 8.0


# The penalized regression of a chance.

A: Term = ("a",)
B: Term = ("b",)
# A penalty too small to move an effect in its sixth decimal place.
HARDLY = 1e-9


def test_log_odds_and_the_chance_they_stand_for_undo_each_other() -> None:
    assert log_odds(0.5) == 0.0
    assert log_odds(0.75) == pytest.approx(math.log(3))
    assert chance_of(log_odds(0.2)) == pytest.approx(0.2)
    # A chance of 0 or 1 is held a millionth away, so it still has log odds.
    assert log_odds(0.0) == pytest.approx(-log_odds(1.0)) and math.isfinite(log_odds(1.0))


def test_with_hardly_a_penalty_a_terms_chance_is_its_own_rows_rate() -> None:
    # 30 of the 40 with the term succeeded, from an offset of even odds: its effect is log 3.
    effects = logistic([[A], []], [30, 10], [40, 20], [0.0, 0.0], {A: HARDLY})
    assert effects == {A: round(math.log(3), 6)}
    # The offset is where a row starts. From odds of 3 to 1 already, the term adds nothing.
    assert logistic([[A]], [30], [40], [math.log(3)], {A: HARDLY}) == {A: 0.0}


def test_a_penalty_pulls_an_effect_toward_nothing_about_as_k_trials_at_the_offsets_chance_would() -> None:
    # 30 of 40, from even odds, with a penalty of 40 trials at a half: k x p x (1 - p) = 10.
    [effect] = logistic([[A]], [30], [40], [0.0], {A: 10.0}).values()
    assert 0 < effect < math.log(3)
    # At the answer the pull of the rows and the pull of the penalty are equal.
    assert 30 - 40 * chance_of(effect) == pytest.approx(10.0 * effect, abs=1e-4)
    # The shared shrinkage would give (30 + 40 x 0.5) / (40 + 40).
    assert chance_of(effect) == pytest.approx(0.625, abs=0.01)
    # A larger penalty pulls harder.
    [harder] = logistic([[A]], [30], [40], [0.0], {A: 100.0}).values()
    assert 0 < harder < effect


def test_a_term_that_never_succeeded_comes_out_finite() -> None:
    [effect] = logistic([[A]], [0], [200], [log_odds(0.3)], {A: 1.0}).values()
    assert math.isfinite(effect) and effect < -3
    # None of 200 leaves the chance small and not nothing: where the 200 pull as hard as the penalty.
    chance = chance_of(log_odds(0.3) + effect)
    assert 0 < chance < 0.02
    assert 200 * chance == pytest.approx(-effect, abs=1e-4)


def test_the_effects_of_a_rows_terms_add_on_the_log_odds() -> None:
    # Planted: an offset of 0.2, a adds 1 and b takes away a half. A million trials a row, with the
    # successes the planted chance says, and hardly a penalty.
    planted = {A: 1.0, B: -0.5}
    rows: list[list[Term]] = [[A], [B], [A, B], []]
    won = [1e6 * chance_of(0.2 + sum(planted[term] for term in row)) for row in rows]
    effects = logistic(rows, won, [1e6] * 4, [0.2] * 4, {A: HARDLY, B: HARDLY})
    assert effects == pytest.approx(planted, abs=1e-5)


def test_the_fit_of_a_chance_gives_the_same_numbers_whatever_order_the_rows_come_in() -> None:
    rows: list[list[Term]] = [[A], [B], [A, B], [], [B], [A]]
    won, tried, offsets = [3, 9, 4, 5, 2, 8], [10, 12, 9, 10, 8, 9], [0.1, -0.3, 0.2, 0.0, 0.4, -0.2]
    penalties = {A: 2.0, B: 0.5}
    first = logistic(rows, won, tried, offsets, penalties)
    order = list(range(len(rows)))
    random.Random(7).shuffle(order)
    again = logistic(
        [rows[place] for place in order],
        [won[place] for place in order],
        [tried[place] for place in order],
        [offsets[place] for place in order],
        penalties,
    )
    assert first == again and set(first) == {A, B}


def test_the_fit_of_a_chance_refuses_what_cannot_be_one() -> None:
    assert logistic([[], []], [1, 2], [3, 4], [0.0, 0.0], {}) == {}
    with pytest.raises(FeatureError, match="one of each for each row"):
        logistic([[A]], [1, 2], [3], [0.0], {A: 1.0})
    with pytest.raises(FeatureError, match="more successes than trials"):
        logistic([[A]], [4], [3], [0.0], {A: 1.0})
    with pytest.raises(FeatureError, match="no penalty above 0 for b"):
        logistic([[A], [B]], [1, 1], [3, 3], [0.0, 0.0], {A: 1.0, B: 0.0})


# One effect for each owner of some rows.


def test_each_owners_effect_is_what_the_fit_of_a_chance_gives_a_term_all_its_own() -> None:
    # Three owners with rows at different offsets. An owner's penalty is k times the mean of
    # p x (1 - p) over its trials at their offsets.
    owners, won, tried = [7, 7, 8, 9, 9, 9], [9, 4, 1, 6, 0, 3], [10, 12, 9, 6, 5, 4]
    offsets, k = [0.4, -0.2, 0.0, 1.5, -1.0, 0.3], 5.0
    penalties: dict[Term, float] = {}
    for owner in set(owners):
        mine = [place for place, name in enumerate(owners) if name == owner]
        spread = sum(
            tried[place] * chance_of(offsets[place]) * (1 - chance_of(offsets[place])) for place in mine
        )
        penalties[("own", str(owner))] = k * spread / sum(tried[place] for place in mine)
    together = logistic([[("own", str(owner))] for owner in owners], won, tried, offsets, penalties)
    apart = own_effects(owners, won, tried, offsets, k)
    assert apart == pytest.approx({owner: together[("own", str(owner))] for owner in set(owners)}, abs=1e-5)
    assert apart[7] > 0 > apart[8]


def test_an_owner_with_few_trials_is_hardly_moved_and_one_with_many_is() -> None:
    # Both always succeeded where the offset said half would. One had 2 trials and the other 200.
    effects = own_effects([1, 2], [2, 200], [2, 200], [0.0, 0.0], 50.0)
    assert 0 < effects[1] < 0.1 and effects[2] > 1.5
    # A larger k pulls harder, and an owner whose trials went as its offsets said isn't moved.
    assert 0 < own_effects([2], [200], [200], [0.0], 500.0)[2] < effects[2]
    assert own_effects([3], [30], [40], [math.log(3)], 50.0) == {3: 0.0}


def test_an_owners_effect_comes_out_finite_from_offsets_that_were_all_but_sure() -> None:
    # The offset said one in a million, and all 20 succeeded.
    [effect] = own_effects([1], [20], [20], [log_odds(0.0)], 50.0).values()
    assert math.isfinite(effect) and effect > 5


def test_the_effects_of_owners_refuse_what_cannot_be_a_fit() -> None:
    assert own_effects([], [], [], [], 50.0) == {}
    with pytest.raises(FeatureError, match="one of each for each row"):
        own_effects([1, 2], [1], [3], [0.0], 50.0)
    with pytest.raises(FeatureError, match="more successes than trials"):
        own_effects([1], [4], [3], [0.0], 50.0)
    with pytest.raises(FeatureError, match="a k of 0"):
        own_effects([1], [1], [3], [0.0], 0.0)


def dense_ridge(places: np.ndarray, values: np.ndarray, weights: np.ndarray, pull: np.ndarray) -> np.ndarray:
    """The same fit with every term laid out, for rows few enough to lay out."""
    laid = np.zeros((len(places), len(pull)))
    for row, terms in enumerate(places):
        laid[row, terms[terms >= 0]] = 1.0
    return np.asarray(
        np.linalg.solve(laid.T @ (laid * weights[:, None]) + np.diag(pull), laid.T @ (weights * values))
    )


def test_the_wide_fit_of_a_number_is_the_fit_with_every_term_laid_out() -> None:
    made_up = np.random.default_rng(5)
    # Forty rows, each with one of three teams and two of six players, or one where the second
    # place is no term.
    team = made_up.integers(0, 3, 40)
    pair = np.array([made_up.permutation(6)[:2] for _ in range(40)]) + 3
    pair[::7, 1] = -1
    places = np.column_stack([team, pair])
    values, weights = made_up.normal(14.0, 3.0, 40), made_up.integers(1, 9, 40).astype(float)
    pull = np.concatenate([np.full(3, 1e-6), np.full(6, 5.0)])
    wide = linear_wide(places, values, weights, pull)
    assert wide == pytest.approx(dense_ridge(places, values, weights, pull), abs=1e-6)
    # The order of the rows changes nothing.
    order = made_up.permutation(40)
    assert linear_wide(places[order], values[order], weights[order], pull) == pytest.approx(wide, abs=1e-6)


def test_a_term_of_the_wide_fit_keeps_n_over_n_and_its_penalty_of_what_its_rows_say() -> None:
    # One term alone in every row: 30 rows' weight at 2.0, pulled by 10.
    places = np.zeros((3, 1), dtype=np.int64)
    values, weights = np.array([2.0, 2.0, 2.0]), np.array([5.0, 10.0, 15.0])
    assert linear_wide(places, values, weights, np.array([10.0])) == pytest.approx([2.0 * 30 / 40])
    # Hardly pulled, it is the weighted mean of its rows.
    free = linear_wide(places, np.array([1.0, 2.0, 4.0]), weights, np.array([1e-9]))
    assert free == pytest.approx([(5 + 20 + 60) / 30], abs=1e-6)
    # No row at all leaves every term at nothing.
    none = linear_wide(np.zeros((0, 2), dtype=np.int64), np.zeros(0), np.zeros(0), np.ones(3))
    assert none == pytest.approx(np.zeros(3))


def test_the_wide_fit_of_a_number_refuses_what_cannot_be_one() -> None:
    one = np.array([[0]])
    with pytest.raises(FeatureError, match="one of each for each row"):
        linear_wide(one, np.array([1.0, 2.0]), np.array([1.0]), np.array([1.0]))
    with pytest.raises(FeatureError, match="a weight below 0"):
        linear_wide(one, np.array([1.0]), np.array([-1.0]), np.array([1.0]))
    with pytest.raises(FeatureError, match="a place past its terms"):
        linear_wide(np.array([[1]]), np.array([1.0]), np.array([1.0]), np.array([1.0]))
    with pytest.raises(FeatureError, match="a penalty that is not above 0"):
        linear_wide(one, np.array([1.0]), np.array([1.0]), np.array([0.0]))


def test_a_tilt_finds_how_a_choice_among_a_few_leans_with_a_number() -> None:
    made_up = np.random.default_rng(11)
    # Two thousand groups of five with shares of their own, a number for each, and 40 choices in
    # each group made with a lean of 0.8.
    shares = made_up.uniform(0.5, 2.0, (2000, 5))
    along = made_up.normal(0.0, 0.5, (2000, 5))
    leaning = shares * np.exp(0.8 * along)
    counts = np.array([made_up.multinomial(40, row / row.sum()) for row in leaning], dtype=float)
    assert tilt(shares, along, counts, 1.0) == pytest.approx(0.8, abs=0.03)
    # The same number for every one of a row leans nothing, whatever was chosen.
    assert tilt(shares, np.ones((2000, 5)), counts, 1.0) == 0.0
    # Choices made by the shares alone have no lean.
    plain = np.array([made_up.multinomial(40, row / row.sum()) for row in shares], dtype=float)
    assert tilt(shares, along, plain, 1.0) == pytest.approx(0.0, abs=0.03)
    # The order of the rows and of the columns changes nothing.
    rows, columns = made_up.permutation(2000), made_up.permutation(5)
    mixed = tilt(shares[rows][:, columns], along[rows][:, columns], counts[rows][:, columns], 1.0)
    assert mixed == pytest.approx(tilt(shares, along, counts, 1.0), abs=1e-6)


def test_a_tilt_keeps_about_n_over_n_and_k_of_what_its_choices_say() -> None:
    made_up = np.random.default_rng(12)
    shares = np.ones((500, 5))
    along = made_up.normal(0.0, 0.3, (500, 5))
    leaning = np.exp(0.5 * along)
    counts = np.array([made_up.multinomial(20, row / row.sum()) for row in leaning], dtype=float)
    free = tilt(shares, along, counts, 1e-6)
    # Ten thousand choices pulled by ten thousand keep about half, and no choice leaves nothing.
    assert tilt(shares, along, counts, 10_000.0) == pytest.approx(free / 2, rel=0.05)
    assert tilt(shares, along, np.zeros((500, 5)), 5.0) == 0.0


def test_a_tilt_refuses_what_cannot_be_one() -> None:
    one = np.ones((2, 5))
    with pytest.raises(FeatureError, match="a row for each group and a column for each choice"):
        tilt(one, np.ones((2, 4)), one, 5.0)
    with pytest.raises(FeatureError, match="a share that isn't above 0"):
        tilt(np.zeros((2, 5)), one, one, 5.0)
    with pytest.raises(FeatureError, match="a count below 0"):
        tilt(one, one, -one, 5.0)
    with pytest.raises(FeatureError, match="a k of 0"):
        tilt(one, one, one, 0.0)
