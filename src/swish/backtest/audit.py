"""The nightly residual audit: the misses too large for chance, and what each was a miss of.

The design is in the Backtest and scoring tab, under "Finding where the error comes from": "the nightly
residual audit separates structural misses (minutes, usage and chances) from shooting variance, so a
night of hot shooting doesn't trigger a model change." What was chosen is in
docs/decisions/2026-12-30-the-residual-audit-and-the-drift-alarm.md.

``audit_days`` is the last part of ``swish backtest live``, over the days it has just scored:

- **Which run.** One run a game: its pre-tip run, or without one its afternoon run, or its morning run.
  It is the newest of its cutoff that passed its checks, and one whose inputs were out of date is
  passed over. Three runs of a game miss the same players, and would say so three times.
- **What is flagged.** The margin and the total, and for each player who played his minutes, points,
  rebounds, assists, threes and the sum of the first three counts. A miss is what happened less the
  projected mean, over the standard deviation of the simulated games, and one of 2.5 or more either
  way is flagged. A statistic with little range, such as the threes of a player who takes few, is
  flagged only where the miss is 3 or more as well.
- **Structural or shooting** (``_kind_of_player`` and ``_kind_of_game``). A miss of minutes, rebounds or
  assists is structural. A miss of points or threes is structural where the player's minutes or his
  shots (for his threes, the threes he took) were off the same way, and shooting where he took about the
  shots he was expected to and they fell or didn't. A game's margin or total is shooting where most of
  the miss is points made or lost on the shots taken, and structural where it is the possessions, the
  turnovers and the rebounds.
- **What a person wrote stays.** The last days are audited again each morning, so a box score corrected
  since changes a flag's numbers. The reviewed mark and the note are never written here. A flag that no
  longer holds is taken away, unless somebody has reviewed it or written a note on it.

The database is visited once to read the days and once to write the flags.
"""

import math
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

import duckdb

from swish.backtest import queries
from swish.backtest.bets import Results
from swish.backtest.clv import read_results
from swish.backtest.pairs import GAME, GAME_STATS
from swish.common import Paths
from swish.common.runs import AFTERNOON, MORNING, PRE_TIP
from swish.db import transaction, visit
from swish.pricer.stats import MINUTES

__all__ = [
    "AUDITED_STATS",
    "FLAG_AT",
    "PREFERRED",
    "SHOOTING",
    "STRUCTURAL",
    "Audited",
    "Miss",
    "audit_days",
]

Kind = Literal["structural", "shooting"]
STRUCTURAL: Kind = "structural"
SHOOTING: Kind = "shooting"

# The cutoffs in the order a game's audited run is chosen.
PREFERRED = (PRE_TIP, AFTERNOON, MORNING)
# A player's statistics that are audited.
AUDITED_STATS = (MINUTES, "points", "rebounds", "assists", "threes_made", "points_rebounds_assists")
# Of those, the ones that shooting can explain.
_SCORING = ("points", "threes_made", "points_rebounds_assists")

# A miss of this many standard deviations is flagged.
FLAG_AT = 2.5
# A statistic that ranges by less than this has to be missed by ``LEAST_MISS`` as well.
LEAST_SD, LEAST_MISS = 0.75, 3.0
# Minutes this many standard deviations off, or a share this far from the shots expected, on the same
# side as the miss, make a scoring miss structural.
MINUTES_OFF, SHOTS_OFF = 1.5, 0.35
# The share of a game's miss that has to be shooting for the miss to be.
MOSTLY = 0.5

_SHOTS, _THREES = "field_goals_attempted", "threes_attempted"


@dataclass(frozen=True)
class Miss:
    """One projection set against what happened, as a row of output.residual_flags without what a person
    says of it. ``z_score`` is above zero where more happened than was projected."""

    run_id: str
    game_id: str
    entity_id: str
    stat_name: str
    projected: float
    actual: float
    sd: float
    kind: Kind

    @property
    def z_score(self) -> float:
        return (self.actual - self.projected) / self.sd

    @property
    def key(self) -> tuple[str, str, str]:
        return self.run_id, self.entity_id, self.stat_name

    @property
    def is_flagged(self) -> bool:
        if abs(self.z_score) < FLAG_AT:
            return False
        return self.sd >= LEAST_SD or abs(self.actual - self.projected) >= LEAST_MISS


@dataclass
class Audited:
    """What the audit of some days found: how many games had a run to audit, and the flagged misses."""

    games: int = 0
    flagged: list[Miss] = field(default_factory=list)

    @property
    def kinds(self) -> Counter[str]:
        return Counter(miss.kind for miss in self.flagged)


@dataclass(frozen=True)
class _Projected:
    """A stored projection: the mean, how far the simulated games ranged, and for a player the share of
    them he took the floor in, which his mean is over."""

    mean: float
    sd: float | None
    p_plays: float


