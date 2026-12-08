"""Group C of the catalog, so far its last line: C12, per-minute box rates. What a player does with
his minutes, as the box score counts it.

The design is in the Features tab, under "C. Offense", and in "How every feature is built" at
"Layered priors". The choices it left open are in docs/decisions/2026-12-08-player-statistics.md.

The baseline in ``swish.models`` multiplies each rate by the player's projected minutes, which gives
his points, rebounds, assists, threes, steals, blocks and turnovers. Only the baseline reads them:
from stage 2 on a player's line comes from the chances the simulator plays.

**How a player's rate is worked out, for each statistic:**

1. The league's rate is every player's count over every player's minutes, in this season's games
   and last season's, as of the latest Monday.
2. His rate last season is his count over his minutes in last season's games, every game alike,
   pulled toward the league's by ``prior_k`` minutes.
3. His rate this season is the same over this season's games, the newest counting most, pulled
   toward step 2's by k minutes.

A player with no game has the league's rate, and one with no game last season is pulled straight
toward it.
"""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from swish.features import fits, queries
from swish.features.arithmetic import games_ago, layered, recency_weights, tally
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day

# The statistics a rate is given for, in the order the statements below give their counts.
STATS = ("points", "rebounds", "assists", "threes", "steals", "blocks", "turnovers")
# A rate is read from this season's games and last season's.
SEASONS = 2
# The number in C12's entry that last season's rate is pulled toward the league's by, in minutes.
PRIOR_K = "prior_k"


# The number in C12's entry for whether the spread of each count is given: 1 for yes, 0 for no.
SPREADS = "spreads"


def spread_of(stat: str) -> str:
    """The name of the value that gives how far one statistic's counts fall from their average, for
    each one expected."""
    return f"{stat}_spread"


def growth_of(stat: str) -> str:
    """The name of the value that gives how much that grows with the number expected."""
    return f"{stat}_spread_growth"


def rate_of(stat: str) -> str:
    """The name of the value that gives one statistic's rate."""
    return f"{stat}_per_minute"


@dataclass(frozen=True)
class _Played:
    """One game a player played: its season, his minutes and his counts, in the order of ``STATS``."""

    season: int
    minutes: float
    counts: tuple[float, ...]


def _lines_of_the_day(asked: Asked) -> dict[str, dict[tuple[int, int], list[_Played]]]:
    """Every rostered player of each game of tonight's date with the games he played, oldest first,
    by game and then by team and player. One statement answers for every game of the date."""
    day = asked.game.game_date

    def read() -> dict[str, dict[tuple[int, int], list[_Played]]]:
        tonight = [game_id for (game_id,) in asked.known.rows(queries.GAMES_ON, [day])]
        found: defaultdict[str, dict[tuple[int, int], list[_Played]]] = defaultdict(dict)
        for game_id, team_id, player_id, season, seconds, *counts in asked.known.rows(
            queries.BOX_LINES_OF_ROSTERS, [tonight]
        ):
            mine = found[game_id].setdefault((team_id, player_id), [])
            if season is not None:
                mine.append(_Played(season, seconds / 60, tuple(float(count) for count in counts)))
        return dict(found)

    return asked.known.once(("box lines of rosters", day), read)


def _league(asked: Asked) -> tuple[float, ...] | None:
    """The league's rate for each statistic over this season and last, as of the latest Monday. None
    before any game."""
    season = asked.game.season

    def read() -> tuple[float, ...] | None:
        ((minutes, *counts),) = asked.known.rows(
            queries.LEAGUE_BOX_TOTALS, [season - SEASONS + 1, season, refit_day(asked.cutoff)]
        )
        if not minutes:
            return None
        return tuple(float(count) / float(minutes) for count in counts)

    return asked.known.weekly(("league box rates", season), read)


@dataclass(frozen=True)
class Spread:
    """How far one statistic's counts fall from their average. The squared miss of a count expected
    to be ``mean`` is ``per_count * mean + growth * mean**2`` on average. ``lines`` is the number of
    box score lines it was fitted on."""

    per_count: float
    growth: float
    lines: int


