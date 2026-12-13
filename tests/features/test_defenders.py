"""The defenders' effects on where the opponents shoot from and on their shots at the rim: D1, D2
and D5."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, fits, read_registry
from swish.features.defenders import REST_WEIGHT, SHOOTER_K, explained
from swish.features.errors import FeatureError
from tests.features.helpers import add_stint
from tests.features.test_offense import (
    ABOVE,
    AFTERNOON,
    AUSTIN,
    CORNER,
    FAST,
    GAME,
    LAKERS_FIVE,
    LEBRON,
    MID,
    NEW,
    NIKOLA,
    NUGGETS_FIVE,
    PAINT,
    RIM,
    Planted,
    of,
    paths,  # noqa: F401
    sample,
)
from tests.features.test_team_strength import settings

K = 40.0
# Denver's five with Nikola on the floor, and with a reserve in his place.
BACKUP = 26
WITH_NIKOLA, WITHOUT_HIM = NUGGETS_FIVE, (BACKUP, *NUGGETS_FIVE[1:])
NAMES = {"D1": "rim_deterrence", "D2": "rim_accuracy_allowed", "D5": "three_point_deterrence"}


@dataclass(frozen=True)
class Shot:
    """One planted field goal attempt, and how many alike."""

    shooter: int
    zone: str
    made: bool
    five: tuple[int, ...]
    many: int = 1
    fast: bool = False
    fouled: bool = False
    season: int = 2025


def lakers(five: tuple[int, ...]) -> list[Shot]:
    """The Lakers' shots against one Denver five. With Nikola on the floor few of their twos are at
    the rim, few of those go in, and few of their shots are threes. Without him it is the other
    way round."""
    there = five == WITH_NIKOLA
    return [
        Shot(LEBRON, RIM, True, five, 1 if there else 5),
        Shot(LEBRON, RIM, False, five, 2),
        Shot(LEBRON, MID, True, five, 3 if there else 1),
        Shot(LEBRON, MID, False, five, 5 if there else 2),
        Shot(LEBRON, ABOVE, True, five, 1 if there else 3),
        Shot(LEBRON, ABOVE, False, five, 1 if there else 3),
        Shot(AUSTIN, RIM, True, five, 1 if there else 2),
        Shot(AUSTIN, RIM, False, five, 2 if there else 1),
        Shot(AUSTIN, PAINT, False, five, 3 if there else 1),
        Shot(AUSTIN, CORNER, True, five, 1 if there else 4),
    ]


# One game of January: the Lakers against each Denver five, and Nikola against the Lakers' five.
JANUARY = [
    *lakers(WITH_NIKOLA),
    *lakers(WITHOUT_HIM),
    Shot(NIKOLA, PAINT, True, LAKERS_FIVE, 3),
    Shot(NIKOLA, RIM, False, LAKERS_FIVE, 2),
    Shot(NIKOLA, RIM, True, LAKERS_FIVE, 1),
    Shot(NIKOLA, ABOVE, False, LAKERS_FIVE, 2),
]


def plant(
    paths: Paths,  # noqa: F811
    shots: Sequence[Shot],
    game_id: str = "0022500540",
    day: date = date(2026, 1, 8),
) -> None:
    """One game with the shots in it: a stint for Denver's five without Nikola beside the one the
    game starts with."""
    [season] = {shot.season for shot in shots}
    game = Planted(paths, game_id, day, season=season)
    add_stint(paths, game_id, 2, WITHOUT_HIM, LAKERS_FIVE)
    for shot in shots:
        how: dict[str, object] = {"zone": shot.zone, "stint": 2 if shot.five == WITHOUT_HIM else 1}
        how |= FAST if shot.fast else {}
        how |= {"is_shooting_foul": True} if shot.fouled else {}
        game.add(shot.shooter, "made_fg" if shot.made else "missed_fg", shot.many, **how)


def build(paths: Paths, **changes: dict[str, float | None]) -> Context:  # noqa: F811
    """Tonight's context for stage 2, with last season counting for half and each effect pulled by
    this file's k, unless a change says otherwise."""
    numbers: dict[str, dict[str, float | None]] = {
        feature_id: {"k": K, "last_season_weight": 0.5} for feature_id in NAMES
    }
    for feature_id, change in changes.items():
        numbers[feature_id] = numbers[feature_id] | change
    registry = read_registry(settings(**numbers))
    with visit(paths) as db:
        return build_context(db, paths, registry, GAME, AFTERNOON, stage=2, cached=False)


