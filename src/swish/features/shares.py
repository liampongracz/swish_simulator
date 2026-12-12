"""Who is credited beside the player who ended a chance: C4, assisted share; C9, assist rate; C10,
offensive rebounding; D3, blocks; D4, forced turnovers; D6, defensive rebounding; and D7, fouls
committed. They enter at stage 2.

The design is in the Features tab, under "C. Offense" and "D. Defense", and in the Possession model
tab, under "The draws". The choices it left open are in
docs/decisions/2026-12-11-assists-blocks-and-rebounds.md and, for D4 and D7,
docs/decisions/2026-12-11-steals-and-fouls-committed.md.

A chance can credit a second player, and the possession model draws who:

- **An assist** on a make. Whether it was assisted starts from the shooter's assisted share in
  the zone (C4), and who of his four teammates passed from their assist rates (C9).
- **A block** on a miss. Whether and by whom starts from the block rates of the five defenders
  for the zone (D3).
- **A rebound** of a miss. Who of the ten gets it, or which team, starts from the offensive
  rebounding shares of the five on offense (C10) and the defensive ones of the five on defense
  (D6).
- **A steal** on a turnover. Who of the five defenders stole the ball starts from their steal
  rates (D4), and the five's rates together move how often the offense loses it that way.
- **A shooting foul** on a try. Who of the five defenders is charged starts from the shooting
  fouls each commits (D7), and the five's together move how often a try draws one.

**A share is for each opportunity on the floor.** C9 is a player's assists over his teammates'
makes while he was on the floor, C10 and D6 his rebounds over the rebounded misses while he was on
the floor on that side, D3 his blocks over the opponents' misses from a zone while he was on it,
D4 his steals over the chances the opponents ended while he was on it, and D7 the shooting fouls
he was charged with over the opponents' tries. The five on the floor are the ones at the action
that ended the chance. A chance is one of five when a player's share
is the league's, so the model takes each as a strength: his chance of the credit is his share over
the sum of those it is drawn among.

**What is counted** is field goal attempts, and for D4 and D7 the chances somebody ended and the
tries among them. Heaves are left out, and so is garbage time by the design's rule. The preseason
is left out and the playoffs are counted with the regular season. A rebound is of a missed field
goal: one after a missed free throw is its own case, and isn't here.

Each is a tally of a player's games, pulled toward a prior with ``swish.features.arithmetic``.
The league's rates are as of the latest Monday.
"""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from swish.features import fits, other_fouls, queries
from swish.features.arithmetic import Estimate, games_ago, layered, recency_weights, shrink, tally
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.offense import (
    ACCURACY_SEASONS,
    OFFSEASON_GAMES,
    ON_THE_FLOOR,
    PRIOR_K,
    ROLE_PRIOR,
    SEASONS,
    ZONES,
    first_prior,
    garbage_time_rule,
    given_rate,
    k_of,
    over,
    role_totals,
)
from swish.features.tables import Given, Table

# The zones a block is counted in, in the order the statements give their counts, and for each
# shot zone the one of them it is in: the two kinds of three are one.
BLOCK_ZONES = tuple(name for name, _ in queries.BLOCK_ZONES)
BLOCK_ZONE_OF = {zone: name for name, zones in queries.BLOCK_ZONES for zone in zones}


def assisted_share_of(zone: str) -> str:
    """The name of the value that gives the share of a player's makes from one zone that were
    assisted."""
    return f"{zone}_assisted_share"


def block_rate_of(zone: str) -> str:
    """The name of the value that gives a player's blocks for each miss from one of
    ``BLOCK_ZONES`` while he is on the floor."""
    return f"{zone}_block_rate"


