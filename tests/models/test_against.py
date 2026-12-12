"""The five on defense: who steals the ball, who is charged, and what the five do to the chance."""

import math

import pytest

from swish.features import Context, Value
from swish.features.context import make_value
from swish.features.defenders import REST_WEIGHT
from swish.features.offense import turnover_rate_of
from swish.features.shares import LINEUP_WEIGHT
from swish.features.tables import Given
from swish.models import against, draws
from swish.models.against import defense, fouler, fouls_against, of_the_league, stealer, steals_against
from swish.models.draws import offense
from tests.features.helpers import NUGGETS, context_of, eastern
from tests.models.test_baseline import GAME
from tests.models.test_draws import ABOVE, CORNER, LEAGUE, MID, PAINT, RIM, SLOW, THROUGH_A_THREE
from tests.models.test_draws import player as with_the_ball

# The league's numbers for a defender: his steals for each chance and the shooting fouls he is
# charged with for each try, and the whole of a five's ratio moving each chance.
DEFENDERS: tuple[Value | Given, ...] = (
    make_value("D4", "league_steal_rate", number=0.016),
    make_value("D4", LINEUP_WEIGHT, number=1.0),
    make_value("D7", "league_shooting_foul_rate", number=0.02),
    make_value("D7", LINEUP_WEIGHT, number=1.0),
)
FIVE = [6, 7, 8, 9, 10]


def defender(player_id: int, feature_id: str, name: str, number: float) -> Value:
    return make_value(feature_id, name, NUGGETS, player_id, number)


def context(*held: Value | Given, league: tuple[Value | Given, ...] = DEFENDERS) -> Context:
    return context_of(GAME, eastern(GAME.game_date, 17), (*LEAGUE, THROUGH_A_THREE, *league, *held), stage=2)


def test_who_stole_it_and_who_was_charged_are_each_defenders_rate_over_the_fives() -> None:
    given = defense(
        context(defender(6, "D4", "steal_rate", 0.032), defender(7, "D7", "shooting_foul_rate", 0.06))
    )
    assert given is not None
    # Four defenders the context says nothing of steal at the league's rate: the five sum to 0.096.
    stole = stealer(given, FIVE)
    assert stole[6] == pytest.approx(0.032 / 0.096) and stole[7] == pytest.approx(0.016 / 0.096)
    assert sum(stole.values()) == pytest.approx(1.0)
    charged = fouler(given, FIVE)
    assert charged[7] == pytest.approx(0.06 / 0.14) and charged[6] == pytest.approx(0.02 / 0.14)
    # The five steal 1.2 times as often as five average defenders, and foul 1.4 times as often.
    assert steals_against(given, FIVE) == pytest.approx(1.2)
    assert fouls_against(given, FIVE) == pytest.approx(1.4)
    # With every defender given the league's, each is as likely as another and nothing moves.
    usual = of_the_league(given)
    assert stealer(usual, FIVE) == dict.fromkeys(FIVE, pytest.approx(0.2))
    assert fouler(usual, FIVE) == dict.fromkeys(FIVE, pytest.approx(0.2))
    assert steals_against(usual, FIVE) == fouls_against(usual, FIVE) == pytest.approx(1.0)


def test_the_five_move_the_odds_of_a_steal_and_of_a_shooting_foul() -> None:
    held = context(
        with_the_ball(1, "C8", turnover_rate_of("live"), 0.1),
        defender(6, "D4", "steal_rate", 0.032),
        defender(7, "D7", "shooting_foul_rate", 0.06),
    )
    rates, given = offense(held), defense(held)
    assert rates is not None and given is not None
    live, dead = draws.turnover(rates, 1)
    assert (live, dead) == (0.1, 0.05)
    # The odds of a steal are 1.2 times his own, and the turnover without one keeps its share of
    # the rest: 0.05 of the 0.9 that weren't steals.
    stolen, lost = against.turnover(rates, given, 1, FIVE)
    assert stolen / (1 - stolen) == pytest.approx(1.2 * 0.1 / 0.9)
    assert lost == pytest.approx(0.05 / 0.9 * (1 - stolen))
    # The odds of a shooting foul are 1.4 times his own, by the try's worth and by its zone.
    for moved, plain in (
        (against.fouled_on(rates, given, 1, 2, FIVE), draws.fouled_on(rates, 1, 2)),
        (against.fouled_on(rates, given, 1, 3, FIVE), draws.fouled_on(rates, 1, 3)),
        (against.fouled(rates, given, 1, RIM, FIVE), draws.fouled(rates, 1, RIM)),
        (against.fouled(rates, given, 1, MID, FIVE), draws.fouled(rates, 1, MID)),
    ):
        assert moved / (1 - moved) == pytest.approx(1.4 * plain / (1 - plain))
    # Five average defenders leave every chance as the player's own.
    usual = of_the_league(given)
    assert against.turnover(rates, usual, 1, FIVE) == pytest.approx((live, dead))
    assert against.fouled_on(rates, usual, 1, 2, FIVE) == pytest.approx(draws.fouled_on(rates, 1, 2))


