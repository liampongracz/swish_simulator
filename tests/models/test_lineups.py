"""The five on offense: how far a five is from a player's usual, and what that adds to his log
odds in each draw."""

import numpy as np
import pytest

from swish.features import Context, Value
from swish.features.lineups import OUTCOMES, SPACED, load_effect_on, spacing_effect_on
from swish.features.offense import EVEN, RIM, ZONES
from swish.features.shares import LINEUP_WEIGHT
from swish.models import laid_out
from swish.models.draws import value_of
from swish.models.errors import ModelError
from swish.models.lineups import apart, lineups_of, load_alone, shifts, spacing_alone
from tests.features.helpers import LAKERS
from tests.models.test_baseline import context as context_with
from tests.models.test_laid_out import ORDER, made_up_models, some_chances

# The load's slope for each outcome and spacing's, before each feature's weight.
LOAD = dict(zip(OUTCOMES, (0.5, -0.4, 0.3, 0.2, -1.0), strict=True))
ROOM = dict(zip(SPACED, (2.0, 1.5, 1.0, -0.5), strict=True))
LEAGUE_SPACING = 0.12


def of(feature: str, name: str, player_id: int, number: float) -> Value:
    return Value(feature, name, team_id=LAKERS, player_id=player_id, number=number)


def context(load_weight: float = 1.0, room_weight: float = 0.5) -> Context:
    """Player 1 has a strength of 0.3 and usually plays in a five that sums to 1.1, 2 has 0.25
    with no usual, and 3 has 0.15. Player 1 makes 0.2 threes for each attempt and usually has
    0.5 around him, 2 makes 0.1 and usually has 0.45, and 3 makes 0.05."""
    return context_with(
        of("C1", "strength", 1, 0.3),
        of("C1", "usual_sum", 1, 1.1),
        of("C1", "strength", 2, 0.25),
        of("C1", "strength", 3, 0.15),
        Value("F1", LINEUP_WEIGHT, number=load_weight),
        *(Value("F1", load_effect_on(outcome), number=slope) for outcome, slope in LOAD.items()),
        Value("F2", LINEUP_WEIGHT, number=room_weight),
        Value("F2", "league_spacing", number=LEAGUE_SPACING),
        *(Value("F2", spacing_effect_on(outcome), number=slope) for outcome, slope in ROOM.items()),
        of("F2", "spacing", 1, 0.2),
        of("F2", "usual_spacing", 1, 0.5),
        of("F2", "spacing", 2, 0.1),
        of("F2", "usual_spacing", 2, 0.45),
        of("F2", "spacing", 3, 0.05),
    )


PLAYERS = (1, 2, 3, 4, 5)
# Each of the first three with the ball in the one five, by place.
SHOOTER = np.array([0, 1, 2])
FIVE = np.tile(np.arange(5), (3, 1))


def test_a_five_is_set_against_what_its_player_usually_has() -> None:
    given = lineups_of(context(), PLAYERS)
    load, room = apart(given, SHOOTER, FIVE)
    # Players 4 and 5 are unknown: an average player's strength and the league's spacing.
    total = 0.3 + 0.25 + 0.15 + 2 * EVEN
    spacing = 0.2 + 0.1 + 0.05 + 2 * LEAGUE_SPACING
    # Player 2 has no usual sum and player 3 no usual of either: nothing is moved by it.
    assert load == pytest.approx([total - 1.1, 0.0, 0.0])
    assert room == pytest.approx([spacing - 0.2 - 0.5, spacing - 0.1 - 0.45, 0.0])


def test_each_log_odds_moves_by_the_weighted_slope_times_how_far() -> None:
    given = lineups_of(context(load_weight=1.0, room_weight=0.5), PLAYERS)
    load, room = apart(given, SHOOTER, FIVE)
    moved = shifts(given, SHOOTER, FIVE)
    assert moved.shape == (3, len(OUTCOMES))
    for place, outcome in enumerate(OUTCOMES):
        expected = LOAD[outcome] * load + 0.5 * ROOM.get(outcome, 0.0) * room
        assert moved[:, place] == pytest.approx(expected)
    # Each part alone, and the two add up.
    assert shifts(load_alone(given), SHOOTER, FIVE) + shifts(spacing_alone(given), SHOOTER, FIVE) == (
        pytest.approx(moved)
    )
    assert shifts(spacing_alone(given), SHOOTER, FIVE)[:, OUTCOMES.index("turnover")].tolist() == [0, 0, 0]


def test_a_context_without_the_features_moves_nothing() -> None:
    given = lineups_of(context_with(of("C1", "strength", 1, 0.3), of("C1", "usual_sum", 1, 1.1)), PLAYERS)
    assert not shifts(given, SHOOTER, FIVE).any()
    # And a weight of nothing switches a feature off.
    off = lineups_of(context(load_weight=0.0, room_weight=0.0), PLAYERS)
    assert not shifts(off, SHOOTER, FIVE).any()


