"""Group B of the catalog: minutes and rotation. How many minutes each player plays.

The design is in the Models tab, under "Part 3: how long". The choices it left open are in
docs/decisions/2026-12-06-minutes.md.

Built so far: B1 and B2, which is step 1.3a, B3 and B4, which is step 1.3b, B5, which is part of
step 1.3c, B10, which is part of step 1.3d, and B12, the user's own word on a player's minutes. The
baseline in ``swish.models`` makes each player's minutes of them, scaled to the team's total.

**How B3 and B4 fit together:**

1. Each Monday, for each team, B4 fits how each player's minutes change when each regular teammate
   is out: a regression of his minutes in the games he entered on which regulars were out of them.
2. Each shift starts from a prior that hands the absent regular's minutes to his teammates in
   proportion to their room below their ceilings, and moves toward the games as they come in.
3. B3 takes those shifts out of each game a player entered, which restates it as a game at full
   strength, and gives the recency-weighted mean.
4. The baseline starts a player from B3 and adds B4's shifts for the regulars who may sit tonight,
   each by the chance that he does.
"""

import math
from collections import defaultdict, deque
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from itertools import groupby

from swish.features import fits, queries
from swish.features.arithmetic import (
    NOTHING,
    Estimate,
    Tally,
    games_ago,
    layered,
    recency_weights,
    shrink,
    spread,
    tally,
)
from swish.features.context import Value
from swish.features.define import Asked, feature, tuning_of
from swish.features.known import refit_day
from swish.features.player_profile import NO_POSITION, POSITIONS, overlap, positions
from swish.features.tables import Given, Table

# A player's minutes are read from this season's games and last season's.
SEASONS = 2
# The high end of a player's minutes, and of a role's: the share of games at or below it.
HIGH_END = 0.9
# A regular is a player who has been playing this many minutes or more in the games he enters. The
# shifts of B4 are for a regular's absence, and the backtest counts the regulars a team is missing.
REGULAR_MINUTES = 20.0

_WITHOUT = "without_"
_STARTS_WITHOUT = "starts_without_"
# B1. Whether a player enters a game he is available for is fitted across the league by where he
# stands on his team that night. A player's standing is over the last this many games he was
# available for.
ENTRY_GAMES = 20
# His rank is among the teammates available that night, by standing. Ranks from this one on are
# counted together.
ENTRY_RANKS = 15
# The share of those games he entered is in bands, each named by the shares in it. A player with no
# such game is new.
ENTRY_BANDS = (
    (0.0, "under_25"),
    (0.25, "25_to_49"),
    (0.5, "50_to_74"),
    (0.75, "75_to_94"),
    (0.95, "95_or_more"),
)
NEW_PLAYER = "new"
# B1's tuned numbers for it: whether the registry has the fit in use, and the player-games a rank's
# rate and a cell's are pulled by.
ENTER_BY_RANK, ENTRY_K = "enter_by_rank", "entry_k"
# The switch in B10's entry for the margin's part in the minutes: the share of his minutes a player
# plays by how far apart the game ends.
MARGIN_MINUTES = "margin_minutes"
# The switch in B1's entry for the margin's part in the chance of entering: how much likelier a deep
# reserve is to enter the further apart the game ends.
ENTER_BY_MARGIN = "enter_by_margin"
# The bands of a game's final margin, either way, by where each starts. Below the first is a close game.
MARGIN_BANDS = ((10.0, "10_to_19"), (20.0, "20_to_29"), (30.0, "30_or_more"))
CLOSE = "under_10"
# The ranks at which the margin moves a player's chance of entering, in groups by where each starts.
# Above them a player nearly always enters, whatever the margin.
DEEP_RANKS = ((9, "9_to_10"), (11, "11_to_12"), (13, "13_or_more"))
_MARGIN_SHARE = "margin_share_"
# How far a player's minutes fall from what was expected of him is given by how many were expected,
# in bands named by the minutes in them, and at these percents of the games, lowest first: every
# fifth from the 5th to the 95th, and each one below and above those. A night cut short or run long
# is far from the rest, and a line through the 5th and 10th doesn't reach it.
MISS_BANDS = ((12.0, "12_to_19"), (20.0, "20_to_27"), (28.0, "28_or_more"))
FEW_MINUTES = "under_12"
MISS_PERCENTS = (1, 2, 3, 4, *range(5, 100, 5), 96, 97, 98, 99)
# What is expected of him, for the fit, is the mean of the last five games he played, and a game
# counts once he has played this many before it. A band with fewer games than the least gives nothing.
MISS_EARLIER_GAMES = 3
MISS_LEAST_GAMES = 20
# B1's tuned number the misses are multiplied by. The baseline's minutes miss by less than the last
# five games' mean does.
MISS_SCALE = "miss_scale"
# B2's tuned number for whether the baseline takes a player's role from the projected five, and the
# name of the value that says so.
PROJECTED_ROLE = "projected_role"
# B2. A team's usual starter is a player who started this share or more of the games he entered, the
# recent ones counting most.
USUAL_SHARE = 0.5
# B10. A player's recent workload is his minutes in the days before tonight, over these two spans. A
# player's level is in bands by the minutes he has averaged, each named by its first minutes. Below the
# first a share of his minutes says little, and he has none.
WORKLOAD_DAYS = (3, 7)
WORKLOAD_BANDS = ((10.0, "10_to_19"), (20.0, "20_to_29"), (30.0, "30_or_more"))
# A night is the team's third game in four nights when it played this many in the three days before.
THIRD_IN_FOUR = 2
# B10's switch for the share of a player's minutes on a heavy night. At 0 the share isn't given, and the
# schedule and the minutes of the days before still are.
WORKLOAD_MINUTES = "workload_minutes"


def without(player_id: int) -> str:
    """The name of B4's value for one absent teammate: how a player's minutes change when the
    teammate with this ID is out."""
    return f"{_WITHOUT}{player_id}"


def teammate_of(name: str) -> int | None:
    """The absent teammate a value of B4 is about, from the value's name. None for any other name."""
    return int(name.removeprefix(_WITHOUT)) if name.startswith(_WITHOUT) else None


