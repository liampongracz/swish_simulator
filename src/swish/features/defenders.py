"""What a defender does to where the opponents shoot from and to their shots at the rim: D1, rim
deterrence; D2, rim accuracy allowed; and D5, three-point deterrence. They enter at stage 2.

The design is in the Features tab, under "D. Defense", and in the Possession model tab, under "How
an adjustment is fitted" and "Lineup effects". The choices it left open are in
docs/decisions/2026-12-11-the-defenders-effects.md.

No source says who guarded a shot, so a defender's effect is read from who was on the floor. Each
of the three is one regression across the league, refitted each Monday, with players of both sides
in it: the log odds of what a field goal attempt was are an effect of the player who took it plus
the effects of the five defenders on the floor, each pulled toward nothing. The shooter's effect
is there so that a defender isn't credited with the habits of the shooters he happened to face. It
is thrown away, as the possession model has the shooter's own rates already.

- **D5, three-point deterrence**: whether an attempt was a three.
- **D1, rim deterrence**: whether a two-point attempt was at the rim.
- **D2, rim accuracy allowed**: whether an attempt at the rim that drew no foul went in.

A defender's effect is in log odds, against an average defender: -0.03 on D1 is a defender with
whom on the floor the odds that an opponent's two is at the rim are 3 percent lower. The five's
effects add up, and the possession model moves the shooter's own chance by their sum.

**Rim protection (F4)** is how the five's effects at the rim add up: the strongest rim protector
counts in full and each other one's protection by ``rest_weight``, since a second protector helps
less than the first. A defender who lets more through counts in full. D1 and D2 each give their
own ``rest_weight``; at 1 the five's effects add up as they are fitted. The choices are in
docs/decisions/2026-12-12-rim-protection.md.

**The three fit the draw as it is made.** The model draws a three or a two first and then, for a
two, the rim or not, so D1 is the rim's share of the twos, where the catalog has its share of every
attempt. A defender who turns shots at the rim into threes shows in D5.

**What is counted** is the field goal attempts of this season and last, last season's counting
for less. Heaves and garbage time are left out, with the preseason, and the playoffs are counted
with the regular season. A chance in transition has an effect of its own in each fit, so that a
defender on the floor for more fast breaks isn't charged with the shots at the rim they bring.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass

import numpy as np

from swish.features import fits, queries
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.offense import garbage_time_rule
from swish.features.shares import LINEUP_WEIGHT

# A fit reads this season's attempts and last season's.
SEASONS = 2
# How much an attempt of last season counts beside one of this season.
LAST_SEASON_WEIGHT = "last_season_weight"
# How much each rim protector of a five after the strongest counts, for D1 and D2 (F4).
REST_WEIGHT = "rest_weight"
# A shooter's own effect is pulled toward nothing by this many attempts: lightly, as it is there
# to take the shooter's habits out of the defenders' effects and is otherwise thrown away.
SHOOTER_K = 10.0
# The two effects every fit has beside the players': a chance in the half court and one in
# transition. Each is pulled by next to nothing.
_HALF_COURT, _IN_TRANSITION, _FREE = 0, 1, 1e-6


@dataclass(frozen=True)
class _Shots:
    """The field goal attempts a fit reads, counted for each season, five defenders, shooter and
    whether the chance was in transition, a row for each: the counts side by side."""

    season: np.ndarray
    five: np.ndarray
    shooter: np.ndarray
    in_transition: np.ndarray
    attempts: np.ndarray
    threes: np.ndarray
    at_rim: np.ndarray
    clean_at_rim: np.ndarray
    made_at_rim: np.ndarray


def _shots(asked: Asked) -> _Shots:
    """The attempts of this season and last, as of the latest Monday. They are read once for a
    reader and not kept from week to week: what is kept is each fit."""
    season = asked.game.season

    def read() -> _Shots:
        rows = asked.known.rows(
            queries.SHOTS_DEFENDED,
            [season - SEASONS + 1, season, refit_day(asked.cutoff), *garbage_time_rule()],
        )
        counted = np.array(rows, dtype=np.int64).reshape(len(rows), 13)
        return _Shots(
            counted[:, 0],
            counted[:, 1:6],
            counted[:, 6],
            counted[:, 7].astype(bool),
            *(counted[:, place] for place in range(8, 13)),
        )

    return asked.known.once(("shots defended", season), read)


@dataclass(frozen=True)
class Effects:
    """What one fit gives: each defender's effect in log odds, the attempts behind it with last
    season's counted for less, and how many attempts the fit read."""

    of: dict[int, float]
    behind: dict[int, float]
    attempts: int


_NO_EFFECTS = Effects({}, {}, 0)


