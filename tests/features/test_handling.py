"""Ball handling (C11), on touches and chances planted beside different teammates."""

from datetime import date

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, fits, read_registry
from swish.features.lineups import _SETTLED, _STRENGTH_K
from swish.features.offense import EVEN, fit_strengths
from tests.features.helpers import add_player_stat, batch
from tests.features.test_lineups import SITS, TwoFives
from tests.features.test_lineups import paths as paths
from tests.features.test_offense import AFTERNOON, AUSTIN, GAME, LAKERS_FIVE, LEBRON, NEW, NIKOLA, RIM, of
from tests.features.test_team_strength import settings

__all__ = ["paths"]

K, OWN_K = 30.0, 50.0
GAME_BEFORE = "0022500540"
# What the cameras counted in the game of the 8th, in which everybody played 30 minutes: the
# Laker who later sits is the one with the ball most, and the new one has it least.
TOUCHES = {LEBRON: 90.0, AUSTIN: 60.0, 13: 30.0, 14: 30.0, SITS: 120.0, NEW: 30.0, NIKOLA: 60.0}
MINUTES = 30.0
LEAGUE = sum(TOUCHES.values()) / (MINUTES * len(TOUCHES))
# Each player's touches of the season over the league's, pulled toward it by 100 minutes.
AGAINST = {player: (touches + 100 * LEAGUE) / (MINUTES + 100) / LEAGUE for player, touches in TOUCHES.items()}
SECOND_FIVE = (*LAKERS_FIVE[:-1], NEW)
# What each of the two fives ended: beside the usual five LeBron, Austin and the one who sits end
# six each, and beside the new player LeBron ends twelve, Austin four and the new player two.
ENDED = {
    LAKERS_FIVE: {LEBRON: 6, AUSTIN: 6, SITS: 6},
    SECOND_FIVE: {LEBRON: 12, AUSTIN: 4, NEW: 2},
}


def build(paths: Paths, **change: float | None) -> Context:
    numbers: dict[str, float | None] = {"k": K, "own_k": OWN_K}
    registry = read_registry(settings(C11=numbers | change))
    with visit(paths) as db:
        return build_context(db, paths, registry, GAME, AFTERNOON, stage=2, cached=False)


def this_season(paths: Paths) -> None:
    with batch(paths):
        game = TwoFives(paths, GAME_BEFORE, date(2026, 1, 8))
        for stint, five in enumerate(ENDED, start=1):
            for player, many in ENDED[five].items():
                game.add(stint, player, "missed_fg", many, zone=RIM)
        for player, touches in TOUCHES.items():
            add_player_stat(paths, GAME_BEFORE, player, "touches", touches)
            add_player_stat(paths, GAME_BEFORE, player, "passes", touches / 2)
        # A hustle number of the same name is not a touch.
        add_player_stat(paths, GAME_BEFORE, LEBRON, "touches", 999.0, group="hustle")


def test_a_players_touches_are_his_count_for_each_minute_pulled_toward_the_leagues(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    assert context.number("C11", "league_touches") == pytest.approx(LEAGUE)
    assert context.number("C11", "league_passes") == pytest.approx(LEAGUE / 2)
    for player in (LEBRON, AUSTIN, NEW, NIKOLA):
        expected = (TOUCHES[player] + OWN_K * LEAGUE) / (MINUTES + OWN_K)
        assert of(context, "C11", "touches", player) == pytest.approx(expected, abs=1e-6)
        assert of(context, "C11", "passes", player) == pytest.approx(expected / 2, abs=1e-6)
    # The sum LeBron usually plays in: the two fives', each over its 18 chances.
    sums = {five: sum(AGAINST[player] for player in five) for five in ENDED}
    assert of(context, "C11", "usual_touches") == pytest.approx(sum(sums.values()) / 2, abs=1e-6)
    assert of(context, "C11", "usual_touches", NEW) == pytest.approx(sums[SECOND_FIVE], abs=1e-6)
    # Nikola ended no chance, so he has no usual five.
    assert of(context, "C11", "usual_touches", NIKOLA) is None
    assert context.number("C11", "lineup_weight") == 1.0
    assert len(context.of("C11")) == 4 + 3 * 4


def test_the_lean_is_fitted_on_top_of_the_fives_usage_strengths(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    # The same fit by hand: the six Lakers' strengths of the season, and for each of them in
    # each five, how far his touches are from the league's times how short the five is of the
    # sum he usually plays in.
    players = sorted({player for five in ENDED for player in five})
    place = {player: at for at, player in enumerate(players)}
    fives = np.array([[place[player] for player in five] for five in ENDED])
    ended = np.array([[ENDED[five].get(player, 0) for player in five] for five in ENDED], dtype=float)
    strengths = fit_strengths(
        fives, ended, np.ones(fives.shape), np.full(len(players), EVEN), _STRENGTH_K, _SETTLED
    ).strength
    sums = [sum(AGAINST[player] for player in five) for five in ENDED]
    usual = {
        player: sum(total for five, total in zip(ENDED, sums, strict=True) if player in five)
        / sum(player in five for five in ENDED)
        for player in players
    }
    along = np.array(
        [
            [(AGAINST[player] - 1) * (usual[player] - total) for player in five]
            for five, total in zip(ENDED, sums, strict=True)
        ]
    )
    by_hand = fits.tilt(strengths[fives], along, ended, K)
    [slope] = [value for value in context.of("C11") if value.name == "handling_effect"]
    assert slope.number == pytest.approx(by_hand, abs=1e-5) and slope.sample == 36
    # LeBron, who has the ball more than most, ended more beside the new player, where the five
    # was short of its usual touches: the chances lean to the ball handler.
    assert by_hand > 0
    # Pulled hard toward nothing, nothing leans.
    assert build(paths, k=1e12).number("C11", "handling_effect") == pytest.approx(0.0, abs=1e-6)


def test_before_the_cameras_have_counted_a_game_only_the_weight_is_known(paths: Paths) -> None:
    game = TwoFives(paths, GAME_BEFORE, date(2026, 1, 8))
    game.add(1, LEBRON, "missed_fg", 3, zone=RIM)
    given = {(value.name, value.player_id): value.number for value in build(paths).of("C11")}
    assert given.pop(("lineup_weight", None)) == 1.0
    assert len(given) == 3 + 3 * 4 and set(given.values()) == {None}
