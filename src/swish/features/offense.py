"""Group C of the catalog at stage 2: what a player does with a chance. So far C1, usage; C2, shot
mix; C3, accuracy by zone; C5, shooting fouls drawn; C7, free-throw accuracy; and C8, turnovers.

The design is in the Features tab, under "C. Offense" and "How every feature is built", and in the
Possession model tab, under "The draws". The choices it left open are in
docs/decisions/2026-12-11-player-offense-rates.md.

A chance is one attempt to score. The possession model plays it as a chain of draws, and each
feature here is the player's own rate for one of them:

- **Who ends it** starts from usage (C1): a player's strength at ending his team's chances.
- **Whether it is a turnover** starts from his turnovers for each chance he ends (C8).
- **Where the shot is from** starts from his shot mix (C2).
- **Whether it draws a shooting foul** starts from the fouls he draws for each try (C5).
- **Whether it goes in** starts from his accuracy in that zone (C3), or through a foul from the
  share of his fouled tries that go in (C5).
- **Whether each free throw goes in** starts from his free-throw accuracy (C7).

**What is counted.** A chance is ended by a field goal attempt, a trip to the line from a shooting
foul, or a turnover. Heaves are left out, and so is garbage time by the design's rule. The preseason
is left out and the playoffs are counted with the regular season.

**A try** is a field goal attempt or a fouled miss. The box score counts no attempt for a shot
that drew a foul and missed, and the simulator draws the foul after the shot is on its way, so the
fouls a player draws are counted for each try.

**C2, C3, C5, C7 and C8 are tallies** of the chances a player ended, game by game, pulled toward a
prior with ``swish.features.arithmetic``. C7 is of his free throws by the box score, which has the
ones a chance doesn't: those in the penalty and after a technical. The league's rates are as of the
latest Monday.

**C1 is fitted**, each Monday, across the league. A player's share of his team's chances depends on
who else is on the floor: a reserve ends more of them beside other reserves than beside the
starters. So usage is a strength, and the chance that a player ends a chance is his strength over
the sum of the five strengths on the floor. The fit finds the strengths at which every player ended
as many chances as that says he would, over all the fives he played in. ``fit_strengths`` has how.
"""

import math
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

import numpy as np

from swish.features import fits, queries
from swish.features.arithmetic import (
    GARBAGE_TIME_MARGIN,
    GARBAGE_TIME_SECONDS_LEFT,
    NOTHING,
    REGULATION_SECONDS,
    Estimate,
    Tally,
    games_ago,
    layered,
    recency_weights,
    shrink,
    tally,
)
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.player_profile import POSITIONS, listed_scores, positions, role_shares
from swish.features.tables import Given, Table

# The five shot zones, in the order the statements give their counts.
ZONES = queries.SHOT_ZONES
# The zones whose shots are worth two, and those worth three. A player's accuracy in one zone says
# most about the others of its kind.
TWOS = ("restricted_area", "paint", "midrange")
THREES = ("corner_three", "above_break_three")
# The zone at the rim, where a try draws a shooting foul most often.
RIM = queries.RIM
# The two kinds of turnover a chance holds: with a steal, and without one.
LIVE, DEAD = "live", "dead"
TURNOVERS = (LIVE, DEAD)
# How many players a team has on the floor, and the strength of each of five alike: the share of
# his team's chances an average player ends beside four average players.
ON_THE_FLOOR = 5
EVEN = 1 / ON_THE_FLOOR
# Shot mix, turnovers and usage read this season's games and last season's. Accuracy changes
# slowly and reads one more.
SEASONS = 2
ACCURACY_SEASONS = 3
# The number in an entry that last season's rate is pulled toward the league's by.
PRIOR_K = "prior_k"
# The number in an entry for whether a player's oldest layer is pulled toward what the players of
# his roles do (P4) in place of the league's: 1 for yes, 0 for no, as C12 has it.
ROLE_PRIOR = "role_prior"
# A position score is counted in this many parts, so that a role's counts are whole numbers.
_SCORE_UNITS = 1_000_000
# The number in C2's entry a player's mix in transition is pulled toward his mix in the half court
# by, in attempts.
TRANSITION_K = "transition_k"
# The numbers in C3's entry: how many of a player's own games an offseason counts as, whether his
# accuracy in the other zones of a zone's kind moves the prior (1 for yes, 0 for no), and the
# number of makes expected at the league's rates that pulls what the other zones say toward nothing.
OFFSEASON_GAMES = "offseason_games"
NEARBY = "nearby"
NEARBY_K = "nearby_k"
# The values a shot has, in the order the statements give their counts, and each in a value's name.
VALUES = queries.SHOT_VALUES
_WORDS = {2: "two", 3: "three"}
# The numbers in C5's entry: what a player's fouls drawn on threes are pulled toward their prior
# by, in tries, and what the share of his fouled twos that go in is pulled toward the league's by,
# in fouled tries.
THREE_K = "three_k"
AND_ONE_K = "and_one_k"
# The league's fouls at the rim are set against its fouls on other twos only with this many fouled
# misses the feed gave a zone. Under it there is no ratio, and a foul is as likely on any two.
LABELLED_MISSES = 200
# A prior of a chance is held this far from none and from sure.
_LEAST_PRIOR = 1e-6
# A fit of strengths stops when no strength moved by this much, or after this many rounds.
_SETTLED = 1e-12
_MOST_ROUNDS = 1000


