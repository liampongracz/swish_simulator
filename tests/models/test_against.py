"""The five on defense: who steals the ball, who is charged, and what the five do to the chance."""

import pytest

from swish.features import Context, Value
from swish.features.context import make_value
from swish.features.offense import turnover_rate_of
from swish.features.shares import LINEUP_WEIGHT
from swish.features.tables import Given
from swish.models import against, draws
from swish.models.against import defense, fouler, fouls_against, of_the_league, stealer, steals_against
from swish.models.draws import offense
from tests.features.helpers import NUGGETS, context_of, eastern
from tests.models.test_baseline import GAME
from tests.models.test_draws import LEAGUE, MID, RIM, THROUGH_A_THREE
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