@dataclass(frozen=True)
class _Night:
    """What a player was credited with in one game he played. ``made`` has for each zone his made
    field goals and how many were assisted. On offense: his teammates' makes while he was on the
    floor and the ones he assisted, and the rebounded misses and the ones he rebounded. On defense:
    the rebounded misses and the ones he rebounded, and for each of ``BLOCK_ZONES`` the opponents'
    misses from it and the ones he blocked, the chances the opponents ended and the ones he stole
    the ball in, and the opponents' tries and the ones he was charged with a shooting foul on."""

    season: int
    made: tuple[tuple[int, int], ...]
    teammates_made: int
    assists: int
    offensive_chances: int
    offensive_rebounds: int
    defensive_chances: int
    defensive_rebounds: int
    blocks: tuple[tuple[int, int], ...]
    defended: int
    steals: int
    tries_against: int
    fouls: int


def _pairs(counts: Sequence[int]) -> tuple[tuple[int, int], ...]:
    return tuple((counts[place], counts[place + 1]) for place in range(0, len(counts), 2))


def _night(season: int, counts: Sequence[int | None]) -> _Night:
    """One game's counts, in the order ``queries.SHARE_COUNTS_OF_ROSTERS`` gives them. A set with
    no counts is one in which there was nothing to count."""
    numbers = [int(count or 0) for count in counts]
    shooter, rest = numbers[: queries.SHOOTER_COUNTS], numbers[queries.SHOOTER_COUNTS :]
    teammates_made, assists, offensive_chances, offensive_rebounds = rest[: queries.OFFENSE_COUNTS]
    defensive_chances, defensive_rebounds, *blocked = rest[queries.OFFENSE_COUNTS : -4]
    defended, steals, tries_against, fouls = rest[-4:]
    return _Night(
        season,
        _pairs(shooter),
        teammates_made,
        assists,
        offensive_chances,
        offensive_rebounds,
        defensive_chances,
        defensive_rebounds,
        _pairs(blocked),
        defended,
        steals,
        tries_against,
        fouls,
    )


def _nights_of_the_day(asked: Asked) -> dict[str, dict[tuple[int, int], list[_Night]]]:
    """Every rostered player of each game of tonight's date with the games he played, oldest first,
    by game and then by team and player. One statement answers for every game of the date and for
    each of the features that read it."""
    day = asked.game.game_date

    def read() -> dict[str, dict[tuple[int, int], list[_Night]]]:
        tonight = [game_id for (game_id,) in asked.known.rows(queries.GAMES_ON, [day])]
        found: defaultdict[str, dict[tuple[int, int], list[_Night]]] = defaultdict(dict)
        for game_id, team_id, player_id, season, *counts in asked.known.rows(
            queries.SHARE_COUNTS_OF_ROSTERS, [tonight, *garbage_time_rule()]
        ):
            mine = found[game_id].setdefault((team_id, player_id), [])
            if season is not None:
                mine.append(_night(season, counts))
        return dict(found)

    return asked.known.once(("share counts of rosters", day), read)


@dataclass(frozen=True)
class _League:
    """What the league's field goal attempts credited over some seasons, as of a Monday: for each
    zone the makes and how many were assisted, the misses that were rebounded and how many of them
    went to a player of the offense, to the offense as a team, to a player of the defense and to
    the defense as a team, for each of ``BLOCK_ZONES`` the misses and how many were blocked, the
    chances somebody ended and how many had a steal, and the tries and how many drew a shooting
    foul a defender was charged with."""

    made: tuple[tuple[int, int], ...]
    rebounded: int
    offensive: int
    team_offensive: int
    defensive: int
    team_defensive: int
    blocks: tuple[tuple[int, int], ...]
    chances: int
    steals: int
    tries: int
    fouls: int


def _league(asked: Asked, seasons: int) -> _League:
    """The league's counts over this season and the ``seasons - 1`` before it, as of the latest
    Monday."""
    season = asked.game.season

    def read() -> _League:
        ((*counts,),) = asked.known.rows(
            queries.LEAGUE_SHARE_TOTALS,
            [season - seasons + 1, season, refit_day(asked.cutoff), *garbage_time_rule()],
        )
        numbers = [int(count or 0) for count in counts]
        shooter, rest = numbers[: queries.SHOOTER_COUNTS], numbers[queries.SHOOTER_COUNTS :]
        rebounded, offensive, team_offensive, defensive, team_defensive, *blocked = rest[:-4]
        return _League(
            _pairs(shooter),
            rebounded,
            offensive,
            team_offensive,
            defensive,
            team_defensive,
            _pairs(blocked),
            *rest[-4:],
        )

    return asked.known.weekly(("league share totals", season, seasons), read)


