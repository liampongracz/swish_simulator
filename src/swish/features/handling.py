"""Ball handling (C11): how much each player has the ball, and how far the chances lean to the
ball handlers in a five that has less of it than usual. It enters at stage 2.

The design is in the Features tab, under "C. Offense": C11 is touches and passes from the
tracking box scores, a candidate that estimates who takes over the ball when a primary handler
is out. The possession model raises every teammate's share in proportion when a high-usage player
sits, and in practice the main ball handler often takes more than that. The choices the design
left open are in docs/decisions/2026-12-11-ball-handling.md.

**A player's touches** are the times he had the ball for each minute he played, from the
tracking box score, and his passes the same. Each is over his games of this season and last, the
newest counting most, pulled toward the league's by a few hundred minutes.

**The lean** is one slope across the league, refitted each Monday. Who ends a chance is each
player's usage strength over the sum of his five's (C1). On top of that, a player's share is
multiplied by e to the power of the slope times two things multiplied together:

- how far his own touches are from the league's: his touches a minute over the league's, less 1;
- how short of touches his five is: the sum of the five's touches over the league's, a five of
  average players being 5, taken from the sum of the fives he usually plays in.

With a slope above 0, a five short of its usual touches leans toward its ball handlers and away
from the players who seldom have the ball, and a five with more than usual leans the other way.
A player in his usual fives is moved by nothing.

**What is counted** is what usage counts: the chances the players ended in this season and last
with five listed on offense, heaves, garbage time and the preseason left out. A player the
cameras never counted has the league's touches.
"""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field

import numpy as np

from swish.features import fits, queries
from swish.features.arithmetic import games_ago, recency_weights, shrink, tally
from swish.features.context import Value
from swish.features.define import Asked, feature, tuning_of
from swish.features.known import refit_day
from swish.features.lineups import strengths_by_season
from swish.features.offense import EVEN, ended_by_fives
from swish.features.shares import LINEUP_WEIGHT

# The rates and the fit read this season's games and last season's.
SEASONS = 2
# The number in C11's entry that a player's own touches and passes are pulled toward the league's
# by, in minutes.
OWN_K = "own_k"
# In the fit a player's touches of a season are pulled toward the league's by this many minutes.
_SEASON_K = 100.0

__all__ = ["OWN_K", "SEASONS", "ball_handling"]


@dataclass(frozen=True)
class _Fitted:
    """What one fit gives: the slope, the chances it was read from, the league's touches and
    passes a minute, and for each player the sum of the fives he usually plays in this season,
    each player's touches set against the league's."""

    slope: float = 0.0
    chances: int = 0
    league_touches: float | None = None
    league_passes: float | None = None
    usual: dict[int, float] = field(default_factory=dict)


