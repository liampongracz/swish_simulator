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
   toward step 2's by the statistic's own k, ``points_k`` and so on, in minutes. A rare count wants
   a heavier pull than points do.

A player with no game has the league's rate, and one with no game last season is pulled straight
toward it.

**The spread of each count** is the league's, fitted each Monday on the lines of this season and
last: how far each count fell from the player's minutes in the game times his rate as it stood
before that game, worked out through the same three layers from his earlier games alone.
"""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

import numpy as np

from swish.features import fits, queries
from swish.features.arithmetic import Tally, games_ago, layered, recency_weights, tally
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
# The number in C12's entry for whether a player with no game of last season is pulled toward what
# rookies at his draft slot have done (P5), where it is known, and not toward the league's rate: 1
# for yes, 0 for no.
SLOT_PRIOR = "slot_prior"
# The number in C12's entry for whether a player's rebounds, steals and blocks are pulled toward what
# players of his height and weight have done (P2), where that is known: 1 for yes, 0 for no.
SIZE_PRIOR = "size_prior"
# The number in C12's entry for whether a player's rate last season is carried into this one as
# players of his age have carried theirs (P1), where that is known: 1 for yes, 0 for no.
AGE_PRIOR = "age_prior"
# The number in C12's entry for whether the league's rate is multiplied by what the players of a
# player's role do (P4), for each statistic his size doesn't speak for: 1 for yes, 0 for no.
ROLE_PRIOR = "role_prior"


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


def times_league_of(stat: str) -> str:
    """The name of the value the draft slot (P5) gives a rookie for one statistic, and size (P2) a
    player for some: what players like him did for each minute, as a multiple of what the league
    did."""
    return f"{stat}_times_league"


def carried_of(stat: str) -> str:
    """The name of the value age (P1) gives a player for one statistic: the share of his rate last
    season, as a multiple of the league's, that he carries into this one."""
    return f"{stat}_carried"


def level_of(stat: str) -> str:
    """The name of the value age (P1) gives the league for one statistic: what every player's rate
    this season starts from before his own of last season is added, as a multiple of the league's."""
    return f"{stat}_level"


def aged(last: Tally, share: float, start: float) -> Tally:
    """Last season's tally carried into this one: over the same minutes, a rate of ``start`` plus
    ``share`` of what it was, and never below none."""
    counts = max(share * last.successes + start * last.opportunities, 0.0)
    return Tally(counts, last.opportunities, last.squares)


def k_of(stat: str) -> str:
    """The name of the number in C12's entry that one statistic's rate this season is pulled toward
    the prior by, in minutes."""
    return f"{stat}_k"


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