def starts_without(player_id: int) -> str:
    """The name of B2's value for one absent starter: how many of the games the starter with this ID
    missed a player started."""
    return f"{_STARTS_WITHOUT}{player_id}"


def starter_of(name: str) -> int | None:
    """The absent starter a value of B2 is about, from the value's name. None for any other name."""
    return int(name.removeprefix(_STARTS_WITHOUT)) if name.startswith(_STARTS_WITHOUT) else None


@dataclass(frozen=True)
class Standing:
    """Where a player stands going into a game: his minutes a game over the last ``ENTRY_GAMES`` games
    he was available for, a game he didn't enter counting as none, and the share of them he entered."""

    minutes: float
    share: float


def standing(minutes: Sequence[float]) -> Standing | None:
    """A player's standing from his minutes in the games he was available for, oldest first. None
    for a player with no such game."""
    last = minutes[-ENTRY_GAMES:]
    if not last:
        return None
    return Standing(math.fsum(last) / len(last), sum(1 for played in last if played > 0) / len(last))


def entry_band(stood: Standing | None) -> str:
    """The band of a player's share of games entered: ``NEW_PLAYER`` for one with no standing."""
    if stood is None:
        return NEW_PLAYER
    return [name for start, name in ENTRY_BANDS if start <= stood.share][-1]


def entry_bands() -> tuple[str, ...]:
    """Every band a player can be in, the new player's first."""
    return (NEW_PLAYER, *(name for _, name in ENTRY_BANDS))


def in_order(players: Iterable[tuple[int, Standing | None]]) -> list[tuple[int, Standing | None]]:
    """Some teammates in the order of their standing: the most minutes a game first, a new player
    after everyone who has one, and the lower ID first where two are level."""
    return sorted(
        players,
        key=lambda player: (player[1] is None, -(player[1].minutes if player[1] else 0.0), player[0]),
    )


def margin_names() -> tuple[str, ...]:
    """The bands of a game's final margin, closest first."""
    return (CLOSE, *(name for _, name in MARGIN_BANDS))


def margin_band(margin: float) -> int:
    """The band of a final margin, either way: 0 for a close game, then one more for each start of
    ``MARGIN_BANDS`` it is at or past."""
    return sum(1 for start, _ in MARGIN_BANDS if start <= abs(margin))


def miss_names() -> tuple[str, ...]:
    """The bands of expected minutes, fewest first."""
    return (FEW_MINUTES, *(name for _, name in MISS_BANDS))


def miss_band(minutes: float) -> str:
    """The band of a number of expected minutes."""
    return miss_names()[sum(1 for start, _ in MISS_BANDS if start <= minutes)]


def deep_group(rank: float) -> str | None:
    """The group of ``DEEP_RANKS`` a rank is in, or None above them."""
    found = None
    for start, name in DEEP_RANKS:
        if rank >= start:
            found = name
    return found


def margin_share(margin_name: str) -> str:
    """The name of the value that gives the share of his minutes a player plays in a game that ends
    in one band of margin."""
    return f"{_MARGIN_SHARE}{margin_name}"


@dataclass(frozen=True)
class Line:
    """One box score line of a player: the game, the team he was with, the season, the minutes he
    played, whether he started and whether he was available. A player who was available and has no
    minutes sat the game out by the coach's decision."""

    game_id: str
    team_id: int
    season: int
    minutes: float
    started: bool
    was_available: bool
    played_on: date | None = None

    @property
    def entered(self) -> bool:
        return self.minutes > 0


@dataclass(frozen=True)
class _Rostered:
    """One player on a roster tonight, with his lines oldest first."""

    team_id: int
    player_id: int
    lines: tuple[Line, ...]


def _rosters_of_the_day(asked: Asked) -> dict[str, list[_Rostered]]:
    """Every rostered player of each game of tonight's date with his lines. One statement answers for
    every game of the date, since a reader is usually asked for all of a night's games."""
    day = asked.game.game_date

    def read() -> dict[str, list[_Rostered]]:
        tonight = [game_id for (game_id,) in asked.known.rows(queries.GAMES_ON, [day])]
        lines: defaultdict[tuple[str, int, int], list[Line]] = defaultdict(list)
        for row in asked.known.rows(queries.LINES_OF_ROSTERS, [tonight]):
            game_id, team_id, player_id, played, played_for, season, played_on, *rest = row
            seconds, started, available = rest
            mine = lines[game_id, team_id, player_id]
            if played is not None:
                mine.append(
                    Line(played, played_for, season, seconds / 60, bool(started), bool(available), played_on)
                )
        found: defaultdict[str, list[_Rostered]] = defaultdict(list)
        for (game_id, team_id, player_id), mine in lines.items():
            found[game_id].append(_Rostered(team_id, player_id, tuple(mine)))
        return dict(found)

    return asked.known.once(("lines of rosters", day), read)


def _tonight(asked: Asked) -> list[_Rostered]:
    """Every rostered player of tonight's game with his lines."""
    return _rosters_of_the_day(asked).get(asked.game.game_id, [])


def high_end(minutes: Sequence[float]) -> float | None:
    """The high end of some games' minutes: the lowest of them that ``HIGH_END`` of them are at or
    below. None with no game."""
    if not minutes:
        return None
    return sorted(minutes)[max(math.ceil(HIGH_END * len(minutes)) - 1, 0)]


@dataclass(frozen=True)
class EntryChances(Table):
    """B1's table of who enters, the league's as of a Monday.

    ``by_rank`` is the chance that a player enters a game he is available for, by his rank by
    standing among the teammates available, from 1 to ``ENTRY_RANKS``, and the band of his share of
    games entered. ``likelier`` is how many times likelier than usual a player of a group of deep
    ranks has been to enter a game that ended in a band of margin, by the group and the band. It is
    empty where the registry has ``enter_by_margin`` off. Each rate has the player-games behind it
    as its sample."""

    by_rank: dict[tuple[int, str], Estimate]
    likelier: dict[tuple[str, str], Estimate]

    def at(self, rank: int, band: str) -> float | None:
        """The chance of entering at one rank for one band. Ranks past ``ENTRY_RANKS`` are counted
        with it. None where the league had no such player."""
        found = self.by_rank.get((min(rank, ENTRY_RANKS), band))
        return None if found is None else found.rate

    def times(self, group: str, margin_name: str) -> float:
        """How many times likelier a player of one group of ranks is to enter a game that ends in
        one band of margin: 1 where the table doesn't say."""
        found = self.likelier.get((group, margin_name))
        return 1.0 if found is None else found.rate