def _fit(asked: Asked) -> _Fitted:
    season = asked.game.season
    totals = asked.known.rows(queries.TOUCH_TOTALS, [season - SEASONS + 1, season, refit_day(asked.cutoff)])
    minutes = sum(float(seconds) for _, _, seconds, _, _ in totals) / 60.0
    if minutes <= 0:
        return _Fitted()
    league = sum(float(touches) for *_, touches, _ in totals) / minutes
    passes = sum(float(passed) for *_, passed in totals) / minutes
    if league <= 0:
        return _Fitted()
    # Each player's touches of a season, over the league's: 1 for a player with the league's.
    against = {
        (int(player_id), int(played)): (float(touches) + _SEASON_K * league)
        / (float(seconds) / 60.0 + _SEASON_K)
        / league
        for player_id, played, seconds, touches, _ in totals
    }
    read = ended_by_fives(asked)
    if read is None:
        return _Fitted(league_touches=league, league_passes=passes)
    strengths = strengths_by_season(asked)
    seasons = read.season.tolist()
    touches = np.array(
        [
            [against.get((int(player), played), 1.0) for player in five]
            for five, played in zip(read.fives.tolist(), seasons, strict=True)
        ]
    )
    shares = np.array(
        [
            [strengths.get((int(player), played), EVEN) for player in five]
            for five, played in zip(read.fives.tolist(), seasons, strict=True)
        ]
    )
    chances = read.ended.sum(axis=1)
    summed = touches.sum(axis=1)
    # The sum each player usually plays in, by his season: the mean over his fives, by their
    # chances.
    key, place = np.unique(read.fives * 10_000 + read.season[:, None], return_inverse=True)
    place = place.reshape(read.fives.shape)
    weight = np.bincount(place.ravel(), np.repeat(chances, read.fives.shape[1]), len(key))
    total = np.bincount(place.ravel(), np.repeat(chances * summed, read.fives.shape[1]), len(key))
    usual = total / np.where(weight > 0, weight, 1.0)
    short = usual[place] - summed[:, None]
    slope = fits.tilt(np.maximum(shares, 1e-9), (touches - 1.0) * short, read.ended, fits.penalty_of(asked))
    now = {
        int(one // 10_000): float(usual[at])
        for at, one in enumerate(key.tolist())
        if one % 10_000 == season and weight[at] > 0
    }
    return _Fitted(slope, int(chances.sum()), league, passes, now)


@feature("C11", tuned=(OWN_K, LINEUP_WEIGHT))
def ball_handling(asked: Asked) -> Iterator[Value]:
    """Ball handling (C11): each player's touches and passes for each minute he plays, and how
    far the chances lean to the ball handlers in a five that has fewer touches than usual.

    Every player on either roster has ``touches`` and ``passes``, each his count over his minutes
    in the games of this season and last that the cameras counted, the newest counting most,
    pulled toward the league's by ``own_k`` minutes. A player with no such game has the league's.
    He has ``usual_touches`` too: the sum of the five's touches, each over the league's, in the
    fives he has played in this season, averaged by their chances. It is missing for a player who
    hasn't ended or shared a chance this season.

    The game has ``league_touches`` and ``league_passes``, the league's for each minute over this
    season and last as of the latest Monday, and ``handling_effect``: the slope that who ends a
    chance leans by, for each 1 of a player's touches over the league's less 1, times how far
    his five's sum is below the sum he usually plays in. It is fitted across the league on the
    chances the players ended, on top of their usage strengths of a season, and pulled toward
    nothing by k chances. Its sample is the chances it was read from. The game also has
    ``lineup_weight``, how much of the lean the possession model uses. Everything but the weight
    is missing before the cameras have counted a game.
    """
    key = ("fit", asked.feature_id, asked.game.season, tuning_of(asked.settings))
    fitted = asked.known.weekly(key, lambda: _fit(asked))
    yield asked.value(LINEUP_WEIGHT, asked.tuned(LINEUP_WEIGHT))
    yield asked.value("league_touches", _kept(fitted.league_touches))
    yield asked.value("league_passes", _kept(fitted.league_passes))
    yield asked.value(
        "handling_effect",
        fitted.slope if fitted.chances else None,
        sample=fitted.chances or None,
    )
    season, own_k = asked.game.season, asked.tuned(OWN_K)
    lines: defaultdict[tuple[int, int], list[tuple[int, float, float, float]]] = defaultdict(list)
    for team_id, player_id, played, seconds, touches, passes in asked.known.rows(
        queries.TOUCHES_OF_ROSTERS, [asked.game.game_id, season - SEASONS + 1, season]
    ):
        lines[int(team_id), int(player_id)].append(
            (int(played), float(seconds) / 60.0, float(touches), float(passes or 0.0))
        )
    for team_id, player_id in asked.known.rows(queries.ROSTERS_OF, [asked.game.game_id]):
        mine = lines.get((int(team_id), int(player_id)), [])
        weights = recency_weights(
            games_ago([played for played, *_ in mine], season), asked.settings.half_life_games
        )
        minutes = [one[1] for one in mine]
        for name, league, place in (
            ("touches", fitted.league_touches, 2),
            ("passes", fitted.league_passes, 3),
        ):
            found = shrink(tally([one[place] for one in mine], minutes, weights), league, own_k)
            yield asked.value(
                name,
                None if found is None else round(found.rate, fits.DECIMALS),
                team_id=team_id,
                player_id=player_id,
                sample=None if found is None else round(found.sample, fits.DECIMALS),
            )
        usual = fitted.usual.get(int(player_id))
        yield asked.value("usual_touches", _kept(usual), team_id=team_id, player_id=player_id)


def _kept(number: float | None) -> float | None:
    return None if number is None else round(number, fits.DECIMALS)