def effect(context: Context, feature_id: str, player_id: int = NIKOLA) -> float:
    """One player's effect as a defender."""
    number = of(context, feature_id, NAMES[feature_id], player_id)
    assert number is not None
    return number


def a_three(shot: Shot) -> bool | None:
    return shot.zone in (CORNER, ABOVE)


def a_two_at_the_rim(shot: Shot) -> bool | None:
    return None if a_three(shot) else shot.zone == RIM


def a_make_at_the_rim(shot: Shot) -> bool | None:
    return shot.made if shot.zone == RIM and not shot.fouled else None


def expected(
    shots: Sequence[Shot], what: Callable[[Shot], bool | None], k: float = K, last: float = 0.5
) -> dict[int, float]:
    """Each defender's effect, from the regression laid out whole: a row for each kind of shot,
    with an effect for the half court or transition, one for the shooter and one for each of the
    five defenders."""
    rows: list[list[fits.Term]] = []
    won: list[float] = []
    tried: list[float] = []
    for shot in shots:
        outcome = what(shot)
        if outcome is None:
            continue
        weight = shot.many * (1.0 if shot.season == 2025 else last)
        court: fits.Term = ("court", "fast" if shot.fast else "slow")
        defenders: list[fits.Term] = [("defender", str(player)) for player in shot.five]
        rows.append([court, ("shooter", str(shot.shooter)), *defenders])
        won.append(weight * outcome)
        tried.append(weight)
    chance = sum(won) / sum(tried)
    spread = chance * (1 - chance)
    pull = {"court": 1e-6, "shooter": SHOOTER_K * spread, "defender": k * spread}
    penalties = {term: pull[term[0]] for row in rows for term in row}
    effects = fits.logistic(rows, won, tried, [0.0] * len(rows), penalties)
    return {int(term[1]): effect for term, effect in effects.items() if term[0] == "defender"}


def test_a_fit_of_many_rows_gives_what_the_fit_laid_out_whole_gives() -> None:
    random = np.random.default_rng(7)
    places = np.column_stack([random.integers(0, 2, 60), 2 + random.integers(0, 3, 60), np.full(60, -1)])
    places[::4, 2] = 5 + random.integers(0, 2, 15)
    tried = random.integers(1, 6, 60).astype(float)
    won = np.minimum(tried, random.integers(0, 4, 60)).astype(float)
    pull = np.array([1e-6, 1e-6, 2.0, 2.0, 2.0, 5.0, 5.0])
    wide = fits.logistic_wide(places, won, tried, pull)
    rows: list[list[fits.Term]] = [[(str(place),) for place in row if place >= 0] for row in places]
    whole = fits.logistic(
        rows, list(won), list(tried), [0.0] * 60, {(str(place),): pull[place] for place in range(7)}
    )
    assert [whole[str(place),] for place in range(7)] == pytest.approx(list(wide), abs=2e-6)
    # A row can have no successes or nothing but, and the effects stay finite.
    lopsided = fits.logistic_wide(
        np.array([[0], [1]]), np.array([0.0, 3.0]), np.array([3.0, 3.0]), pull[:2] + 1
    )
    assert lopsided[0] < 0 < lopsided[1] and np.all(np.isfinite(lopsided))
    with pytest.raises(FeatureError, match="more successes than trials"):
        fits.logistic_wide(np.array([[0]]), np.array([2.0]), np.array([1.0]), np.array([1.0]))
    with pytest.raises(FeatureError, match="a place past its terms"):
        fits.logistic_wide(np.array([[1]]), np.array([0.0]), np.array([1.0]), np.array([1.0]))