def share_of(zone: str) -> str:
    """The name of the value that gives the share of a player's attempts from one zone in the half
    court."""
    return f"{zone}_share"


def transition_share_of(zone: str) -> str:
    """The name of the value that gives the share of his attempts from one zone in transition."""
    return f"{zone}_share_in_transition"


def accuracy_of(zone: str) -> str:
    """The name of the value that gives a player's accuracy from one zone."""
    return f"{zone}_accuracy"


def turnover_rate_of(kind: str) -> str:
    """The name of the value that gives a player's turnovers of one kind for each chance he ends."""
    return f"{kind}_turnover_rate"


def foul_rate_of(value: int) -> str:
    """The name of the value that gives the shooting fouls a player draws for each try worth
    ``value``."""
    return f"{_WORDS[value]}_foul_rate"


def and_one_share_of(value: int) -> str:
    """The name of the value that gives the share of fouled tries worth ``value`` that go in."""
    return f"{_WORDS[value]}_and_one_share"


def k_of(zone: str) -> str:
    """The name of the number in C3's entry that accuracy from one zone is pulled toward its prior
    by, in attempts."""
    return f"{zone}_k"


@dataclass(frozen=True)
class _Night:
    """What a player did with the chances he ended in one game he played. ``attempts`` has for each
    zone his field goal attempts in the half court and in transition, and ``clean`` his attempts
    that drew no foul and how many went in. ``fouls`` has, for twos and then for threes, his tries,
    the tries that drew a shooting foul and the fouled tries that went in. ``at_rim`` is his made
    shots at the rim that drew a foul, and his fouled misses the feed put at the rim and in the
    other two-point zones. ``free_throws`` is the free throws he made and took by the box score."""

    season: int
    ended: int
    live: int
    dead: int
    attempts: tuple[tuple[int, int], ...]
    clean: tuple[tuple[int, int], ...]
    fouls: tuple[tuple[int, int, int], ...]
    at_rim: tuple[int, int, int]
    free_throws: tuple[int, int] = (0, 0)

    def turnovers(self, kind: str) -> int:
        return self.live if kind == LIVE else self.dead


def _night(season: int, counts: Sequence[int | None], free_throws: tuple[int, int] = (0, 0)) -> _Night:
    """One game's counts, in the order ``queries.CHANCE_COUNTS_OF_ROSTERS`` gives them. A game with
    no counts is one in which he ended no chance."""
    ended, live, dead, *rest = (int(count or 0) for count in counts)
    many = len(ZONES)
    zones, fouls = rest[: 4 * many], rest[4 * many :]
    rim, missed_at_rim, missed_elsewhere = fouls[3 * len(VALUES) :]
    return _Night(
        season,
        ended,
        live,
        dead,
        tuple((zones[2 * place], zones[2 * place + 1]) for place in range(many)),
        tuple((zones[2 * (many + place)], zones[2 * (many + place) + 1]) for place in range(many)),
        tuple((fouls[3 * place], fouls[3 * place + 1], fouls[3 * place + 2]) for place in range(len(VALUES))),
        (rim, missed_at_rim, missed_elsewhere),
        free_throws,
    )


def garbage_time_rule() -> tuple[int, int]:
    """The two numbers of the garbage-time rule a statement takes: the margin, and the seconds into
    the game after which it holds."""
    return GARBAGE_TIME_MARGIN, REGULATION_SECONDS - GARBAGE_TIME_SECONDS_LEFT


def _nights_of_the_day(asked: Asked) -> dict[str, dict[tuple[int, int], list[_Night]]]:
    """Every rostered player of each game of tonight's date with the games he played, oldest first,
    by game and then by team and player. One statement answers for every game of the date and for
    each of the features that read it."""
    day = asked.game.game_date

    def read() -> dict[str, dict[tuple[int, int], list[_Night]]]:
        tonight = [game_id for (game_id,) in asked.known.rows(queries.GAMES_ON, [day])]
        found: defaultdict[str, dict[tuple[int, int], list[_Night]]] = defaultdict(dict)
        for game_id, team_id, player_id, season, made, taken, *counts in asked.known.rows(
            queries.CHANCE_COUNTS_OF_ROSTERS, [tonight, *garbage_time_rule()]
        ):
            mine = found[game_id].setdefault((team_id, player_id), [])
            if season is not None:
                mine.append(_night(season, counts, (int(made or 0), int(taken or 0))))
        return dict(found)

    return asked.known.once(("chance counts of rosters", day), read)


@dataclass(frozen=True)
class _League:
    """What the league did with its chances over some seasons, as of a Monday: the turnovers
    charged to a team, and the players' counts as one ``_Night``."""

    team_turnovers: int
    players: _Night


def _league(asked: Asked, seasons: int) -> _League | None:
    """The league's counts over this season and the ``seasons - 1`` before it, as of the latest
    Monday. None before any chance."""
    season = asked.game.season

    def read() -> _League | None:
        ((team_turnovers, *counts),) = asked.known.rows(
            queries.LEAGUE_CHANCE_TOTALS,
            [season - seasons + 1, season, refit_day(asked.cutoff), *garbage_time_rule()],
        )
        players = _night(season, counts)
        return _League(int(team_turnovers or 0), players) if players.ended else None

    return asked.known.weekly(("league chance totals", season, seasons), read)


