"""D8 and F6 of the catalog, at stage 3: who guards whom, and the size mismatch it makes. Step 3.4,
candidates.

The design is in the Features tab, rows D8 and F6, and in the Possession model tab, where defensive
effects "apply to the whole opposing lineup until defensive assignments (D8) are tested at stage
3". The matchup box score says, for each player on offense in a game, how many possessions each
defender guarded him; how far it can be trusted for this is the design's open question. What was
chosen is in docs/decisions/2026-12-15-matchups-and-familiarity.md.

- **D8, defensive assignments.** For each player on the two rosters, the share of the possessions he
  guarded that were against guards, wings and bigs (``guards_<role>_share``), counting each player he
  guarded by his position scores (P3), this season and last with last season's for half. Each is
  pulled toward what defenders of his own roles do by k possessions, from the league's table of who
  guards whom by role. With them ``guarded_per_game``, the possessions he guards in a game he guards
  anybody. The table ``Assignments`` gives, for each player on offense on either roster, how likely
  each player on the other roster is to be the one guarding him: from how much each defender plays
  and how much of his time goes to players of the shooter's roles, moved toward what the two rosters'
  past meetings showed by ``meeting_k`` possessions.
- **F6, size mismatch.** For each player on the two rosters, how many inches taller he is than the
  defenders D8 expects on him (``height_edge``), and than the likeliest of them, from P2's heights.
  With them the player's usual edge, from the defenders the matchup box score had on him this season
  and last, his usual edge as D8 would expect it, which is what tonight's is set against, and three slopes
  each Monday on every player's games: how far the log odds of a three, of a make at the rim and of a
  make elsewhere move for each inch a game's edge is above the player's usual one, beyond his own rates
  of the season. A fourth, for a two at the rim, didn't have
  the sign it should in two seasons of three and is left out since version 2.
"""

import math
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from swish.features import fits, queries
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.offense import garbage_time_rule
from swish.features.player_profile import NO_POSITION, POSITIONS, Position, positions
from swish.features.tables import Given, Table

SEASONS = 2
LAST_SEASON = 0.5
# D8's tuned number: how many possessions of past meetings weigh as much as the expectation from
# the defenders' roles and time on the floor.
MEETING_K = "meeting_k"
# And how far the possession model leans two things the five on defense do to the one guarding the player
# with the ball: who is charged with a shooting foul (D7), and how many of the twos are at the rim (D1).
# 0 is the five alike and 1 all of it by who guards him.
FOULER_LEAN, RIM_LEAN = "fouler_lean", "rim_lean"
# A player's own rate of a season is pulled toward the league's by this many trials in F6's fit.
_OWN_K = 20.0
# What F6's slopes are on, as in the five on offense (F2).
THREE, RIM_MAKE, OTHER_MAKE = "three", "rim_make", "other_make"
SLOPES = (THREE, RIM_MAKE, OTHER_MAKE)


def share_name(role: str) -> str:
    """The name of the share of a defender's possessions against players of one role."""
    return f"guards_{role}_share"


def _number(count: object) -> float:
    """A count as a float: an exact sum comes back from the database as a Decimal."""
    return 0.0 if count is None else float(count)  # type: ignore[arg-type]


@dataclass(frozen=True)
class Assignments(Table):
    """Who guards whom. ``league`` has, for defenders of each role of ``roles``, the share of their
    possessions against players on offense of each role, this season and last as of the latest
    Monday. ``shares`` has each player on the two rosters' own shares, as his values give them.
    ``guarded_by`` has, for each player on offense on either roster, each player on the other roster
    who has guarded anybody this season or last with the chance that he is the one guarding him over
    a game, the likeliest first. On the floor the simulator takes the five's chances from it and
    scales them to add to 1.

    ``usual`` has, for players on offense of each role, what the same shares say of the league as a
    whole: how much of the league's guarding is of them, and the average height of whoever does it. It
    is empty where no defender with a height has guarded anybody.
    """

    roles: tuple[str, ...]
    league: tuple[tuple[float, ...], ...]
    shares: dict[int, tuple[float, ...]]
    guarded_by: dict[int, tuple[tuple[int, float], ...]]
    usual: tuple[tuple[float, float], ...] = ()