@dataclass(frozen=True)
class _Shots:
    """Shots, taken or expected."""

    fgm: float = 0.0
    fga: float = 0.0
    fg3m: float = 0.0
    fg3a: float = 0.0
    ftm: float = 0.0
    fta: float = 0.0

    def __add__(self, other: "_Shots") -> "_Shots":
        return _Shots(
            self.fgm + other.fgm, self.fga + other.fga, self.fg3m + other.fg3m, self.fg3a + other.fg3a,
            self.ftm + other.ftm, self.fta + other.fta,
        )  # fmt: skip


@dataclass
class _Game:
    """One game as it is audited: its run, what the run projected by entity and statistic, what
    happened, the home and the away team, and everyone in the box score with his team and his shots."""

    game_id: str
    run_id: str
    teams: tuple[int, int]
    results: Results
    projected: dict[tuple[str, str, str], _Projected] = field(default_factory=dict)
    # By player: his team, and his shots if he played.
    box: dict[int, tuple[int, _Shots | None]] = field(default_factory=dict)
    possessions: dict[int, int] = field(default_factory=dict)


# What a miss was of.


def _shots_off(game: _Game, player_id: int, stat: str, above: bool) -> bool:
    """Whether a player's shots were off by ``SHOTS_OFF`` on the same side as a miss: more than he was
    expected to take where he scored more, and fewer where he scored less. The shots behind his threes are
    the threes he took, since he can take twice as many of those and no more shots."""
    of_threes = stat == "threes_made"
    expected = game.projected.get(("player", str(player_id), _THREES if of_threes else _SHOTS))
    _, taken = game.box.get(player_id, (0, None))
    if expected is None or expected.mean <= 0 or taken is None:
        return False
    apart = (taken.fg3a if of_threes else taken.fga) / expected.mean - 1
    return apart >= SHOTS_OFF if above else apart <= -SHOTS_OFF


def _kind_of_player(
    game: _Game, player_id: int, stat: str, projected: _Projected, actual: float, minutes: float
) -> Kind:
    """What a player's miss was of. A scoring miss is structural where his minutes were off either way:
    what he scored in another role says little of how he shoots."""
    if stat not in _SCORING:
        return STRUCTURAL
    expected = game.projected.get(("player", str(player_id), MINUTES))
    if expected is not None and expected.sd and abs(minutes - expected.mean) / expected.sd >= MINUTES_OFF:
        return STRUCTURAL
    return STRUCTURAL if _shots_off(game, player_id, stat, actual > projected.mean) else SHOOTING


def _expected_shots(game: _Game, team_id: int) -> _Shots | None:
    """The shots a team was expected to take: each of its players' if he plays, times his chance of
    playing. None where the run has none, as a stage 1 run hasn't."""
    whole, found = _Shots(), False
    for player_id, (team, _) in game.box.items():
        if team != team_id:
            continue
        line = {
            name: game.projected.get(("player", str(player_id), stat))
            for name, stat in (
                ("fgm", "field_goals_made"), ("fga", _SHOTS), ("fg3m", "threes_made"),
                ("ftm", "free_throws_made"), ("fta", "free_throws_attempted"),
            )
        }  # fmt: skip
        if line["fgm"] is None or line["fga"] is None:
            continue
        found = True
        whole += _Shots(**{name: one.mean * one.p_plays for name, one in line.items() if one is not None})
    return whole if found and whole.fga > 0 else None


def _points_from_shooting(taken: _Shots, expected: _Shots) -> float:
    """The points a team made over what its own shots would have brought at the expected shares: from the
    floor by effective field goal percentage, and at the line."""
    expected_floor = 2 * (expected.fgm + 0.5 * expected.fg3m) / expected.fga
    from_floor = 2 * (taken.fgm + 0.5 * taken.fg3m) - taken.fga * expected_floor
    if expected.fta <= 0:
        return from_floor
    return from_floor + taken.ftm - taken.fta * expected.ftm / expected.fta


def _points_from_pace(game: _Game, team_id: int) -> float | None:
    """The points a team made or lost by having more or fewer possessions than projected, at the points
    a possession it was projected to score."""
    possessions = game.projected.get(("team", str(team_id), "possessions"))
    points = game.projected.get(("team", str(team_id), "points"))
    had = game.possessions.get(team_id)
    if possessions is None or points is None or had is None or possessions.mean <= 0:
        return None
    return (had - possessions.mean) * points.mean / possessions.mean


def _kind_of_game(game: _Game, stat: str, miss: float) -> Kind:
    """What a miss of the margin or the total was of. The points each team made over what its own shots
    were expected to bring are shooting. The rest of the miss is the shots themselves, which the pace,
    the turnovers, the rebounds and the fouls decide. Where the run has no shots to compare, the miss is
    structural if the possessions explain most of it, and shooting if they don't. With neither to go
    by it is structural, so that somebody looks at it."""
    signs = (1.0, 1.0 if stat == "total" else -1.0)
    shooting, pace = 0.0, 0.0
    shots_known = pace_known = True
    for sign, team_id in zip(signs, game.teams, strict=True):
        taken = _Shots()
        for team, shots in game.box.values():
            if team == team_id and shots is not None:
                taken += shots
        expected = _expected_shots(game, team_id)
        if expected is None or taken.fga <= 0:
            shots_known = False
        else:
            shooting += sign * _points_from_shooting(taken, expected)
        from_pace = _points_from_pace(game, team_id)
        if from_pace is None:
            pace_known = False
        else:
            pace += sign * from_pace
    if shots_known:
        return SHOOTING if shooting / miss >= MOSTLY else STRUCTURAL
    if pace_known:
        return STRUCTURAL if pace / miss >= MOSTLY else SHOOTING
    return STRUCTURAL