def role_totals(asked: Asked, rows: Sequence[Sequence[int | None]], width: int) -> list[list[int]]:
    """Some counts of the league's players, added up for each role: a row of ``width`` counts for
    the guards, the wings and the bigs, in the order of ``POSITIONS``. Each of ``rows`` is a
    player and his counts, and they count toward a role by his position score for it (P3), in
    millionths, so a role's counts are whole numbers that only make sense over each other. A
    player with no scores is left out."""
    scores = positions(asked)
    totals = [[0] * width for _ in POSITIONS]
    for player_id, *counts in rows:
        mine = None if player_id is None else scores.get(int(player_id))
        if mine is None:
            continue
        for role, score in enumerate(mine.scores):
            units = round(score * _SCORE_UNITS)
            for place, count in enumerate(counts):
                totals[role][place] += units * int(count or 0)
    return totals


def _roles(asked: Asked, seasons: int) -> tuple[_Night, ...] | None:
    """What the league's players of each role did with the chances they ended, over the seasons
    ``_league`` reads and as of the same Monday: one ``_Night`` for each role, from
    ``role_totals``. None before each role has ended a chance."""
    season = asked.game.season

    def read() -> tuple[_Night, ...] | None:
        rows = asked.known.rows(
            queries.CHANCE_TOTALS_BY_PLAYER,
            [season - seasons + 1, season, refit_day(asked.cutoff), *garbage_time_rule()],
        )
        roles = tuple(_night(season, counts) for counts in role_totals(asked, rows, queries.CHANCE_COUNTS))
        return roles if all(role.ended for role in roles) else None

    return asked.known.weekly(("role chance totals", season, seasons), read)


def _role_shares(asked: Asked) -> dict[int, tuple[float, ...]]:
    """How far each player on tonight's rosters belongs to each role, as P4 has it: his position
    scores where he has played, his listed position where he hasn't, and some of each with few
    minutes. A player with neither isn't in it."""

    def read() -> dict[int, tuple[float, ...]]:
        scores = positions(asked)
        found = {}
        for _, player_id, position in asked.known.rows(
            queries.LISTED_POSITIONS_OF_ROSTERS, [asked.game.game_id]
        ):
            shares = role_shares(scores.get(player_id), listed_scores(position))
            if shares is not None:
                found[int(player_id)] = shares
        return found

    return asked.known.once(("role shares", asked.game.game_id), read)


def first_prior(
    asked: Asked, player_id: int, league: float | None, by_role: Sequence[float | None] | None
) -> float | None:
    """What the oldest layer of one player's rate is pulled toward: the league's rate, or with
    the entry's ``role_prior`` on, what the players of his roles do, each role's rate counted by
    how far he belongs to it. It is the league's where the switch is off, where the roles have no
    rate, and for a player with no role."""
    if league is None or by_role is None or asked.tuned(ROLE_PRIOR) == 0:
        return league
    shares = _role_shares(asked).get(player_id)
    rates = [rate for rate in by_role if rate is not None]
    if shares is None or len(rates) < len(by_role):
        return league
    return math.fsum(share * rate for share, rate in zip(shares, rates, strict=True))


def given_rate(asked: Asked, name: str, estimate: Estimate | None, team_id: int, player_id: int) -> Value:
    """One player's rate as a value, with the sample behind it. Missing where there is none."""
    return asked.value(
        name,
        None if estimate is None else round(estimate.rate, fits.DECIMALS),
        team_id=team_id,
        player_id=player_id,
        sample=None if estimate is None else round(estimate.sample, fits.DECIMALS),
    )


def over(count: float, of: float) -> float | None:
    return count / of if of > 0 else None


# C8: turnovers.


@feature("C8", tuned=(PRIOR_K, ROLE_PRIOR))
def turnovers(asked: Asked) -> Iterator[Value]:
    """Turnovers for each chance ended (C8): how often the chance a player ends is a turnover, with
    a steal and without one.

    ``live_turnover_rate`` and ``dead_turnover_rate`` are given for every player on either roster:
    his turnovers of the kind over the chances he ended in this season's games, the newest counting
    most, pulled toward his rate last season by k chances. Last season's is pulled toward the
    league's by ``prior_k``. The sample is the chances behind the rate, the priors' among them.

    The game has ``league_live_turnover_rate`` and ``league_dead_turnover_rate``, the league's over
    this season and last as of the latest Monday. Every value is missing before the league has
    ended a chance.

    With ``role_prior`` on, last season's rate is pulled toward what the players of his roles do
    in place of the league's: ``first_prior``.
    """
    season, half_life = asked.game.season, asked.settings.half_life_games
    prior_k, k = asked.tuned(PRIOR_K), fits.penalty_of(asked)
    league = _league(asked, SEASONS)
    roles = _roles(asked, SEASONS) if asked.tuned(ROLE_PRIOR) != 0 else None
    firsts: dict[str, float | None] = {
        kind: None if league is None else over(league.players.turnovers(kind), league.players.ended)
        for kind in TURNOVERS
    }
    for kind in TURNOVERS:
        first = firsts[kind]
        yield asked.value(
            f"league_{turnover_rate_of(kind)}", None if first is None else round(first, fits.DECIMALS)
        )
    players = _nights_of_the_day(asked).get(asked.game.game_id, {})
    for (team_id, player_id), nights in sorted(players.items()):
        before = [night for night in nights if night.season == season - 1]
        now = [night for night in nights if night.season == season]
        weights = recency_weights(games_ago([night.season for night in now], season), half_life)
        for kind in TURNOVERS:
            last = tally([night.turnovers(kind) for night in before], [night.ended for night in before])
            this = tally([night.turnovers(kind) for night in now], [night.ended for night in now], weights)
            by_role = None if roles is None else [over(role.turnovers(kind), role.ended) for role in roles]
            first = first_prior(asked, player_id, firsts[kind], by_role)
            rate = layered(first, [(last, prior_k), (this, k)])
            yield given_rate(asked, turnover_rate_of(kind), rate, team_id, player_id)