@dataclass(frozen=True)
class Misses:
    """How far the minutes of the players expected to play a band of minutes fell from them: the
    number of games in the band, and the miss at each of ``MISS_PERCENTS``, lowest first."""

    games: int
    at: tuple[float, ...]


@dataclass(frozen=True)
class MinutesMisses(Table):
    """B1's table of how far a player's minutes fall from what was expected of him, the league's as
    of a Monday, by band of expected minutes. A band with too few games isn't in it."""

    bands: dict[str, Misses]

    def of(self, minutes: float) -> tuple[float, ...] | None:
        """The misses of a player expected to play ``minutes``, at each of ``MISS_PERCENTS``. None
        where his band isn't in the table."""
        found = self.bands.get(miss_band(minutes))
        return None if found is None else found.at


def _fit_entry(asked: Asked) -> EntryChances:
    """The chance that a player enters a game he is available for, by his rank among the teammates
    available that night and the band of his share of games entered, over the league's games of this
    season and last before the latest Monday.

    A player's standing in a game is from the games before it, of that game's season and the one
    before. A rank's rate is pulled toward the league's by ``entry_k`` player-games, and a cell's
    toward its rank's by as many.

    With it is the margin's part, for the deep ranks: the rate at which players of a group of ranks
    entered the games that ended in each band of margin, pulled toward the group's own rate by
    ``entry_k`` player-games, over the group's rate.
    """
    game, k = asked.game, asked.tuned(ENTRY_K)
    first = game.season - SEASONS + 1
    rows = asked.known.rows(queries.LINES_OF_LEAGUE, [first - 1, game.season, refit_day(asked.cutoff)])
    # Each player's minutes in the last games he was available for, with the season of each.
    before: defaultdict[int, deque[tuple[int, float]]] = defaultdict(lambda: deque(maxlen=ENTRY_GAMES))
    entered: defaultdict[tuple[int, str], int] = defaultdict(int)
    available: defaultdict[tuple[int, str], int] = defaultdict(int)
    # The same two counts for the deep ranks, by group of ranks and band of the game's final margin.
    deep_entered: defaultdict[tuple[str, int], int] = defaultdict(int)
    deep_available: defaultdict[tuple[str, int], int] = defaultdict(int)
    for (_, _, season), listed in groupby(rows, key=lambda row: (row[0], row[1], row[2])):
        lines = list(listed)
        ended = margin_band(lines[0][6]) if lines[0][6] is not None else None
        dressed = [(player_id, seconds / 60) for _, _, _, player_id, seconds, could, _ in lines if could]
        if season >= first:
            stood = [
                (player_id, standing([played for of, played in before[player_id] if of >= season - 1]))
                for player_id, _ in dressed
            ]
            minutes = dict(dressed)
            for place, (player_id, his) in enumerate(in_order(stood), start=1):
                cell = (min(place, ENTRY_RANKS), entry_band(his))
                available[cell] += 1
                entered[cell] += int(minutes[player_id] > 0)
                group = deep_group(place)
                if group is not None and ended is not None:
                    deep_available[group, ended] += 1
                    deep_entered[group, ended] += int(minutes[player_id] > 0)
        for player_id, played in dressed:
            before[player_id].append((season, played))

    def counted(cells: Iterable[tuple[int, str]]) -> Tally:
        cells = list(cells)
        games = float(sum(available[cell] for cell in cells))
        return Tally(float(sum(entered[cell] for cell in cells)), games, games) if games else NOTHING

    league = counted(available).rate
    found: dict[tuple[int, str], Estimate] = {}
    for rank in range(1, ENTRY_RANKS + 1):
        of_rank = counted(cell for cell in available if cell[0] == rank)
        for band in entry_bands():
            chance = layered(league, [(of_rank, k), (counted([(rank, band)]), k)])
            if chance is not None:
                found[rank, band] = Estimate(
                    round(chance.rate, fits.DECIMALS), round(chance.sample, fits.DECIMALS)
                )
    likelier: dict[tuple[str, str], Estimate] = {}
    for _, group in DEEP_RANKS:
        apart = range(len(MARGIN_BANDS) + 1)
        games = float(sum(deep_available[group, ended] for ended in apart))
        usual = sum(deep_entered[group, ended] for ended in apart) / games if games else 0.0
        for ended, margin_name in zip(apart, margin_names(), strict=True):
            there = float(deep_available[group, ended])
            in_these = Tally(float(deep_entered[group, ended]), there, there) if there else NOTHING
            rate = shrink(in_these, usual, k) if usual > 0 else None
            if rate is not None:
                likelier[group, margin_name] = Estimate(
                    round(rate.rate / usual, fits.DECIMALS), round(rate.sample, fits.DECIMALS)
                )
    return EntryChances(found, likelier)


def quantile(ordered: Sequence[float], share: float) -> float:
    """The number that a share of some numbers, given lowest first, are at or below, read between the
    two nearest of them."""
    place = share * (len(ordered) - 1)
    low = math.floor(place)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (place - low) * (ordered[high] - ordered[low])


def _fit_misses(asked: Asked) -> MinutesMisses:
    """How far a player's minutes fell from what was expected of him, by band of expected minutes,
    over the league's games of this season and last before the latest Monday: the number of games in
    the band, and the miss at each of ``MISS_PERCENTS``.

    The feature builder doesn't have the baseline's own projections of past games, so what was
    expected is a stand-in: the mean of the last five games he played. A band's misses are taken from
    their own mean, so that they are spread around none, and multiplied by ``miss_scale``.
    """
    season, scale = asked.game.season, asked.tuned(MISS_SCALE)
    first = season - SEASONS + 1
    rows = asked.known.rows(
        queries.MINUTES_AGAINST_LAST_FIVE,
        [first - 1, season, refit_day(asked.cutoff), MISS_EARLIER_GAMES, first],
    )
    by_band: defaultdict[str, list[float]] = defaultdict(list)
    for usual, minutes in rows:
        by_band[miss_band(usual)].append(minutes - usual)
    found = {}
    for band, misses in by_band.items():
        if len(misses) >= MISS_LEAST_GAMES:
            middle = sum(misses) / len(misses)
            ordered = sorted(miss - middle for miss in misses)
            found[band] = Misses(
                len(misses),
                tuple(
                    round(scale * quantile(ordered, percent / 100), fits.DECIMALS)
                    for percent in MISS_PERCENTS
                ),
            )
    return MinutesMisses(found)