def _misses(game: _Game) -> list[Miss]:
    """Every audited projection of a game with a range, set against what happened."""
    found: list[Miss] = []

    def add(entity: str, stat: str, projected: _Projected | None, actual: float | None, kind: Kind) -> None:
        if projected is not None and projected.sd and actual is not None:
            found.append(
                Miss(
                    game.run_id, game.game_id, entity, stat, projected.mean, actual, projected.sd, kind
                )
            )  # fmt: skip

    for stat, actual in zip(GAME_STATS, (game.results.margin, game.results.total), strict=True):
        projected = game.projected.get((GAME, game.game_id, stat))
        if projected is not None and actual != projected.mean:
            add(GAME, stat, projected, actual, _kind_of_game(game, stat, actual - projected.mean))
    for player_id, line in game.results.players.items():
        for stat in AUDITED_STATS:
            projected, did = game.projected.get(("player", str(player_id), stat)), line.get(stat)
            if projected is not None and did is not None:
                kind = _kind_of_player(game, player_id, stat, projected, did, line[MINUTES])
                add(str(player_id), stat, projected, did, kind)
    return found


# The database.


def _read(
    db: duckdb.DuckDBPyConnection, first: date, last: date
) -> tuple[list[_Game], set[tuple[str, str, str]]]:
    """The finished games of some days that have a run to audit, and the flags of theirs that somebody
    has reviewed or written a note on."""
    chosen = db.execute(queries.AUDITED_RUNS, [first, last, list(PREFERRED)]).fetchall()
    game_ids = [str(game_id) for game_id, _ in chosen]
    if not game_ids:
        return [], set()
    results = read_results(db, game_ids)
    teams = {
        str(game_id): (int(home), int(away))
        for game_id, home, away in db.execute(queries.TEAMS_OF_GAMES, [game_ids]).fetchall()
    }
    games = {
        str(run_id): _Game(str(game_id), str(run_id), teams[str(game_id)], results[str(game_id)])
        for game_id, run_id in chosen
    }
    for run_id, kind, entity, stat, mean, sd, p_plays in db.execute(
        queries.AUDITED_PROJECTIONS, [list(games)]
    ).fetchall():
        games[str(run_id)].projected[str(kind), str(entity), str(stat)] = _Projected(
            float(mean),
            None if sd is None or not math.isfinite(sd) else float(sd),
            1.0 if p_plays is None else float(p_plays),
        )
    by_game = {game.game_id: game for game in games.values()}
    for game_id, team_id, player_id, played, *shots in db.execute(queries.SHOTS_TAKEN, [game_ids]).fetchall():
        by_game[game_id].box[int(player_id)] = (
            int(team_id), _Shots(*(float(one) for one in shots)) if played else None,
        )  # fmt: skip
    for game_id, team_id, had in db.execute(queries.POSSESSIONS_HAD, [game_ids]).fetchall():
        by_game[game_id].possessions[int(team_id)] = int(had)
    reviewed = {
        (str(run_id), str(entity), str(stat))
        for run_id, entity, stat in db.execute(queries.REVIEWED_FLAGS, [game_ids]).fetchall()
    }
    return list(games.values()), reviewed


def _write(db: duckdb.DuckDBPyConnection, game_ids: Sequence[str], rows: Sequence[Miss]) -> None:
    columns: Mapping[str, list[object]] = defaultdict(list)
    for miss in rows:
        for name in ("run_id", "game_id", "entity_id", "stat_name", "projected", "actual", "z_score", "kind"):
            columns[name].append(getattr(miss, name))
    with transaction(db):
        db.execute(
            queries.DROP_FLAGS,
            [list(game_ids), columns["run_id"], columns["entity_id"], columns["stat_name"]],
        )
        if rows:
            db.execute(queries.WRITE_FLAGS, list(columns.values()))


def audit_days(paths: Paths, first: date, last: date) -> Audited:
    """Audit the finished games from one day to another and write the flagged misses to
    output.residual_flags, in place of the numbers a game's flags had. A game with no result yet, or
    with no run at a cutoff that passed its checks on inputs that were up to date, isn't audited."""
    with visit(paths) as db:
        games, reviewed = _read(db, first, last)
    if not games:
        return Audited()
    misses = [miss for game in games for miss in _misses(game)]
    flagged = [miss for miss in misses if miss.is_flagged]
    # A flag somebody has looked at keeps its row, and the row has the numbers as they are now.
    kept = [miss for miss in misses if not miss.is_flagged and miss.key in reviewed]
    with visit(paths) as db:
        _write(db, [game.game_id for game in games], [*flagged, *kept])
    return Audited(len(games), flagged)
