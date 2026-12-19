"""The usage load (F1) and spacing (F2), fitted on chances planted beside different teammates."""

import math
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, fits, read_registry
from swish.features.errors import FeatureError
from swish.features.lineups import OUTCOMES, SPACED, load_effect_on, spacing_effect_on
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_chance,
    add_game,
    add_player_game,
    add_roster_spell,
    add_stint,
    batch,
    database,
    eastern,
)
from tests.features.test_offense import (
    ABOVE,
    AFTERNOON,
    AUSTIN,
    CORNER,
    GAME,
    GAME_DAY,
    LAKERS_FIVE,
    LEBRON,
    NEW,
    NIKOLA,
    NUGGETS_FIVE,
    PAINT,
    RIM,
    of,
)
from tests.features.test_team_strength import settings

K = 30.0
# The Laker whom the new one comes on for, and the five with the new one in it.
SITS = LAKERS_FIVE[-1]
SECOND_FIVE = (*LAKERS_FIVE[:-1], NEW)


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
        for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NEW, LAKERS), (NIKOLA, NUGGETS)):
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
    return paths


def build(paths: Paths, cutoff: datetime = AFTERNOON, **changes: dict[str, float | None]) -> Context:
    numbers: dict[str, dict[str, float | None]] = {"F1": {"k": K}, "F2": {"k": K}, "F3": {"k": K}}
    for feature_id, change in changes.items():
        numbers[feature_id] = numbers[feature_id] | change
    with visit(paths) as db:
        return build_context(
            db, paths, read_registry(settings(**numbers)), GAME, cutoff, stage=2, cached=False
        )


class TwoFives:
    """One past game in which the Lakers play two fives: their usual one in the first stint, and
    in the second the new player in place of one of them."""

    def __init__(self, paths: Paths, game_id: str, day: date, season: int = 2025) -> None:
        self.paths, self.game_id, self.seq = paths, game_id, 0
        add_game(paths, game_id, day, LAKERS, NUGGETS, season=season)
        for player in (*LAKERS_FIVE, NEW):
            add_player_game(paths, game_id, player, LAKERS)
        add_player_game(paths, game_id, NIKOLA, NUGGETS)
        add_stint(paths, game_id, 1, NUGGETS_FIVE, LAKERS_FIVE)
        add_stint(paths, game_id, 2, NUGGETS_FIVE, SECOND_FIVE)

    def add(self, stint: int, player_id: int, end_type: str, many: int = 1, **how: str) -> None:
        for _ in range(many):
            self.seq += 1
            add_chance(
                self.paths,
                self.game_id,
                self.seq,
                LAKERS,
                NUGGETS,
                player_id,
                end_type,
                stint=stint,
                zone=how.get("zone"),
                turnover_type=how.get("turnover_type"),
            )

    def shots(self, stint: int, player_id: int, zone: str, made: int, missed: int) -> None:
        self.add(stint, player_id, "made_fg", made, zone=zone)
        self.add(stint, player_id, "missed_fg", missed, zone=zone)


def this_season(paths: Paths, game_id: str = "0022500540", day: date = date(2026, 1, 8)) -> TwoFives:
    """One game of January. Beside the usual five LeBron makes 2 of 6 at the rim and loses the
    ball four times, Austin makes 4 of 8 from above the break, and the Laker who later sits makes
    2 of 4 in the paint. Beside the new player, who makes 6 of 8 from the corner, LeBron makes 5
    of 6 at the rim and Austin 1 of 2 from above the break."""
    game = TwoFives(paths, game_id, day)
    game.shots(1, LEBRON, RIM, 2, 4)
    game.add(1, LEBRON, "turnover", 4, turnover_type="dead")
    game.shots(1, AUSTIN, ABOVE, 4, 4)
    game.shots(1, SITS, PAINT, 2, 2)
    game.shots(2, LEBRON, RIM, 5, 1)
    game.shots(2, AUSTIN, ABOVE, 1, 1)
    game.shots(2, NEW, CORNER, 6, 2)
    return game


# The league made 11 threes on 34 attempts, and each player's own is pulled toward that by 50.
LEAGUE = 11 / 34
ROOM = {
    LEBRON: 50 * LEAGUE / (12 + 50),
    AUSTIN: (5 + 50 * LEAGUE) / (10 + 50),
    SITS: 50 * LEAGUE / (4 + 50),
    NEW: (6 + 50 * LEAGUE) / (8 + 50),
}
# The room around LeBron in each stint: Austin's, the two Lakers with no attempt at the league's,
# and the fifth player's.
AROUND = (ROOM[AUSTIN] + 2 * LEAGUE + ROOM[SITS], ROOM[AUSTIN] + 2 * LEAGUE + ROOM[NEW])