@dataclass(frozen=True)
class Explained:
    """The whole of one fit: the log odds of an attempt in the half court and in transition, each
    shooter's effect and each defender's, by the players from the lowest id up, the attempts behind
    each defender and the league's chance over the fit, last season's attempts counted for less in
    both, and how many attempts the fit read. A fit on top of the players' effects (E4) reads what
    they give each attempt from it."""

    base: np.ndarray
    shooters: np.ndarray
    shooter_effects: np.ndarray
    defenders: np.ndarray
    defender_effects: np.ndarray
    defended: np.ndarray
    chance: float
    attempts: int

    def odds(self, five: np.ndarray, shooter: np.ndarray, in_transition: np.ndarray) -> np.ndarray:
        """The log odds the fit gives each row: its base, its shooter's effect and its five
        defenders'. A player the fit didn't see has no effect."""
        transition = np.asarray(in_transition).astype(bool)
        summed: np.ndarray = (
            np.where(transition, self.base[_IN_TRANSITION], self.base[_HALF_COURT])
            + _looked_up(self.shooters, self.shooter_effects, np.asarray(shooter))
            + _looked_up(self.defenders, self.defender_effects, np.asarray(five)).sum(axis=1)
        )
        return summed


def _looked_up(players: np.ndarray, effects: np.ndarray, wanted: np.ndarray) -> np.ndarray:
    """Each wanted player's effect, from players sorted by id, and 0 for one who isn't there."""
    if not len(players):
        return np.zeros(wanted.shape)
    at = np.minimum(np.searchsorted(players, wanted), len(players) - 1)
    found: np.ndarray = np.where(players[at] == wanted, effects[at], 0.0)
    return found


def explained(
    season: int,
    seasons: np.ndarray,
    five: np.ndarray,
    shooter: np.ndarray,
    in_transition: np.ndarray,
    tried: np.ndarray,
    won: np.ndarray,
    *,
    k: float,
    last_season_weight: float,
) -> Explained | None:
    """Fit the shooter's and the five defenders' effects on one thing an attempt can be, for a game
    of ``season``. Each row is some attempts of one season by one shooter against one five, in
    transition or not: ``tried`` of them, of which ``won`` were that thing. A row of last season
    counts ``last_season_weight`` of one of this season. A defender is pulled toward nothing by
    ``k`` attempts and a shooter by ``SHOOTER_K``. None with no attempt to fit."""
    rows = tried > 0
    if not rows.any():
        return None
    weight = np.where(seasons[rows] == season, 1.0, last_season_weight)
    weighed, made = tried[rows] * weight, won[rows] * weight
    if weighed.sum() <= 0:
        return None
    shooters, shooter_at = np.unique(shooter[rows], return_inverse=True)
    defenders, defender_at = np.unique(five[rows], return_inverse=True)
    first_shooter, first_defender = 2, 2 + len(shooters)
    places = np.column_stack(
        [
            np.where(in_transition[rows], _IN_TRANSITION, _HALF_COURT),
            first_shooter + shooter_at,
            first_defender + defender_at.reshape(-1, 5),
        ]
    )
    # A penalty of k x p x (1 - p) pulls about as hard as k attempts at the league's chance.
    chance = float(made.sum() / weighed.sum())
    spread = max(chance * (1.0 - chance), _FREE)
    pull = np.concatenate(
        [
            np.full(2, _FREE),
            np.full(len(shooters), SHOOTER_K * spread),
            np.full(len(defenders), max(k, _FREE) * spread),
        ]
    )
    effects = fits.logistic_wide(places, made, weighed, pull)
    defended = np.bincount(defender_at.ravel(), weights=np.repeat(weighed, 5), minlength=len(defenders))
    return Explained(
        effects[:2],
        shooters,
        effects[first_shooter:first_defender],
        defenders,
        effects[first_defender:],
        defended,
        chance,
        int(tried.sum()),
    )


def _fit(asked: Asked, counts: Callable[[_Shots], tuple[np.ndarray, np.ndarray]]) -> Effects:
    """Fit the defenders' effects on one thing an attempt can be. ``counts`` gives, for each row of
    the shots, how many attempts it was and how many of them were that thing."""
    shots = _shots(asked)
    tried, won = counts(shots)
    whole = explained(
        asked.game.season,
        shots.season,
        shots.five,
        shots.shooter,
        shots.in_transition,
        tried,
        won,
        k=fits.penalty_of(asked),
        last_season_weight=asked.tuned(LAST_SEASON_WEIGHT),
    )
    if whole is None:
        return _NO_EFFECTS
    return Effects(
        {int(player): float(whole.defender_effects[at]) for at, player in enumerate(whole.defenders)},
        {int(player): float(whole.defended[at]) for at, player in enumerate(whole.defenders)},
        whole.attempts,
    )