def test_a_defenders_effect_is_what_the_opponents_did_with_him_on_the_floor(paths: Paths) -> None:  # noqa: F811
    plant(paths, JANUARY)
    context = build(paths)
    for feature_id, what in (("D1", a_two_at_the_rim), ("D2", a_make_at_the_rim), ("D5", a_three)):
        name, effects = NAMES[feature_id], expected(JANUARY, what)
        # With Nikola on the floor the Lakers got to the rim less, made less there and took fewer
        # threes, and the reserve in his place is charged with the opposite.
        assert effects[NIKOLA] < -0.01 and effects[BACKUP] > 0.01
        assert of(context, feature_id, name, NIKOLA) == pytest.approx(effects[NIKOLA], abs=2e-6)
        assert of(context, feature_id, name, LEBRON) == pytest.approx(effects[LEBRON], abs=2e-6)
        # A rostered player the fit never saw is an average defender, on the penalty alone.
        assert of(context, feature_id, name, NEW) == 0.0
        assert sample(context, feature_id, name, NEW) == K
        assert context.number(feature_id, "lineup_weight") == 1.0
        # The weight, at the rim how much each protector after the strongest counts (F4), and an
        # effect for each of the four on a roster.
        at_the_rim = feature_id in ("D1", "D2")
        assert context.number(feature_id, REST_WEIGHT) == (1.0 if at_the_rim else None)
        assert len(context.of(feature_id)) == 1 + at_the_rim + 4
    # The sample is the attempts he defended: 17 twos, 6 shots at the rim and 20 attempts.
    assert sample(context, "D1", NAMES["D1"], NIKOLA) == 17 + K
    assert sample(context, "D2", NAMES["D2"], NIKOLA) == 6 + K
    assert sample(context, "D5", NAMES["D5"], NIKOLA) == 20 + K
    # The more an effect is pulled toward nothing, the nearer nothing it is.
    held = build(paths, D1={"k": 4000.0})
    assert 0 > effect(held, "D1") > effect(context, "D1") / 10
    assert build(paths, D1={"lineup_weight": 0.25}).number("D1", "lineup_weight") == 0.25


def test_a_defender_isnt_charged_with_the_shooters_he_faced_or_the_fast_breaks(paths: Paths) -> None:  # noqa: F811
    # Each shooter is the same against either five: LeBron lives at the rim and Austin away from
    # it. The reserve happened to be on the floor for LeBron's shots and for the fast breaks.
    shots = [
        Shot(LEBRON, RIM, True, WITH_NIKOLA, 32),
        Shot(LEBRON, MID, False, WITH_NIKOLA, 8),
        Shot(AUSTIN, RIM, True, WITH_NIKOLA, 24),
        Shot(AUSTIN, MID, False, WITH_NIKOLA, 96),
        Shot(LEBRON, RIM, True, WITHOUT_HIM, 128),
        Shot(LEBRON, MID, False, WITHOUT_HIM, 32),
        Shot(AUSTIN, RIM, True, WITHOUT_HIM, 8),
        Shot(AUSTIN, MID, False, WITHOUT_HIM, 32),
        Shot(AUSTIN, RIM, True, WITHOUT_HIM, 40, fast=True),
        Shot(AUSTIN, MID, False, WITHOUT_HIM, 8, fast=True),
    ]
    plant(paths, shots)
    # By the count alone the rim's share was 35 percent with Nikola and 71 percent without him,
    # which is 1.5 apart in log odds. The fit leaves him next to none of it.
    context = build(paths, D1={"k": 1.0})
    assert abs(effect(context, "D1")) < 0.1
    assert effect(context, "D1") == pytest.approx(expected(shots, a_two_at_the_rim, k=1.0)[NIKOLA], abs=2e-6)


