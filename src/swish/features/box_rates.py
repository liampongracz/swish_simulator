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
before that game, worked out through the same three layers from his earlier games alone. The
spreads are given whole, as the table ``CountSpreads``.

**Two more things the range of a count takes**, each the league's, fitted the same Monday and in
the same table:

- How many points are made at a time. A point comes with a free throw, a two or a three, so a low
  scorer has none far more often than a count made one at a time would. ``points_made_in`` is the
  shares of the league's makes worth each.
- The lift of each count: how much faster than his minutes a player's count grows when he plays
  more than he has been playing. A count that grew just as his minutes did would have a lift of
  none. With a lift of 0.3, a player who plays twice his usual minutes does 2 to the power of 1.3
  times his usual count, and the spread is fitted around that. It is fitted on the lines of the
  players who usually play 12 minutes or more.
"""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace

import numpy as np

from swish.features import fits, queries
from swish.features.arithmetic import Tally, games_ago, layered, recency_weights, tally
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.tables import Given, Table

# The statistics a rate is given for, in the order the statements below give their counts.
STATS = ("points", "rebounds", "assists", "threes", "steals", "blocks", "turnovers")
# A rate is read from this season's games and last season's.
SEASONS = 2
# The number in C12's entry that last season's rate is pulled toward the league's by, in minutes.
PRIOR_K = "prior_k"


# The number in C12's entry for whether the spread of each count is given: 1 for yes, 0 for no.
SPREADS = "spreads"
# The number in C12's entry for whether the shares of the league's points made one, two and three at
# a time are given with the spreads: 1 for yes, 0 for no.
LUMPS = "lumps"
# The number in C12's entry for whether the lift of each count is given with the spreads, and the
# spreads fitted around it: 1 for yes, 0 for no.
LIFTS = "lifts"
# What a make is worth, by the name of its share: a free throw, a two and a three.
AT_A_TIME = ("ones", "twos", "threes")
# The statistics that are not made one at a time.
LUMPED = ("points",)
# Minutes below this many count as this many where the lift sets the minutes played against the usual.
LEAST_MINUTES = 1.0
# A lift is held within this much of none.
MOST_LIFT = 1.0
# A lift is fitted on the lines of players whose usual minutes were at least this many. A player of
# fewer plays the ends of games already decided, and what he does for each of those minutes says
# little of a night he plays more: on 2024-25 the lift of points was 0.03 on his lines and 0.20 on
# the rest, and it is the rest's that the baseline's own misses of minutes asked for.
LIFT_LEAST_USUAL = 12.0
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


def rate_of(stat: str) -> str:
    """The name of the value that gives one statistic's rate."""
    return f"{stat}_per_minute"


def past_usual(minutes: np.ndarray | float, usual: np.ndarray | float) -> np.ndarray:
    """How far minutes played are past the usual, as the natural logarithm of one over the other,
    with either counted as ``LEAST_MINUTES`` where it is less. A count with a lift is its rate times
    the minutes times e to the power of the lift times this."""
    return np.log(np.maximum(minutes, LEAST_MINUTES) / np.maximum(usual, LEAST_MINUTES))


def times_league_of(stat: str) -> str:
    """The name of the value the draft slot (P5) gives a rookie for one statistic, and size (P2) a
    player for some: what players like him did for each minute, as a multiple of what the league
    did."""
    return f"{stat}_times_league"


def carried_of(stat: str) -> str:
    """The name of the value age (P1) gives a player for one statistic: the share of his rate last
    season, as a multiple of the league's, that he carries into this one."""
    return f"{stat}_carried"


@dataclass(frozen=True)
class Level:
    """What every player's rate in one statistic starts from this season before his own of last
    season is added, as a multiple of the league's rate. ``pairs`` is the number of pairs of
    seasons it was fitted on."""

    level: float
    pairs: int