def test_the_weight_says_how_much_of_the_fives_ratio_moves_the_chance() -> None:
    weights = (
        make_value("D4", "league_steal_rate", number=0.016),
        make_value("D4", LINEUP_WEIGHT, number=0.5),
        make_value("D7", "league_shooting_foul_rate", number=0.02),
        make_value("D7", LINEUP_WEIGHT, number=0.0),
    )
    held = context(
        defender(6, "D4", "steal_rate", 0.032),
        defender(7, "D7", "shooting_foul_rate", 0.06),
        league=weights,
    )
    rates, given = offense(held), defense(held)
    assert rates is not None and given is not None
    assert (given.steal_weight, given.foul_weight) == (0.5, 0.0)
    stolen, _ = against.turnover(rates, given, 1, FIVE)
    assert stolen / (1 - stolen) == pytest.approx(1.2**0.5 * 0.07 / 0.93)
    # A weight of nothing leaves the shooting foul as the player's own, whoever defends.
    assert against.fouled_on(rates, given, 1, 2, FIVE) == pytest.approx(draws.fouled_on(rates, 1, 2))


def test_a_context_with_no_league_rate_for_a_defender_gives_nothing() -> None:
    for missing in range(len(DEFENDERS)):
        league = tuple(one for place, one in enumerate(DEFENDERS) if place != missing)
        assert defense(context(league=league)) is None
    held = context()
    assert defense(held) is defense(held)
    # A stage 1 context has no defender's rate at all.
    assert defense(context_of(GAME, eastern(GAME.game_date, 17), ())) is None


# The five's effects on where a shot comes from and on a shot at the rim, the whole of each moving
# the draw.
EFFECTS: tuple[Value | Given, ...] = (
    make_value("D1", LINEUP_WEIGHT, number=1.0),
    make_value("D2", LINEUP_WEIGHT, number=1.0),
    make_value("D5", LINEUP_WEIGHT, number=0.5),
)


def log_odds(chance: float) -> float:
    return math.log(chance / (1 - chance))


def test_the_five_move_where_a_shot_comes_from_and_whether_it_goes_in_at_the_rim() -> None:
    held = context(
        *EFFECTS,
        defender(6, "D1", "rim_deterrence", -0.3),
        defender(7, "D1", "rim_deterrence", 0.1),
        defender(6, "D2", "rim_accuracy_allowed", -0.25),
        defender(8, "D5", "three_point_deterrence", 0.4),
    )
    rates, given = offense(held), defense(held)
    assert rates is not None and given is not None
    assert against.rim_deterrence(given, FIVE) == pytest.approx(-0.2)
    assert against.rim_accuracy_allowed(given, FIVE) == pytest.approx(-0.25)
    assert against.three_point_deterrence(given, FIVE) == pytest.approx(0.4)
    alone = dict(zip((RIM, PAINT, MID, CORNER, ABOVE), draws.zones(rates, 1), strict=True))
    moved = dict(zip((RIM, PAINT, MID, CORNER, ABOVE), against.zones(rates, given, 1, FIVE), strict=True))
    assert tuple(alone.values()) == SLOW and sum(moved.values()) == pytest.approx(1.0)
    # The log odds of a three move by half the five's 0.4, as the weight says.
    threes, threes_alone = moved[CORNER] + moved[ABOVE], alone[CORNER] + alone[ABOVE]
    assert log_odds(threes) == pytest.approx(log_odds(threes_alone) + 0.5 * 0.4)
    # Then the log odds that a two is at the rim move by the five's -0.2.
    at_rim, at_rim_alone = moved[RIM] / (1 - threes), alone[RIM] / (1 - threes_alone)
    assert log_odds(at_rim) == pytest.approx(log_odds(at_rim_alone) - 0.2)
    # Within the threes and within the twos away from the rim his own mix is kept.
    assert moved[CORNER] / moved[ABOVE] == pytest.approx(alone[CORNER] / alone[ABOVE])
    assert moved[PAINT] / moved[MID] == pytest.approx(alone[PAINT] / alone[MID])
    # A 65 percent finisher against rim protection worth -0.25 makes 59 percent, as the design has
    # it, and nothing moves away from the rim.
    made = against.makes(rates, given, 1, RIM, FIVE)
    assert draws.makes(rates, 1, RIM) == 0.65 and made == pytest.approx(0.5912, abs=1e-4)
    assert against.makes(rates, given, 1, MID, FIVE) == draws.makes(rates, 1, MID)
    # The zones of tries are the attempts against the five with the fouled misses put back.
    tried = against.tries(rates, given, 1, FIVE)
    back = [
        share / (1 - against.fouled(rates, given, 1, zone, FIVE) * (1 - draws.makes_through(rates, 1, value)))
        for (zone, share), value in zip(moved.items(), (2, 2, 2, 3, 3), strict=True)
    ]
    assert tried == pytest.approx([one / sum(back) for one in back])
    # Five average defenders leave every one of them as the player's own.
    usual = of_the_league(given)
    assert against.zones(rates, usual, 1, FIVE) == pytest.approx(draws.zones(rates, 1))
    assert against.zones(rates, usual, 1, FIVE, in_transition=True) == pytest.approx(
        draws.zones(rates, 1, in_transition=True)
    )
    assert against.tries(rates, usual, 1, FIVE) == pytest.approx(draws.tries(rates, 1))
    assert against.makes(rates, usual, 1, RIM, FIVE) == pytest.approx(0.65)