def test_last_seasons_shots_count_for_less_and_older_ones_not_at_all(paths: Paths) -> None:  # noqa: F811
    plant(paths, JANUARY)
    before = [
        Shot(LEBRON, RIM, True, WITH_NIKOLA, 12, season=2024),
        Shot(LEBRON, MID, False, WITH_NIKOLA, 2, season=2024),
    ]
    plant(paths, before, "0022400900", date(2025, 3, 3))
    older = [Shot(LEBRON, RIM, True, WITH_NIKOLA, 30, season=2023)]
    plant(paths, older, "0022300900", date(2024, 3, 3))
    name = NAMES["D1"]
    for last in (0.5, 0.0, 1.0):
        context = build(paths, D1={"last_season_weight": last})
        effects = expected([*JANUARY, *before], a_two_at_the_rim, last=last)
        assert of(context, "D1", name, NIKOLA) == pytest.approx(effects[NIKOLA], abs=2e-6), last
        assert sample(context, "D1", name, NIKOLA) == pytest.approx(17 + 14 * last + K)
    # Last season he let LeBron to the rim, which a fit that counts it holds against him.
    assert (
        expected([*JANUARY, *before], a_two_at_the_rim, last=1.0)[NIKOLA]
        > expected(JANUARY, a_two_at_the_rim)[NIKOLA]
    )


def test_before_the_league_has_taken_a_shot_there_are_only_the_weights(paths: Paths) -> None:  # noqa: F811
    context = build(paths)
    for feature_id in NAMES:
        weights = {value.name: value.number for value in context.of(feature_id)}
        rest = {REST_WEIGHT: 1.0} if feature_id in ("D1", "D2") else {}
        assert weights == {"lineup_weight": 1.0, **rest}
    # A heave, garbage time and the preseason aren't read, nor a chance with four defenders listed.
    game = Planted(paths, "0022500540", date(2026, 1, 8))
    game.add(LEBRON, "missed_fg", zone=ABOVE, is_heave=True)
    game.add(LEBRON, "made_fg", 3, zone=RIM, start_margin=25, start_seconds=2500.0)
    add_stint(paths, "0022500540", 2, WITH_NIKOLA[:4], LAKERS_FIVE)
    game.add(LEBRON, "made_fg", zone=RIM, stint=2)
    Planted(paths, "0012500010", date(2025, 10, 8), season_type="preseason").add(LEBRON, "made_fg", zone=RIM)
    later = build(paths)
    assert all(len(later.of(feature_id)) == len(context.of(feature_id)) for feature_id in NAMES)


def test_the_whole_of_a_fit_gives_each_attempt_its_odds() -> None:
    """E4 reads what the shooter and the five give each attempt from the whole of one fit."""
    made_up = np.random.default_rng(3)
    rows = 400
    five = np.array([made_up.choice(np.arange(10, 30), 5, replace=False) for _ in range(rows)])
    shooter = made_up.integers(1, 6, rows)
    in_transition = made_up.random(rows) < 0.2
    tried = made_up.integers(1, 4, rows)
    won = made_up.binomial(tried, 0.4)
    seasons = np.where(made_up.random(rows) < 0.5, 2025, 2024)
    whole = explained(2025, seasons, five, shooter, in_transition, tried, won, k=50.0, last_season_weight=0.5)
    assert whole is not None
    assert whole.attempts == int(tried.sum())
    assert list(whole.shooters) == [1, 2, 3, 4, 5] and len(whole.defenders) == 20
    odds = whole.odds(five[:2], shooter[:2], in_transition[:2])
    for row in range(2):
        by_hand = (
            whole.base[int(in_transition[row])]
            + whole.shooter_effects[list(whole.shooters).index(shooter[row])]
            + sum(whole.defender_effects[list(whole.defenders).index(player)] for player in five[row])
        )
        assert odds[row] == pytest.approx(by_hand)
    # A player the fit didn't see has no effect.
    unseen = whole.odds(np.array([[90, 91, 92, 93, 94]]), np.array([99]), np.array([False]))
    assert unseen[0] == pytest.approx(whole.base[0])
    # With nothing tried there is no fit.
    assert (
        explained(
            2025, seasons, five, shooter, in_transition, tried * 0, won * 0, k=50.0, last_season_weight=0.5
        )
        is None
    )
