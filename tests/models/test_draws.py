"""The draws of a chance from the players' own rates."""

import pytest

from swish.features import Context, Value, tables
from swish.features.context import make_value
from swish.features.offense import (
    EVEN,
    ZONES,
    ShotMix,
    ZoneAccuracy,
    accuracy_of,
    share_of,
    transition_share_of,
    turnover_rate_of,
)
from swish.features.tables import Given
from swish.models.draws import makes, of_the_league, offense, turnover, who_ends, zones
from tests.features.helpers import LAKERS, context_of, eastern
from tests.models.test_baseline import GAME

RIM, PAINT, MID, CORNER, ABOVE = ZONES
SLOW, FAST = (0.3, 0.2, 0.1, 0.1, 0.3), (0.5, 0.1, 0.05, 0.1, 0.25)
MADE = (0.65, 0.42, 0.41, 0.39, 0.36)
# The league's numbers: the two mixes, the accuracy, a team's share of the chances and the turnovers.
LEAGUE: tuple[Value | Given, ...] = (
    tables.given(
        "C2", ShotMix(dict(zip(ZONES, SLOW, strict=True)), dict(zip(ZONES, FAST, strict=True)), (9, 9))
    ),
    tables.given("C3", ZoneAccuracy(dict(zip(ZONES, MADE, strict=True)), (9, 9, 9, 9, 9))),
    make_value("C1", "league_team_share", number=0.01),
    make_value("C8", f"league_{turnover_rate_of('live')}", number=0.07),
    make_value("C8", f"league_{turnover_rate_of('dead')}", number=0.05),
)


def player(player_id: int, feature_id: str, name: str, number: float) -> Value:
    return make_value(feature_id, name, LAKERS, player_id, number)


def context(*held: Value | Given) -> Context:
    return context_of(GAME, eastern(GAME.game_date, 17), (*LEAGUE, *held), stage=2)


def test_who_ends_a_chance_is_each_strength_over_the_five_on_the_floor() -> None:
    rates = offense(context(player(1, "C1", "strength", 0.4), player(2, "C1", "strength", 0.1)))
    assert rates is not None
    # Three players the context says nothing of have a fifth each: the five sum to 1.1.
    chances = who_ends(rates, [1, 2, 3, 4, 5])
    assert chances[None] == 0.01
    assert chances[1] == pytest.approx(0.99 * 0.4 / 1.1) and chances[2] == pytest.approx(0.99 * 0.1 / 1.1)
    assert chances[3] == pytest.approx(0.99 * EVEN / 1.1)
    assert sum(chances.values()) == pytest.approx(1.0)
    # Beside four players of a tenth, the same player ends more: his share depends on the five.
    alone = offense(context(*(player(one, "C1", "strength", 0.1) for one in (2, 3, 4, 5))))
    assert alone is not None
    assert who_ends(alone, [1, 2, 3, 4, 5])[1] == pytest.approx(0.99 * EVEN / 0.6)
    # With the league's rates every player is the same.
    assert who_ends(of_the_league(rates), [1, 2, 3, 4, 5])[1] == pytest.approx(0.99 / 5)


def test_a_player_has_his_own_rates_and_the_leagues_where_he_has_none() -> None:
    rates = offense(
        context(
            player(1, "C8", turnover_rate_of("live"), 0.12),
            *(
                player(1, "C2", share_of(zone), share)
                for zone, share in zip(ZONES, (0.6, 0.1, 0.1, 0.1, 0.1), strict=True)
            ),
            player(1, "C2", transition_share_of(RIM), 0.9),
            player(1, "C3", accuracy_of(RIM), 0.7),
            player(2, "C3", accuracy_of(ABOVE), 0.45),
        )
    )
    assert rates is not None
    # His own with a steal, and the league's without one.
    assert turnover(rates, 1) == (0.12, 0.05) and turnover(rates, 2) == (0.07, 0.05)
    assert zones(rates, 1) == pytest.approx((0.6, 0.1, 0.1, 0.1, 0.1))
    assert zones(rates, 2) == SLOW and zones(rates, 2, in_transition=True) == FAST
    # In transition he has one share of his own and the league's for the rest, made to add up to 1.
    fast = zones(rates, 1, in_transition=True)
    assert sum(fast) == pytest.approx(1.0) and fast[0] == pytest.approx(0.9 / 1.4)
    assert makes(rates, 1, RIM) == 0.7 and makes(rates, 1, ABOVE) == 0.36
    assert makes(rates, 2, ABOVE) == 0.45 and makes(rates, 9, MID) == 0.41
    # Under the league's rates nobody has his own.
    league = of_the_league(rates)
    assert turnover(league, 1) == (0.07, 0.05) and zones(league, 1) == SLOW and makes(league, 1, RIM) == 0.65


def test_a_context_with_no_league_rate_gives_nothing_to_draw_from() -> None:
    for place in range(len(LEAGUE)):
        without = LEAGUE[:place] + LEAGUE[place + 1 :]
        assert offense(context_of(GAME, eastern(GAME.game_date, 17), without, stage=2)) is None
    # Nor does one whose league has no attempt from a zone.
    made = ZoneAccuracy(dict(zip(ZONES[:4], MADE[:4], strict=True)), (9, 9, 9, 9, 0))
    held = (
        *(one for one in LEAGUE if not (isinstance(one, Given) and one.feature == "C3")),
        tables.given("C3", made),
    )
    assert offense(context_of(GAME, eastern(GAME.game_date, 17), held, stage=2)) is None


def test_the_rates_are_read_once_for_a_context() -> None:
    held = context(player(1, "C1", "strength", 0.4))
    assert offense(held) is offense(held)