def test_rim_protection_counts_the_strongest_in_full_and_the_rest_by_its_weight() -> None:
    # Two who keep shots away from the rim, one who lets them in, and two with no effect.
    effects = (-0.1, 0.05, -0.3, 0.0, -0.2)
    assert against.protection(effects, 1.0) == pytest.approx(-0.55)
    assert against.protection(effects, 0.5) == pytest.approx(-0.3 + 0.5 * (-0.2 - 0.1) + 0.05)
    assert against.protection(effects, 0.0) == pytest.approx(-0.25)
    # With nobody who protects the rim, the effects add up whatever the weight.
    assert against.protection((0.1, 0.0, 0.2, 0.0, 0.0), 0.3) == pytest.approx(0.3)
    # Each weight is read from the context, D1's for the rim and D2's for the make there, and held
    # to 0 to 1.
    held = context(
        *EFFECTS,
        make_value("D1", REST_WEIGHT, number=0.5),
        make_value("D2", REST_WEIGHT, number=1.5),
        defender(6, "D1", "rim_deterrence", -0.3),
        defender(7, "D1", "rim_deterrence", -0.2),
        defender(8, "D1", "rim_deterrence", 0.1),
        defender(6, "D2", "rim_accuracy_allowed", -0.25),
        defender(7, "D2", "rim_accuracy_allowed", -0.05),
    )
    rates, given = offense(held), defense(held)
    assert rates is not None and given is not None
    assert (given.rim_rest, given.rim_make_rest) == (0.5, 1.0)
    assert against.rim_deterrence(given, FIVE) == pytest.approx(-0.3 - 0.1 + 0.1)
    assert against.rim_accuracy_allowed(given, FIVE) == pytest.approx(-0.3)
    alone = draws.zones(rates, 1)
    moved = against.zones(rates, given, 1, FIVE)
    twos, twos_alone = moved[0] + moved[1] + moved[2], alone[0] + alone[1] + alone[2]
    assert log_odds(moved[0] / twos) == pytest.approx(log_odds(alone[0] / twos_alone) - 0.3)
    # Without the weights in the context, the effects add up.
    without = defense(
        context(
            *EFFECTS, defender(6, "D1", "rim_deterrence", -0.3), defender(7, "D1", "rim_deterrence", -0.2)
        )
    )
    assert without is not None and (without.rim_rest, without.rim_make_rest) == (1.0, 1.0)
    assert against.rim_deterrence(without, FIVE) == pytest.approx(-0.5)


def test_a_context_without_an_effect_leaves_its_draw_alone() -> None:
    # Built without D1, D2 and D5, the context has no weight for them, and an effect counts for
    # nothing.
    held = context(defender(6, "D1", "rim_deterrence", -0.3), defender(6, "D2", "rim_accuracy_allowed", -0.3))
    rates, given = offense(held), defense(held)
    assert rates is not None and given is not None
    assert (given.rim_weight, given.rim_make_weight, given.three_weight) == (0.0, 0.0, 0.0)
    assert against.zones(rates, given, 1, FIVE) == pytest.approx(draws.zones(rates, 1))
    assert against.makes(rates, given, 1, RIM, FIVE) == draws.makes(rates, 1, RIM)