def fit_spread(expected: np.ndarray, counts: np.ndarray) -> Spread | None:
    """The curve of one statistic's squared misses against the counts expected, through none at
    none, with each line weighed by one over its expected count. That weight makes the curve give
    the misses' total exactly. A curve that would bend down, or start below none, is the straight
    line with the same total. None with nothing expected."""
    missed = (counts - expected) ** 2
    one, two, three = (float((expected**power).sum()) for power in (1, 2, 3))
    total, weighed = float(missed.sum()), float((expected * missed).sum())
    if one <= 0:
        return None
    bend = one * three - two * two
    per_count = (total * three - two * weighed) / bend if bend > 0 else 0.0
    growth = (one * weighed - two * total) / bend if bend > 0 else 0.0
    if bend <= 0 or growth < 0 or per_count <= 0:
        per_count, growth = total / one, 0.0
    return Spread(round(per_count, fits.DECIMALS), round(growth, fits.DECIMALS), len(expected))


def _spreads(asked: Asked) -> tuple[Spread | None, ...] | None:
    """The spread of each statistic over the league's lines of this season and last, as of the
    latest Monday. None before any game.

    What was expected of a player in a game is a stand-in for the baseline's line: his minutes in it
    times his rate over his other games of the two seasons, pulled toward the league's by k minutes.
    """
    season, k = asked.game.season, fits.penalty_of(asked)

    def read() -> tuple[Spread | None, ...] | None:
        rows = asked.known.rows(
            queries.LEAGUE_BOX_LINES, [season - SEASONS + 1, season, refit_day(asked.cutoff)]
        )
        if not rows:
            return None
        lines = np.asarray(rows, dtype=float)
        _, player = np.unique(lines[:, 0], return_inverse=True)
        minutes, counts = lines[:, 1], lines[:, 2:]
        his_minutes = np.bincount(player, weights=minutes)[player]
        found = []
        for place in range(len(STATS)):
            mine = counts[:, place]
            his = np.bincount(player, weights=mine)[player]
            league = float(mine.sum()) / float(minutes.sum())
            # A player with this one game and no pull has no other game: he is given the league's.
            others = his_minutes - minutes + k
            rate = np.where(others > 0, (his - mine + k * league) / np.where(others > 0, others, 1.0), league)
            found.append(fit_spread(rate * minutes, mine))
        return tuple(found)

    return asked.known.weekly(("box spreads", season, k), read)


@feature("C12", tuned=(PRIOR_K, SPREADS))
def box_rates(asked: Asked) -> Iterator[Value]:
    """Per-minute box rates: what each player on the two rosters does for each minute he plays.

    ``points_per_minute``, and the same for rebounds, assists, threes, steals, blocks and turnovers,
    are his count over his minutes in this season's games, the newest counting most, pulled toward
    his rate last season by k minutes. Last season's is pulled toward the league's by ``prior_k``
    minutes. The sample is the minutes behind the rate, the priors' among them. A value is missing
    only before the league has played a game and he has none of his own.

    Where the registry has ``spreads`` in use there are the league's ``points_spread`` and
    ``points_spread_growth``, and the same for each other statistic, fitted each Monday: the squared
    miss of a count expected to be m is ``spread * m + growth * m**2`` on average. The baseline draws
    each count from them for its range.
    """
    if asked.tuned(SPREADS) != 0:
        for stat, fitted in zip(STATS, _spreads(asked) or (), strict=False):
            if fitted is not None:
                yield asked.value(spread_of(stat), fitted.per_count, sample=float(fitted.lines))
                yield asked.value(growth_of(stat), fitted.growth, sample=float(fitted.lines))
    season, half_life = asked.game.season, asked.settings.half_life_games
    k, prior_k = fits.penalty_of(asked), asked.tuned(PRIOR_K)
    league = _league(asked)
    players = _lines_of_the_day(asked).get(asked.game.game_id, {})
    for (team_id, player_id), games in sorted(players.items()):
        before = [game for game in games if game.season < season]
        now = [game for game in games if game.season == season]
        weights = recency_weights(games_ago([game.season for game in now], season), half_life)
        for place, stat in enumerate(STATS):
            last = tally([game.counts[place] for game in before], [game.minutes for game in before])
            this = tally([game.counts[place] for game in now], [game.minutes for game in now], weights)
            rate = layered(None if league is None else league[place], [(last, prior_k), (this, k)])
            yield asked.value(
                rate_of(stat),
                None if rate is None else round(rate.rate, fits.DECIMALS),
                team_id=team_id,
                player_id=player_id,
                sample=None if rate is None else round(rate.sample, fits.DECIMALS),
            )