@dataclass(frozen=True)
class _Week:
    """What D8 reads as of a Monday, last season's counted for half: the league's table of who
    guards whom by role; for each defender the possessions he guarded players of each role and in
    all; and for each defender the possessions he guarded each player on offense."""

    league: tuple[tuple[float, ...], ...]
    seen: dict[int, tuple[tuple[float, ...], float]]
    guarded: dict[int, dict[int, float]]


def _role(scores: Mapping[int, Position], player: int) -> tuple[float, float, float]:
    return scores.get(player, NO_POSITION).scores


def league_matrix(counted: np.ndarray) -> tuple[tuple[float, ...], ...]:
    """The shares of each row of a table of possessions by the defender's role and the role of the
    player on offense: a third each where a row has none."""
    rows = []
    for row in counted:
        total = float(row.sum())
        rows.append(
            tuple(
                round(float(one) / total, fits.DECIMALS) if total > 0 else round(1 / 3, fits.DECIMALS)
                for one in row
            )
        )
    return tuple(rows)


def week_of(
    rows: Sequence[tuple[int, int, int, float]], scores: Mapping[int, Position], season: int
) -> _Week:
    """D8's week from the matchups by season, defender and player on offense, oldest first: each
    pair counted by both players' position scores for the league's table, last season's for half."""
    counted = np.zeros((len(POSITIONS), len(POSITIONS)))
    seen: dict[int, list[Any]] = {}
    guarded: dict[int, dict[int, float]] = {}
    for year, defender, attacker, possessions in rows:
        weight = (1.0 if year == season else LAST_SEASON) * possessions
        mine, theirs = np.asarray(_role(scores, defender)), np.asarray(_role(scores, attacker))
        counted += weight * np.outer(mine, theirs)
        his = seen.setdefault(defender, [np.zeros(len(POSITIONS)), 0.0])
        his[0] = his[0] + weight * theirs
        his[1] += weight
        pairs = guarded.setdefault(defender, {})
        pairs[attacker] = pairs.get(attacker, 0.0) + weight
    return _Week(
        league_matrix(counted),
        {d: (tuple(float(one) for one in by_role), float(total)) for d, (by_role, total) in seen.items()},
        guarded,
    )


def defender_shares(
    week: _Week, scores: Mapping[int, Position], defender: int, k: float
) -> tuple[tuple[float, ...], float]:
    """One defender's shares of his possessions against each role, pulled toward what defenders of
    his roles do by ``k`` possessions, and the possessions behind them."""
    by_role, behind = week.seen.get(defender, ((0.0,) * len(POSITIONS), 0.0))
    prior = np.asarray(_role(scores, defender)) @ np.asarray(week.league, dtype=float)
    shares = (np.asarray(by_role) + k * prior) / (behind + k)
    return tuple(round(float(one), fits.DECIMALS) + 0.0 for one in shares), round(behind, fits.DECIMALS)


def usual_heights(
    week: _Week, scores: Mapping[int, Position], heights: Mapping[int, float], k: float
) -> tuple[tuple[float, float], ...]:
    """For players on offense of each role, the share of the league's guarding that is of them and the
    average height of whoever does it: every defender with a height by his possessions and his shares, as
    ``defender_shares`` has them. Nothing where there is no such defender."""
    known = [defender for defender in sorted(week.seen) if defender in heights and week.seen[defender][1] > 0]
    if not known:
        return ()
    by_role = np.array(
        [np.multiply(*defender_shares(week, scores, defender, k)) for defender in known], dtype=float
    )
    tall = np.array([heights[defender] for defender in known], dtype=float)
    of_role = by_role.sum(axis=0)
    average = tall @ by_role / np.where(of_role > 0, of_role, 1.0)
    return tuple(
        (round(float(part), fits.DECIMALS), round(float(height), fits.DECIMALS))
        for part, height in zip(of_role / of_role.sum(), average, strict=True)
    )


def pooled(by_season: Mapping[int, Sequence[float]], season: int) -> tuple[float, float] | None:
    """The mean of a player's games of this season and last, last season's counting for half, with
    the games behind it counted the same way, or None where he has neither. A first game of a season
    moves the mean by its share of the games, not all the way. The seasons are added oldest first,
    whatever order they come in, so the sum is the same each time."""
    total = weight = 0.0
    for year, games in sorted(by_season.items()):
        counts = 1.0 if year == season else LAST_SEASON
        total += counts * math.fsum(games)
        weight += counts * len(games)
    if weight <= 0:
        return None
    return round(total / weight, fits.DECIMALS), round(weight, fits.DECIMALS)