@feature("B1", tuned=("offseason_games", ENTER_BY_RANK, ENTRY_K, ENTER_BY_MARGIN, MISS_SCALE))
def recent_minutes(asked: Asked) -> Iterator[Value | Given]:
    """Recent minutes: how long each player on the two rosters has been playing, and how often.

    ``minutes`` is the recency-weighted mean of his minutes in the games he entered, of this season
    and last, with the offseason between counted as extra games. It is pulled toward his plain mean
    this season by k games, or toward last season's until he has entered one. ``spread`` is how far
    his minutes vary from game to game under the same weights, and ``high_minutes`` the high end of
    them. ``entered_share`` is the share of the games he was available for that he entered, under
    the same weights. Each is missing for a player with no such game.

    Where the registry has ``enter_by_rank`` in use, there is also what the chance of entering is
    made of. ``standing_minutes`` is a player's minutes a game over the last ``ENTRY_GAMES`` games he
    was available for, a game he didn't enter counting as none, and ``standing_share`` the share of
    them he entered. With them is the table ``EntryChances``, the league's, fitted each Monday: the
    chance that a player in a band of share, at a rank by standing among the teammates available,
    enters.

    Where it also has ``enter_by_margin`` in use, the table says how many times likelier than usual
    a player at the ranks from 9 down has been to enter a game that ended that far apart: a bench
    empties in a blowout.

    The table ``MinutesMisses`` is the league's too, fitted each Monday: how far the minutes of a
    player expected to play that many fell from them, at each percent of the games, lowest first.
    The baseline draws a player's minutes from it for the range of each statistic. It is left out
    where ``miss_scale`` is 0.
    """
    game, k = asked.game, fits.penalty_of(asked)
    if asked.tuned(MISS_SCALE) != 0:
        key = ("minutes misses", game.season, asked.tuned(MISS_SCALE))
        misses = asked.known.weekly(key, lambda: _fit_misses(asked))
        if misses.bands:
            yield asked.table(misses)
    if asked.tuned(ENTER_BY_RANK) != 0:
        key = ("entry by rank", game.season, asked.tuned(ENTRY_K))
        fitted = asked.known.weekly(key, lambda: _fit_entry(asked))
        if fitted.by_rank:
            by_margin = asked.tuned(ENTER_BY_MARGIN) != 0
            yield asked.table(fitted if by_margin else replace(fitted, likelier={}))
        for player in _tonight(asked):
            stood = standing([line.minutes for line in player.lines if line.was_available])
            for name, number in (
                ("standing_minutes", None if stood is None else round(stood.minutes, fits.DECIMALS)),
                ("standing_share", None if stood is None else round(stood.share, fits.DECIMALS)),
            ):
                yield asked.value(name, number, team_id=player.team_id, player_id=player.player_id)
    half_life, offseason = asked.settings.half_life_games, asked.tuned("offseason_games")
    for player in _tonight(asked):
        entered = [line for line in player.lines if line.entered]
        minutes = [line.minutes for line in entered]
        weights = recency_weights(
            games_ago([line.season for line in entered], game.season, offseason), half_life
        )
        this_season = [line.minutes for line in entered if line.season == game.season]
        prior = tally(this_season or minutes, [1.0] * len(this_season or minutes)).rate
        recent = shrink(tally(minutes, [1.0] * len(minutes), weights), prior, k)
        available = [line for line in player.lines if line.was_available]
        ages = games_ago([line.season for line in available], game.season, offseason)
        share = tally(
            [float(line.entered) for line in available],
            [1.0] * len(available),
            recency_weights(ages, half_life),
        )
        team_id, player_id = player.team_id, player.player_id
        yield asked.value(
            "minutes",
            None if recent is None else round(recent.rate, fits.DECIMALS),
            team_id=team_id,
            player_id=player_id,
            sample=None if recent is None else round(recent.sample, fits.DECIMALS),
        )
        apart = spread(minutes, weights)
        yield asked.value(
            "spread",
            None if apart is None else round(apart, fits.DECIMALS),
            team_id=team_id,
            player_id=player_id,
        )
        yield asked.value("high_minutes", high_end(minutes), team_id=team_id, player_id=player_id)
        yield asked.value(
            "entered_share",
            None if share.rate is None else round(share.rate, fits.DECIMALS),
            team_id=team_id,
            player_id=player_id,
            sample=round(share.sample, fits.DECIMALS) if share.rate is not None else None,
        )


def _high_by_role(asked: Asked) -> dict[bool, tuple[float, int]]:
    """The high end of the minutes of the league's starters and of its reserves, each with the number
    of lines behind it, over the games before the latest Monday."""
    season = asked.game.season

    def read() -> dict[bool, tuple[float, int]]:
        rows = asked.known.rows(
            queries.HIGH_SECONDS_BY_ROLE, [HIGH_END, season - SEASONS + 1, season, refit_day(asked.cutoff)]
        )
        return {bool(started): (seconds / 60, int(lines)) for started, seconds, lines in rows}

    return asked.known.weekly(("high minutes by role", season), read)


