"""Rebounding size (F5): what the two fives' combined rebounding and their heights add to the
players' own shares of a rebounded miss. It enters at stage 2.

The design is in the Features tab, under "F. Lineup and matchup": F5 is the combined rebounding
rates and heights of each side's five. The choices it left open are in
docs/decisions/2026-12-11-rebounding-size.md.

The possession model gives a rebounded miss to the offense by the players' own shares (C10, D6):
each player's share on his side is a strength, and the offense's chance is its strengths over
both sides'. A player's share was earned beside his usual teammates, so that rule takes five
strong rebounders to get five strong shares' worth, where they compete with each other for the
same misses. And it knows nothing of size but what the shares already hold. F5 is three slopes
across the league on the log odds that a rebounded miss goes to the offense, on top of that rule:

- ``OFFENSE``: for each 1 the log of the offense's combined strength is above the league's usual.
  Below 0 where strong rebounders together get less than their shares add up to.
- ``DEFENSE``: the same of the defense's combined strength. Above 0 where a strong five on
  defense gets less than its shares add up to.
- ``HEIGHT``: for each inch the offense's five is taller than the defense's, on average.

Each is fitted once a week on the rebounded misses of this season and last, by which fives were
on the floor, the three one after another with the ones before already in. A player's strength
in the fit is his share over those seasons, as crashing the glass (E3) reads it.
"""

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from swish.features import fits, queries
from swish.features.context import Value
from swish.features.define import Asked, feature, tuning_of
from swish.features.offense import ON_THE_FLOOR
from swish.features.shares import LINEUP_WEIGHT
from swish.features.tendencies import DEFENSE, OFFENSE, rebounds_by_fives

HEIGHT = "height"
# What a slope is fitted for, in the order they are fitted.
SIZED = (OFFENSE, DEFENSE, HEIGHT)

__all__ = ["HEIGHT", "SIZED", "rebounding_size", "size_effect_of", "usual_strength_of"]


def size_effect_of(name: str) -> str:
    """The name of the slope for one of ``SIZED``."""
    return f"{name}_effect"


def usual_strength_of(side: str) -> str:
    """The name of the league's usual combined strength of a five on one side."""
    return f"usual_{side}_strength"


@dataclass(frozen=True)
class _Fitted:
    """What one fit gives: the slopes by ``SIZED``, the rebounded misses they were read from, the
    league's usual combined strength of a five on each side, and the league's height."""

    slopes: dict[str, float]
    misses: int
    usual: dict[str, float]
    league_height: float | None


_NOT_FITTED = _Fitted({}, 0, {}, None)


def _heights(asked: Asked) -> dict[int, float]:
    """Each player's height in inches, where one is on file."""
    return asked.known.once(
        ("heights on file",),
        lambda: {int(player_id): float(height) for player_id, height in asked.known.rows(queries.HEIGHTS)},
    )


def _fit(asked: Asked) -> _Fitted:
    rows = rebounds_by_fives(asked)
    if rows is None or not rows.rebounded.sum():
        return _NOT_FITTED
    misses = rows.rebounded.astype(float)
    total = float(misses.sum())
    # The usual strength of a five is the one whose log is the mean over the league's misses.
    usual = {
        OFFENSE: float(np.exp(np.sum(misses * np.log(rows.mine)) / total)),
        DEFENSE: float(np.exp(np.sum(misses * np.log(rows.theirs)) / total)),
    }
    heights = _heights(asked)
    on_file = np.vectorize(lambda player_id: heights.get(int(player_id), np.nan), otypes=[float])
    tall = np.column_stack([on_file(rows.offense), on_file(rows.defense)])
    known = ~np.isnan(tall)
    weighed = float((known * misses[:, None]).sum())
    league_height = float(np.where(known, tall, 0.0).sum(axis=1) @ misses / weighed) if weighed else None
    filled = np.where(known, tall, league_height if league_height is not None else 0.0)
    along = {
        OFFENSE: np.log(rows.mine / usual[OFFENSE]),
        DEFENSE: np.log(rows.theirs / usual[DEFENSE]),
        HEIGHT: filled[:, :ON_THE_FLOOR].mean(axis=1) - filled[:, ON_THE_FLOOR:].mean(axis=1),
    }
    odds = np.log(rows.mine) - np.log(rows.theirs)
    k = fits.penalty_of(asked)
    slopes: dict[str, float] = {}
    for name in SIZED:
        slopes[name] = fits.slope(along[name], rows.got, rows.rebounded, odds, k)
        odds = odds + slopes[name] * along[name]
    return _Fitted(slopes, int(total), usual, league_height)


@feature("F5", tuned=(LINEUP_WEIGHT,))
def rebounding_size(asked: Asked) -> Iterator[Value]:
    """Rebounding size (F5): what the two fives' combined rebounding and their heights add to the
    log odds that a rebounded miss goes to the offense, on top of the ten players' own shares.

    For each of ``SIZED``, its name and ``_effect`` is a slope. ``offense_effect`` is how far the
    log odds move for each 1 the log of the offense's combined strength, its five players' shares
    and the team's, is above ``usual_offense_strength``, the league's usual. ``defense_effect``
    is the same of the defense's against ``usual_defense_strength``. ``height_effect`` is for
    each inch the offense's five is taller than the defense's on average. Each is fitted across
    the league on the rebounded misses of this season and last as of the latest Monday, the three
    one after another with the ones before already in, and pulled toward nothing by k misses.
    The sample is the misses they were read from.

    ``height`` is given for every player on either roster who has one on file, in inches, and
    ``league_height`` is what a player without one is taken to have: the mean over the players
    on the floor for those misses.

    The game has ``lineup_weight``, how much of the slopes the possession model uses. Everything
    but the weight and the heights on file is missing before the league has rebounded a miss.
    """
    key = ("fit", asked.feature_id, asked.game.season, tuning_of(asked.settings))
    fitted = asked.known.weekly(key, lambda: _fit(asked))
    yield asked.value(LINEUP_WEIGHT, asked.tuned(LINEUP_WEIGHT))
    for side in (OFFENSE, DEFENSE):
        usual = fitted.usual.get(side)
        yield asked.value(usual_strength_of(side), None if usual is None else round(usual, fits.DECIMALS))
    tall = fitted.league_height
    yield asked.value("league_height", None if tall is None else round(tall, fits.DECIMALS))
    for name in SIZED:
        yield asked.value(size_effect_of(name), fitted.slopes.get(name), sample=fitted.misses or None)
    heights = _heights(asked)
    for team_id, player_id in asked.known.rows(queries.ROSTERS_OF, [asked.game.game_id]):
        yield asked.value(HEIGHT, heights.get(player_id), team_id=team_id, player_id=player_id)