def _presence(asked: Asked) -> tuple[dict[int, int], dict[int, tuple[float, float] | None]]:
    """Each roster player's team, and the possessions he guarded in a game he guarded anybody with
    the games behind it: over his games of this season and last, last season's for half, and None
    where he has neither."""
    teams: dict[int, int] = {}
    for team, player in asked.known.rows(queries.ROSTERS_OF, [asked.game.game_id]):
        teams[int(player)] = int(team)
    games: defaultdict[int, defaultdict[int, list[float]]] = defaultdict(lambda: defaultdict(list))
    for team, player, _, year, possessions in asked.known.rows(
        queries.GUARDED_BY_ROSTERS, [asked.game.game_id]
    ):
        teams.setdefault(int(player), int(team))
        games[int(player)][int(year)].append(_number(possessions))
    season = asked.game.season
    presence = {player: pooled(games.get(player, {}), season) for player in teams}
    return teams, presence


def assignments(
    teams: Mapping[int, int],
    shares: Mapping[int, Sequence[float]],
    presence: Mapping[int, tuple[float, float] | None],
    guarded: Mapping[int, Mapping[int, float]],
    scores: Mapping[int, Position],
    k: float,
) -> dict[int, tuple[tuple[int, float], ...]]:
    """For each player on offense, the chance each defender on the other team is the one guarding
    him: each defender's possessions in a game times his share against the player's roles, over the
    sum of that across the defenders, moved toward the shares of their past meetings by ``k``
    possessions. A defender with no possessions in a game is left out."""
    found: dict[int, tuple[tuple[int, float], ...]] = {}
    for attacker, team in sorted(teams.items()):
        role = np.asarray(_role(scores, attacker))
        expected: dict[int, float] = {}
        for defender in sorted(teams):
            here = presence.get(defender)
            if teams[defender] != team and here is not None and here[0] > 0:
                expected[defender] = here[0] * float(role @ np.asarray(shares[defender]))
        total = math.fsum(expected.values())
        if total <= 0:
            continue
        met = {d: guarded.get(d, {}).get(attacker, 0.0) for d in expected}
        seen = math.fsum(met.values())
        weights = {d: (met[d] + k * expected[d] / total) / (seen + k) for d in expected}
        found[attacker] = tuple(
            sorted(
                ((d, round(w, fits.DECIMALS)) for d, w in weights.items()),
                key=lambda pair: (-pair[1], pair[0]),
            )
        )
    return found


@feature("D8", tuned=(MEETING_K, FOULER_LEAN, RIM_LEAN))
def defensive_assignments(asked: Asked) -> Iterator[Value | Given]:
    """Defensive assignments (D8): for each player on the two rosters, ``guards_guard_share``,
    ``guards_wing_share`` and ``guards_big_share``, the shares of the possessions he guards against
    each role, with the possessions behind them as their sample, and ``guarded_per_game``, the
    possessions he guards in a game, with its games as its sample, missing for a player the matchup
    box score hasn't had this season or last. Both read this season and last, last season's for half,
    so a first game of a season moves them only by its share. With them the table ``Assignments``, and
    for the game ``fouler_lean`` and ``rim_lean``, how far the possession model leans who is charged with
    a shooting foul and what the five do to the twos at the rim to the one guarding the player."""
    season, k = asked.game.season, fits.penalty_of(asked)
    scores = positions(asked)

    def read() -> _Week:
        rows = asked.known.rows(
            queries.MATCHUP_TOTALS, [season - SEASONS + 1, season, refit_day(asked.cutoff)]
        )
        return week_of([(int(y), int(d), int(o), _number(pp)) for y, d, o, pp, _, _ in rows], scores, season)

    week = asked.known.weekly(("who guards whom", season), read)
    usual = asked.known.weekly(
        ("how tall who guards each role is", season, k),
        lambda: usual_heights(
            week, scores, {int(one): float(tall) for one, tall in asked.known.rows(queries.HEIGHTS)}, k
        ),
    )
    teams, presence = _presence(asked)
    shares = {player: defender_shares(week, scores, player, k) for player in sorted(teams)}
    for player, team in sorted(teams.items(), key=lambda pair: (pair[1], pair[0])):
        mine, behind = shares[player]
        for role, share in zip(POSITIONS, mine, strict=True):
            yield asked.value(share_name(role), share, team_id=team, player_id=player, sample=behind)
        here = presence[player]
        yield asked.value(
            "guarded_per_game",
            None if here is None else here[0],
            team_id=team,
            player_id=player,
            sample=None if here is None else here[1],
        )
    for lean in (FOULER_LEAN, RIM_LEAN):
        yield asked.value(lean, asked.tuned(lean))
    guarded_by = assignments(
        teams, {p: s for p, (s, _) in shares.items()}, presence, week.guarded, scores, asked.tuned(MEETING_K)
    )
    yield asked.table(
        Assignments(POSITIONS, week.league, {p: s for p, (s, _) in shares.items()}, guarded_by, usual)
    )