# C2: shot mix.


@dataclass(frozen=True)
class ShotMix(Table):
    """C2's table: the league's shot mix over this season and last, as of a Monday. ``half_court``
    and ``transition`` each give the share of the league's attempts from each zone, by the zone,
    and ``attempts`` how many attempts of each kind they were counted on."""

    half_court: dict[str, float]
    transition: dict[str, float]
    attempts: tuple[int, int]


def _league_mix(league: _League) -> ShotMix | None:
    """The league's mix. None before it has an attempt of each kind."""
    slow, fast = (sum(zone[kind] for zone in league.players.attempts) for kind in (0, 1))
    if not slow or not fast:
        return None
    return ShotMix(
        {
            zone: round(made[0] / slow, fits.DECIMALS)
            for zone, made in zip(ZONES, league.players.attempts, strict=True)
        },
        {
            zone: round(made[1] / fast, fits.DECIMALS)
            for zone, made in zip(ZONES, league.players.attempts, strict=True)
        },
        (slow, fast),
    )


def moved_to_transition(half_court: Sequence[float], league: ShotMix) -> list[float]:
    """A mix of the half court as it would be in transition, if it moved as the league's does: each
    zone's share times the league's share of it in transition over the league's in the half court,
    and the five made to add up to 1 again. A zone the league never shoots from in the half court
    keeps its share."""
    moved = [
        share * (league.transition[zone] / league.half_court[zone] if league.half_court[zone] > 0 else 1.0)
        for zone, share in zip(ZONES, half_court, strict=True)
    ]
    total = sum(moved)
    return [share / total for share in moved] if total > 0 else list(half_court)


@feature("C2", tuned=(PRIOR_K, TRANSITION_K, ROLE_PRIOR))
def shot_mix(asked: Asked) -> Iterator[Value | Given]:
    """Shot mix (C2): the share of a player's field goal attempts from each zone, in the half court
    and in transition.

    For every player on either roster and each zone, ``<zone>_share`` is his attempts from it over
    his attempts in the half court in this season's games, the newest counting most, pulled toward
    his mix last season by k attempts. Last season's is pulled toward the league's by ``prior_k``.
    Every zone is pulled by the same k, so the five shares add up to 1.

    ``<zone>_share_in_transition`` is the same over his attempts in transition in both seasons'
    games, the newest counting most, pulled by ``transition_k`` attempts toward his mix of the half
    court moved as the league's mix moves in transition. A player with few attempts in transition
    is then given more shots at the rim there, as the league takes, and not his mix of the half
    court as it is.

    The league's two mixes are the table ``ShotMix``. Everything is missing before the league has
    an attempt of each kind.

    With ``role_prior`` on, last season's mix in the half court is pulled toward the mix of the
    players of his roles in place of the league's: ``first_prior``. A guard with nothing behind
    him then starts from the guards' mix and a big from the bigs'.
    """
    season, half_life = asked.game.season, asked.settings.half_life_games
    prior_k, transition_k, k = asked.tuned(PRIOR_K), asked.tuned(TRANSITION_K), fits.penalty_of(asked)
    totals = _league(asked, SEASONS)
    league = None if totals is None else _league_mix(totals)
    roles = _roles(asked, SEASONS) if asked.tuned(ROLE_PRIOR) != 0 else None
    mixes = None if roles is None else [_league_mix(_League(0, role)) for role in roles]
    if league is not None:
        yield asked.table(league)
    players = _nights_of_the_day(asked).get(asked.game.game_id, {})
    for (team_id, player_id), nights in sorted(players.items()):
        nights = [night for night in nights if night.season > season - SEASONS]
        before = [night for night in nights if night.season < season]
        now = [night for night in nights if night.season == season]
        weights = recency_weights(games_ago([night.season for night in now], season), half_life)
        both = recency_weights(games_ago([night.season for night in nights], season), half_life)

        def taken(some: Sequence[_Night], kind: int) -> list[int]:
            return [sum(zone[kind] for zone in night.attempts) for night in some]

        slow: list[Estimate | None] = []
        for place, zone in enumerate(ZONES):
            last = tally([night.attempts[place][0] for night in before], taken(before, 0))
            this = tally([night.attempts[place][0] for night in now], taken(now, 0), weights)
            by_role = (
                None if mixes is None else [None if mix is None else mix.half_court[zone] for mix in mixes]
            )
            first = first_prior(
                asked, player_id, None if league is None else league.half_court[zone], by_role
            )
            slow.append(layered(first, [(last, prior_k), (this, k)]))
            yield given_rate(asked, share_of(zone), slow[-1], team_id, player_id)
        priors: list[float] | list[None] = [None] * len(ZONES)
        if league is not None and all(share is not None for share in slow):
            priors = moved_to_transition([share.rate for share in slow if share is not None], league)
        for place, zone in enumerate(ZONES):
            fast = tally([night.attempts[place][1] for night in nights], taken(nights, 1), both)
            rate = shrink(fast, priors[place], transition_k) if priors[place] is not None else None
            yield given_rate(asked, transition_share_of(zone), rate, team_id, player_id)