def league_totals(asked: Asked, seasons: int) -> _League:
    """The league's counts, as the features here read them, for a feature elsewhere that sets a
    team against what its players' shares give."""
    return _league(asked, seasons)


def totals_by_player(asked: Asked, seasons: int) -> dict[int, _Night]:
    """What each of the league's players was credited with over this season and the
    ``seasons - 1`` before it, as of the latest Monday, by player: his counts of all those games
    as one ``_Night``."""
    season = asked.game.season

    def read() -> dict[int, _Night]:
        rows = asked.known.rows(
            queries.SHARE_TOTALS_BY_PLAYER,
            [season - seasons + 1, season, refit_day(asked.cutoff), *garbage_time_rule()],
        )
        return {int(player_id): _night(season, counts) for player_id, *counts in rows}

    return asked.known.weekly(("share totals by player", season, seasons), read)


def _roles(asked: Asked, seasons: int) -> tuple[_Night, ...] | None:
    """What the league's players of each role were credited with, over the seasons ``_league``
    reads and as of the same Monday: one ``_Night`` for the guards, the wings and the bigs, from
    ``swish.features.offense.role_totals``. None where the entry's ``role_prior`` is off."""
    if asked.tuned(ROLE_PRIOR) == 0:
        return None
    season = asked.game.season

    def read() -> tuple[_Night, ...]:
        rows = asked.known.rows(
            queries.SHARE_TOTALS_BY_PLAYER,
            [season - seasons + 1, season, refit_day(asked.cutoff), *garbage_time_rule()],
        )
        width = queries.SHOOTER_COUNTS + queries.OFFENSE_COUNTS + queries.DEFENSE_COUNTS
        return tuple(_night(season, counts) for counts in role_totals(asked, rows, width))

    return asked.known.weekly(("role share totals", season, seasons), read)


def _layers(asked: Asked, nights: Sequence[_Night]) -> tuple[list[_Night], list[_Night], list[float]]:
    """A player's games of last season, those of this one, and this season's recency weights."""
    season = asked.game.season
    before = [night for night in nights if night.season == season - 1]
    now = [night for night in nights if night.season == season]
    weights = recency_weights(
        games_ago([night.season for night in now], season), asked.settings.half_life_games
    )
    return before, now, weights


def _rounded(number: float | None) -> float | None:
    return None if number is None else round(number, fits.DECIMALS)


# C4: assisted share.


@dataclass(frozen=True)
class AssistedShares(Table):
    """C4's table: the share of the league's made field goals from each zone that were assisted,
    over this season and last, as of a Monday. ``by_zone`` is the share, by the zone, and ``makes``
    how many makes each was counted on, in the order of ``ZONES``. A zone with no make isn't in
    ``by_zone``."""

    by_zone: dict[str, float]
    makes: tuple[int, ...]


