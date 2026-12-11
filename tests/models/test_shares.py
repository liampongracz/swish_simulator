"""The draws of who is credited beside the shooter, from the players' own shares."""

import pytest

from swish.features import Context, Value, tables
from swish.features.context import make_value
from swish.features.offense import ZONES
from swish.features.shares import (
    BLOCK_ZONES,
    AssistedShares,
    BlockRates,
    assisted_share_of,
    block_rate_of,
)
from swish.features.tables import Given
from swish.models.shares import DEFENSIVE, OFFENSIVE, assist, block, of_the_league, rebound, shares
from tests.features.helpers import LAKERS, context_of, eastern
from tests.models.test_baseline import GAME

RIM, PAINT, MID, CORNER, ABOVE = ZONES
ASSISTED = (0.5, 0.4, 0.3, 0.95, 0.8)
BLOCKED = (0.03, 0.02, 0.01, 0.002)
# The league's numbers: the assisted share of the makes from each zone, the blocks for each miss
# and defender, a passer's share of his teammates' makes, a player's share of the rebounded misses
# on each side, and each team's. The twelve rebounding shares add up to 1.
LEAGUE: tuple[Value | Given, ...] = (
    tables.given("C4", AssistedShares(dict(zip(ZONES, ASSISTED, strict=True)), (9, 9, 9, 9, 9))),
    tables.given("D3", BlockRates(dict(zip(BLOCK_ZONES, BLOCKED, strict=True)), (9, 9, 9, 9))),
    make_value("C9", "league_assist_rate", number=0.15),
    make_value("C10", "league_offensive_rebound_share", number=0.05),
    make_value("C10", "league_team_offensive_share", number=0.04),
    make_value("D6", "league_defensive_rebound_share", number=0.13),
    make_value("D6", "league_team_defensive_share", number=0.06),
)
FIVE, OTHERS = [1, 2, 3, 4, 5], [6, 7, 8, 9, 10]


def player(player_id: int, feature_id: str, name: str, number: float) -> Value:
    return make_value(feature_id, name, LAKERS, player_id, number)


def context(*held: Value | Given) -> Context:
    return context_of(GAME, eastern(GAME.game_date, 17), (*LEAGUE, *held), stage=2)


def test_an_assist_is_the_shooters_assisted_share_split_by_his_teammates_assist_rates() -> None:
    given = shares(
        context(
            player(1, "C4", assisted_share_of(RIM), 0.6),
            player(2, "C9", "assist_rate", 0.45),
        )
    )
    assert given is not None
    # Three teammates the context says nothing of pass at the league's rate: the four sum to 0.9.
    chances = assist(given, 1, [2, 3, 4, 5], RIM)
    assert chances[None] == pytest.approx(0.4)
    assert chances[2] == pytest.approx(0.6 * 0.45 / 0.9) and chances[3] == pytest.approx(0.6 * 0.15 / 0.9)
    assert sum(chances.values()) == pytest.approx(1.0)
    # From a zone he has no share for, the league's, and a shooter isn't his own passer.
    assert assist(given, 1, [2, 3, 4, 5], CORNER)[None] == pytest.approx(0.05)
    passed = assist(given, 2, [1, 3, 4, 5], ABOVE)
    assert passed[1] == pytest.approx(0.8 / 4) and 2 not in passed
    # With the league's shares every teammate is the same.
    usual = assist(of_the_league(given), 1, [2, 3, 4, 5], RIM)
    assert usual[None] == pytest.approx(0.5) and usual[2] == usual[5] == pytest.approx(0.5 / 4)


def test_teammates_who_never_pass_are_as_likely_as_one_another() -> None:
    given = shares(context(*(player(one, "C9", "assist_rate", 0.0) for one in (2, 3, 4, 5))))
    assert given is not None
    assert assist(given, 1, [2, 3, 4, 5], PAINT)[3] == pytest.approx(0.4 / 4)


