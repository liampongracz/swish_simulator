"""C13 of the catalog, the player's night: how much a player's usage and his accuracy swing from
game to game beyond what chance alone produces. It enters at stage 2.

The design is in the Features tab, under "C. Player offense", and in the Possession model tab,
under "Ranges", where the player's night is the third of five layers. The choices it left open are
in docs/decisions/2026-12-11-the-players-night.md.

A player who ends a fifth of his team's chances doesn't end a fifth of them every night, and the
draws of a simulated game already give him good nights and bad ones. C13 is what is left over: the
nights are further apart than the draws alone would put them. The simulator gives each player one
swing in usage and one in accuracy for a whole simulated game, which widens the range of his line
without moving its average.

**A swing is a spread, in the units the possession model moves a chance by.** The usage swing is
the standard deviation of the log of a player's strength at ending chances (C1) from night to
night, and the accuracy swing that of the log odds that his attempt goes in, the same shift for
every zone. A swing of 0 is chance alone.

**How one is measured.** For each player and each season, his nights are set against his own
average of that season:

- **Usage**: the chances he ended in a game, against the chances he would have ended with his
  strength of that season beside the fives he was on the floor with. The strengths are fitted
  across the league for the season, every game alike, so a night beside four low-usage players is
  expected to be a busy one and isn't counted as a swing.
- **Accuracy**: the shots he made in a game, of his attempts that drew no foul, against his
  accuracy of that season from each zone he shot from.

Chance alone would put the squared miss of a night at its binomial spread, v. A swing of spread s
adds about s squared times v squared. So the swing's square is what the squared misses have beyond
chance, summed over the nights, over the sum of v squared. Both are corrected for the average
being the player's own: a night is part of the average it is set against, which pulls it in.

**The league's and a player's own.** The league's swing is that ratio over every player's nights
of this season and last, as of the latest Monday. A player's own is the same over his nights,
pulled toward the league's by k games. One player's nights say little about his spread, so k is
large and most players are close to the league's.
"""

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from swish.features import fits, queries
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.offense import EVEN, ON_THE_FLOOR, ended_by_fives, fit_strengths, garbage_time_rule

# This season's nights and last season's.
SEASONS = 2
USAGE_SWING, ACCURACY_SWING = "usage_swing", "accuracy_swing"
# The accuracy swing is pulled toward the league's by this many games. Usage's is the feature's k.
ACCURACY_K = "accuracy_k"
# A player's strength of one season, for the chances he is expected to end, is pulled toward an
# average player's by this many chances on the floor: next to nothing, as it is his own average
# that his nights are set against. It is there to give the strengths a scale.
_OWN_K = 1.0
# The fit of those strengths stops once none moves by this much. A spread doesn't need more.
_SETTLED = 1e-7
_ZONES = len(queries.SHOT_ZONES)


@dataclass(frozen=True)
class Spread:
    """What the nights say of one swing. For each player with a night: ``beyond``, the sum of his
    nights' squared misses beyond chance; ``weight``, the sum that it is over, which is what a
    swing of 1 would add; and ``nights``, how many nights they were."""

    beyond: dict[int, float]
    weight: dict[int, float]
    nights: dict[int, int]

    @property
    def games(self) -> int:
        """How many nights of how many players the league's swing is counted from."""
        return sum(self.nights.values())

    @property
    def league(self) -> float | None:
        """The square of the league's swing: 0 where the nights are no further apart than chance
        puts them. None before the league has a night."""
        total = float(np.sum(list(self.weight.values())))
        if total <= 0:
            return None
        return max(float(np.sum(list(self.beyond.values()))) / total, 0.0)

    def of(self, player_id: int, k: float) -> float | None:
        """One player's swing: its square is his own nights' pulled toward the league's by k
        nights of an average player. The league's for a player with no night, and None before the
        league has one."""
        league = self.league
        if league is None:
            return None
        pull = k * float(np.sum(list(self.weight.values()))) / self.games
        weight = self.weight.get(player_id, 0.0) + pull
        if weight <= 0:
            return float(np.sqrt(league))
        return float(np.sqrt(max((self.beyond.get(player_id, 0.0) + pull * league) / weight, 0.0)))