@feature("C4", tuned=(PRIOR_K, ROLE_PRIOR))
def assisted_share(asked: Asked) -> Iterator[Value | Given]:
    """Assisted share (C4): the share of a player's made field goals from each zone that were
    assisted.

    For every player on either roster and each zone, ``<zone>_assisted_share`` is his assisted
    makes over his makes from it in this season's games, the newest counting most where the entry
    has a half-life, pulled toward his share last season by k makes. Last season's is pulled toward
    the league's for the zone by ``prior_k``. The sample is the makes behind it, the priors' among
    them.

    The league's shares are the table ``AssistedShares``. A value is missing where the league has
    no make from the zone.

    With ``role_prior`` on, last season's share is pulled toward that of the players of his
    roles in place of the league's: ``swish.features.offense.first_prior``.
    """
    prior_k, k = asked.tuned(PRIOR_K), fits.penalty_of(asked)
    totals = _league(asked, SEASONS)
    roles = _roles(asked, SEASONS)
    league = {
        zone: assisted / made for zone, (made, assisted) in zip(ZONES, totals.made, strict=True) if made
    }
    if league:
        yield asked.table(
            AssistedShares(
                {zone: round(share, fits.DECIMALS) for zone, share in league.items()},
                tuple(made for made, _ in totals.made),
            )
        )
    players = _nights_of_the_day(asked).get(asked.game.game_id, {})
    for (team_id, player_id), nights in sorted(players.items()):
        before, now, weights = _layers(asked, nights)
        for place, zone in enumerate(ZONES):
            last = tally(
                [night.made[place][1] for night in before], [night.made[place][0] for night in before]
            )
            this = tally(
                [night.made[place][1] for night in now], [night.made[place][0] for night in now], weights
            )
            by_role = (
                None if roles is None else [over(role.made[place][1], role.made[place][0]) for role in roles]
            )
            first = first_prior(asked, player_id, league.get(zone), by_role)
            rate = layered(first, [(last, prior_k), (this, k)])
            yield given_rate(asked, assisted_share_of(zone), rate, team_id, player_id)


# C9, C10 and D6: a player's share of what his five could be credited with.


def _share_on_the_floor(
    asked: Asked, name: str, league: float | None, counts: tuple[str, str]
) -> Iterator[Value]:
    """One share for every player on either roster: what he was credited with over his chances on
    the floor in this season's games, the newest counting most, pulled toward his share last
    season by k chances, which is pulled toward the league's by ``prior_k``. ``counts`` names the
    two counts of a night: his credits and his chances. With the entry's ``role_prior`` on, last
    season's is pulled toward the share of the players of his roles in place of the league's."""
    prior_k, k = asked.tuned(PRIOR_K), fits.penalty_of(asked)
    credited, chances = counts
    roles = _roles(asked, SEASONS)
    by_role = (
        None if roles is None else [over(getattr(role, credited), getattr(role, chances)) for role in roles]
    )
    players = _nights_of_the_day(asked).get(asked.game.game_id, {})
    for (team_id, player_id), nights in sorted(players.items()):
        before, now, weights = _layers(asked, nights)
        last = tally(
            [getattr(night, credited) for night in before], [getattr(night, chances) for night in before]
        )
        this = tally(
            [getattr(night, credited) for night in now], [getattr(night, chances) for night in now], weights
        )
        first = first_prior(asked, player_id, league, by_role)
        yield given_rate(asked, name, layered(first, [(last, prior_k), (this, k)]), team_id, player_id)


@feature("C9", tuned=(PRIOR_K, ROLE_PRIOR))
def assist_rate(asked: Asked) -> Iterator[Value]:
    """Assist rate (C9): the share of his teammates' made field goals a player assisted while he
    was on the floor.

    ``assist_rate`` is given for every player on either roster: his assists over his teammates'
    makes while he was on the floor in this season's games, the newest counting most, pulled toward
    his rate last season by k makes. Last season's is pulled toward the league's by ``prior_k``.
    The sample is the makes behind it, the priors' among them.

    The game has ``league_assist_rate``: the league's assisted makes over this season and last,
    over four times its makes, as each make has four teammates of the shooter on the floor. It is
    missing before the league has made a shot.
    """
    totals = _league(asked, SEASONS)
    made = sum(made for made, _ in totals.made)
    league = over(sum(assisted for _, assisted in totals.made), (ON_THE_FLOOR - 1) * made)
    yield asked.value("league_assist_rate", _rounded(league))
    yield from _share_on_the_floor(asked, "assist_rate", league, ("assists", "teammates_made"))