@feature("B2", tuned=("offseason_games", PROJECTED_ROLE))
def starter(asked: Asked) -> Iterator[Value]:
    """Starter: how often each player on the two rosters has been starting, who has started when a
    usual starter was out, and how long a starter and a reserve play at the high end.

    ``started_last`` is whether he started the last game he entered, and ``started_share`` the share
    of the games he entered, of this season and last, that he started, the recent ones counting most
    and the offseason between counted as extra games. Both are missing for a player who has entered
    no game this season or last. A usual starter is one whose share is ``USUAL_SHARE`` or more.

    ``starts_without_<a usual starter's ID>`` is how many of the team's games this season that the
    usual starter didn't enter a teammate started. Its sample is how many of those games the teammate
    entered. It is given only where he started one.

    ``starter_high_minutes`` and ``reserve_high_minutes`` are the league's, over this season and
    last as of the latest Monday: the minutes that nine in ten of a role's games were at or below.
    The baseline in ``swish.models`` makes the five a team is projected to start of these. The
    starters a team has posted (A5) come later.

    ``projected_role`` is given where the registry has it in use: it tells the baseline to give a
    starter's ceiling to the projected five, and not to whoever started the last game he entered.
    """
    game = asked.game
    if asked.tuned(PROJECTED_ROLE) != 0:
        yield asked.value(PROJECTED_ROLE, 1.0)
    half_life, offseason = asked.settings.half_life_games, asked.tuned("offseason_games")
    by_role = _high_by_role(asked)
    for started, name in ((True, "starter_high_minutes"), (False, "reserve_high_minutes")):
        high, lines = by_role.get(started, (None, None))
        yield asked.value(name, high, sample=lines)
    usual: defaultdict[int, list[_Rostered]] = defaultdict(list)
    players = _tonight(asked)
    for player in players:
        entered = [line for line in player.lines if line.entered]
        team_id, player_id = player.team_id, player.player_id
        yield asked.value(
            "started_last",
            float(entered[-1].started) if entered else None,
            team_id=team_id,
            player_id=player_id,
        )
        ages = games_ago([line.season for line in entered], game.season, offseason)
        share = tally(
            [float(line.started) for line in entered], [1.0] * len(entered), recency_weights(ages, half_life)
        )
        yield asked.value(
            "started_share",
            None if share.rate is None else round(share.rate, fits.DECIMALS),
            team_id=team_id,
            player_id=player_id,
            sample=None if share.rate is None else round(share.sample, fits.DECIMALS),
        )
        if share.rate is not None and share.rate >= USUAL_SHARE:
            usual[team_id].append(player)
    for player in players:
        team_id = player.team_id
        mine = {line.game_id: line for line in player.lines if line.team_id == team_id and line.entered}
        for regular in sorted(usual[team_id], key=lambda one: one.player_id):
            if regular.player_id == player.player_id:
                continue
            # The team's games of this season that the usual starter was on its list for and didn't enter.
            missed = [
                line.game_id
                for line in regular.lines
                if line.team_id == team_id and line.season == game.season and not line.entered
            ]
            entered_then = [mine[game_id] for game_id in missed if game_id in mine]
            starts = sum(1 for line in entered_then if line.started)
            if starts:
                yield asked.value(
                    starts_without(regular.player_id),
                    float(starts),
                    team_id=team_id,
                    player_id=player.player_id,
                    sample=float(len(entered_then)),
                )


@dataclass(frozen=True)
class Shifts:
    """One team's shifts as of a Monday. ``regulars`` are its regulars then. ``of`` has, for a player
    on its list and a regular, how many minutes the player gains when the regular is out, and the
    number of games the player entered with the regular out."""

    regulars: frozenset[int]
    of: dict[tuple[int, int], tuple[float, float]]


def _lists_of(asked: Asked, team_id: int) -> dict[str, dict[int, Line]]:
    """One team's box score lists in its games of this season and last before the latest Monday,
    oldest first: each player's line by game. Read once for each reader, or once a week where readers
    share fits."""
    game = asked.game

    def read() -> dict[str, dict[int, Line]]:
        lists: dict[str, dict[int, Line]] = {}
        for row in asked.known.rows(
            queries.LINES_OF_TEAMS,
            [[team_id], game.season - SEASONS + 1, game.season, refit_day(asked.cutoff), False],
        ):
            _, game_id, season, player_id, seconds, started, available = row
            lists.setdefault(game_id, {})[player_id] = Line(
                game_id, team_id, season, seconds / 60, bool(started), bool(available)
            )
        return lists

    return asked.known.weekly(("lists of a team", game.season, team_id), read)