# C3: accuracy by zone.


@dataclass(frozen=True)
class ZoneAccuracy(Table):
    """C3's table: the league's accuracy from each zone on the attempts that drew no foul, over
    this season and the two before, as of a Monday. ``by_zone`` is the share that went in, by the
    zone, and ``attempts`` how many attempts each was counted on, in the order of ``ZONES``. A zone
    with no attempt isn't in ``by_zone``."""

    by_zone: dict[str, float]
    attempts: tuple[int, ...]


def _league_accuracy(league: _League) -> ZoneAccuracy:
    return ZoneAccuracy(
        {
            zone: round(made / tried, fits.DECIMALS)
            for zone, (tried, made) in zip(ZONES, league.players.clean, strict=True)
            if tried
        },
        tuple(tried for tried, _ in league.players.clean),
    )


def beside_league(made: Sequence[float], expected: Sequence[float], k: float) -> float:
    """What a player makes as a multiple of what the league would make of his attempts: his makes
    over the makes expected of them at the league's rates, with ``k`` makes at the league's rate
    added to both, so that a player with few attempts is close to 1."""
    return (sum(made) + k) / (sum(expected) + k)


@feature("C3", tuned=(*(k_of(zone) for zone in ZONES), OFFSEASON_GAMES, NEARBY, NEARBY_K))
def accuracy(asked: Asked) -> Iterator[Value | Given]:
    """Accuracy by zone (C3): how often a player's attempt from each zone goes in, on the attempts
    that drew no foul.

    For every player on either roster and each zone, ``<zone>_accuracy`` is his makes over his
    attempts from it in the games he played of this season and the two before, the newest counting
    most and each offseason since counted as ``offseason_games`` more games, pulled toward a prior
    by the zone's own k, ``restricted_area_k`` and so on, in attempts. The sample is the attempts
    behind it, the prior's among them.

    The prior is the league's accuracy from the zone. Where the registry has ``nearby`` in use it
    is first multiplied by what the player makes from the other zones of its kind, the twos or the
    threes, as a multiple of what the league would make of those attempts, with ``nearby_k`` makes
    at the league's rates added. A player who shoots well from above the break is then expected to
    shoot well from the corner before he has taken a shot there.

    A made shot that drew a foul is left out with the fouled misses, so the rate is of an attempt
    left alone. The league's rates are the table ``ZoneAccuracy``. A value is missing where the
    league has no attempt from the zone.
    """
    season, half_life = asked.game.season, asked.settings.half_life_games
    ks = [asked.tuned(k_of(zone)) for zone in ZONES]
    nearby, nearby_k = asked.tuned(NEARBY) != 0, asked.tuned(NEARBY_K)
    totals = _league(asked, ACCURACY_SEASONS)
    league = None if totals is None else _league_accuracy(totals)
    if league is not None and league.by_zone:
        yield asked.table(league)
    rates = {} if league is None else league.by_zone
    players = _nights_of_the_day(asked).get(asked.game.game_id, {})
    for (team_id, player_id), nights in sorted(players.items()):
        ages = games_ago([night.season for night in nights], season, asked.tuned(OFFSEASON_GAMES))
        weights = recency_weights(ages, half_life)
        counted = [
            tally(
                [night.clean[place][1] for night in nights],
                [night.clean[place][0] for night in nights],
                weights,
            )
            for place in range(len(ZONES))
        ]
        for place, zone in enumerate(ZONES):
            prior = rates.get(zone)
            if prior is not None and nearby:
                others = [
                    at
                    for at, other in enumerate(ZONES)
                    if other != zone and other in rates and (other in TWOS) == (zone in TWOS)
                ]
                multiple = beside_league(
                    [counted[at].successes for at in others],
                    [counted[at].opportunities * rates[ZONES[at]] for at in others],
                    nearby_k,
                )
                prior = min(max(prior * multiple, _LEAST_PRIOR), 1 - _LEAST_PRIOR)
            rate = shrink(counted[place], prior, ks[place]) if prior is not None else None
            yield given_rate(asked, accuracy_of(zone), rate, team_id, player_id)


# C5: shooting fouls drawn.


def rim_foul_ratio(league: _Night) -> float | None:
    """How many times likelier a try at the rim is to draw a shooting foul than another two-point
    try, across the league.

    A made shot that drew a foul has its zone. A fouled miss has the zone the feed gave it, which
    it does in some seasons and not in others, so the fouled misses with no zone are shared
    between the rim and the rest as those with one are. None with fewer than ``LABELLED_MISSES``
    of those, or where either rate would be nothing.
    """
    _, fouled, made = league.fouls[VALUES.index(2)]
    made_at_rim, missed_at_rim, missed_elsewhere = league.at_rim
    labelled = missed_at_rim + missed_elsewhere
    if labelled < LABELLED_MISSES:
        return None
    each = (fouled - made) / labelled
    rates = []
    for zones, made_here, missed_here in (
        ((RIM,), made_at_rim, missed_at_rim * each),
        (queries.OTHER_TWOS, made - made_at_rim, missed_elsewhere * each),
    ):
        attempts = sum(sum(league.attempts[ZONES.index(zone)]) for zone in zones)
        if attempts + missed_here <= 0 or made_here + missed_here <= 0:
            return None
        rates.append((made_here + missed_here) / (attempts + missed_here))
    return rates[0] / rates[1]