@feature("C10", tuned=(PRIOR_K, ROLE_PRIOR))
def offensive_rebounding(asked: Asked) -> Iterator[Value]:
    """Offensive rebounding (C10): the share of his team's rebounded misses a player rebounded
    while he was on the floor.

    ``offensive_rebound_share`` is given for every player on either roster: his offensive rebounds
    over his team's missed field goals that were rebounded while he was on the floor, in this
    season's games, the newest counting most, pulled toward his share last season by k misses.
    Last season's is pulled toward the league's by ``prior_k``. The sample is the misses behind it,
    the priors' among them.

    The game has ``league_offensive_rebound_share``, the share of the league's rebounded misses
    over this season and last that one player of the offense got, a fifth of what its players got
    between them, and ``league_team_offensive_share``, the share credited to the offense as a team
    and to no player. Both are missing before the league has rebounded a miss.
    """
    totals = _league(asked, SEASONS)
    league = over(totals.offensive, ON_THE_FLOOR * totals.rebounded)
    yield asked.value("league_offensive_rebound_share", _rounded(league))
    yield asked.value("league_team_offensive_share", _rounded(over(totals.team_offensive, totals.rebounded)))
    counts = ("offensive_rebounds", "offensive_chances")
    yield from _share_on_the_floor(asked, "offensive_rebound_share", league, counts)


@feature("D6", tuned=(PRIOR_K, ROLE_PRIOR))
def defensive_rebounding(asked: Asked) -> Iterator[Value]:
    """Defensive rebounding (D6): the share of the opponents' rebounded misses a player rebounded
    while he was on the floor.

    ``defensive_rebound_share`` is given for every player on either roster: his defensive rebounds
    over the opponents' missed field goals that were rebounded while he was on the floor, in this
    season's games, the newest counting most, pulled toward his share last season by k misses.
    Last season's is pulled toward the league's by ``prior_k``. The sample is the misses behind it,
    the priors' among them.

    The game has ``league_defensive_rebound_share``, the share of the league's rebounded misses
    over this season and last that one player of the defense got, and
    ``league_team_defensive_share``, the share credited to the defense as a team. Both are missing
    before the league has rebounded a miss.
    """
    totals = _league(asked, SEASONS)
    league = over(totals.defensive, ON_THE_FLOOR * totals.rebounded)
    yield asked.value("league_defensive_rebound_share", _rounded(league))
    yield asked.value("league_team_defensive_share", _rounded(over(totals.team_defensive, totals.rebounded)))
    counts = ("defensive_rebounds", "defensive_chances")
    yield from _share_on_the_floor(asked, "defensive_rebound_share", league, counts)


# D3: blocks.


@dataclass(frozen=True)
class BlockRates(Table):
    """D3's table: how often one defender blocked a missed field goal from each of ``BLOCK_ZONES``
    across the league, over this season and the two before, as of a Monday. ``by_zone`` is the
    blocks over five times the misses, by the zone, as five defenders were on the floor for each,
    and ``misses`` how many misses each was counted on, in the order of ``BLOCK_ZONES``. A zone
    with no miss isn't in ``by_zone``."""

    by_zone: dict[str, float]
    misses: tuple[int, ...]