def _fit_shifts(asked: Asked, team_id: int) -> Shifts:
    """Fit one team's shifts from its games of this season and last before the latest Monday.

    The team's players are those on its list in the last of those games. A regular is one of them
    whose recency-weighted minutes are ``REGULAR_MINUTES`` or more. For each player, his minutes in
    the games he entered for the team are regressed on which regulars were out of each, with a level
    for each season. Each shift is pulled by k games toward its prior: the regular's minutes times the
    player's share of the room that the regular's teammates have below their ceilings, each
    teammate's room counted by how often he enters and by how far he plays the regular's positions.
    The prior is never more than the player's own room, nor more than the minutes handed out.
    """
    game, k = asked.game, fits.penalty_of(asked)
    half_life, offseason = asked.settings.half_life_games, asked.tuned("offseason_games")
    by_role = _high_by_role(asked)
    lists = _lists_of(asked, team_id)
    if not lists:
        return Shifts(frozenset(), {})
    out = {
        game_id: frozenset(player for player, line in listed.items() if not line.was_available)
        for game_id, listed in lists.items()
    }
    # The rows come oldest first, so the last list is the latest game's.
    people = sorted(lists[next(reversed(lists))])
    entered: dict[int, list[Line]] = {}
    # Each player's minutes in a game he enters, his room below his ceiling in one, and how often he
    # enters the games he is available for.
    usual: dict[int, float] = {}
    room: dict[int, float] = {}
    enters: dict[int, float] = {}
    for player in people:
        mine = [listed[player] for listed in lists.values() if player in listed]
        played = [line for line in mine if line.entered]
        if not played:
            continue
        minutes = [line.minutes for line in played]
        ages = games_ago([line.season for line in played], game.season, offseason)
        level = tally(minutes, [1.0] * len(minutes), recency_weights(ages, half_life)).rate
        assert level is not None
        of_role = by_role.get(played[-1].started)
        ceiling = max(level, high_end(minutes) or level, of_role[0] if of_role else level)
        available = [line for line in mine if line.was_available]
        ages = games_ago([line.season for line in available], game.season, offseason)
        often = tally(
            [float(line.entered) for line in available],
            [1.0] * len(available),
            recency_weights(ages, half_life),
        ).rate
        entered[player], usual[player], room[player] = played, level, ceiling - level
        enters[player] = 1.0 if often is None else often
    regulars = [player for player in usual if usual[player] >= REGULAR_MINUTES]
    share, by_position = asked.tuned("prior_share"), asked.tuned("position_weight")
    scores = positions(asked) if by_position else {}
    # A teammate's room for a regular's minutes: his room below his ceiling, by how far the two play
    # the same positions.
    takes = {
        (player, regular): room[player]
        * overlap(scores.get(player, NO_POSITION), scores.get(regular, NO_POSITION)) ** by_position
        for regular in regulars
        for player in usual
        if player != regular
    }
    found: dict[tuple[int, int], tuple[float, float]] = {}
    for player, played in entered.items():
        others = [regular for regular in regulars if regular != player]
        priors = {}
        for regular in others:
            # The room of everyone but the regular himself, each by how often he enters. The shift is
            # for a game the player enters, so his own room counts whole.
            pool = math.fsum(enters[other] * takes[other, regular] for other in usual if other != regular)
            left = share * usual[regular]
            handed = left * takes[player, regular] / pool if pool > 1e-9 else 0.0
            # No prior hands a player more than his own room, or more than the regular leaves. One
            # who seldom enters and holds most of the room there is would be handed many times both:
            # his room counts whole here and by how often he enters in the pool.
            priors[regular] = min(handed, room[player], left)
        rows: list[dict[fits.Column, float]] = []
        outcomes = []
        for line in played:
            gone = [regular for regular in others if regular in out[line.game_id]]
            rows.append({("base", line.season): 1.0, **{("out", regular): 1.0 for regular in gone}})
            outcomes.append(line.minutes - math.fsum(priors[regular] for regular in gone))
        effects = fits.ridge(rows, outcomes, [1.0] * len(rows), {"out": k})
        for regular in others:
            apart = sum(1 for row in rows if ("out", regular) in row)
            shift = priors[regular] + effects.get(("out", regular), 0.0)
            found[player, regular] = (round(shift, fits.DECIMALS) + 0.0, float(apart))
    return Shifts(frozenset(regulars), found)


def _shifts(asked: Asked, team_id: int) -> Shifts:
    """One team's shifts, fitted once for each reader, or once a week where readers share fits."""
    key = ("fit", asked.feature_id, asked.game.season, team_id, tuning_of(asked.settings))
    return asked.known.weekly(key, lambda: _fit_shifts(asked, team_id))


@feature("B4", tuned=("offseason_games", "prior_share", "position_weight"))
def minutes_when_a_teammate_sits(asked: Asked) -> Iterator[Value]:
    """Minutes when a teammate sits: how each player's minutes change when each regular teammate is
    out.

    For each player on a roster and each regular on it with him, ``without_<the regular's ID>`` is
    the minutes the player gains in a game he enters and the regular misses. Its sample is the number
    of games the player entered with the regular out. A regular is a teammate who has been playing
    ``REGULAR_MINUTES`` or more. It is fitted for each team as of the latest Monday, and a player or a
    regular who wasn't on the team's list in its last game before then has no shift yet.
    """
    rostered: defaultdict[int, list[int]] = defaultdict(list)
    for player in _tonight(asked):
        rostered[player.team_id].append(player.player_id)
    for team_id, players in sorted(rostered.items()):
        shifts = _shifts(asked, team_id)
        for player_id in sorted(players):
            for regular in sorted(shifts.regulars.intersection(players)):
                if (player_id, regular) in shifts.of:
                    shift, apart = shifts.of[player_id, regular]
                    yield asked.value(
                        without(regular), shift, team_id=team_id, player_id=player_id, sample=apart
                    )


def _absences(asked: Asked) -> dict[tuple[int, str], frozenset[int]]:
    """Who was out of each past game of the teams that play on tonight's date: the players on the
    team's list who weren't available, by team and game. The statement is the one the shifts are
    fitted from."""
    game = asked.game

    def read() -> dict[tuple[int, str], frozenset[int]]:
        teams = sorted(
            {player.team_id for players in _rosters_of_the_day(asked).values() for player in players}
        )
        out: defaultdict[tuple[int, str], set[int]] = defaultdict(set)
        for team_id, game_id, _, player_id, *_ in asked.known.rows(
            queries.LINES_OF_TEAMS, [teams, game.season - SEASONS + 1, game.season, game.game_date, True]
        ):
            out[team_id, game_id].add(player_id)
        return {key: frozenset(players) for key, players in out.items()}

    return asked.known.once(("absences", game.game_date), read)


@feature("B3", needs=("B4",), tuned=("offseason_games",))
def full_strength_minutes(asked: Asked) -> Iterator[Value]:
    """Full-strength minutes: how long each player on the two rosters plays when his team's regulars
    are all available.

    ``minutes`` is the recency-weighted mean of his minutes in the games he entered, of this season
    and last, each restated as a game at full strength: the shifts (B4) for the regular teammates who
    were out of it are taken out. A game he played for another team counts as it was. It is pulled
    toward nothing: on 2024-25 a pull toward last season's level made the minutes worse at every
    half-life tried. It is missing for a player who has entered no game.

    It can be below zero, for a player who plays only when a regular is out. The shifts for the
    regulars who sit tonight are added back to it, and the baseline gives no player less than a
    minute.
    """
    game = asked.game
    half_life, offseason = asked.settings.half_life_games, asked.tuned("offseason_games")
    shifts: defaultdict[int, dict[int, float]] = defaultdict(dict)
    for value in asked.built["B4"]:
        regular = teammate_of(value.name)
        if regular is not None and value.player_id is not None and value.number is not None:
            shifts[value.player_id][regular] = value.number
    out = _absences(asked)
    for player in _tonight(asked):
        mine = shifts.get(player.player_id, {})
        entered = [line for line in player.lines if line.entered]
        restated = []
        for line in entered:
            gone = out.get((line.team_id, line.game_id), ()) if line.team_id == player.team_id else ()
            restated.append(line.minutes - math.fsum(mine.get(regular, 0.0) for regular in gone))
        weights = recency_weights(
            games_ago([line.season for line in entered], game.season, offseason), half_life
        )
        level = tally(restated, [1.0] * len(restated), weights)
        yield asked.value(
            "minutes",
            None if level.rate is None else round(level.rate, fits.DECIMALS),
            team_id=player.team_id,
            player_id=player.player_id,
            sample=None if level.rate is None else round(level.sample, fits.DECIMALS),
        )