def test_a_five_without_its_player_is_refused() -> None:
    given = lineups_of(context(), PLAYERS)
    with pytest.raises(ModelError, match="the player with the ball among them"):
        apart(given, np.array([0]), np.array([[1, 2, 3, 4, 4]]))
    with pytest.raises(ModelError, match="five places"):
        apart(given, np.array([0]), np.array([[0, 1, 2, 3]]))


def log_odds(chance: np.ndarray) -> np.ndarray:
    odds: np.ndarray = np.log(chance / (1 - chance))
    return odds


def test_the_draws_move_by_what_the_five_add() -> None:
    laid = laid_out.of(*made_up_models(), ORDER)
    offense, defenders, _, in_transition = some_chances()
    shooter = offense[:, 0]
    chances = len(shooter)
    beside = np.random.default_rng(3).normal(0, 0.3, (chances, len(OUTCOMES)))
    three, rim, rim_make, other_make, lost = (beside[:, place] for place in range(len(OUTCOMES)))
    threes = np.array([value_of(zone) == 3 for zone in ZONES])
    at_rim = ZONES.index(RIM)
    slow = ~in_transition.astype(bool)

    # A turnover of either kind moves by the shift, and the two kinds keep their shares.
    before, after = (
        laid_out.turnover(laid, shooter, defenders),
        laid_out.turnover(laid, shooter, defenders, beside),
    )
    assert log_odds(after.sum(axis=1)) - log_odds(before.sum(axis=1)) == pytest.approx(lost)
    assert after[:, 0] / after.sum(axis=1) == pytest.approx(before[:, 0] / before.sum(axis=1))

    # A three in the half court moves by its shift, then the rim among the twos by its own.
    before = laid_out.zones(laid, shooter, defenders, in_transition)
    after = laid_out.zones(laid, shooter, defenders, in_transition, beside)
    assert after.sum(axis=1) == pytest.approx(1.0)
    moved = log_odds(after[:, threes].sum(axis=1)) - log_odds(before[:, threes].sum(axis=1))
    assert moved == pytest.approx(np.where(slow, three, 0.0), abs=1e-9)
    twos_before, twos_after = 1 - before[:, threes].sum(axis=1), 1 - after[:, threes].sum(axis=1)
    moved = log_odds(after[:, at_rim] / twos_after) - log_odds(before[:, at_rim] / twos_before)
    assert moved == pytest.approx(np.where(slow, rim, 0.0), abs=1e-9)
    # In transition nothing moves, and the two kinds of three keep their shares.
    assert after[~slow] == pytest.approx(before[~slow])
    corner = ZONES.index("corner_three")
    assert after[:, corner] / after[:, threes].sum(axis=1) == pytest.approx(
        before[:, corner] / before[:, threes].sum(axis=1)
    )

    # A make at the rim moves by one shift and one from anywhere else by the other.
    before, after = laid_out.makes(laid, shooter, defenders), laid_out.makes(laid, shooter, defenders, beside)
    moved = log_odds(after) - log_odds(before)
    for place in range(len(ZONES)):
        assert moved[:, place] == pytest.approx(rim_make if place == at_rim else other_make)

    # A try is an attempt with the fouled misses put back, with the five in as they are in zones.
    tries = laid_out.tries(laid, shooter, defenders, in_transition, beside)
    back = laid_out.zones(laid, shooter, defenders, in_transition, beside) / (
        1 - laid_out.fouled(laid, shooter, defenders) * (1 - laid.through[shooter])
    )
    assert tries == pytest.approx(back / back.sum(axis=1, keepdims=True))


def test_no_shift_leaves_every_draw_as_it_was() -> None:
    laid = laid_out.of(*made_up_models(), ORDER)
    offense, defenders, _, in_transition = some_chances()
    shooter = offense[:, 0]
    nothing = np.zeros((len(shooter), len(OUTCOMES)))
    assert laid_out.turnover(laid, shooter, defenders, nothing) == pytest.approx(
        laid_out.turnover(laid, shooter, defenders)
    )
    assert laid_out.zones(laid, shooter, defenders, in_transition, nothing) == pytest.approx(
        laid_out.zones(laid, shooter, defenders, in_transition)
    )
    assert laid_out.makes(laid, shooter, defenders, nothing) == pytest.approx(
        laid_out.makes(laid, shooter, defenders)
    )
    with pytest.raises(ModelError, match="a column for each of three, rim"):
        laid_out.makes(laid, shooter, defenders, nothing[:, :2])