def rates_as_they_stood(
    player: np.ndarray,
    season: np.ndarray,
    minutes: np.ndarray,
    counts: np.ndarray,
    league: np.ndarray,
    *,
    half_life: float | None,
    prior_k: float,
    ks: Sequence[float],
) -> np.ndarray:
    """Each line's rate for each statistic as it stood before that game, from the player's earlier
    lines alone: a row for each line and a column for each statistic.

    The lines are oldest first, each with its player, its season, his minutes and his counts.
    ``league`` is the league's rate for each statistic. A rate is worked out as ``box_rates`` works
    one out: his games of the season before, pulled toward the league's by ``prior_k`` minutes, are
    the prior of his earlier games of the same season, the newest counting most, which are pulled
    toward it by the statistic's k. It is not a number where ``box_rates`` would have none: with no
    pull and no game of his to go by.
    """
    key = player.astype(np.int64) * 10_000 + season.astype(np.int64)
    spells, spell = np.unique(key, return_inverse=True)
    # The lines put player by player and season by season, each player's still oldest first.
    order = np.argsort(spell, kind="stable")
    starts = np.concatenate(([0], np.cumsum(np.bincount(spell))[:-1]))
    place = np.empty(len(key))
    place[order] = np.arange(len(key)) - starts[spell[order]]
    decay = 1.0 if half_life is None else 0.5 ** (1.0 / half_life)

    def earlier(values: np.ndarray) -> np.ndarray:
        """Each line's sum of the values of his earlier games of the season, the game before it
        counting in full and each one before that a little less."""
        lifted = (values * decay**-place)[order]
        before = np.cumsum(lifted) - lifted
        within = np.empty(len(values))
        within[order] = before - before[starts][spell[order]]
        return within * decay ** (place - 1)

    # His totals of the season before, where he played in it.
    behind = np.minimum(np.searchsorted(spells, key - 1), len(spells) - 1)
    played_it = spells[behind] == key - 1

    def last_season(values: np.ndarray) -> np.ndarray:
        return np.where(played_it, np.bincount(spell, weights=values)[behind], 0.0)

    last_minutes, this_minutes = last_season(minutes), earlier(minutes)
    has_own = this_minutes > 0
    stood = np.full(counts.shape, np.nan)
    for column, k in enumerate(ks):
        last_counts, this_counts = last_season(counts[:, column]), earlier(counts[:, column])
        if prior_k > 0:
            has_prior = np.ones(len(key), dtype=bool)
            prior = (last_counts + prior_k * league[column]) / (last_minutes + prior_k)
        else:
            has_prior = last_minutes > 0
            prior = np.where(has_prior, last_counts / np.where(has_prior, last_minutes, 1.0), np.nan)
        own = np.where(has_own, this_counts / np.where(has_own, this_minutes, 1.0), np.nan)
        if k > 0:
            pulled = (this_counts + k * np.where(has_prior, prior, 0.0)) / (this_minutes + k)
            stood[:, column] = np.where(has_prior, pulled, own)
        else:
            stood[:, column] = np.where(has_own, own, prior)
    return stood


def _spreads(asked: Asked) -> tuple[Spread | None, ...] | None:
    """The spread of each statistic over the league's lines of this season and last, as of the
    latest Monday. None before any game.

    What was expected of a player in a game is a stand-in for the baseline's line: his minutes in it
    times his rate as it stood before the game, from his earlier games and the season before them.
    The season before last is read for that and is not itself fitted on.
    """
    season, half_life = asked.game.season, asked.settings.half_life_games
    prior_k, ks = asked.tuned(PRIOR_K), tuple(asked.tuned(k_of(stat)) for stat in STATS)

    def read() -> tuple[Spread | None, ...] | None:
        rows = asked.known.rows(queries.LEAGUE_BOX_LINES, [season - SEASONS, season, refit_day(asked.cutoff)])
        lines = np.asarray(rows, dtype=float).reshape(len(rows), len(STATS) + 3)
        player, played_in, minutes, counts = lines[:, 0], lines[:, 1], lines[:, 2], lines[:, 3:]
        fitted_on = played_in > season - SEASONS
        if not fitted_on.any():
            return None
        league = counts[fitted_on].sum(axis=0) / minutes[fitted_on].sum()
        stood = rates_as_they_stood(
            player, played_in, minutes, counts, league, half_life=half_life, prior_k=prior_k, ks=ks
        )
        found = []
        for column in range(len(STATS)):
            use = fitted_on & ~np.isnan(stood[:, column])
            found.append(fit_spread(stood[use, column] * minutes[use], counts[use, column]))
        return tuple(found)

    return asked.known.weekly(("box spreads", season, half_life, prior_k, ks), read)