@feature("B5", tuned=("offseason_games", "spreads"))
def positional_minutes_pool(asked: Asked) -> Iterator[Value]:
    """Positional minutes pool: the share of each team's minutes it usually plays at guard, at wing
    and at big.

    For each team and each position, ``<position>_share`` is the recency-weighted mean, over the
    team's games of this season and last before the latest Monday, of the share of the game's minutes
    that were that position's: each player's minutes counted by his position score (P3). Its sample
    is the weight of the games behind it. ``<position>_low`` and ``<position>_high`` are the usual
    range: the share less and plus the tuned number of spreads of it from game to game. Each is
    missing for a team with no such game.
    """
    game = asked.game
    half_life, offseason = asked.settings.half_life_games, asked.tuned("offseason_games")
    scores = positions(asked)
    for team_id in sorted({game.home_team_id, game.away_team_id}):
        seasons: list[int] = []
        shares: list[list[float]] = []
        for listed in _lists_of(asked, team_id).values():
            played = [(player, line) for player, line in listed.items() if line.entered]
            total = math.fsum(line.minutes for _, line in played)
            if total <= 0:
                continue
            seasons.append(played[0][1].season)
            shares.append(
                [
                    math.fsum(
                        line.minutes * scores.get(player, NO_POSITION).scores[place]
                        for player, line in played
                    )
                    / total
                    for place in range(len(POSITIONS))
                ]
            )
        weights = recency_weights(games_ago(seasons, game.season, offseason), half_life)
        for place, position in enumerate(POSITIONS):
            mine = [share[place] for share in shares]
            usual = tally(mine, [1.0] * len(mine), weights)
            apart = spread(mine, weights)
            wide = None if usual.rate is None else asked.tuned("spreads") * (apart or 0.0)
            for name, number in (
                ("share", usual.rate),
                ("low", None if usual.rate is None or wide is None else max(usual.rate - wide, 0.0)),
                ("high", None if usual.rate is None or wide is None else min(usual.rate + wide, 1.0)),
            ):
                yield asked.value(
                    f"{position}_{name}",
                    None if number is None else round(number, fits.DECIMALS),
                    team_id=team_id,
                    sample=round(usual.sample, fits.DECIMALS)
                    if name == "share" and number is not None
                    else None,
                )


@dataclass(frozen=True)
class _Nights:
    """One group of player-nights alike in what the workload share is fitted on: whether the players
    started, the band of their level, and whether the night was a second of a back-to-back and a third
    game in four nights. With them are how many there were, their minutes and their levels."""

    started: bool
    band: int
    second_night: bool
    third_in_four: bool
    games: int
    minutes: float
    levels: float


# The kinds of night: whether it is a second of a back-to-back, and whether a third game in four.
NIGHTS = ((False, False), (True, False), (False, True), (True, True))


def workload_band(level: float | None) -> int:
    """The band of a player's level, counted from 1 for the first of ``WORKLOAD_BANDS``, or 0 below it."""
    if level is None:
        return 0
    return sum(1 for start, _ in WORKLOAD_BANDS if start <= level)


def _fit_workload(asked: Asked) -> dict[tuple[bool, int, bool, bool], Estimate]:
    """The share of his level a player plays on each kind of night, by his role and the band of his
    level. His role is whether he started the last game he played before the night, as tonight's is:
    on a second night a rested starter's place is taken by a reserve, who plays far above his level.

    A share is the players' minutes over their levels on such nights, against the same over every
    night of their role and band. A player's level is an average over every kind of night, so the
    share is taken against that too, and every kind of night has one: on a heavy schedule a starter's
    is below 1 and a reserve's may be above it, and on the other nights a little the other way. It is
    pulled toward 1 by k player-nights. The counts are read once a week and shared by every setting.
    """
    k, season = fits.penalty_of(asked), asked.game.season

    def read() -> list[_Nights]:
        first, day = season - SEASONS + 1, refit_day(asked.cutoff)
        rows = asked.known.rows(
            queries.MINUTES_BY_SCHEDULE,
            [first, season, first, season, day, [start for start, _ in WORKLOAD_BANDS]],
        )
        return [
            _Nights(
                bool(started), int(band), bool(second), bool(third), int(games), seconds / 60, float(levels)
            )
            for started, band, second, third, games, seconds, levels in rows
        ]

    nights = asked.known.weekly(("minutes by schedule", season), read)
    found: dict[tuple[bool, int, bool, bool], Estimate] = {}
    for started in (True, False):
        for band in range(1, len(WORKLOAD_BANDS) + 1):
            alike = [one for one in nights if one.started == started and one.band == band]
            levels = math.fsum(one.levels for one in alike)
            usual = math.fsum(one.minutes for one in alike) / levels if levels > 0 else 0.0
            for second, third in NIGHTS:
                cell = [one for one in alike if one.second_night == second and one.third_in_four == third]
                games = sum(one.games for one in cell)
                cell_levels = math.fsum(one.levels for one in cell)
                counted = NOTHING
                if games > 0 and cell_levels > 0 and usual > 0:
                    share = math.fsum(one.minutes for one in cell) / cell_levels / usual
                    counted = Tally(games * share, games, games)
                shrunk = shrink(counted, 1.0, k)
                if shrunk is not None:
                    found[started, band, second, third] = Estimate(
                        round(shrunk.rate, fits.DECIMALS), round(shrunk.sample, fits.DECIMALS)
                    )
    return found