def test_a_slope_is_read_from_how_the_odds_move_with_a_number() -> None:
    made_up = np.random.default_rng(4)
    along = made_up.normal(0.0, 0.5, 4000)
    offsets = made_up.normal(-0.3, 0.4, 4000)
    tried = np.full(4000, 25.0)
    won = made_up.binomial(25, 1 / (1 + np.exp(-(offsets + 0.8 * along)))).astype(float)
    assert fits.slope(along, won, tried, offsets, 1.0) == pytest.approx(0.8, abs=0.03)
    # A heavier pull keeps less of it: about n over n + k.
    held = fits.slope(along, won, tried, offsets, 100_000.0)
    assert held == pytest.approx(0.8 / 2, abs=0.03)
    # A number that doesn't vary, and no tries, say nothing.
    assert fits.slope(np.zeros(3), np.ones(3), np.full(3, 2.0), np.zeros(3), 1.0) == 0.0
    assert fits.slope(np.ones(2), np.zeros(2), np.zeros(2), np.zeros(2), 1.0) == 0.0
    with pytest.raises(FeatureError, match="more successes than trials"):
        fits.slope(np.ones(1), np.array([3.0]), np.array([2.0]), np.zeros(1), 1.0)
    with pytest.raises(FeatureError, match="k of 0"):
        fits.slope(np.ones(1), np.array([1.0]), np.array([2.0]), np.zeros(1), 0.0)


def test_spacing_is_a_players_made_threes_for_each_attempt(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    assert context.number("F2", "league_spacing") == pytest.approx(LEAGUE, abs=1e-6)
    for player in (LEBRON, AUSTIN, NEW):
        assert of(context, "F2", "spacing", player) == pytest.approx(ROOM[player], abs=1e-6)
    # Nikola ended no chance: the league's room, and no usual around him.
    assert of(context, "F2", "spacing", NIKOLA) == pytest.approx(LEAGUE, abs=1e-6)
    assert of(context, "F2", "usual_spacing", NIKOLA) is None
    # LeBron ended ten chances beside the usual five and six beside the new player.
    usual = (10 * AROUND[0] + 6 * AROUND[1]) / 16
    assert of(context, "F2", "usual_spacing", LEBRON) == pytest.approx(usual, abs=1e-6)
    # The new player ended chances in one five only.
    around_new = ROOM[LEBRON] + ROOM[AUSTIN] + 2 * LEAGUE
    assert of(context, "F2", "usual_spacing", NEW) == pytest.approx(around_new, abs=1e-6)
    assert context.number("F2", "lineup_weight") == 1.0
    assert len(context.of("F2")) == 2 + len(SPACED) + 2 * 4


def test_spacings_slope_is_fitted_on_top_of_a_players_own_rate(paths: Paths) -> None:
    this_season(paths)
    # With the load's slopes pulled to nothing, spacing is fitted on the players' own rates alone.
    context = build(paths, F1={"k": 1e15})
    assert context.number("F1", load_effect_on("rim_make")) == pytest.approx(0.0, abs=1e-6)
    # Only LeBron shot at the rim: 7 of 12, which is his own rate and the league's. He made 2 of
    # 6 with less room than usual and 5 of 6 with more.
    usual = (10 * AROUND[0] + 6 * AROUND[1]) / 16
    apart = np.array([AROUND[0] - usual, AROUND[1] - usual])
    own = math.log((7 / 12) / (5 / 12))
    expected = fits.slope(apart, np.array([2.0, 5.0]), np.array([6.0, 6.0]), np.full(2, own), K)
    assert expected > 0
    assert context.number("F2", spacing_effect_on("rim_make")) == pytest.approx(expected, abs=1e-5)
    [value] = [one for one in context.of("F2") if one.name == spacing_effect_on("rim_make")]
    assert value.sample == 12


def test_the_loads_slopes_are_given_with_the_tries_behind_them(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    # 34 attempts, 18 of them threes, 12 at the rim that drew no foul, and 38 chances ended.
    tries = {"three": 34, "rim": 34 - 18, "rim_make": 12, "other_make": 22, "turnover": 38}
    for outcome in OUTCOMES:
        [value] = [one for one in context.of("F1") if one.name == load_effect_on(outcome)]
        assert value.number is not None and value.sample == tries[outcome]
    # LeBron lost the ball only beside the usual five, whose fifth player ends fewer chances
    # than the new one: beside the five with the higher sum he turned it over less.
    turned_over = context.number("F1", load_effect_on("turnover"))
    assert turned_over is not None and turned_over < 0
    assert context.number("F1", "lineup_weight") == 1.0
    assert len(context.of("F1")) == 1 + len(OUTCOMES)


def test_every_slope_is_missing_before_the_league_has_a_chance(paths: Paths) -> None:
    context = build(paths)
    assert {value.name: value.number for value in context.of("F1")} == {
        "lineup_weight": 1.0,
        **{load_effect_on(outcome): None for outcome in OUTCOMES},
    }
    assert {value.name: value.number for value in context.of("F2")} == {
        "lineup_weight": 1.0,
        "league_spacing": None,
        **{spacing_effect_on(outcome): None for outcome in SPACED},
    }