@feature("D3", tuned=(*(k_of(zone) for zone in BLOCK_ZONES), OFFSEASON_GAMES, ROLE_PRIOR))
def blocks(asked: Asked) -> Iterator[Value | Given]:
    """Blocks (D3): how often a player blocks an opponent's missed field goal from each zone while
    he is on the floor.

    For every player on either roster and each of ``BLOCK_ZONES``, the rim, the paint, midrange
    and the threes as one, ``<zone>_block_rate`` is his blocks over the opponents' misses from it
    while he was on the floor, in the games he played of this season and the two before, the
    newest counting most and each offseason since counted as ``offseason_games`` more games. It is
    pulled toward the league's rate for the zone by the zone's own k, ``restricted_area_k`` and so
    on, in misses. The sample is the misses behind it, the prior's among them.

    It is for each miss and not for each attempt, as the catalog has it: the possession model
    draws the make first, and then whether the miss was blocked. The league's rates are the table
    ``BlockRates``. A value is missing where the league has no miss from the zone.

    With ``role_prior`` on, it is pulled toward the rate of the players of his roles in place of
    the league's: ``swish.features.offense.first_prior``. A big blocks several times the shots a
    guard does.
    """
    season, half_life = asked.game.season, asked.settings.half_life_games
    ks = [asked.tuned(k_of(zone)) for zone in BLOCK_ZONES]
    totals = _league(asked, ACCURACY_SEASONS)
    roles = _roles(asked, ACCURACY_SEASONS)
    league = {
        zone: blocked / (ON_THE_FLOOR * missed)
        for zone, (missed, blocked) in zip(BLOCK_ZONES, totals.blocks, strict=True)
        if missed
    }
    if league:
        yield asked.table(
            BlockRates(
                {zone: round(rate, fits.DECIMALS) for zone, rate in league.items()},
                tuple(missed for missed, _ in totals.blocks),
            )
        )
    players = _nights_of_the_day(asked).get(asked.game.game_id, {})
    for (team_id, player_id), nights in sorted(players.items()):
        ages = games_ago([night.season for night in nights], season, asked.tuned(OFFSEASON_GAMES))
        weights = recency_weights(ages, half_life)
        for place, zone in enumerate(BLOCK_ZONES):
            counted = tally(
                [night.blocks[place][1] for night in nights],
                [night.blocks[place][0] for night in nights],
                weights,
            )
            by_role = (
                None
                if roles is None
                else [over(role.blocks[place][1], role.blocks[place][0]) for role in roles]
            )
            prior = first_prior(asked, player_id, league.get(zone), by_role)
            rate: Estimate | None = shrink(counted, prior, ks[place]) if prior is not None else None
            yield given_rate(asked, block_rate_of(zone), rate, team_id, player_id)


# D4 and D7: what a defender does to the player with the ball.

# How much of the five defenders' rates, set against the league's, moves the offense's own chance:
# 0 is none of it and 1 all of it. It is the model's number, given with the feature that it weighs.
LINEUP_WEIGHT = "lineup_weight"


@feature("D4", tuned=(OFFSEASON_GAMES, LINEUP_WEIGHT, ROLE_PRIOR))
def forced_turnovers(asked: Asked) -> Iterator[Value]:
    """Forced turnovers (D4): how often a player steals the ball while he is on the floor.

    ``steal_rate`` is given for every player on either roster: his steals over the chances the
    opponents ended while he was on the floor, in the games he played of this season and the two
    before, the newest counting most and each offseason since counted as ``offseason_games`` more
    games. It is pulled toward the league's rate by k chances. The sample is the chances behind
    it, the prior's among them.

    The game has ``league_steal_rate``, the league's steals over five times its chances, as five
    defenders were on the floor for each, and ``lineup_weight``, how much of the five defenders'
    rates against the league's the possession model moves a live-ball turnover's chance by. The
    rate is missing before the league has ended a chance.

    The catalog's charges drawn aren't here: a chance doesn't say who drew an offensive foul.

    With ``role_prior`` on, the rate is pulled toward that of the players of his roles in place
    of the league's: ``swish.features.offense.first_prior``.
    """
    season, k = asked.game.season, fits.penalty_of(asked)
    totals = _league(asked, ACCURACY_SEASONS)
    roles = _roles(asked, ACCURACY_SEASONS)
    by_role = None if roles is None else [over(role.steals, role.defended) for role in roles]
    league = over(totals.steals, ON_THE_FLOOR * totals.chances)
    yield asked.value("league_steal_rate", _rounded(league))
    yield asked.value(LINEUP_WEIGHT, asked.tuned(LINEUP_WEIGHT))
    players = _nights_of_the_day(asked).get(asked.game.game_id, {})
    for (team_id, player_id), nights in sorted(players.items()):
        ages = games_ago([night.season for night in nights], season, asked.tuned(OFFSEASON_GAMES))
        weights = recency_weights(ages, asked.settings.half_life_games)
        counted = tally([night.steals for night in nights], [night.defended for night in nights], weights)
        prior = first_prior(asked, player_id, league, by_role)
        rate: Estimate | None = shrink(counted, prior, k) if prior is not None else None
        yield given_rate(asked, "steal_rate", rate, team_id, player_id)