def _fitted(asked: Asked, counts: Callable[[_Shots], tuple[np.ndarray, np.ndarray]]) -> Effects:
    """A feature's fit, worked out once for a week. The weight the model gives the five isn't part
    of the fit, so a fit is shared by every setting of it."""
    settings = asked.settings
    key = ("fit", asked.feature_id, asked.game.season, settings.version, settings.k)
    return asked.known.weekly((*key, asked.tuned(LAST_SEASON_WEIGHT)), lambda: _fit(asked, counts))


def _given(asked: Asked, name: str, fitted: Effects, *, at_the_rim: bool = False) -> Iterator[Value]:
    """The weight the model gives the five's effects, at the rim how much each protector after the
    strongest counts, and the effect of every player on either roster. A player the fit didn't see
    has none: 0, with a sample of the penalty alone."""
    k = fits.penalty_of(asked)
    yield asked.value(LINEUP_WEIGHT, asked.tuned(LINEUP_WEIGHT))
    if at_the_rim:
        yield asked.value(REST_WEIGHT, asked.tuned(REST_WEIGHT))
    if not fitted.attempts:
        return
    for team_id, player_id in asked.known.rows(queries.ROSTERS_OF, [asked.game.game_id]):
        yield asked.value(
            name,
            fitted.of.get(player_id, 0.0),
            team_id=team_id,
            player_id=player_id,
            sample=round(fitted.behind.get(player_id, 0.0) + k, fits.DECIMALS),
        )


def _threes(shots: _Shots) -> tuple[np.ndarray, np.ndarray]:
    return shots.attempts, shots.threes


def _twos_at_the_rim(shots: _Shots) -> tuple[np.ndarray, np.ndarray]:
    return shots.attempts - shots.threes, shots.at_rim


def _makes_at_the_rim(shots: _Shots) -> tuple[np.ndarray, np.ndarray]:
    return shots.clean_at_rim, shots.made_at_rim


@feature("D1", tuned=(LAST_SEASON_WEIGHT, LINEUP_WEIGHT, REST_WEIGHT))
def rim_deterrence(asked: Asked) -> Iterator[Value]:
    """Rim deterrence (D1): what a defender on the floor does to the share of the opponents'
    two-point attempts that are at the rim.

    ``rim_deterrence`` is given for every player on either roster, in log odds against an average
    defender: below 0 for a defender who keeps shots away from the rim. It is his effect in one
    regression of every two-point attempt of this season and last on the shooter and the five
    defenders, pulled toward nothing by k attempts. The sample is the two-point attempts he
    defended, last season's counted for less, and k.

    The game has ``lineup_weight``, how much of the five defenders' effects, added up, the
    possession model moves the shooter's own chance by, and ``rest_weight``, how much each rim
    protector after the strongest counts in that sum (F4). An effect is missing before the league
    has taken a two.
    """
    yield from _given(asked, "rim_deterrence", _fitted(asked, _twos_at_the_rim), at_the_rim=True)


@feature("D2", tuned=(LAST_SEASON_WEIGHT, LINEUP_WEIGHT, REST_WEIGHT))
def rim_accuracy_allowed(asked: Asked) -> Iterator[Value]:
    """Rim accuracy allowed (D2): what a defender on the floor does to the opponents' accuracy at
    the rim.

    ``rim_accuracy_allowed`` is given for every player on either roster, in log odds against an
    average defender: below 0 for a defender the opponents miss more with. It is his effect in one
    regression of every attempt at the rim that drew no foul, of this season and last, on the
    shooter and the five defenders, pulled toward nothing by k attempts. The sample is the
    attempts at the rim he defended, last season's counted for less, and k.

    The game has ``lineup_weight`` and ``rest_weight``, as D1 has. An effect is missing before the
    league has taken a shot at the rim.
    """
    yield from _given(asked, "rim_accuracy_allowed", _fitted(asked, _makes_at_the_rim), at_the_rim=True)


@feature("D5", tuned=(LAST_SEASON_WEIGHT, LINEUP_WEIGHT))
def three_point_deterrence(asked: Asked) -> Iterator[Value]:
    """Three-point deterrence (D5): what a defender on the floor does to the share of the
    opponents' attempts that are threes.

    ``three_point_deterrence`` is given for every player on either roster, in log odds against an
    average defender: below 0 for a defender who keeps the opponents from taking threes. It is his
    effect in one regression of every field goal attempt of this season and last on the shooter
    and the five defenders, pulled toward nothing by k attempts. The sample is the attempts he
    defended, last season's counted for less, and k.

    The game has ``lineup_weight``, as D1 has. Accuracy allowed on threes is mostly noise and isn't
    given. An effect is missing before the league has taken a shot.
    """
    yield from _given(asked, "three_point_deterrence", _fitted(asked, _threes))