@dataclass(frozen=True)
class AgeLevels(Table):
    """The table of age (P1): the level of each statistic, by the statistic. It is the league's,
    from every pair of seasons that was over before this season began. It is defined here because
    P1's module takes the statistics from this one."""

    by_stat: dict[str, Level]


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
    box score lines it was fitted on. ``lift`` is the lift the counts expected were given before the
    misses were taken, none where there was none."""

    per_count: float
    growth: float
    lines: int
    lift: float = 0.0


@dataclass(frozen=True)
class CountSpreads(Table):
    """C12's table of how far counts fall from what was expected, the league's as of a Monday.

    ``by_stat`` is the spread of each statistic, by the statistic. One the league has too few lines
    to fit isn't in it. A spread's ``lift`` is 0 where the registry has ``lifts`` off.
    ``points_made_in`` is the shares of the league's makes worth one, two and three points, in the
    order of ``AT_A_TIME``. It is None where the registry has ``lumps`` off, or before any make."""

    by_stat: dict[str, Spread]
    points_made_in: tuple[float, ...] | None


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


def fit_lift(expected: np.ndarray, counts: np.ndarray, apart: np.ndarray) -> float | None:
    """How much faster than his minutes a count grows when a player plays more than usual: the lift
    at which the counts' misses from ``expected * exp(lift * apart)`` no longer lean with ``apart``,
    which is ``past_usual`` for each line. It is held within ``MOST_LIFT`` of none. None where no
    line with something expected of it was apart from the usual."""
    if float((expected * apart**2).sum()) <= 0:
        return None
    lift = 0.0
    for _ in range(50):
        lifted = expected * np.exp(lift * apart)
        step = float((apart * (counts - lifted)).sum()) / float((lifted * apart**2).sum())
        lift = min(max(lift + step, -MOST_LIFT), MOST_LIFT)
        if abs(step) < 1e-10:
            break
    return round(lift, fits.DECIMALS)


class _Earlier:
    """Where each of some lines, given oldest first, stands among its player's lines of its season,
    for sums over his earlier lines of the season and over the season before."""

    def __init__(self, player: np.ndarray, season: np.ndarray, half_life: float | None) -> None:
        key = player.astype(np.int64) * 10_000 + season.astype(np.int64)
        spells, self.spell = np.unique(key, return_inverse=True)
        self.spells = len(spells)
        # Each line's place among his lines of the season, the oldest at none: the lines are put
        # player by player and season by season, each player's still oldest first, and counted
        # from the start of his.
        order = np.argsort(self.spell, kind="stable")
        lines = np.bincount(self.spell, minlength=len(spells))
        starts = np.concatenate(([0], np.cumsum(lines)[:-1]))
        self.place = np.empty(len(key), dtype=np.int64)
        self.place[order] = np.arange(len(key)) - starts[self.spell[order]]
        self.longest = int(lines.max()) if len(key) else 0
        self.decay = 1.0 if half_life is None else 0.5 ** (1.0 / half_life)
        # His lines of the season before, where he played in it.
        self.behind = np.minimum(np.searchsorted(spells, key - 1), len(spells) - 1)
        self.played_it = spells[self.behind] == key - 1

    def this_season(self, values: np.ndarray) -> np.ndarray:
        """Each line's sum of the values of his earlier games of the season, the game before it
        counting in full and each one before that a little less.

        Each player's season is summed on its own, one game at a time: the sum so far, made a
        little less, plus the game before. Nothing is carried from one player to the next, and no
        value is made large to be made small again, so a short half-life loses no digits.
        """
        # A row for each player's season and a column for each place in it.
        by_place = np.zeros((self.spells, self.longest))
        by_place[self.spell, self.place] = values
        before = np.zeros_like(by_place)
        for place in range(1, self.longest):
            before[:, place] = before[:, place - 1] * self.decay + by_place[:, place - 1]
        return before[self.spell, self.place]

    def last_season(self, values: np.ndarray) -> np.ndarray:
        """Each line's sum of the values of his games of the season before, none where he had none."""
        return np.where(self.played_it, np.bincount(self.spell, weights=values)[self.behind], 0.0)