@feature("C5", tuned=(PRIOR_K, THREE_K, AND_ONE_K, ROLE_PRIOR))
def shooting_fouls(asked: Asked) -> Iterator[Value]:
    """Shooting fouls drawn (C5): how often a player's try draws a shooting foul, for twos and for
    threes, and how often his fouled two goes in.

    A try is a field goal attempt or a fouled miss. For every player on either roster,
    ``two_foul_rate`` and ``three_foul_rate`` are the tries of that value that drew a shooting foul
    over his tries of it in this season's games, the newest counting most, pulled toward his rate
    last season. Last season's is pulled toward the league's. Twos are pulled by k tries and by
    ``prior_k``, and threes by ``three_k`` for both, as a foul on a three is rare and a player's
    own rate takes far longer to show. The sample is the tries behind the rate, the priors' among
    them.

    ``two_and_one_share`` is the share of his fouled twos that went in, over both seasons' games,
    the newest counting most, pulled toward the league's by ``and_one_k`` fouled tries.

    The game has the league's rates over this season and last as of the latest Monday:
    ``league_two_foul_rate``, ``league_three_foul_rate``, ``league_two_and_one_share`` and
    ``league_three_and_one_share``, which is every player's for a fouled three. It also has
    ``league_rim_foul_ratio``: how many times likelier a try at the rim is to draw a foul than
    another two, which the possession model splits each player's rate on twos by. It is missing
    where the feed gave too few fouled misses a zone to say.

    With ``role_prior`` on, last season's foul rates are pulled toward what the players of his
    roles draw in place of the league's: ``first_prior``.
    """
    season, half_life = asked.game.season, asked.settings.half_life_games
    prior_k, three_k, and_one_k = asked.tuned(PRIOR_K), asked.tuned(THREE_K), asked.tuned(AND_ONE_K)
    ks = {2: (prior_k, fits.penalty_of(asked)), 3: (three_k, three_k)}
    league = _league(asked, SEASONS)
    drawn: dict[int, float | None] = {}
    through: dict[int, float | None] = {}
    for place, value in enumerate(VALUES):
        tried, fouled, made = (0, 0, 0) if league is None else league.players.fouls[place]
        drawn[value], through[value] = over(fouled, tried), over(made, fouled)
    ratio = None if league is None else rim_foul_ratio(league.players)
    roles = _roles(asked, SEASONS) if asked.tuned(ROLE_PRIOR) != 0 else None
    for name, number in (
        *((f"league_{foul_rate_of(value)}", drawn[value]) for value in VALUES),
        *((f"league_{and_one_share_of(value)}", through[value]) for value in VALUES),
        ("league_rim_foul_ratio", ratio),
    ):
        yield asked.value(name, None if number is None else round(number, fits.DECIMALS))
    players = _nights_of_the_day(asked).get(asked.game.game_id, {})
    for (team_id, player_id), nights in sorted(players.items()):
        nights = [night for night in nights if night.season > season - SEASONS]
        before = [night for night in nights if night.season < season]
        now = [night for night in nights if night.season == season]
        weights = recency_weights(games_ago([night.season for night in now], season), half_life)
        both = recency_weights(games_ago([night.season for night in nights], season), half_life)
        for place, value in enumerate(VALUES):
            last = tally(
                [night.fouls[place][1] for night in before], [night.fouls[place][0] for night in before]
            )
            this = tally(
                [night.fouls[place][1] for night in now], [night.fouls[place][0] for night in now], weights
            )
            by_role = (
                None
                if roles is None
                else [over(role.fouls[place][1], role.fouls[place][0]) for role in roles]
            )
            first = first_prior(asked, player_id, drawn[value], by_role)
            rate = layered(first, [(last, ks[value][0]), (this, ks[value][1])])
            yield given_rate(asked, foul_rate_of(value), rate, team_id, player_id)
        at = VALUES.index(2)
        went_in = tally(
            [night.fouls[at][2] for night in nights], [night.fouls[at][1] for night in nights], both
        )
        share = shrink(went_in, through[2], and_one_k) if through[2] is not None else None
        yield given_rate(asked, and_one_share_of(2), share, team_id, player_id)


# C7: free-throw accuracy.


def _league_free_throws(asked: Asked) -> float | None:
    """The share of its free throws the league made over this season and the two before, by the
    box scores, as of the latest Monday. None before it has taken one."""
    season = asked.game.season

    def read() -> float | None:
        ((made, taken),) = asked.known.rows(
            queries.LEAGUE_FREE_THROWS, [season - ACCURACY_SEASONS + 1, season, refit_day(asked.cutoff)]
        )
        return over(int(made or 0), int(taken or 0))

    return asked.known.weekly(("league free throws", season), read)


@feature("C7", tuned=(OFFSEASON_GAMES,))
def free_throws(asked: Asked) -> Iterator[Value]:
    """Free-throw accuracy (C7): how often a player's free throw goes in.

    For every player on either roster, ``free_throw_accuracy`` is the free throws he made over
    those he took, by the box score, in the games he played of this season and the two before, the
    newest counting most and each offseason since counted as ``offseason_games`` more games, pulled
    toward the league's by k free throws. The sample is the free throws behind it, the prior's
    among them.

    The box score has every free throw: those of a shooting foul, of a foul in the penalty and of
    a technical. The game has ``league_free_throw_accuracy``, the league's over the same seasons as
    of the latest Monday. Both are missing before the league has taken a free throw.
    """
    season, half_life, k = asked.game.season, asked.settings.half_life_games, fits.penalty_of(asked)
    league = _league_free_throws(asked)
    yield asked.value("league_free_throw_accuracy", None if league is None else round(league, fits.DECIMALS))
    players = _nights_of_the_day(asked).get(asked.game.game_id, {})
    for (team_id, player_id), nights in sorted(players.items()):
        ages = games_ago([night.season for night in nights], season, asked.tuned(OFFSEASON_GAMES))
        made = tally(
            [night.free_throws[0] for night in nights],
            [night.free_throws[1] for night in nights],
            recency_weights(ages, half_life),
        )
        rate = shrink(made, league, k) if league is not None else None
        yield given_rate(asked, "free_throw_accuracy", rate, team_id, player_id)


