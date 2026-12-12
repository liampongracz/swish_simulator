"""The referee crew (G5): how much more often tonight's officials call a foul than the teams and
the players on the floor would draw. It enters at stage 2.

The design is in the Features tab, under "G. Game context": G5 is each official's fouls for each
possession relative to what the teams would draw, from a regression controlling for teams, and
the crew's value combines the three. The choices it left open are in
docs/decisions/2026-12-11-the-referee-crew.md.

The team foul tendency (E5) starts from what the five defenders' own rates leave over in each
team's chances of each game: the fouls beyond them, in log odds, once for a shooting foul on a
try and once for a foul that isn't on a shot. This is one more regression on the same leftovers,
refitted each Monday: what was left over is the league's, plus the offense's of the season, plus
the defense's of the season, plus an effect of each official who worked the game. An official's
effect is pulled toward nothing by k of a team's games, and the teams are in the fit so that an
official isn't charged with the teams he happened to see. Their effects are thrown away, as E5
has them already.

**The crew** is the game's officials as the latest version of the referee assignments known at
the cutoff had them, the alternate left out. Its value is the sum of its officials' effects: each
row of the fit has every official of its game in it, so the sum is what the fit itself gives for
those officials together. An official the fit never saw adds nothing.

**What is counted** is what E5 counts: the chances of this season and last with five listed on
defense, heaves and garbage time left out, in the games whose crew is known.
"""

from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field

from swish.features import fits, queries
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.team_strength import LEAGUE, PLAYOFFS
from swish.features.tendencies import (
    A_GAME_OF_ALL_CHANCES,
    A_GAME_OF_TRIES,
    DEFENSE,
    OFFENSE,
    SEASONS,
    WEIGHT,
    fouls_beyond,
)

OFFICIAL = "official"
# A team's own effect of one season, on either side, is pulled toward nothing by this many games,
# as E5's k has it.
_TEAM_K = 20.0

__all__ = ["OFFICIAL", "referee_crew"]


@dataclass(frozen=True)
class _Fitted:
    """One fit: each official's effect in log odds, the weight of the teams' games behind it, and
    how many games the fit read."""

    of: dict[int, float] = field(default_factory=dict)
    behind: dict[int, float] = field(default_factory=dict)
    games: int = 0


def _crews(asked: Asked) -> dict[str, tuple[int, ...]]:
    """Every game's crew as it stood at the cutoff, by the game."""
    return {
        game_id: tuple(int(official) for official in officials)
        for game_id, officials in asked.known.rows(queries.CREWS)
    }


def _fit_one(
    asked: Asked,
    counted: Mapping[tuple[str, int], tuple[float, int]] | None,
    crews: Mapping[str, tuple[int, ...]],
    a_game: float,
) -> _Fitted:
    """Fit each official's effect from what the defenders' rates left over in each team's chances
    of each game, by the game and the team with the ball. ``a_game`` is how many of those chances
    count as one game of a team."""
    if counted is None:
        return _Fitted()
    rows: list[dict[fits.Column, float]] = []
    outcomes: list[float] = []
    weights: list[float] = []
    behind: defaultdict[int, float] = defaultdict(float)
    read = 0
    for played in fits.games_before(asked.known, asked.game.season, SEASONS):
        crew = crews.get(played.game_id)
        if not crew:
            continue
        before = len(rows)
        for team, opponent in (
            (played.home_team_id, played.away_team_id),
            (played.away_team_id, played.home_team_id),
        ):
            total, over = counted.get((played.game_id, team), (0.0, 0))
            if not over:
                continue
            row: dict[fits.Column, float] = {
                LEAGUE: 1.0,
                (OFFENSE, team, played.season): 1.0,
                (DEFENSE, opponent, played.season): 1.0,
            }
            if played.is_playoff:
                row[PLAYOFFS] = 1.0
            for official in crew:
                row[OFFICIAL, official] = 1.0
                behind[official] += over / a_game
            rows.append(row)
            outcomes.append(total / over)
            weights.append(over / a_game)
        read += len(rows) > before
    effects = fits.ridge(
        rows, outcomes, weights, {OFFENSE: _TEAM_K, DEFENSE: _TEAM_K, OFFICIAL: fits.penalty_of(asked)}
    )
    return _Fitted(
        {int(column[-1]): effect for column, effect in effects.items() if column[0] == OFFICIAL},
        {official: round(weight, fits.DECIMALS) for official, weight in behind.items()},
        read,
    )


def _fit(asked: Asked) -> tuple[_Fitted, _Fitted]:
    shooting, other = fouls_beyond(asked)
    if shooting is None and other is None:
        return _Fitted(), _Fitted()
    crews = _crews(asked)
    return (
        _fit_one(asked, shooting, crews, A_GAME_OF_TRIES),
        _fit_one(asked, other, crews, A_GAME_OF_ALL_CHANCES),
    )


@feature("G5", tuned=(WEIGHT,))
def referee_crew(asked: Asked) -> Iterator[Value]:
    """The referee crew (G5): what tonight's officials add to the fouls, beyond what the teams
    and the players on the floor would draw.

    The game has ``crew_shooting_fouls``, what its crew adds to the log odds that a try draws a
    shooting foul, and ``crew_other_fouls``, what it adds to the log odds that a chance has a foul
    that isn't on a shot. Each is the sum of the effects of the game's officials, as the latest
    referee assignments known at the cutoff name them, the alternate left out. An official's
    effect is his own in one regression of what the defenders' rates left over in each team's
    chances of each game of this season and last (E5's leftovers), on the two teams' own of the
    season and the officials of the game, pulled toward nothing by k of a team's games. A game
    counts by its tries, 95 of them as one game of a team, or by its chances, 110 as one.

    Each value's sample is the weight of the teams' games behind the crew's officials, added up.
    The game also has ``officials``, how many the crew has, and ``weight``, how much of the
    crew's value the possession model uses. An official the fit never saw adds nothing. Both of
    the crew's values are missing where no crew of the game was known at the cutoff, and each is
    missing before the league has had a foul of its kind in a game whose crew is known.
    """
    shooting, other = fits.fitted_once(asked, _fit)
    yield asked.value(WEIGHT, asked.tuned(WEIGHT))
    crew = [
        None if official is None else int(official)
        for (official,) in asked.known.rows(queries.CREW_OF_GAME, [asked.game.game_id])
    ]
    yield asked.value("officials", len(crew) if crew else None)
    for name, fitted in (("crew_shooting_fouls", shooting), ("crew_other_fouls", other)):
        if not crew or not fitted.games:
            yield asked.value(name)
            continue
        named = [official for official in crew if official is not None]
        number = sum(fitted.of.get(official, 0.0) for official in named)
        sample = sum(fitted.behind.get(official, 0.0) for official in named)
        yield asked.value(name, round(number, fits.DECIMALS), sample=round(sample, fits.DECIMALS))