@feature(
    "C12",
    needs=("P1", "P2", "P4", "P5"),
    tuned=(PRIOR_K, SPREADS, SLOT_PRIOR, SIZE_PRIOR, AGE_PRIOR, ROLE_PRIOR, *(k_of(stat) for stat in STATS)),
)
def box_rates(asked: Asked) -> Iterator[Value]:
    """Per-minute box rates: what each player on the two rosters does for each minute he plays.

    ``points_per_minute``, and the same for rebounds, assists, threes, steals, blocks and turnovers,
    are his count over his minutes in this season's games, the newest counting most, pulled toward
    his rate last season by the statistic's own k, ``points_k`` and so on, in minutes. Last season's
    is pulled toward the league's by ``prior_k`` minutes. The sample is the minutes behind the rate,
    the priors' among them. A value is missing only before the league has played a game and he has
    none of his own.

    Where the registry has ``slot_prior`` in use, a player with no game of last season whom the
    draft slot (P5) gives a multiple of the league's rate is pulled toward the league's rate times
    it, in place of the league's rate itself. Where it has ``size_prior`` in use, the league's rate
    is also multiplied by what size (P2) gives for the statistic, for any player it gives one.
    Where it has ``role_prior`` in use, the league's rate of a statistic size said nothing of is
    multiplied by what the role cluster (P4) gives for it.
    Where it has ``age_prior`` in use, his rate last season is first carried into this one as age
    (P1) says: the league's rate times the statistic's level, plus his own times the share a player
    of his age carries.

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
    prior_k, ks = asked.tuned(PRIOR_K), [asked.tuned(k_of(stat)) for stat in STATS]
    # What rookies at a player's draft slot did, as a multiple of the league's rate, by player and
    # by the value's name.
    slots: dict[int | None, dict[str, float]] = defaultdict(dict)
    if asked.tuned(SLOT_PRIOR) != 0:
        for given in asked.built["P5"]:
            if given.number is not None:
                slots[given.player_id][given.name] = given.number
    # And what players of his size did, the same way.
    sizes: dict[int | None, dict[str, float]] = defaultdict(dict)
    if asked.tuned(SIZE_PRIOR) != 0:
        for given in asked.built["P2"]:
            if given.number is not None:
                sizes[given.player_id][given.name] = given.number
    # And what the players of his role do.
    roles: dict[int | None, dict[str, float]] = defaultdict(dict)
    if asked.tuned(ROLE_PRIOR) != 0:
        for given in asked.built["P4"]:
            if given.number is not None:
                roles[given.player_id][given.name] = given.number
    # The share of last season's rate each player carries, by player and by the value's name, and
    # the level each statistic starts from, by its name.
    carried: dict[int | None, dict[str, float]] = defaultdict(dict)
    if asked.tuned(AGE_PRIOR) != 0:
        for given in asked.built["P1"]:
            if given.number is not None:
                carried[given.player_id][given.name] = given.number
    levels = carried[None]
    league = _league(asked)
    players = _lines_of_the_day(asked).get(asked.game.game_id, {})
    for (team_id, player_id), games in sorted(players.items()):
        before = [game for game in games if game.season < season]
        now = [game for game in games if game.season == season]
        weights = recency_weights(games_ago([game.season for game in now], season), half_life)
        for place, stat in enumerate(STATS):
            last = tally([game.counts[place] for game in before], [game.minutes for game in before])
            this = tally([game.counts[place] for game in now], [game.minutes for game in now], weights)
            first = None if league is None else league[place]
            share, level = carried[player_id].get(carried_of(stat)), levels.get(level_of(stat))
            if first is not None and share is not None and level is not None:
                last = aged(last, share, level * first)
            multiple = slots[player_id].get(times_league_of(stat))
            if first is not None and multiple is not None and not before:
                first *= multiple
            by_size = sizes[player_id].get(times_league_of(stat))
            by_role = roles[player_id].get(times_league_of(stat))
            if first is not None and by_size is not None:
                first *= by_size
            elif first is not None and by_role is not None:
                first *= by_role
            rate = layered(first, [(last, prior_k), (this, ks[place])])
            yield asked.value(
                rate_of(stat),
                None if rate is None else round(rate.rate, fits.DECIMALS),
                team_id=team_id,
                player_id=player_id,
                sample=None if rate is None else round(rate.sample, fits.DECIMALS),
            )
