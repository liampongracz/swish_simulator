"""Lineup pace (F8): what the five on offense add to how long a chance takes, beyond their team's
pace. It enters at stage 2.

The design is in the Features tab, under "F. Lineup and matchup": F8 is the sum of the five
players' fitted effects on chance length, from a regularized regression on possessions, for the
possessions of a lineup that isn't the team's usual one, such as a bench unit. The choices it left
open are in docs/decisions/2026-12-11-lineup-pace.md.

Pace (E1) is a team's seconds to the end of a first chance, whoever is on the floor. This is one
regression across the league, refitted each Monday: the seconds a possession's first chance took
are its offense's of the season, plus its defense's of the season, plus an effect of each of the
five players on offense, the players' effects pulled toward nothing by k possessions. The teams
are in the fit so that a player isn't credited with his team's pace, and their effects are thrown
away, as pace has them already.

A team's own pace holds its usual lineups, so what the model adds for a five is the sum of its
players' effects less the sum the team usually has on the floor, ``usual_lineup_pace``: the mean
of that sum over the team's first chances of this season. A team in its usual lineups is moved
by nothing.

**What is counted** is what pace counts: the first chance of each possession of this season and
last that the clock didn't end, garbage time in and the preseason out, with five listed on
offense.
"""

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from swish.features import fits, queries
from swish.features.context import Value
from swish.features.define import Asked, feature, tuning_of
from swish.features.known import refit_day
from swish.features.offense import ON_THE_FLOOR
from swish.features.shares import LINEUP_WEIGHT

# A fit reads this season's first chances and last season's.
SEASONS = 2
# The effects every fit has beside the players': the league's seconds, pulled by next to nothing,
# and each team's own of a season on offense and on defense, pulled by one possession.
_FREE, _TEAM_PULL = 1e-6, 1.0

__all__ = ["SEASONS", "lineup_pace"]


@dataclass(frozen=True)
class _Fitted:
    """What one fit gives: each player's effect in seconds, the first chances behind it, each
    team's usual sum of the five's effects this season, and how many first chances the fit read."""

    of: dict[int, float]
    behind: dict[int, int]
    usual: dict[int, float]
    chances: int


_NOT_FITTED = _Fitted({}, {}, {}, 0)


def _fit(asked: Asked) -> _Fitted:
    season = asked.game.season
    rows = asked.known.rows(
        queries.FIRST_CHANCES_BY_FIVES, [season - SEASONS + 1, season, refit_day(asked.cutoff)]
    )
    if not rows:
        return _NOT_FITTED
    seasons = np.array([row[0] for row in rows], dtype=np.int64)
    teams = np.array([row[1:3] for row in rows], dtype=np.int64)
    fives = np.array([row[3] for row in rows], dtype=np.int64)
    chances = np.array([row[4] for row in rows], dtype=float)
    seconds = np.array([row[5] for row in rows], dtype=float)
    # A team's own seconds are of one season: it is another team the next.
    span = int(teams.max()) + 1
    offenses, offense_at = np.unique(seasons * span + teams[:, 0], return_inverse=True)
    defenses, defense_at = np.unique(seasons * span + teams[:, 1], return_inverse=True)
    players, player_at = np.unique(fives, return_inverse=True)
    player_at = player_at.reshape(-1, ON_THE_FLOOR)
    first_defense, first_player = 1 + len(offenses), 1 + len(offenses) + len(defenses)
    places = np.column_stack(
        [
            np.zeros(len(rows), dtype=np.int64),
            1 + offense_at,
            first_defense + defense_at,
            first_player + player_at,
        ]
    )
    pull = np.concatenate(
        [
            np.full(1, _FREE),
            np.full(len(offenses) + len(defenses), _TEAM_PULL),
            np.full(len(players), max(fits.penalty_of(asked), _FREE)),
        ]
    )
    effects = fits.linear_wide(places, seconds / chances, chances, pull)[first_player:]
    behind = np.bincount(player_at.ravel(), weights=np.repeat(chances, ON_THE_FLOOR), minlength=len(players))
    # What each team usually has on the floor: the mean of its fives' sums over this season's
    # first chances.
    summed = effects[player_at].sum(axis=1)
    usual: dict[int, float] = {}
    now = seasons == season
    for team_id in np.unique(teams[now, 0]):
        mine = now & (teams[:, 0] == team_id)
        usual[int(team_id)] = round(float(summed[mine] @ chances[mine] / chances[mine].sum()), fits.DECIMALS)
    return _Fitted(
        {int(player): float(effects[at]) for at, player in enumerate(players)},
        {int(player): int(behind[at]) for at, player in enumerate(players)},
        usual,
        int(chances.sum()),
    )


@feature("F8", tuned=(LINEUP_WEIGHT,))
def lineup_pace(asked: Asked) -> Iterator[Value]:
    """Lineup pace (F8): what each player on offense adds to the seconds a possession takes to the
    end of its first chance, beyond his team's pace.

    ``pace_effect`` is given for every player on either roster, in seconds: below 0 for a player
    whose fives play faster than their teams do. It is his effect in one regression of the first
    chances of this season and last, as of the latest Monday, on the offense's and the defense's
    own seconds of a season and the five players on offense, pulled toward nothing by k
    possessions. The sample is the first chances he was on offense for, and k. A player the fit
    didn't see has 0.

    Each team has ``usual_lineup_pace``: the sum of the five's effects it usually has on the
    floor, the mean over its first chances of this season. The team's own pace (E1) holds that
    already, so the possession model adds a five's sum less this. It is missing for a team with
    no first chance this season.

    The game has ``lineup_weight``, how much of it the possession model uses. Everything but the
    weight is missing before the league has a first chance.
    """
    key = ("fit", asked.feature_id, asked.game.season, tuning_of(asked.settings))
    fitted = asked.known.weekly(key, lambda: _fit(asked))
    yield asked.value(LINEUP_WEIGHT, asked.tuned(LINEUP_WEIGHT))
    if not fitted.chances:
        return
    k = fits.penalty_of(asked)
    for team_id, player_id in asked.known.rows(queries.ROSTERS_OF, [asked.game.game_id]):
        yield asked.value(
            "pace_effect",
            fitted.of.get(player_id, 0.0),
            team_id=team_id,
            player_id=player_id,
            sample=round(fitted.behind.get(player_id, 0) + k, fits.DECIMALS),
        )
    for team_id in (asked.game.home_team_id, asked.game.away_team_id):
        yield asked.value("usual_lineup_pace", fitted.usual.get(team_id), team_id=team_id)