# F6: the size mismatch.


@dataclass(frozen=True)
class _Mismatch:
    """F6's fit: the slope of each of ``SLOPES`` for each inch, each player's usual edge of each
    season with the possessions behind it, the edge his slopes are read from, and his usual edge of
    this season and last together, last season's possessions counting for half, as the game is
    given it."""

    slopes: dict[str, float]
    usual: dict[tuple[int, int], tuple[float, float]]
    pooled: dict[int, tuple[float, float]]


def _logit(won: float, tried: float, prior: float) -> float:
    return fits.log_odds((won + _OWN_K * prior) / (tried + _OWN_K))


def _fit_mismatch(asked: Asked) -> _Mismatch:
    season, k = asked.game.season, fits.penalty_of(asked)
    day = refit_day(asked.cutoff)
    heights = {int(player): float(height) for player, height in asked.known.rows(queries.HEIGHTS)}
    edges: dict[tuple[int, str, int], tuple[float, float]] = {}
    usual_sums: defaultdict[tuple[int, int], list[float]] = defaultdict(lambda: [0.0, 0.0])
    for year, game_id, player, possessions, inches in asked.known.rows(
        queries.GUARDED_HEIGHTS, [season - SEASONS + 1, season, day]
    ):
        guarded, summed = _number(possessions), _number(inches)
        tall = heights.get(int(player))
        if tall is None or guarded <= 0:
            continue
        edge = tall - summed / guarded
        edges[int(year), str(game_id), int(player)] = (edge, guarded)
        usual_sums[int(year), int(player)][0] += edge * guarded
        usual_sums[int(year), int(player)][1] += guarded
    usual = {
        key: (round(total / many, fits.DECIMALS), round(many, fits.DECIMALS))
        for key, (total, many) in usual_sums.items()
        if many > 0
    }
    both: defaultdict[int, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for (year, player), (total, many) in usual_sums.items():
        part = 1.0 if year == season else LAST_SEASON
        both[player][0] += part * total
        both[player][1] += part * many
    pooled_edges = {
        player: (round(total / many, fits.DECIMALS), round(many, fits.DECIMALS))
        for player, (total, many) in sorted(both.items())
        if many > 0
    }
    shots = asked.known.rows(
        queries.SHOTS_BY_PLAYER_GAME, [season - SEASONS + 1, season, day, *garbage_time_rule()]
    )
    # Each player's own rates of each season, and the league's.
    own: defaultdict[tuple[int, int], np.ndarray] = defaultdict(lambda: np.zeros(8))
    for year, _, player, *counts in shots:
        own[int(year), int(player)] += np.asarray(counts, dtype=float)
    league = np.sum(list(own.values()), axis=0) if own else np.zeros(8)
    # The successes and trials of each slope, as places in the counts: attempts, threes, twos, rim,
    # clean at the rim, made, clean elsewhere, made.
    places = {THREE: (1, 0), RIM_MAKE: (5, 4), OTHER_MAKE: (7, 6)}
    slopes: dict[str, float] = {}
    for outcome, (won_at, tried_at) in places.items():
        usual_rate = league[won_at] / league[tried_at] if league[tried_at] > 0 else 0.5
        along, won, tried, offsets = [], [], [], []
        for year, game_id, player, *counts in shots:
            key = (int(year), str(game_id), int(player))
            if key not in edges or (int(year), int(player)) not in usual:
                continue
            if not counts[tried_at]:
                continue
            weight = 1.0 if int(year) == season else LAST_SEASON
            mine = own[int(year), int(player)]
            along.append(edges[key][0] - usual[int(year), int(player)][0])
            won.append(weight * float(counts[won_at]))
            tried.append(weight * float(counts[tried_at]))
            offsets.append(_logit(float(mine[won_at]), float(mine[tried_at]), usual_rate))
        slopes[outcome] = fits.slope(
            np.asarray(along), np.asarray(won), np.asarray(tried), np.asarray(offsets), k
        )
    return _Mismatch(slopes, usual, pooled_edges)


def expected_height(usual: Sequence[Sequence[float]], role: Sequence[float]) -> float | None:
    """How tall whoever guards a player of some roles usually is, from ``Assignments.usual``. None where
    it has nothing for them."""
    if not usual:
        return None
    parts = [score * part for score, (part, _) in zip(role, usual, strict=True)]
    whole = math.fsum(parts)
    if whole <= 0:
        return None
    return math.fsum(part * height for part, (_, height) in zip(parts, usual, strict=True)) / whole


@feature("F6", needs=("D8", "P2", "P3"))
def size_mismatch(asked: Asked) -> Iterator[Value]:
    """Size mismatch (F6): for each player on the two rosters with a height, ``height_edge``, how many
    inches taller he is than the defenders D8 expects on him, each by his chance of being the one,
    and ``primary_height_edge``, than the likeliest of them. Each is missing where no defender with a
    height is expected on him. ``usual_height_edge`` is his edge over the defenders who guarded him
    this season and last, last season's possessions counting for half, with the possessions behind
    it: a first game of a season moves it only by its share. The slopes are read from each season's
    own usual edge.

    ``usual_expected_edge`` is his edge over whoever D8's shares put on players of his roles across the
    league. The box score's usual edge can't be set against what D8 expects: D8 spreads a big's defenders
    over the whole five more than the box score does, so he would have an edge above his usual every
    night, and a guard one below. An edge on the floor is set against this one, which is spread alike.

    The game has ``three_per_inch``, ``rim_make_per_inch`` and ``other_make_per_inch``: how far the log
    odds of a three, of a make at the rim and of a make elsewhere move for each inch a game's edge is
    above the player's usual one.
    """
    fitted = fits.fitted_once(asked, _fit_mismatch)
    for outcome in SLOPES:
        yield asked.value(f"{outcome}_per_inch", fitted.slopes[outcome])
    table = asked.table_of("D8", Assignments)
    heights: dict[int, float] = {}
    teams: dict[int, int] = {}
    for value in asked.built.get("P2", ()):
        if value.name == "height_in" and value.player_id is not None and value.team_id is not None:
            teams[value.player_id] = value.team_id
            if value.number is not None:
                heights[value.player_id] = value.number
    roles: defaultdict[int, dict[str, float]] = defaultdict(dict)
    for value in asked.built.get("P3", ()):
        if value.name in POSITIONS and value.player_id is not None and value.number is not None:
            roles[value.player_id][value.name] = value.number
    for player, team in sorted(teams.items(), key=lambda pair: (pair[1], pair[0])):
        own = heights.get(player)
        guarded = table.guarded_by.get(player, ()) if table is not None else ()
        known = [(d, w) for d, w in guarded if d in heights]
        weight = math.fsum(w for _, w in known)
        edge = primary = None
        if own is not None and weight > 0:
            edge = round(own - math.fsum(w * heights[d] for d, w in known) / weight, fits.DECIMALS)
            primary = round(own - heights[known[0][0]], fits.DECIMALS)
        yield asked.value("height_edge", edge, team_id=team, player_id=player)
        yield asked.value("primary_height_edge", primary, team_id=team, player_id=player)
        role = [roles[player].get(name, 1 / len(POSITIONS)) for name in POSITIONS]
        across = expected_height(table.usual, role) if table is not None else None
        yield asked.value(
            "usual_expected_edge",
            None if own is None or across is None else round(own - across, fits.DECIMALS),
            team_id=team,
            player_id=player,
        )
        usual = fitted.pooled.get(player)
        yield asked.value(
            "usual_height_edge",
            None if usual is None else usual[0],
            team_id=team,
            player_id=player,
            sample=None if usual is None else usual[1],
        )