# C1: usage.


@dataclass(frozen=True)
class Strengths:
    """What one fit of strengths gives, for each player in it by his place: his strength, the
    tally behind it, and the average sum of the five strengths of the fives he was counted in."""

    strength: np.ndarray
    counted: list[Tally]
    usual_sum: np.ndarray


def fit_strengths(
    fives: np.ndarray,
    ended: np.ndarray,
    weights: np.ndarray,
    prior: np.ndarray,
    k: float,
    settled: float = _SETTLED,
) -> Strengths:
    """The strength of each player at ending his team's chances.

    ``fives`` has a row for each five in each game, with the place of each of its players, and
    ``ended`` the chances each of them ended in it. ``weights`` has what that row counts for in
    each player's own rate: a player's games are weighted by how many of his own games have come
    since, so one row can count for more with one of its five than with another. ``prior`` is each
    player's strength before any of this, and ``k`` the number of chances on the floor, beside four
    average players, that weigh as much as it.

    The chance that a player ends a chance is his strength over the sum of the five on the floor.
    Had every five the same sum, his strength would be a plain rate: the chances he ended, over the
    chances he was on the floor for, pulled toward the prior by k. With fives of different sums,
    each chance he was on the floor for counts as one over its five's sum: a chance beside four
    players of low usage is an easy one to end, and counts for more against him. So his strength is

        (the chances he ended + k x prior) / (the sum of chances over their fives' sums + k)

    which is ``swish.features.arithmetic.shrink`` with that sum as his opportunities. Every
    strength depends on the others through the sums, so the rule is applied to all of them, round
    after round, until none moves. Each round is the step of the standard method for such a model
    (Hunter, 2004, "MM algorithms for generalized Bradley-Terry models"), which never makes the fit
    worse where the weights are all alike.

    A strength of ``EVEN`` is the share an average player ends beside four average players. The
    rounds stop once no strength moves by ``settled``.
    """
    players = len(prior)
    chances = ended.sum(axis=1)
    mine = np.bincount(fives.ravel(), (weights * ended).ravel(), players)
    strength = prior.astype(np.float64).copy()
    for _ in range(_MOST_ROUNDS):
        sums = strength[fives].sum(axis=1)
        faced = np.bincount(fives.ravel(), (weights * (chances / sums)[:, None]).ravel(), players)
        moved = (mine + k * prior) / (faced + k)
        still = float(np.abs(moved - strength).max(initial=0.0)) < settled
        strength = moved
        if still:
            break
    sums = strength[fives].sum(axis=1)
    each = (chances / sums)[:, None]
    faced = np.bincount(fives.ravel(), (weights * each).ravel(), players)
    squares = np.bincount(fives.ravel(), (weights * weights * each).ravel(), players)
    counted = [
        Tally(float(made), float(opportunities), float(square))
        for made, opportunities, square in zip(mine, faced, squares, strict=True)
    ]
    on_floor = np.bincount(fives.ravel(), (weights * chances[:, None]).ravel(), players)
    summed = np.bincount(fives.ravel(), (weights * (chances * sums)[:, None]).ravel(), players)
    everyone = float((chances * sums).sum() / chances.sum()) if chances.sum() > 0 else 1.0
    usual = (summed + k * everyone) / (on_floor + k)
    return Strengths(strength, counted, usual)


@dataclass(frozen=True)
class Usage:
    """What a fit of usage gives, as of a Monday: each player's strength with the sample behind
    it, and the usual sum of the fives he played in. ``fives`` is how many rows the fit read, a
    five in a game being one. A player in none of them isn't here."""

    strength: dict[int, Estimate]
    usual_sum: dict[int, float]
    fives: int


_NO_USAGE = Usage({}, {}, 0)


def _ages(player: np.ndarray, game: np.ndarray) -> np.ndarray:
    """For each row, how many of its player's own later games are among the rows. ``player`` and
    ``game`` are each row's player and game by their places, the games' in the order they were
    played."""
    games = int(game.max()) + 1 if len(game) else 1
    # Each player's games once, sorted by the player and then by the game.
    pairs, where = np.unique(player.astype(np.int64) * games + game, return_inverse=True)
    of = pairs // games
    last = np.searchsorted(of, of, side="right") - 1
    return (last - np.arange(len(pairs)))[where].astype(np.float64)


@dataclass(frozen=True)
class EndedByFives:
    """The chances the players ended, a row for each five in each game: the five's players, what
    each of them ended, the season, and the game by its place among the games in the order they
    were played."""

    fives: np.ndarray
    ended: np.ndarray
    season: np.ndarray
    game: np.ndarray


