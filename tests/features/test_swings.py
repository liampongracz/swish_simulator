"""The game-to-game swing (C13), counted from nights planted by hand."""

from datetime import date, datetime
from pathlib import Path

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.swings import Spread, spread_of
from tests.features.helpers import LAKERS, NUGGETS, add_game, add_roster_spell, batch, database, eastern
from tests.features.test_offense import (
    AFTERNOON,
    AUSTIN,
    GAME,
    GAME_DAY,
    LAKERS_FIVE,
    LEBRON,
    NEW,
    NIKOLA,
    NUGGETS_FIVE,
    RIM,
    Planted,
    of,
    sample,
)
from tests.features.test_team_strength import settings

K, ACCURACY_K = 4.0, 6.0


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
        for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NEW, LAKERS), (NIKOLA, NUGGETS)):
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
    return paths


def build(paths: Paths, cutoff: datetime = AFTERNOON) -> Context:
    registry = read_registry(settings(C13={"k": K, "accuracy_k": ACCURACY_K}))
    with visit(paths) as db:
        return build_context(db, paths, registry, GAME, cutoff, stage=2, cached=False)


def night(
    paths: Paths, game_id: str, day: date, lebron: tuple[int, int], austin: int, season: int = 2025
) -> None:
    """One game. LeBron makes and misses so many at the rim, Austin loses the ball so many times
    and Nikola four times, and nobody else ends a chance."""
    game = Planted(paths, game_id, day, season=season)
    game.shots(LEBRON, RIM, *lebron)
    game.add(AUSTIN, "turnover", austin, turnover_type="dead")
    game.add(NIKOLA, "turnover", 4, turnover_type="dead")


def two_nights(paths: Paths) -> None:
    """LeBron ends six of the Lakers' eight chances one night and two the next, and Austin the
    rest. LeBron makes 4 of 6 at the rim and then 0 of 2."""
    night(paths, "0022500540", date(2026, 1, 8), (4, 2), 2)
    night(paths, "0022500560", date(2026, 1, 10), (0, 2), 6)


def test_a_swing_is_what_the_squared_misses_have_beyond_chance() -> None:
    # One player's three nights of one season, each with a binomial spread of 1: chance expects a
    # squared miss of 2/3 for each, as a night is a third of its own average.
    player, own = np.array([7, 7, 7]), np.array([0, 0, 0])
    missed, chance = np.array([2.0, -1.0, -1.0]), np.ones(3)
    spread = spread_of(player, own, missed, chance, np.full(3, 2 / 3))
    assert spread.nights == {7: 3}
    assert spread.beyond[7] == pytest.approx(6 - 2)
    assert spread.weight[7] == pytest.approx(3 * (2 / 3) ** 2)
    assert spread.league == pytest.approx(3.0)
    assert spread.of(7, 0.0) == pytest.approx(3.0**0.5)


def test_a_players_swing_is_pulled_toward_the_leagues_by_k_nights() -> None:
    spread = Spread({1: 9.0, 2: -1.0}, {1: 3.0, 2: 1.0}, {1: 6, 2: 2})
    # The league's is 8 over 4, and a night of an average player weighs 4 over 8.
    assert spread.league == pytest.approx(2.0)
    assert spread.of(1, 4.0) == pytest.approx(((9 + 4 * 0.5 * 2) / (3 + 4 * 0.5)) ** 0.5)
    # Nights no further apart than chance are a swing of nothing, and a player with no night has
    # the league's.
    assert spread.of(2, 0.0) == 0.0
    assert spread.of(3, 4.0) == pytest.approx(2.0**0.5)
    assert Spread({1: -2.0}, {1: 1.0}, {1: 3}).league == 0.0
    assert Spread({}, {}, {}).league is None
    assert Spread({}, {}, {}).of(1, 4.0) is None


def test_a_night_that_is_its_whole_season_says_nothing() -> None:
    spread = spread_of(np.array([7]), np.array([0]), np.array([1.5]), np.array([2.0]), np.array([0.0]))
    assert spread.league is None


