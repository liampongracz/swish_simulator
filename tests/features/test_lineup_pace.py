"""Lineup pace (F8), fitted on first chances planted with two fives that take different times."""

from datetime import date

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from tests.features.helpers import LAKERS, NUGGETS, add_chance
from tests.features.test_lineups import SECOND_FIVE, SITS, TwoFives
from tests.features.test_lineups import paths as paths
from tests.features.test_offense import (
    AFTERNOON,
    AUSTIN,
    GAME,
    LAKERS_FIVE,
    LEBRON,
    NEW,
    NIKOLA,
    NUGGETS_FIVE,
)
from tests.features.test_team_strength import settings

__all__ = ["paths"]

K = 4.0
FIVES = {1: LAKERS_FIVE, 2: SECOND_FIVE}


def build(paths: Paths, **changes: float | None) -> Context:
    numbers: dict[str, float | None] = {"k": K}
    registry = read_registry(settings(F8=numbers | changes))
    with visit(paths) as db:
        return build_context(db, paths, registry, GAME, AFTERNOON, stage=2, cached=False)


class Timed(TwoFives):
    """A game of two Laker fives whose possessions take a set time."""

    def first(self, stint: int, team: int, many: int, seconds: float, start_type: str = "made_shot") -> None:
        """``many`` possessions of one team, each a missed shot after ``seconds``."""
        other, shooter = (NUGGETS, LEBRON) if team == LAKERS else (LAKERS, NIKOLA)
        for _ in range(many):
            self.seq += 1
            add_chance(
                self.paths, self.game_id, self.seq, team, other, shooter,
                stint=stint, seconds=seconds, start_type=start_type,
            )  # fmt: skip


# What is planted: the season, the team with the ball, the stint, how many first chances and the
# seconds each took. The Lakers' usual five takes 12 seconds this season and the five with the new
# player 18, and Denver 14 against either.
PLANTED = (
    (2025, LAKERS, 1, 6, 12.0),
    (2025, LAKERS, 2, 4, 18.0),
    (2025, NUGGETS, 1, 5, 14.0),
    (2024, LAKERS, 1, 3, 10.0),
)


def planted(paths: Paths) -> None:
    games = {
        2025: Timed(paths, "0022500540", date(2026, 1, 8)),
        2024: Timed(paths, "0022400540", date(2025, 1, 8), season=2024),
    }
    for season, team, stint, many, seconds in PLANTED:
        games[season].first(stint, team, many, seconds)


def by_hand() -> tuple[dict[int, float], float]:
    """The same regression with every term laid out: each player's effect, and the sum the Lakers
    usually have on the floor this season."""
    terms: dict[object, int] = {"league": 0}
    rows = []
    for season, team, stint, many, seconds in PLANTED:
        five = FIVES[stint] if team == LAKERS else NUGGETS_FIVE
        other = NUGGETS if team == LAKERS else LAKERS
        has = ["league", ("offense", season, team), ("defense", season, other), *five]
        rows.append(([terms.setdefault(term, len(terms)) for term in has], many, seconds))
    laid, weights = np.zeros((len(rows), len(terms))), np.array([float(many) for _, many, _ in rows])
    for row, (places, _, _) in enumerate(rows):
        laid[row, places] = 1.0
    pull = np.array([1e-6 if term == "league" else 1.0 if isinstance(term, tuple) else K for term in terms])
    took = np.array([seconds for _, _, seconds in rows])
    effects = np.linalg.solve(laid.T @ (laid * weights[:, None]) + np.diag(pull), laid.T @ (weights * took))
    of = {term: float(effects[place]) for term, place in terms.items() if isinstance(term, int)}
    usual = (6 * sum(of[one] for one in LAKERS_FIVE) + 4 * sum(of[one] for one in SECOND_FIVE)) / 10
    return of, usual


def test_a_players_effect_is_his_own_in_one_fit_with_the_teams_pace_in_it(paths: Paths) -> None:
    planted(paths)
    context = build(paths)
    assert context.number("F8", "lineup_weight") == 1.0
    of, usual = by_hand()
    given = {
        value.player_id: value
        for value in context.of("F8")
        if value.name == "pace_effect" and value.player_id is not None
    }
    assert set(given) == {LEBRON, AUSTIN, NEW, NIKOLA}
    for player_id, value in given.items():
        assert value.number == pytest.approx(of[player_id], abs=1e-5)
    # The new player's five was the slower one, and the player he came on for sat through it.
    assert of[NEW] > 0 > of[SITS]
    # The sample is the first chances a player was on offense for, of both seasons, and k.
    assert given[LEBRON].sample == 6 + 4 + 3 + K
    assert given[NEW].sample == 4 + K
    assert given[NIKOLA].sample == 5 + K
    # What the Lakers usually have on the floor is this season's alone, by its first chances.
    assert context.number("F8", "usual_lineup_pace", team_id=LAKERS) == pytest.approx(usual, abs=1e-5)
    assert context.number("F8", "usual_lineup_pace", team_id=NUGGETS) == pytest.approx(
        sum(of[one] for one in NUGGETS_FIVE), abs=1e-5
    )
    # Tonight the usual five is faster than the Lakers usually are, and the other slower.
    assert sum(of[one] for one in LAKERS_FIVE) < usual < sum(of[one] for one in SECOND_FIVE)


def test_an_effect_is_pulled_toward_nothing_by_k_first_chances(paths: Paths) -> None:
    planted(paths)
    held = build(paths, k=1e9)
    for value in held.of("F8"):
        if value.name in ("pace_effect", "usual_lineup_pace"):
            assert value.number == pytest.approx(0.0, abs=1e-5)
    # The weight is the registry's, whatever is fitted.
    assert build(paths, lineup_weight=0.25).number("F8", "lineup_weight") == 0.25


def test_before_the_league_has_a_first_chance_only_the_weight_is_known(paths: Paths) -> None:
    given = [(value.name, value.number) for value in build(paths).of("F8")]
    assert given == [("lineup_weight", 1.0)]