def ended_by_fives(asked: Asked) -> EndedByFives | None:
    """What every five ended in each game of this season and last, as of the refit day. None
    before any chance. It is read once for a reader and not kept from week to week: what is kept
    is each fit."""
    season = asked.game.season

    def read() -> EndedByFives | None:
        rows = asked.known.rows(
            queries.CHANCES_ENDED_BY_FIVES,
            [season - SEASONS + 1, season, refit_day(asked.cutoff), *garbage_time_rule()],
        )
        # One row for each five in each game, with what each of its players ended.
        units: dict[tuple[str, tuple[int, ...]], list[int]] = {}
        seasons: list[int] = []
        for game_id, played, five, player_id, count in rows:
            key = (game_id, tuple(five))
            if key not in units:
                units[key] = [0] * ON_THE_FLOOR
                seasons.append(int(played))
            # A free throw can be shot by a player sent on for it, who was in no five.
            if player_id in key[1]:
                units[key][key[1].index(player_id)] += int(count)
        if not units:
            return None
        games = {
            game_id: place for place, game_id in enumerate(dict.fromkeys(game_id for game_id, _ in units))
        }
        return EndedByFives(
            np.array([five for _, five in units], dtype=np.int64),
            np.array(list(units.values()), dtype=np.float64),
            np.array(seasons, dtype=np.int64),
            np.array([games[game_id] for game_id, _ in units], dtype=np.int64),
        )

    return asked.known.once(("chances ended by fives", season), read)


def _fit_usage(asked: Asked) -> Usage:
    """Fit every player's usage, as of the refit day, in two layers: last season's games with every
    game alike, each player pulled toward ``EVEN`` by ``prior_k``, and then this season's, the
    newest of a player's games counting most, each player pulled toward his strength of last
    season by k."""
    season, half_life = asked.game.season, asked.settings.half_life_games
    prior_k, k = asked.tuned(PRIOR_K), fits.penalty_of(asked)
    read = ended_by_fives(asked)
    if read is None:
        return _NO_USAGE
    every, ended, played_in, game = read.fives, read.ended, read.season, read.game
    players, places = np.unique(every, return_inverse=True)
    places = places.reshape(every.shape)
    counted = ended.sum(axis=1) > 0

    before = counted & (played_in < season)
    prior = np.full(len(players), EVEN)
    if before.any():
        alike = np.ones((int(before.sum()), ON_THE_FLOOR))
        prior = fit_strengths(places[before], ended[before], alike, prior, prior_k).strength

    now = counted & (played_in == season)
    behind, usual = [NOTHING] * len(players), np.full(len(players), np.nan)
    if now.any():
        rows_now = places[now]
        ages = _ages(rows_now.ravel(), np.repeat(game[now], ON_THE_FLOOR)).reshape(rows_now.shape)
        weights = np.ones(rows_now.shape) if half_life is None else 0.5 ** (ages / half_life)
        this = fit_strengths(rows_now, ended[now], weights, prior, k)
        behind = this.counted
        usual[np.unique(rows_now)] = this.usual_sum[np.unique(rows_now)]
    estimates: dict[int, Estimate] = {}
    for place, player_id in enumerate(players):
        # A player with no chance on the floor this season has his strength of last season, with
        # a sample of k, as a layer with nothing in it gives.
        estimate = shrink(behind[place], float(prior[place]), k)
        assert estimate is not None
        estimates[int(player_id)] = estimate
    usual_sum = {int(players[place]): float(usual[place]) for place in np.flatnonzero(~np.isnan(usual))}
    return Usage(estimates, usual_sum, len(every))


@feature("C1", tuned=(PRIOR_K,))
def usage(asked: Asked) -> Iterator[Value]:
    """Usage (C1): a player's strength at ending his team's chances, fitted across the league as of
    the latest Monday so that it doesn't depend on which teammates he happened to play with.

    ``strength`` is given for every player on either roster. The chance that he ends a chance is
    his strength over the sum of the five strengths on the floor, so ``EVEN``, a fifth, is the
    share an average player ends beside four average players. It is fitted on this season's games,
    the newest of his own counting most, pulled toward his strength of last season by k chances on
    the floor. Last season's is pulled toward ``EVEN`` by ``prior_k``. The sample is the chances
    behind it, the priors' among them. A player with no chance on the floor in either season has
    ``EVEN``, with a sample of k.

    ``usual_sum`` is the sum of the five strengths on the floor averaged over the chances he was
    on the floor for this season, weighted as his strength is and pulled toward the league's
    average sum by k. It is the usage load his other rates were earned under. It is missing for a
    player with no chance on the floor this season.

    The game has ``league_team_share``: the share of the league's ended chances over this season
    and last that were a turnover charged to a team and no player. It is missing before the league
    has ended a chance.
    """
    k = fits.penalty_of(asked)
    fitted = fits.fitted_once(asked, _fit_usage)
    league = _league(asked, SEASONS)
    team_share = None
    if league is not None:
        team_share = league.team_turnovers / (league.team_turnovers + league.players.ended)
    yield asked.value("league_team_share", None if team_share is None else round(team_share, fits.DECIMALS))
    for team_id, player_id in sorted(_nights_of_the_day(asked).get(asked.game.game_id, {})):
        estimate = fitted.strength.get(player_id, Estimate(EVEN, k))
        yield given_rate(asked, "strength", estimate, team_id, player_id)
        usual = fitted.usual_sum.get(player_id)
        yield asked.value(
            "usual_sum",
            None if usual is None else round(usual, fits.DECIMALS),
            team_id=team_id,
            player_id=player_id,
        )