def usual_minutes(
    player: np.ndarray, season: np.ndarray, minutes: np.ndarray, *, half_life: float | None
) -> np.ndarray:
    """Each line's minutes a game as they stood before that game: the mean of his earlier games of
    the season, the newest counting most, or the mean of the season before where he has none yet.
    Not a number with neither. The lines are oldest first."""
    earlier, each = _Earlier(player, season, half_life), np.ones(len(minutes))
    games, played = earlier.this_season(each), earlier.this_season(minutes)
    last_games, last_played = earlier.last_season(each), earlier.last_season(minutes)
    before = np.where(last_games > 0, last_played / np.where(last_games > 0, last_games, 1.0), np.nan)
    return np.where(games > 0, played / np.where(games > 0, games, 1.0), before)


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
    earlier = _Earlier(player, season, half_life)
    last_minutes, this_minutes = earlier.last_season(minutes), earlier.this_season(minutes)
    has_own = this_minutes > 0
    stood = np.full(counts.shape, np.nan)
    for column, k in enumerate(ks):
        last_counts = earlier.last_season(counts[:, column])
        this_counts = earlier.this_season(counts[:, column])
        if prior_k > 0:
            has_prior = np.ones(len(player), dtype=bool)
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

    Where the registry has ``lifts`` in use, each statistic's lift is fitted first, on the lines of
    the players whose usual minutes were ``LIFT_LEAST_USUAL`` or more, and the spread is of every
    line's miss from the count expected with that lift.
    """
    season, half_life = asked.game.season, asked.settings.half_life_games
    prior_k, ks = asked.tuned(PRIOR_K), tuple(asked.tuned(k_of(stat)) for stat in STATS)
    lifts = asked.tuned(LIFTS) != 0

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
        usual = usual_minutes(player, played_in, minutes, half_life=half_life)
        apart = np.where(np.isnan(usual), 0.0, past_usual(minutes, np.nan_to_num(usual, nan=1.0)))
        regular = np.nan_to_num(usual, nan=0.0) >= LIFT_LEAST_USUAL
        found = []
        for column in range(len(STATS)):
            line = stood[:, column] * minutes
            use = fitted_on & ~np.isnan(line)
            expected, lift = line[use], 0.0
            if lifts:
                regulars = use & regular
                lift = fit_lift(line[regulars], counts[regulars, column], apart[regulars]) or 0.0
                expected = expected * np.exp(lift * apart[use])
            fitted = fit_spread(expected, counts[use, column])
            found.append(None if fitted is None else replace(fitted, lift=lift))
        return tuple(found)

    return asked.known.weekly(("box spreads", season, half_life, prior_k, ks, lifts), read)


def _makes(asked: Asked) -> tuple[float, ...] | None:
    """The share of the league's makes worth one, two and three points, in the order of
    ``AT_A_TIME``, over this season and last as of the latest Monday. None before any make."""
    season = asked.game.season

    def read() -> tuple[float, ...] | None:
        ((*made,),) = asked.known.rows(
            queries.LEAGUE_MAKES, [season - SEASONS + 1, season, refit_day(asked.cutoff)]
        )
        made = [float(one or 0) for one in made]
        if sum(made) <= 0:
            return None
        return tuple(round(one / sum(made), fits.DECIMALS) for one in made)

    return asked.known.weekly(("league makes", season), read)


@feature(
    "C12",
    needs=("P1", "P2", "P4", "P5"),
    tuned=(
        PRIOR_K,
        SPREADS,
        LUMPS,
        LIFTS,
        SLOT_PRIOR,
        SIZE_PRIOR,
        AGE_PRIOR,
        ROLE_PRIOR,
        *(k_of(stat) for stat in STATS),
    ),
)
def box_rates(asked: Asked) -> Iterator[Value | Given]:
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

    Where the registry has ``spreads`` in use there is the table ``CountSpreads``, the league's,
    fitted each Monday. It has each statistic's spread and its growth: the squared miss of a count
    expected to be m is ``spread * m + growth * m**2`` on average. The baseline draws each count
    from them for its range.

    Where it also has ``lifts`` in use the table has each statistic's lift: a player who plays x
    times his usual minutes does x to the power of one plus the lift times his usual count, and the
    spread is of the misses from that. Where it has ``lumps`` in use the table has the shares of
    the league's makes that are free throws, twos and threes.
    """
    if asked.tuned(SPREADS) != 0:
        spreads = {
            stat: fitted
            for stat, fitted in zip(STATS, _spreads(asked) or (), strict=False)
            if fitted is not None
        }
        makes = _makes(asked) if asked.tuned(LUMPS) != 0 else None
        if spreads or makes is not None:
            yield asked.table(CountSpreads(spreads, makes))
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
    # the level each statistic starts from, by the statistic.
    carried: dict[int | None, dict[str, float]] = defaultdict(dict)
    levels: dict[str, Level] = {}
    if asked.tuned(AGE_PRIOR) != 0:
        for given in asked.built["P1"]:
            if given.number is not None:
                carried[given.player_id][given.name] = given.number
        age_levels = asked.table_of("P1", AgeLevels)
        levels = {} if age_levels is None else age_levels.by_stat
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
            share, level = carried[player_id].get(carried_of(stat)), levels.get(stat)
            if first is not None and share is not None and level is not None:
                last = aged(last, share, level.level * first)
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