# D7's other half is weighed by a number of its own, and pulled toward its priors by its own ks.
OTHER_LINEUP_WEIGHT = "other_lineup_weight"
OTHER_K = "other_k"
OTHER_PRIOR_K = "other_prior_k"
# The share of a player's turnovers without a steal that are his offensive fouls is pulled toward
# last season's, and that toward the league's, by this many such turnovers.
OFFENSIVE_K = "offensive_k"


@feature(
    "D7",
    tuned=(PRIOR_K, LINEUP_WEIGHT, OTHER_K, OTHER_PRIOR_K, OTHER_LINEUP_WEIGHT, OFFENSIVE_K, ROLE_PRIOR),
)
def fouls_committed(asked: Asked) -> Iterator[Value]:
    """Fouls committed (D7): how often a player is charged with a shooting foul on an opponent's
    try while he is on the floor, and how often with a foul that isn't on a shot.

    ``shooting_foul_rate`` is given for every player on either roster: the shooting fouls he was
    charged with over the opponents' tries while he was on the floor, a try being a field goal
    attempt or a fouled miss, in this season's games, the newest counting most, pulled toward his
    rate last season by k tries. Last season's is pulled toward the league's by ``prior_k``, or
    with ``role_prior`` on toward the rate of the players of his roles. The sample is the tries
    behind it, the priors' among them.

    The game has ``league_shooting_foul_rate``, the league's shooting fouls charged to a defender
    over this season and last, over five times its tries, and ``lineup_weight``, how much of the
    five defenders' rates against the league's the possession model moves a shooting foul's
    chance by. The rate is missing before the league has had a try.

    ``other_foul_rate`` is the other half: the fouls not on a shot he was charged with over the
    chances the opponents had while he was on the floor, as ``swish.features.other_fouls`` counts
    them, pulled toward last season's by ``other_k`` chances and that toward the league's by
    ``other_prior_k``. With it are ``league_other_foul_rate``, the league's such fouls charged to
    a defender over five times its chances, and ``other_lineup_weight``.

    ``offensive_foul_share`` is the third part: of the turnovers without a steal he was charged
    with, the share that were his offensive fouls, a charge among them, counted from the fouls
    themselves. It is pulled toward last season's and that toward the league's by ``offensive_k``
    turnovers each, and ``league_offensive_foul_share`` is the league's.
    """
    totals = _league(asked, SEASONS)
    league = over(totals.fouls, ON_THE_FLOOR * totals.tries)
    yield asked.value("league_shooting_foul_rate", _rounded(league))
    yield asked.value(LINEUP_WEIGHT, asked.tuned(LINEUP_WEIGHT))
    yield from _share_on_the_floor(asked, "shooting_foul_rate", league, ("fouls", "tries_against"))
    others = other_fouls.league_fouls(asked)
    other_league = over(others.charged, ON_THE_FLOOR * others.chances)
    yield asked.value("league_other_foul_rate", _rounded(other_league))
    yield asked.value(OTHER_LINEUP_WEIGHT, asked.tuned(OTHER_LINEUP_WEIGHT))
    yield from other_fouls.rates_on_the_floor(
        asked,
        other_fouls.CHARGED_RATE,
        other_league,
        ("charged", "defense"),
        (asked.tuned(OTHER_PRIOR_K), asked.tuned(OTHER_K)),
    )
    share = over(others.offensive, others.dead_turnovers)
    share = None if share is None else min(share, 1.0)
    yield asked.value("league_offensive_foul_share", _rounded(share))
    yield from other_fouls.rates_on_the_floor(
        asked,
        other_fouls.OFFENSIVE_SHARE,
        share,
        ("offensive", "lost"),
        (asked.tuned(OFFENSIVE_K), asked.tuned(OFFENSIVE_K)),
    )