def _usage_sums() -> dict[int, tuple[float, float]]:
    """Each player's sums over the two nights, worked out by hand. With a prior of one chance the
    strengths of a season come to LeBron's and Austin's 41/85 each and 1/85 for the other three,
    and to Nikola's 41/45 and 1/45 for the other four."""
    ended = {LEBRON: (6, 2), AUSTIN: (2, 6), NIKOLA: (4, 4)}
    sums = {}
    for five, chances, high, low in ((LAKERS_FIVE, 8, 41 / 85, 1 / 85), (NUGGETS_FIVE, 4, 41 / 45, 1 / 45)):
        for player in five:
            share = high if player in ended else low
            spread = chances * share * (1 - share)
            missed = [count - chances * share for count in ended.get(player, (0, 0))]
            # Each night is half of its season's spread.
            beyond = sum(miss**2 - spread / 2 for miss in missed)
            sums[player] = (beyond, 2 * (spread / 2) ** 2)
    return sums


def test_the_usage_swing_sets_a_night_against_the_players_strength(paths: Paths) -> None:
    two_nights(paths)
    context = build(paths)
    sums = _usage_sums()
    beyond, weight = sum(one for one, _ in sums.values()), sum(one for _, one in sums.values())
    league = beyond / weight
    assert context.number("C13", "league_usage_swing") == pytest.approx(league**0.5, abs=1e-5)
    # Ten players and two nights each.
    assert next(v for v in context.of("C13") if v.name == "league_usage_swing").sample == 20
    pull = K * weight / 20
    mine = (sums[LEBRON][0] + pull * league) / (sums[LEBRON][1] + pull)
    assert of(context, "C13", "usage_swing", LEBRON) == pytest.approx(mine**0.5, abs=1e-5)
    assert sample(context, "C13", "usage_swing", LEBRON) == 2 + K
    # A player with no night has the league's.
    assert of(context, "C13", "usage_swing", NEW) == pytest.approx(league**0.5, abs=1e-5)
    assert sample(context, "C13", "usage_swing", NEW) == K


def test_the_accuracy_swing_sets_a_night_against_the_players_accuracy(paths: Paths) -> None:
    two_nights(paths)
    context = build(paths)
    # LeBron made 4 of 8 at the rim. His nights are 1 over and 1 under, with binomial spreads of
    # 1.5 and 0.5. Chance expects 1.5 x (1 - 6/8) x 8/7 and 0.5 x (1 - 2/8) x 8/7, 3/7 each.
    beyond = 2 * (1 - 3 / 7)
    weight = (1.5 * (1 - 1.5 / 2)) ** 2 + (0.5 * (1 - 0.5 / 2)) ** 2
    league = (beyond / weight) ** 0.5
    assert context.number("C13", "league_accuracy_swing") == pytest.approx(league, abs=1e-5)
    # Only he took a shot, so his own is the league's whatever the pull.
    assert of(context, "C13", "accuracy_swing", LEBRON) == pytest.approx(league, abs=1e-5)
    assert sample(context, "C13", "accuracy_swing", LEBRON) == 2 + ACCURACY_K
    assert of(context, "C13", "accuracy_swing", NIKOLA) == pytest.approx(league, abs=1e-5)
    assert len(context.of("C13")) == 2 + 2 * 4


def test_a_night_is_set_against_its_own_season(paths: Paths) -> None:
    two_nights(paths)
    before = build(paths)
    # One night of last season, alone in it: it is its own average and changes nothing.
    night(paths, "0022400300", date(2024, 12, 1), (2, 0), 1, season=2024)
    after = build(paths)
    for name in ("league_usage_swing", "league_accuracy_swing"):
        assert after.number("C13", name) == before.number("C13", name)


def test_every_swing_is_missing_before_the_league_has_a_night(paths: Paths) -> None:
    context = build(paths)
    assert len(context.of("C13")) == 2 + 2 * 4
    assert all(value.number is None and value.sample is None for value in context.of("C13"))