_NO_SPREAD = Spread({}, {}, {})


def spread_of(
    player: np.ndarray, own: np.ndarray, missed: np.ndarray, chance: np.ndarray, expected: np.ndarray
) -> Spread:
    """One swing from the nights, a row for each: the player, the place of the player's season
    his average is of, how far the night's count fell from what his average expected, the binomial
    spread of the count, and the squared miss chance alone expects.

    A night counts for its spread squared, less its part in its own average. A night that is the
    whole of its season's spread is its own average, says nothing and is left out.
    """
    if not len(player):
        return _NO_SPREAD
    whole = np.bincount(own, chance)[own]
    said = whole > chance
    if not said.any():
        return _NO_SPREAD
    player, missed, chance, expected, whole = (
        rows[said] for rows in (player, missed, chance, expected, whole)
    )
    weight = (chance * (1.0 - chance / whole)) ** 2
    players, at = np.unique(player, return_inverse=True)
    beyond = np.bincount(at, missed**2 - expected, len(players))
    weights = np.bincount(at, weight, len(players))
    nights = np.bincount(at, minlength=len(players))
    return Spread(
        {int(one): float(value) for one, value in zip(players, beyond, strict=True)},
        {int(one): float(value) for one, value in zip(players, weights, strict=True)},
        {int(one): int(value) for one, value in zip(players, nights, strict=True)},
    )


def _own_seasons(player: np.ndarray, season: np.ndarray) -> np.ndarray:
    """The place of each row's player and season among the players' seasons."""
    _, own = np.unique(np.column_stack([player, season]), axis=0, return_inverse=True)
    return own.ravel()


