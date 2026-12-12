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
    and_one_share_of,
    foul_rate_of,
    share_of,
    transition_share_of,
    turnover_rate_of,
)
from swish.features.tables import Given
from swish.models.draws import (
    fouled,
    fouled_on,
    free_throw,
    makes,
    makes_through,
    of_the_league,
    offense,
    tries,
    turnover,
    value_of,
    who_ends,
    zones,
)
from tests.features.helpers import LAKERS, context_of, eastern
from tests.models.test_baseline import GAME

RIM, PAINT, MID, CORNER, ABOVE = ZONES
SLOW, FAST = (0.3, 0.2, 0.1, 0.1, 0.3), (0.5, 0.1, 0.05, 0.1, 0.25)
MADE = (0.65, 0.42, 0.41, 0.39, 0.36)
# The league's numbers: the two mixes, the accuracy, a team's share of the chances, the turnovers,
# the shooting fouls for each try, the share of fouled tries that go in and the free throws.
LEAGUE: tuple[Value | Given, ...] = (
    tables.given(
        "C2", ShotMix(dict(zip(ZONES, SLOW, strict=True)), dict(zip(ZONES, FAST, strict=True)), (9, 9))
    ),
    tables.given("C3", ZoneAccuracy(dict(zip(ZONES, MADE, strict=True)), (9, 9, 9, 9, 9))),
    make_value("C1", "league_team_share", number=0.01),
    make_value("C8", f"league_{turnover_rate_of('live')}", number=0.07),
    make_value("C8", f"league_{turnover_rate_of('dead')}", number=0.05),
    make_value("C5", f"league_{foul_rate_of(2)}", number=0.12),
    make_value("C5", f"league_{foul_rate_of(3)}", number=0.02),
    make_value("C5", f"league_{and_one_share_of(2)}", number=0.3),
    make_value("C7", "league_free_throw_accuracy", number=0.78),
)
# What a context can be without: how often a fouled three goes in, and how many times likelier a
# foul is at the rim than on another two.
THROUGH_A_THREE = make_value("C5", f"league_{and_one_share_of(3)}", number=0.05)
RATIO = make_value("C5", "league_rim_foul_ratio", number=2.5)


def player(player_id: int, feature_id: str, name: str, number: float) -> Value:
    return make_value(feature_id, name, LAKERS, player_id, number)


def context(*held: Value | Given) -> Context:
    return context_of(GAME, eastern(GAME.game_date, 17), (*LEAGUE, THROUGH_A_THREE, *held), stage=2)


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
    # Before the league has had a fouled three, one goes in as often as a fouled two.
    bare = offense(context_of(GAME, eastern(GAME.game_date, 17), LEAGUE, stage=2))
    assert bare is not None and makes_through(bare, 1, 3) == makes_through(bare, 1, 2) == 0.3


def test_the_rates_are_read_once_for_a_context() -> None:
    held = context(player(1, "C1", "strength", 0.4))
    assert offense(held) is offense(held)


def test_a_try_draws_a_foul_goes_in_through_it_and_is_followed_by_free_throws_at_his_own_rates() -> None:
    rates = offense(
        context(
            player(1, "C5", foul_rate_of(2), 0.2),
            player(1, "C5", and_one_share_of(2), 0.4),
            player(1, "C7", "free_throw_accuracy", 0.9),
            player(2, "C5", foul_rate_of(3), 0.04),
        )
    )
    assert rates is not None
    assert fouled_on(rates, 1, 2) == 0.2 and fouled_on(rates, 1, 3) == 0.02
    assert fouled_on(rates, 2, 2) == 0.12 and fouled_on(rates, 2, 3) == 0.04
    # A fouled three goes in at the league's rate, whoever shot it.
    assert makes_through(rates, 1, 2) == 0.4 and makes_through(rates, 1, 3) == 0.05
    assert free_throw(rates, 1) == 0.9 and free_throw(rates, 2) == 0.78
    league = of_the_league(rates)
    assert (fouled_on(league, 1, 2), makes_through(league, 1, 2), free_throw(league, 1)) == (0.12, 0.3, 0.78)
    # With no ratio for the rim, a foul is as likely on any two.
    assert [fouled(rates, 1, zone) for zone in ZONES] == [0.2, 0.2, 0.2, 0.02, 0.02]
    assert value_of(RIM) == 2 and value_of(CORNER) == 3


def test_a_players_fouls_on_twos_are_split_between_the_rim_and_the_rest() -> None:
    rates = offense(context(RATIO, player(1, "C5", foul_rate_of(2), 0.2)))
    assert rates is not None
    for player_id, rate in ((1, 0.2), (2, 0.12)):
        fouls = [fouled(rates, player_id, zone) for zone in ZONES]
        # The rim's is two and a half times the other twos', and a three's is his rate for threes.
        assert fouls[0] == pytest.approx(2.5 * fouls[1]) and fouls[1] == fouls[2]
        assert fouls[3:] == [0.02, 0.02]
        # Over his tries in the half court, his fouls for each two-point try are his own rate.
        mix = tries(rates, player_id)
        twos = [
            (share, foul) for zone, share, foul in zip(ZONES, mix, fouls, strict=True) if value_of(zone) == 2
        ]
        assert sum(share * foul for share, foul in twos) / sum(share for share, _ in twos) == pytest.approx(
            rate
        )
        assert fouls[1] < rate < fouls[0]


def test_the_zones_of_tries_have_the_fouled_misses_put_back() -> None:
    rates = offense(context(RATIO, player(1, "C5", foul_rate_of(2), 0.2)))
    assert rates is not None
    for in_transition in (False, True):
        mix = tries(rates, 1, in_transition=in_transition)
        assert sum(mix) == pytest.approx(1.0)
        # Of the tries from a zone, the box score counts those that drew no foul and those that went
        # in through one. Counted so, the tries give back his mix of attempts.
        counted = [
            share * (1 - fouled(rates, 1, zone) * (1 - makes_through(rates, 1, value_of(zone))))
            for zone, share in zip(ZONES, mix, strict=True)
        ]
        attempts = zones(rates, 1, in_transition=in_transition)
        assert [share / sum(counted) for share in counted] == pytest.approx(attempts)
        # More of his tries than of his attempts are at the rim, where the fouled misses are.
        assert mix[0] > attempts[0] and mix[4] < attempts[4]


def test_a_rate_too_high_to_split_is_held_under_one() -> None:
    rates = offense(context(RATIO, player(1, "C5", foul_rate_of(2), 0.99)))
    assert rates is not None
    assert all(0 < fouled(rates, 1, zone) <= 0.95 for zone in ZONES)
    assert sum(tries(rates, 1)) == pytest.approx(1.0)