def _fit_margin(asked: Asked) -> dict[tuple[bool, int, int], Estimate]:
    """The share of his level a player plays in a game by how far apart it ends, by his role and the
    band of his level, as the workload's share is: the players' minutes over their levels in the
    games that ended in a band of margin, against the same over every game of their role and band.
    It is pulled toward 1 by k player-games."""
    k, season = fits.penalty_of(asked), asked.game.season

    def read() -> list[tuple[bool, int, int, int, float, float]]:
        first, day = season - SEASONS + 1, refit_day(asked.cutoff)
        levels, margins = [start for start, _ in WORKLOAD_BANDS], [start for start, _ in MARGIN_BANDS]
        rows = asked.known.rows(queries.MINUTES_BY_MARGIN, [first, season, day, levels, margins])
        return [
            (bool(started), int(band), int(ended), int(games), seconds / 60, float(levels))
            for started, band, ended, games, seconds, levels in rows
        ]

    cells = asked.known.weekly(("minutes by margin", season), read)
    found: dict[tuple[bool, int, int], Estimate] = {}
    for started in (True, False):
        for band in range(1, len(WORKLOAD_BANDS) + 1):
            alike = [cell for cell in cells if cell[0] == started and cell[1] == band]
            levels = math.fsum(cell[5] for cell in alike)
            usual = math.fsum(cell[4] for cell in alike) / levels if levels > 0 else 0.0
            for ended in range(len(MARGIN_BANDS) + 1):
                games = sum(cell[3] for cell in alike if cell[2] == ended)
                there = math.fsum(cell[5] for cell in alike if cell[2] == ended)
                counted = NOTHING
                if games > 0 and there > 0 and usual > 0:
                    share = math.fsum(cell[4] for cell in alike if cell[2] == ended) / there / usual
                    counted = Tally(games * share, games, games)
                shrunk = shrink(counted, 1.0, k)
                if shrunk is not None:
                    found[started, band, ended] = Estimate(
                        round(shrunk.rate, fits.DECIMALS), round(shrunk.sample, fits.DECIMALS)
                    )
    return found


@feature("B10", tuned=(WORKLOAD_MINUTES, MARGIN_MINUTES))
def recent_workload(asked: Asked) -> Iterator[Value]:
    """Recent workload: how heavy tonight's schedule is for each team, and how much each player on the
    two rosters has been playing.

    ``second_night`` is 1 for a team on the second night of a back-to-back, and ``third_in_four`` for
    a team playing its third game in four nights. ``minutes_3_days`` and ``minutes_7_days`` are a
    player's minutes in the games of the 3 and the 7 days before tonight, whichever team he played
    them for.

    ``minutes_share`` is for a player of at least 10 minutes a game this season: the share of his
    level that players of his role, by whether they started their last game, and of about his level
    have played on tonight's kind of night, against what they played over all nights. It is fitted
    across the league each Monday, and given only where the registry has ``workload_minutes`` in use.

    ``margin_share_<margin>`` is for the same players, where the registry has ``margin_minutes`` in
    use: the share of his level that players of his role and about his level have played in the
    games that ended that far apart, either way. A starter sits the end of a blowout and a reserve
    plays it. The baseline weighs the four by the chance that tonight's game ends in each.
    """
    game, day = asked.game, asked.game.game_date
    heavy: dict[int, tuple[bool, bool]] = {}
    for team_id, second, before in asked.known.rows(queries.TEAM_NIGHTS, [game.game_id]):
        third = int(before) >= THIRD_IN_FOUR
        heavy[team_id] = (bool(second), third)
        yield asked.value("second_night", float(bool(second)), team_id=team_id)
        yield asked.value("third_in_four", float(third), team_id=team_id)
    shares = fits.fitted_once(asked, _fit_workload) if asked.tuned(WORKLOAD_MINUTES) != 0 else {}
    by_margin: dict[tuple[bool, int, int], Estimate] = {}
    if asked.tuned(MARGIN_MINUTES) != 0:
        key = ("margin shares", game.season, tuning_of(asked.settings))
        by_margin = asked.known.weekly(key, lambda: _fit_margin(asked))
    for player in _tonight(asked):
        team_id, player_id = player.team_id, player.player_id
        for days in WORKLOAD_DAYS:
            since = day - timedelta(days=days)
            worked = math.fsum(
                line.minutes
                for line in player.lines
                if line.played_on is not None and since <= line.played_on < day
            )
            yield asked.value(f"minutes_{days}_days", worked, team_id=team_id, player_id=player_id)
        entered = [line for line in player.lines if line.entered]
        played = [line.minutes for line in entered if line.season == game.season]
        band = workload_band(math.fsum(played) / len(played) if played else None)
        second, third = heavy.get(team_id, (False, False))
        share = shares.get((entered[-1].started, band, second, third)) if band and entered else None
        if share is not None:
            yield asked.value(
                "minutes_share", share.rate, team_id=team_id, player_id=player_id, sample=share.sample
            )
        for ended, margin_name in enumerate(margin_names()):
            apart = by_margin.get((entered[-1].started, band, ended)) if band and entered else None
            if apart is not None:
                yield asked.value(
                    margin_share(margin_name),
                    apart.rate,
                    team_id=team_id,
                    player_id=player_id,
                    sample=apart.sample,
                )


# B12: manual minutes.

# The names of B12's two values, by the override type each is from.
MANUAL_MINUTES = {"minutes_cap": "cap", "minutes_target": "target"}
# The most minutes an override may give a player: a game's regulation length.
MOST_MINUTES = 48.0


@feature("B12")
def manual_minutes(asked: Asked) -> Iterator[Value]:
    """Manual minutes: the minutes overrides in force for each player on the two rosters, as the user
    entered them in ``model.overrides``.

    ``cap`` is the most minutes the player may play, and ``target`` the minutes he is to play. Each
    is of the override of its type that applies to tonight's game at the cutoff: entered by then,
    not withdrawn or expired, for this game or for every game until a time at or after the tip. One
    for this game outranks one for every game, and of two alike the later entry stands. A player
    may have one of each.
    """
    rows = asked.known.rows(queries.MINUTES_OVERRIDES, [asked.game.game_id, MOST_MINUTES])
    for team_id, player_id, override_type, value in rows:
        yield asked.value(MANUAL_MINUTES[override_type], value, team_id=team_id, player_id=player_id)
