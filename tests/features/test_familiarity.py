"""What a five's possessions together do to a chance (F7), fitted on games planted on different dates."""

import math
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, fits, queries, read_registry
from swish.features.familiarity import five_effect_on, of_five, of_pairs, pairs_effect_on
from swish.features.known import Known
from swish.features.lineups import OUTCOMES
from tests.features.helpers import LAKERS, NUGGETS, add_game, add_roster_spell, batch, database, eastern
from tests.features.test_lineups import SECOND_FIVE, TwoFives
from tests.features.test_offense import (
    AFTERNOON,
    AUSTIN,
    GAME,
    GAME_DAY,
    LAKERS_FIVE,
    LEBRON,
    NEW,
    NIKOLA,
    RIM,
    of,
)
from tests.features.test_team_strength import settings

K = 30.0
# Each of a planted game's two stints has 100 possessions of each team.
A_STINT = 200


@pytest.fixture
def paths(home: Path) -> Paths:
    """Two games of this season and one of the last. LeBron makes 2 of 6 at the rim in this season's
    first, when nobody has played together, and 5 of 6 in its second."""
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
        for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NEW, LAKERS), (NIKOLA, NUGGETS)):
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
        TwoFives(paths, "0022400500", date(2025, 1, 8), season=2024)
        first = TwoFives(paths, "0022500500", date(2026, 1, 6))
        first.shots(1, LEBRON, RIM, 2, 4)
        second = TwoFives(paths, "0022500520", date(2026, 1, 8))
        second.shots(1, LEBRON, RIM, 5, 1)
    return paths


def build(paths: Paths, k: float = K) -> Context:
    with visit(paths) as db:
        registry = read_registry(settings(F1={"k": 1e15}, F2={"k": 1e15}, F7={"k": k}))
        return build_context(db, paths, registry, GAME, AFTERNOON, stage=3, cached=False)


def test_a_fives_possessions_are_counted_to_the_day_before_each_game(paths: Paths) -> None:
    with visit(paths) as db, Known(db, AFTERNOON) as known:
        rows = known.rows(queries.TOGETHER_BEFORE, [2024, 2025, date(2026, 1, 19)])
    found = {(game_id, tuple(five)): (before, pairs) for game_id, five, before, pairs in rows}
    usual, other = tuple(sorted(LAKERS_FIVE)), tuple(sorted(SECOND_FIVE))
    # A season's first game has nothing before it, whatever the season before had.
    for game_id in ("0022400500", "0022500500"):
        assert found[game_id, usual] == (0, [0] * 10) and found[game_id, other] == (0, [0] * 10)
    # In the second game each five has its own stint of the first behind it. The four in both fives have
    # both stints, and each one's pairs with the fifth player have one.
    for five in (usual, other):
        before, pairs = found["0022500520", five]
        assert before == A_STINT and sorted(pairs) == [A_STINT] * 4 + [2 * A_STINT] * 6
    # Denver's five played both stints of each game.
    [denver] = [five for game_id, five in found if game_id == "0022500520" and five not in (usual, other)]
    assert found["0022500520", denver] == (2 * A_STINT, [2 * A_STINT] * 10)


def test_the_slopes_are_read_from_how_a_player_did_as_his_five_grew_together(paths: Paths) -> None:
    context = build(paths)
    # He ended six chances in each game, so his usual is half of what the second had.
    five, pairs = of_five(A_STINT), of_pairs([2 * A_STINT] * 6 + [A_STINT] * 4)
    assert of(context, "F7", "usual_five", LEBRON) == pytest.approx(five / 2, abs=1e-6)
    assert of(context, "F7", "usual_pairs", LEBRON) == pytest.approx(pairs / 2, abs=1e-6)
    assert of(context, "F7", "usual_five", AUSTIN) is None
    # He made 2 of 6 before the five had played and 5 of 6 after, 7 of 12 in all.
    own, won, tried = math.log(7 / 5), np.array([2.0, 5.0]), np.array([6.0, 6.0])
    side = np.array([-0.5, 0.5])
    by_pairs = fits.slope(pairs * side, won, tried, np.full(2, own), K)
    by_five = fits.slope(five * side, won, tried, own + by_pairs * pairs * side, K)
    assert by_pairs > 0 and by_five > 0
    assert context.number("F7", pairs_effect_on("rim_make")) == pytest.approx(by_pairs, abs=1e-5)
    assert context.number("F7", five_effect_on("rim_make")) == pytest.approx(by_five, abs=1e-5)
    [value] = [one for one in context.of("F7") if one.name == five_effect_on("rim_make")]
    assert value.sample == 12
    assert len(context.of("F7")) == 2 * 2 + 2 * len(OUTCOMES) + 2 * 4


def test_a_slope_is_pulled_toward_nothing_by_its_k(paths: Paths) -> None:
    held = build(paths, k=1e15)
    for name_of in (pairs_effect_on, five_effect_on):
        assert held.number("F7", name_of("rim_make")) == pytest.approx(0.0, abs=1e-6)


def test_before_any_chance_there_is_no_slope(home: Path) -> None:
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
        add_roster_spell(paths, LEBRON, LAKERS, eastern(date(2025, 10, 1), 12))
    context = build(paths)
    assert context.number("F7", "possessions", team_id=LAKERS) == 0
    for outcome in OUTCOMES:
        assert context.number("F7", pairs_effect_on(outcome)) is None
    assert of(context, "F7", "usual_pairs", LEBRON) is None