def test_a_block_is_each_defenders_own_rate_for_the_zone() -> None:
    given = shares(
        context(
            player(6, "D3", block_rate_of(RIM), 0.12),
            player(6, "D3", block_rate_of("three"), 0.01),
        )
    )
    assert given is not None
    chances = block(given, OTHERS, RIM)
    assert chances[6] == pytest.approx(0.12) and chances[7] == pytest.approx(0.03)
    assert chances[None] == pytest.approx(1 - 0.12 - 4 * 0.03)
    # The two kinds of three are one zone for a block.
    assert block(given, OTHERS, CORNER) == block(given, OTHERS, ABOVE)
    assert block(given, OTHERS, CORNER)[6] == pytest.approx(0.01)
    assert block(given, OTHERS, MID)[6] == pytest.approx(0.01)
    assert block(of_the_league(given), OTHERS, RIM)[None] == pytest.approx(1 - 5 * 0.03)
    # Five defenders who block nearly everything between them leave a sliver for no block.
    walls = shares(context(*(player(one, "D3", block_rate_of(RIM), 0.4) for one in OTHERS)))
    assert walls is not None
    chances = block(walls, OTHERS, RIM)
    assert chances[None] == pytest.approx(0.05) and chances[6] == pytest.approx(0.95 / 5)


def test_a_rebound_is_each_strength_over_the_ten_on_the_floor_and_the_two_teams() -> None:
    given = shares(
        context(
            player(1, "C10", "offensive_rebound_share", 0.15),
            player(1, "D6", "defensive_rebound_share", 0.5),
            player(6, "D6", "defensive_rebound_share", 0.33),
        )
    )
    assert given is not None
    # With the league's shares the twelve add up to 1, and each chance is the share itself.
    usual = rebound(of_the_league(given), FIVE, OTHERS)
    assert usual[OFFENSIVE, 1] == pytest.approx(0.05) and usual[DEFENSIVE, 6] == pytest.approx(0.13)
    assert usual[OFFENSIVE, None] == pytest.approx(0.04) and usual[DEFENSIVE, None] == pytest.approx(0.06)
    # A big man on each side adds a tenth and a fifth: the twelve sum to 1.3. His share on the
    # other side of the ball plays no part.
    chances = rebound(given, FIVE, OTHERS)
    assert len(chances) == 12 and sum(chances.values()) == pytest.approx(1.0)
    assert chances[OFFENSIVE, 1] == pytest.approx(0.15 / 1.3)
    assert chances[DEFENSIVE, 6] == pytest.approx(0.33 / 1.3)
    assert chances[OFFENSIVE, 2] == pytest.approx(0.05 / 1.3)
    assert chances[DEFENSIVE, None] == pytest.approx(0.06 / 1.3)
    # The offense gets it more often with him than the league's does.
    offense = sum(chance for (side, _), chance in chances.items() if side == OFFENSIVE)
    assert offense == pytest.approx((0.15 + 4 * 0.05 + 0.04) / 1.3)


def test_a_context_without_a_league_share_has_no_shares() -> None:
    assert shares(context()) is not None
    for without in range(len(LEAGUE)):
        held = LEAGUE[:without] + LEAGUE[without + 1 :]
        assert shares(context_of(GAME, eastern(GAME.game_date, 17), held, stage=2)) is None
    # Nor does one whose league has no make from a zone, or no miss from one.
    makes = tables.given(
        "C4", AssistedShares(dict(zip(ZONES[1:], ASSISTED[1:], strict=True)), (0, 9, 9, 9, 9))
    )
    misses = tables.given(
        "D3", BlockRates(dict(zip(BLOCK_ZONES[:3], BLOCKED[:3], strict=True)), (9, 9, 9, 0))
    )
    for table in (makes, misses):
        held = tuple(one for one in LEAGUE if not (isinstance(one, Given) and one.feature == table.feature))
        assert shares(context_of(GAME, eastern(GAME.game_date, 17), (*held, table), stage=2)) is None
