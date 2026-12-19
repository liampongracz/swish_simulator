"""Rebounding size (F5), fitted on rebounded misses planted between fives of different sizes."""

from datetime import date

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, fits, read_registry
from swish.features.sizes import HEIGHT, SIZED, size_effect_of, usual_strength_of
from tests.features.helpers import CELTICS, LAKERS, NUGGETS, add_player, add_roster_spell, batch, eastern
from tests.features.test_team_strength import settings
from tests.features.test_tendencies import AFTERNOON, FIVES, GAME, Played
from tests.features.test_tendencies import paths as paths

__all__ = ["paths"]

K = 40.0
# A Laker who has played no game and has no height on file.
UNKNOWN = 16
# Each team's inches. Two of the Celtics have no height on file.
INCHES = {LAKERS: 80, NUGGETS: 78, CELTICS: 76}
ON_FILE = (*FIVES[LAKERS], *FIVES[NUGGETS], *FIVES[CELTICS][:3])
# Each team at each of the others: the team with the ball, the team defending, and how many of
# its ten rebounded misses its first player got. The defense's first player got the rest.
MISSES = (
    (LAKERS, NUGGETS, 4),
    (NUGGETS, LAKERS, 2),
    (NUGGETS, CELTICS, 3),
    (CELTICS, NUGGETS, 1),
    (CELTICS, LAKERS, 5),
    (LAKERS, CELTICS, 3),
)


def build(paths: Paths, **changes: float | None) -> Context:
    numbers: dict[str, float | None] = {"k": K}
    registry = read_registry(settings(F5=numbers | changes))
    with visit(paths) as db:
        return build_context(db, paths, registry, GAME, AFTERNOON, stage=2, cached=False)


def on_file(paths: Paths) -> None:
    with batch(paths):
        for team, five in FIVES.items():
            for player in five:
                if player in ON_FILE:
                    add_player(paths, player, height=INCHES[team])
        add_roster_spell(paths, FIVES[LAKERS][0], LAKERS, eastern(date(2025, 10, 1), 12))
        add_roster_spell(paths, FIVES[NUGGETS][0], NUGGETS, eastern(date(2025, 10, 1), 12))
        add_roster_spell(paths, UNKNOWN, LAKERS, eastern(date(2025, 10, 1), 12))


def round_robin(paths: Paths) -> None:
    pairs = ((LAKERS, NUGGETS), (NUGGETS, CELTICS), (CELTICS, LAKERS))
    for place, (away, home) in enumerate(pairs):
        game = Played(paths, f"002250050{place}", date(2026, 1, 6 + 2 * place), away, home)
        for team, opponent, got in MISSES:
            if {team, opponent} == {away, home}:
                game.add(team, got, rebound="offensive", rebounder=FIVES[team][0])
                game.add(team, 10 - got, rebound="defensive", rebounder=FIVES[opponent][0])


def test_the_slopes_are_fitted_on_top_of_what_the_players_shares_give(paths: Paths) -> None:
    on_file(paths)
    round_robin(paths)
    context = build(paths)
    assert context.number("F5", "lineup_weight") == 1.0
    # The league's player gets 18 of 60 misses between five on offense and 42 between five on
    # defense. Each team's first player was on the floor for 20 misses on each side, and his
    # share is pulled toward the league's by 80. His four teammates got none.
    got = {team: sum(mine for offense, _, mine in MISSES if offense == team) for team in FIVES}
    kept = {team: sum(10 - theirs for _, defense, theirs in MISSES if defense == team) for team in FIVES}
    offense = {team: (got[team] + 80 * 0.06) / 100 + 4 * (80 * 0.06) / 100 for team in FIVES}
    defense = {team: (kept[team] + 80 * 0.14) / 100 + 4 * (80 * 0.14) / 100 for team in FIVES}
    mine = np.array([offense[team] for team, _, _ in MISSES])
    theirs = np.array([defense[team] for _, team, _ in MISSES])
    # Every pair of fives has ten misses, so the usual strength is the plain mean of the logs.
    usual = float(np.exp(np.log(mine).mean())), float(np.exp(np.log(theirs).mean()))
    assert context.number("F5", usual_strength_of("offense")) == pytest.approx(usual[0], abs=1e-6)
    assert context.number("F5", usual_strength_of("defense")) == pytest.approx(usual[1], abs=1e-6)
    # Thirteen of the fifteen players have a height on file, and each was on the floor as often.
    league = (5 * 80 + 5 * 78 + 3 * 76) / 13
    assert context.number("F5", "league_height") == pytest.approx(league, abs=1e-6)
    tall = {LAKERS: 80.0, NUGGETS: 78.0, CELTICS: (3 * 76 + 2 * league) / 5}
    along = (
        np.log(mine / usual[0]),
        np.log(theirs / usual[1]),
        np.array([tall[team] - tall[opponent] for team, opponent, _ in MISSES]),
    )
    won, tried = np.array([float(one) for _, _, one in MISSES]), np.full(len(MISSES), 10.0)
    odds = np.log(mine) - np.log(theirs)
    samples = {value.name: value.sample for value in context.of("F5")}
    for name, far in zip(SIZED, along, strict=True):
        slope = fits.slope(far, won, tried, odds, K)
        assert context.number("F5", size_effect_of(name)) == pytest.approx(slope, abs=1e-6)
        assert samples[size_effect_of(name)] == 60
        assert slope != 0.0
        # The next is fitted with this one already in.
        odds = odds + slope * far
    # A rostered player's height is as it is on file, and one with none on file has none.
    assert context.number("F5", HEIGHT, team_id=LAKERS, player_id=FIVES[LAKERS][0]) == 80
    assert context.number("F5", HEIGHT, team_id=NUGGETS, player_id=FIVES[NUGGETS][0]) == 78
    assert context.number("F5", HEIGHT, team_id=LAKERS, player_id=UNKNOWN) is None


def test_a_slope_is_pulled_toward_nothing_by_k_misses(paths: Paths) -> None:
    on_file(paths)
    round_robin(paths)
    loose, held = build(paths), build(paths, k=1e12)
    for name in SIZED:
        slope, pulled = loose.number("F5", size_effect_of(name)), held.number("F5", size_effect_of(name))
        assert slope is not None and pulled is not None
        assert abs(pulled) < 1e-6 < abs(slope)
    # The weight is the registry's, whatever is fitted.
    assert build(paths, lineup_weight=0.5).number("F5", "lineup_weight") == 0.5


def test_before_the_league_has_rebounded_a_miss_only_the_weight_and_the_heights_are_known(
    paths: Paths,
) -> None:
    on_file(paths)
    given = {(value.name, value.player_id): value.number for value in build(paths).of("F5")}
    assert given.pop(("lineup_weight", None)) == 1.0
    assert given.pop((HEIGHT, FIVES[LAKERS][0])) == 80
    assert given.pop((HEIGHT, FIVES[NUGGETS][0])) == 78
    assert set(given.values()) == {None}
    assert {name for name, _ in given} == {
        usual_strength_of("offense"),
        usual_strength_of("defense"),
        "league_height",
        *(size_effect_of(name) for name in SIZED),
        HEIGHT,
    }