def usage_spread(asked: Asked) -> Spread:
    """The usage swing's sums over this season and last, as of the refit day."""
    read = ended_by_fives(asked)
    if read is None:
        return _NO_SPREAD
    chances = read.ended.sum(axis=1)
    games = int(read.game.max()) + 1
    players_of: list[np.ndarray] = []
    seasons_of: list[np.ndarray] = []
    missed_of: list[np.ndarray] = []
    chance_of: list[np.ndarray] = []
    for season in np.unique(read.season):
        rows = (read.season == season) & (chances > 0)
        if not rows.any():
            continue
        players, places = np.unique(read.fives[rows], return_inverse=True)
        places = places.reshape(-1, ON_THE_FLOOR)
        alike = np.ones(places.shape)
        prior = np.full(len(players), EVEN)
        strength = fit_strengths(places, read.ended[rows], alike, prior, _OWN_K, _SETTLED).strength
        among = strength[places]
        share = among / among.sum(axis=1, keepdims=True)
        # Each player's nights: his place and the game's, as one number.
        nights, night = np.unique(places * games + read.game[rows][:, None], return_inverse=True)
        night = night.ravel()
        over = np.repeat(chances[rows], ON_THE_FLOOR)
        ended = np.bincount(night, read.ended[rows].ravel(), len(nights))
        expected = np.bincount(night, over * share.ravel(), len(nights))
        spread = np.bincount(night, over * (share * (1.0 - share)).ravel(), len(nights))
        players_of.append(players[nights // games])
        seasons_of.append(np.full(len(nights), season))
        missed_of.append(ended - expected)
        chance_of.append(spread)
    if not players_of:
        return _NO_SPREAD
    player, chance = np.concatenate(players_of), np.concatenate(chance_of)
    own = _own_seasons(player, np.concatenate(seasons_of))
    # A night is part of the average it is set against, which takes its own share out of the
    # squared miss chance expects.
    whole = np.bincount(own, chance)[own]
    expected = chance * (1.0 - chance / np.where(whole > 0, whole, 1.0))
    return spread_of(player, own, np.concatenate(missed_of), chance, expected)


def accuracy_spread(asked: Asked) -> Spread:
    """The accuracy swing's sums over this season and last, as of the refit day."""
    season = asked.game.season
    rows = asked.known.rows(
        queries.CLEAN_SHOTS_BY_GAME,
        [season - SEASONS + 1, season, refit_day(asked.cutoff), *garbage_time_rule()],
    )
    if not rows:
        return _NO_SPREAD
    player = np.array([row[0] for row in rows], dtype=np.int64)
    counts = np.array([row[3:] for row in rows], dtype=np.float64).reshape(len(rows), _ZONES, 2)
    tried, made = counts[:, :, 0], counts[:, :, 1]
    own = _own_seasons(player, np.array([row[1] for row in rows], dtype=np.int64))
    seasons = int(own.max()) + 1
    tried_in = np.column_stack([np.bincount(own, tried[:, zone], seasons) for zone in range(_ZONES)])
    made_in = np.column_stack([np.bincount(own, made[:, zone], seasons) for zone in range(_ZONES)])
    usual = made_in / np.where(tried_in > 0, tried_in, 1.0)
    mine, all_mine = usual[own], tried_in[own]
    binomial = tried * mine * (1.0 - mine)
    # A night's own attempts are in the accuracy it is set against, and an accuracy counted from n
    # attempts understates its own spread by one part in n.
    several = all_mine > 1
    less = np.where(several, (1.0 - tried / np.where(several, all_mine, 1.0)), 0.0)
    fuller = np.where(several, all_mine / np.where(several, all_mine - 1.0, 1.0), 0.0)
    missed = (made - tried * mine).sum(axis=1)
    return spread_of(player, own, missed, binomial.sum(axis=1), (binomial * less * fuller).sum(axis=1))


@dataclass(frozen=True)
class Swung:
    """What one week's fit gives: the sums behind each of the two swings."""

    usage: Spread
    accuracy: Spread


def _fit(asked: Asked) -> Swung:
    return Swung(usage_spread(asked), accuracy_spread(asked))


@feature("C13", tuned=(ACCURACY_K,))
def players_night(asked: Asked) -> Iterator[Value]:
    """Game-to-game swing (C13): how far apart a player's nights are, in usage and in accuracy,
    beyond what chance alone produces.

    ``usage_swing`` and ``accuracy_swing`` are given for every player on either roster. The first
    is the standard deviation of the log of his strength at ending chances (C1) from one game to
    the next, and the second that of the log odds that his attempt goes in. Each is counted from
    his nights of this season and last as of the latest Monday, set against his own average of
    each season, and pulled toward the league's: usage's by k games and accuracy's by
    ``accuracy_k``. The sample is his nights and the k. A player with no night has the league's.

    The game has ``league_usage_swing`` and ``league_accuracy_swing``, the same over every
    player's nights, with the nights as the sample. A swing of 0 says the nights were no further
    apart than chance puts them. Every value is missing before the league has a night.
    """
    # The sums don't depend on the two ks, so one week's are shared by every setting of them.
    key = ("fit", asked.feature_id, asked.game.season, asked.settings.version)
    swung = asked.known.weekly(key, lambda: _fit(asked))
    ks = (fits.penalty_of(asked), asked.tuned(ACCURACY_K))
    spreads = (swung.usage, swung.accuracy)
    for name, spread in zip((USAGE_SWING, ACCURACY_SWING), spreads, strict=True):
        league = spread.league
        yield asked.value(
            f"league_{name}",
            None if league is None else round(float(np.sqrt(league)), fits.DECIMALS),
            sample=spread.games if league is not None else None,
        )
    for team_id, player_id in asked.known.rows(queries.ROSTERS_OF, [asked.game.game_id]):
        for name, spread, k in zip((USAGE_SWING, ACCURACY_SWING), spreads, ks, strict=True):
            swing = spread.of(player_id, k)
            yield asked.value(
                name,
                None if swing is None else round(swing, fits.DECIMALS),
                team_id=team_id,
                player_id=player_id,
                sample=None if swing is None else spread.nights.get(player_id, 0) + k,
            )
