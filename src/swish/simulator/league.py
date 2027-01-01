"""Step S2's check: the loop at the league's rates on real rotations, set against the league.

The design is in the Simulator tab, step S2: "The loop, with real rotations replayed and every
player at league rates. Passes when every check passes, league pace, scoring, free throw and
rebound rates are matched, and the speed target is measured on the MacBook." What was chosen here
is in docs/decisions/2026-12-11-the-loop-at-league-rates.md.

Three things are read from a season's games that are final and have their play-by-play loaded:

- ``count_rates``: the league's rates, counted from the season's chances (``core.chances``) and
  its box scores. This is counting, not fitting: every rate is one count over another.
- ``games_of``: each game with its stints, from which its roster and plan are made.
- ``box_scores``: each team's line in each game, which the simulated games are set against.

``compare`` then plays each game's rotation at those rates and sets what the simulated teams did
for each 48 minutes against what the real ones did. The loop is handed the league's own rates, so a
gap here isn't a model's error: it is something the loop counts twice, drops or gives to the wrong
team.

**How the rates are counted.** A chance the horn ended is left out, and so is the time it took: a
period's chances are the others. Of those:

- ``lost`` is a chance that ends with the ball going over and nothing charged: a jump ball lost,
  the offense's own foul with no turnover, a heave credited to the team, a break the feed doesn't
  explain.
- A fouled attempt that missed has its zone from the foul's place on the floor. Where the feed has
  none, it is shared among the zones worth as much, as the fouled misses with a zone fall.
- A make with a free throw after it is a fouled make, whether or not the foul was called a
  shooting foul.
- A rebound is ``dead_kept`` where a miss has no rebound and the possession goes on, and
  ``dead_lost`` where it has none and the possession ends. For a missed last free throw the two are
  counted on the fouled shots whose free throws all missed, the only trips whose last free throw
  is known to have missed.
- A trip for a foul away from a shot keeps the ball when it has no rebound and the possession goes
  on: the flagrant, clear-path and take fouls, which give free throws and the ball.
- Fouls by the offense are what the box scores' personal fouls leave once the defense's are taken
  out. They are all charged as a player's own foul on a dead-ball turnover, the offensive foul. A
  loose-ball foul by the offense is a few of them, and is charged the same way.
- A technical foul's free throws are what the box scores' free throws leave once the chances' are
  taken out.
"""

import os
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from datetime import time as time_of_day

import duckdb
import numpy as np

from swish.common import EASTERN, Paths
from swish.features import Context, Registry, context_from
from swish.features.flow import WINDOW_SECONDS
from swish.features.known import Known
from swish.simulator import loop, output, queries, seeds
from swish.simulator.checks import Check, check
from swish.simulator.errors import SimulatorError
from swish.simulator.output import Simulations
from swish.simulator.rates import (
    DEAD_KEPT,
    DEAD_LOST,
    FREE_THROW_CASE,
    MOST_TRIP_SHOTS,
    REBOUND_CASES,
    REBOUND_OUTCOMES,
    START_TYPES,
    ZONE_VALUES,
    ZONES,
    LeagueRates,
    at_league_rates,
)
from swish.simulator.rotation import (
    OVERTIME_STEPS,
    QUARTERS,
    REGULATION_STEPS,
    STEP_SECONDS,
    Plan,
    Roster,
    Stint,
    replayed,
)
from swish.simulator.stage3 import Stage3

REGULAR = "regular"
# The longest chance counted by its own length. The few longer ones are counted as this long.
MOST_TENTHS = 600
_CREDITED = ("offensive", "defensive", "team_offensive", "team_defensive")
_SHOT_ENDS = ("made_fg", "missed_fg")
_LOST_ENDS = ("jump_ball", "foul", "unlogged")
REGULATION_MINUTES = 48.0

# What a team's box score line holds, in the order ``queries.TEAM_LINES`` gives it.
BOX_STATS = (
    "points", "possessions", "fgm", "fga", "fg3m", "fg3a", "ftm", "fta", "oreb", "dreb", "ast", "stl",
    "blk", "tov", "pf",
)  # fmt: skip


def _ratio(over: float, under: float, name: str) -> float:
    if under <= 0:
        raise SimulatorError(
            f"The games counted have nothing to work out the league's {name} from. Count more games."
        )
    return min(max(over / under, 0.0), 1.0)


def _spread(known: np.ndarray, unknown: Sequence[float], like: np.ndarray) -> np.ndarray:
    """Counts by zone, with those of an unknown zone shared among the zones worth as much: as the
    known ones fall, or as ``like`` falls where there are none."""
    whole = known.astype(float).copy()
    for value, count in zip((2, 3), unknown, strict=True):
        if not count:
            continue
        of_value = np.array([worth == value for worth in ZONE_VALUES])
        for basis in (known, like, np.ones(len(ZONES))):
            weights = np.where(of_value, basis, 0.0)
            if weights.sum() > 0:
                whole += count * weights / weights.sum()
                break
    return whole


def _shares_of(counts: np.ndarray) -> tuple[float, ...]:
    return tuple(float(share) for share in counts / counts.sum())


def _lengths_by_start(
    starts: Sequence[tuple[str, int, int]], usual: np.ndarray | None = None
) -> tuple[np.ndarray, np.ndarray]:
    """Counts of chances by how each started and how many tenths it took, as arrays: over every start,
    and for each of ``START_TYPES``, where one with none is given ``usual``, or those over every
    start."""
    by_start = np.zeros((len(START_TYPES), MOST_TENTHS + 1))
    place_of = {name: place for place, name in enumerate(START_TYPES)}
    for start_type, tenths, chances in starts:
        if start_type in place_of:
            by_start[place_of[start_type], min(max(int(tenths), 0), MOST_TENTHS)] += chances
    whole = by_start.sum(axis=0)
    by_start[by_start.sum(axis=1) == 0] = whole if usual is None else usual
    return whole, by_start


def rates_from(
    chances: Sequence[tuple],
    lengths: Sequence[tuple[int, int]],
    box: Sequence[tuple],
    games: int,
    periods: int,
    source: str,
    starts: Sequence[tuple[str, int, int]] = (),
    early: Sequence[tuple[str, int, int]] = (),
    heaves: bool = True,
) -> LeagueRates:
    """The league's rates from the counts ``queries.CHANCES`` and ``queries.CHANCE_LENGTHS`` give,
    the box score lines of the same games, and how many games and periods they are. ``starts`` are
    the lengths by how each chance started, as ``queries.CHANCE_LENGTHS_BY_START`` gives them; a
    start type with none is given the lengths of every chance. ``early`` are the same of the chances
    that began before their period's last shot clock. Without ``heaves`` a chance that ended
    in one is among those a period holds and in no other rate, for a loop that draws them apart, as
    stage 3's end of a period does.

    Raises SimulatorError where the games have too little to count a rate from.
    """
    zone_place = {zone: place for place, zone in enumerate(ZONES)}
    by_zone: defaultdict[str, np.ndarray] = defaultdict(lambda: np.zeros(len(ZONES)))
    unknown: defaultdict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    rebounds = np.zeros((len(REBOUND_CASES), len(REBOUND_OUTCOMES)))
    count: defaultdict[str, float] = defaultdict(float)
    trip_shots = np.zeros(MOST_TRIP_SHOTS)
    for (
        end_type, has_player, zone, shot_value, is_made, is_shooting_foul, turnover_type, is_assisted,
        is_blocked, rebound_type, is_kept, fta, ftm, other_fouls, is_regulation, is_heave,
        chances_counted,
    ) in chances:  # fmt: skip
        n = float(chances_counted)
        # A make with a free throw after it is an and-one, whatever the foul was called.
        and_one = end_type == "made_fg" and fta > 0 and not is_shooting_foul
        if is_heave and not heaves:
            count["in_regulation"] += n * bool(is_regulation)
            count["heave_fta"] += n * fta
            count["heave_ftm"] += n * ftm
            count["heave_pf"] += n * (other_fouls + bool(is_shooting_foul) + (and_one and not other_fouls))
            continue
        count["fta"] += n * fta
        count["ftm"] += n * ftm
        count["other_fouls"] += n * other_fouls
        if end_type == "period_end":
            count["cut"] += n
            continue
        count["in_regulation"] += n * bool(is_regulation)
        count["chances"] += n
        fouled_miss = end_type == "free_throws" and is_shooting_foul
        trip = end_type == "free_throws" and not is_shooting_foul
        shot = (end_type in _SHOT_ENDS and has_player) or fouled_miss
        if end_type in _LOST_ENDS or (end_type in _SHOT_ENDS and not has_player):
            count["lost"] += n
        elif end_type == "turnover" and not has_player:
            count["team_turnover"] += n
        elif end_type == "turnover":
            count["turnover"] += n
            count["live" if turnover_type == "live" else "dead"] += n
        elif trip:
            count["trip"] += n
            trip_shots[min(max(fta, 1), MOST_TRIP_SHOTS) - 1] += n
            count["trip_keeps"] += n * (rebound_type is None and is_kept)
            # The foul that sent him to the line is among the chance's other fouls.
            count["other_fouls"] -= n * (other_fouls > 0)
        elif shot:
            fouled = bool(is_shooting_foul) or and_one
            # A foul that wasn't a shooting foul is among the chance's other fouls, like a trip's.
            count["other_fouls"] -= n * (and_one and other_fouls > 0)
            kind = ("fouled_" if fouled else "clean_") + ("made" if is_made else "missed")
            value = shot_value if shot_value in (2, 3) else (3 if fta == 3 else 2)
            count[f"fouled_{value}"] += n * fouled
            count[f"fouled_made_{value}"] += n * (fouled and is_made)
            if zone in zone_place:
                by_zone[kind][zone_place[zone]] += n
                if is_made:
                    by_zone["made"][zone_place[zone]] += n
                    by_zone["assisted"][zone_place[zone]] += n * is_assisted
                elif not fouled:
                    by_zone["blocked"][zone_place[zone]] += n * is_blocked
            else:
                unknown[kind][value - 2] += n
            if end_type == "missed_fg" and zone in zone_place:
                fell = (
                    _CREDITED.index(rebound_type)
                    if rebound_type in _CREDITED
                    else (DEAD_KEPT if is_kept else DEAD_LOST)
                )
                rebounds[zone_place[zone], fell] += n
        if fta > 0 and rebound_type in _CREDITED:
            rebounds[FREE_THROW_CASE, _CREDITED.index(rebound_type)] += n
        if fta > 0 and ftm == 0 and is_shooting_foul:
            count["all_missed"] += n
            if rebound_type is None:
                count["all_missed_kept" if is_kept else "all_missed_lost"] += n

    if not count["chances"] or games < 1 or periods < 1:
        raise SimulatorError("No chance was counted, so there are no rates. Is the play-by-play loaded?")
    attempts = by_zone["clean_made"] + by_zone["clean_missed"]
    kinds = {
        kind: _spread(by_zone[kind], unknown[kind], attempts)
        for kind in ("clean_made", "clean_missed", "fouled_made", "fouled_missed")
    }
    clean = kinds["clean_made"] + kinds["clean_missed"]
    fouled = kinds["fouled_made"] + kinds["fouled_missed"]
    shots = clean + fouled
    for place, zone in enumerate(ZONES):
        if clean[place] <= 0 or rebounds[place].sum() <= 0 or by_zone["made"][place] <= 0:
            raise SimulatorError(f"The games counted have no shot from the {zone}. Count more games.")
    # A missed last free throw: dead as often as the fouled shots whose free throws all missed
    # were, and otherwise rebounded as the free throws with a rebound were.
    dead = [
        _ratio(count[name], count["all_missed"], "rebounds of a missed free throw")
        if count["all_missed"]
        else 0.0
        for name in ("all_missed_kept", "all_missed_lost")
    ]
    credited = rebounds[FREE_THROW_CASE, : len(_CREDITED)].copy()
    if credited.sum() <= 0:
        raise SimulatorError("The games counted have no rebound of a free throw. Count more games.")
    rebounds[FREE_THROW_CASE] = [*(credited / credited.sum() * (1 - sum(dead))), *dead]
    rebounds /= rebounds.sum(axis=1, keepdims=True)

    his = count["chances"] - count["lost"] - count["team_turnover"]
    box_total = {name: float(sum(line[place] or 0 for line in box)) for place, name in enumerate(BOX_STATS)}
    # A heave left out takes its free throws and fouls with it, or they would pass for technicals and
    # offensive fouls below.
    for name in ("fta", "ftm", "pf"):
        box_total[name] -= count[f"heave_{name}"]
    by_defense = float(fouled.sum()) + count["trip"] + max(count["other_fouls"], 0.0)
    technicals = max(box_total["fta"] - count["fta"], 0.0)
    histogram = np.zeros(MOST_TENTHS + 1)
    for tenths, chances_counted in lengths:
        histogram[min(max(int(tenths), 0), MOST_TENTHS)] += chances_counted
    of_early, early_by_start = _lengths_by_start(early)
    return LeagueRates(
        lengths=_shares_of(histogram),
        lengths_by_start=tuple(_shares_of(one) for one in _lengths_by_start(starts, histogram)[1])
        if starts
        else (),
        early_lengths=_shares_of(of_early) if of_early.any() else (),
        early_lengths_by_start=tuple(_shares_of(one) for one in early_by_start) if of_early.any() else (),
        chances_per_quarter=count["in_regulation"] / (QUARTERS * games),
        leftover=_ratio(count["cut"], periods, "unfinished chances"),
        team_turnover=count["team_turnover"] / count["chances"],
        lost=count["lost"] / count["chances"],
        turnover=_ratio(count["turnover"], his, "turnovers"),
        live=_ratio(count["live"], count["turnover"], "steals"),
        offensive_foul=_ratio(box_total["pf"] - by_defense, count["dead"], "offensive fouls"),
        trip=_ratio(count["trip"], his - count["turnover"], "trips to the line"),
        trip_shots=tuple(float(share) for share in trip_shots / max(trip_shots.sum(), 1.0))
        if trip_shots.sum()
        else (0.0, 1.0, 0.0),
        trip_keeps=_ratio(count["trip_keeps"], count["trip"], "trips") if count["trip"] else 0.0,
        zones=tuple(float(share) for share in shots / shots.sum()),
        shooting_foul=tuple(float(share) for share in fouled / shots),
        make=tuple(float(share) for share in kinds["clean_made"] / clean),
        assisted=tuple(float(share) for share in by_zone["assisted"] / by_zone["made"]),
        blocked=tuple(
            float(share) for share in by_zone["blocked"] / np.maximum(by_zone["clean_missed"], 1.0)
        ),
        make_fouled=tuple(
            count[f"fouled_made_{value}"] / count[f"fouled_{value}"] if count[f"fouled_{value}"] else 0.0
            for value in (2, 3)
        ),
        free_throw=_ratio(count["ftm"], count["fta"], "free throws"),
        rebounds=tuple(tuple(float(share) for share in line) for line in rebounds),
        other_fouls=min(max(count["other_fouls"], 0.0) / count["chances"], 1.0),
        technicals=min(technicals / count["chances"], 1.0),
        technical_made=_ratio(box_total["ftm"] - count["ftm"], technicals, "technicals")
        if technicals
        else 0.0,
        source=source,
    )


@dataclass(frozen=True)
class Played:
    """One real game of the check: its teams, how many periods it went to, and its stints."""

    game_id: str
    home_team_id: int
    away_team_id: int
    periods: int
    stints: tuple[Stint, ...]


def games_of(db: duckdb.DuckDBPyConnection, season: int, season_type: str = REGULAR) -> list[Played]:
    """The season's games that are final and have their play-by-play loaded, each with its stints,
    in the order they were played."""
    stints: defaultdict[str, list[Stint]] = defaultdict(list)
    for game_id, start, end, home, away in db.execute(queries.STINTS, [season, season_type]).fetchall():
        stints[game_id].append(Stint(float(start), float(end), tuple(home), tuple(away)))
    return [
        Played(game_id, home, away, int(periods), tuple(stints[game_id]))
        for game_id, _, home, away, periods in db.execute(queries.GAMES, [season, season_type]).fetchall()
    ]


def box_scores(db: duckdb.DuckDBPyConnection, season: int, season_type: str = REGULAR) -> list[tuple]:
    """Each team's box score line in each of the season's games: the game, the team, whether it was
    at home, the game's periods, and then each of ``BOX_STATS``."""
    return db.execute(queries.TEAM_LINES, [season, season_type]).fetchall()


def count_rates(
    db: duckdb.DuckDBPyConnection, season: int, season_type: str = REGULAR, *, heaves: bool = True
) -> LeagueRates:
    """The league's rates over one season's games of one type, with its heaves among the shots or, as
    ``rates_from`` has it, without them.

    Raises SimulatorError where the season has no game with its play-by-play loaded.
    """
    games = db.execute(queries.GAMES, [season, season_type]).fetchall()
    if not games:
        raise SimulatorError(
            f"No {season_type} game of the season starting in {season} is final with its play-by-play "
            "loaded, so there is nothing to count the league's rates from."
        )
    box = [line[4:] for line in box_scores(db, season, season_type)]
    return rates_from(
        db.execute(queries.CHANCES, [season, season_type]).fetchall(),
        db.execute(queries.CHANCE_LENGTHS, [season, season_type]).fetchall(),
        box,
        games=len(games),
        periods=sum(int(game[4]) for game in games),
        source=f"counted from the {len(games):,} {season_type} games of the season starting in {season}",
        starts=db.execute(queries.CHANCE_LENGTHS_BY_START, [season, season_type]).fetchall(),
        early=db.execute(queries.EARLY_LENGTHS_BY_START, [season, season_type, WINDOW_SECONDS]).fetchall(),
        heaves=heaves,
    )


def rates_on_file(paths: Paths, season: int, season_type: str = REGULAR) -> LeagueRates | None:
    """The league's rates over one season's games as ``kept_rates`` kept them. None where they haven't
    been counted here, or the file can't be read."""
    try:
        return LeagueRates.read(paths.league_rates_file(season, season_type).read_text(encoding="utf-8"))
    except (OSError, SimulatorError):
        return None


def kept_rates(
    db: duckdb.DuckDBPyConnection,
    paths: Paths,
    season: int,
    season_type: str = REGULAR,
    *,
    afresh: bool = False,
) -> LeagueRates:
    """The league's rates over one season's games of one type, read from the file they were kept in
    the last time they were counted, or counted now and kept.

    Counting reads every chance of the season, which a live run of one game has no time for, and a
    finished season's rates don't change from one run to the next. With ``afresh`` they are counted
    again whatever is kept, which is how a game loaded late or a corrected box score reaches them.
    The file is below this environment's models folder. A file that can't be read is counted again.

    Raises SimulatorError where the season has no game with its play-by-play loaded.
    """
    if not afresh and (kept := rates_on_file(paths, season, season_type)) is not None:
        return kept
    counted = count_rates(db, season, season_type)
    target = paths.writable(paths.league_rates_file(season, season_type))
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(counted.written(), encoding="utf-8")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return counted


def player_seconds(
    db: duckdb.DuckDBPyConnection, season: int, season_type: str = REGULAR
) -> dict[tuple[str, int], int]:
    """The seconds each player really played in each of the season's games, by game and player."""
    rows = db.execute(queries.PLAYER_SECONDS, [season, season_type]).fetchall()
    return {(game_id, int(player_id)): int(seconds) for game_id, player_id, seconds in rows}


# What the simulated league is set against the real one on. The first four are step S2's: pace,
# scoring, the free throw rate and the rebound rate. ``within`` is how far apart the two may be and
# still match. The design flags a run whose scoring is half a point for each 100 possessions from
# its target, and the others are held as near for their size.
@dataclass(frozen=True)
class Figure:
    name: str
    words: str
    of: Callable[[dict[str, float]], float]
    within: float | None = None


def _a_team_game(stat: str) -> Callable[[dict[str, float]], float]:
    return lambda totals: totals[stat] / totals["team_48s"]


def _for_100_possessions(stat: str) -> Callable[[dict[str, float]], float]:
    return lambda totals: 100 * totals[stat] / totals["possessions"]


def _share(stat: str, *of: str) -> Callable[[dict[str, float]], float]:
    return lambda totals: totals[stat] / sum(totals[each] for each in of)


FIGURES = (
    Figure("pace", "possessions a team, for each 48 minutes", _a_team_game("possessions"), 0.5),
    Figure("scoring", "points for each 100 possessions", _for_100_possessions("points"), 0.5),
    Figure("free_throw_rate", "free throws tried for each field goal tried", _share("fta", "fga"), 0.005),
    Figure(
        "offensive_rebound_rate",
        "share of rebounds by players that are offensive",
        _share("oreb", "oreb", "dreb"),
        0.005,
    ),
    Figure("three_rate", "share of field goals tried that are threes", _share("fg3a", "fga"), 0.005),
    Figure(
        "turnover_rate", "turnovers by players for each 100 possessions", _for_100_possessions("tov"), 0.2
    ),
    Figure("free_throw_made", "share of free throws made", _share("ftm", "fta"), 0.005),
    Figure("field_goal_made", "share of field goals made", _share("fgm", "fga"), 0.005),
    Figure("assists", "assists a team, for each 48 minutes", _a_team_game("ast"), 0.3),
    Figure("steals", "steals a team, for each 48 minutes", _a_team_game("stl"), 0.1),
    Figure("blocks", "blocks a team, for each 48 minutes", _a_team_game("blk"), 0.1),
    Figure("fouls", "personal fouls a team, for each 48 minutes", _a_team_game("pf"), 0.3),
)
REQUIRED = ("pace", "scoring", "free_throw_rate", "offensive_rebound_rate")


@dataclass(frozen=True)
class Gap:
    """One figure of the league: what the real games had, what the simulated ones had, and whether
    the two are near enough to match."""

    name: str
    words: str
    actual: float
    simulated: float
    within: float | None

    @property
    def apart(self) -> float:
        return self.simulated - self.actual

    @property
    def matched(self) -> bool:
        return self.within is None or abs(self.apart) <= self.within


@dataclass(frozen=True)
class Compared:
    """What step S2's check found: how many real games were replayed and how many simulated games
    that came to, each figure of the league, the run checks over every simulated game, how far a
    player's replayed seconds are from the seconds he really played, on average, and how the
    simulated scores are spread beside the real ones."""

    games: int
    simulated: int
    gaps: tuple[Gap, ...]
    checks: tuple[Check, ...]
    seconds_apart: float | None
    spreads: dict[str, tuple[float, float]]
    seconds: float

    @property
    def passed(self) -> bool:
        """Whether step S2 passes on these games: every check, and the four rates it names."""
        named = [gap for gap in self.gaps if gap.name in REQUIRED]
        return all(one.passed for one in self.checks) and all(gap.matched for gap in named)


def totals_of(sims: Simulations) -> dict[str, float]:
    """What the simulated teams of one game did, summed over its simulated games and both teams."""
    assert sims.possessions is not None
    minutes = REGULATION_MINUTES + sims.overtimes.astype(float) * OVERTIME_STEPS * STEP_SECONDS / 60
    totals = {
        stat: float(sims.stat(stat).astype(np.int64).sum())
        for stat in output.LOOP_STATS
        if stat != output.SECONDS
    }
    totals["possessions"] = float(sims.possessions.astype(np.int64).sum())
    totals["team_48s"] = float(2 * (minutes / REGULATION_MINUTES).sum())
    return totals


def box_totals(box: Sequence[tuple]) -> dict[str, float]:
    """What the real teams did, summed over the team lines given, as ``box_scores`` gives them,
    in the form ``totals_of`` gives the simulated ones."""
    actual: defaultdict[str, float] = defaultdict(float)
    for _game_id, _team_id, _is_home, periods, *line in box:
        for name, number in zip(BOX_STATS, line, strict=True):
            actual[name] += float(number or 0)
        minutes = REGULATION_MINUTES + max(int(periods) - QUARTERS, 0) * OVERTIME_STEPS * STEP_SECONDS / 60
        actual["team_48s"] += minutes / REGULATION_MINUTES
    return dict(actual)


def end_of_season(
    db: duckdb.DuckDBPyConnection, registry: Registry, season: int, season_type: str = REGULAR
) -> Context:
    """The stage 3 context of the season's last game, as known at noon on its date: what the features
    say of a league that has played its season. Nothing is kept.

    Raises SimulatorError where the season has no game with its play-by-play loaded.
    """
    games = db.execute(queries.GAMES, [season, season_type]).fetchall()
    if not games:
        raise SimulatorError(f"The season starting in {season} has no {season_type} game to end with.")
    game_id, game_date = games[-1][:2]
    with Known(db, datetime.combine(game_date, time_of_day(12), tzinfo=EASTERN)) as known:
        return context_from(known, registry, game_id, stage=3)


def replay(
    played: Played,
    league: LeagueRates,
    games: int,
    seed: int,
    *,
    block: int = 0,
    later: Stage3 | None = None,
) -> tuple[Simulations, Roster, Plan]:
    """One block of simulated games on a real game's rotation, every player at the league's rates.
    With ``later`` it is played at stage 3, with what that says of an average team, and still holds no
    substitution: a real rotation has each change where it was made."""
    roster, plan = replayed(played.home_team_id, played.away_team_id, played.stints)
    rates = at_league_rates(league, roster.places)
    sims = loop.play(
        played.game_id,
        rates,
        roster,
        plan,
        games,
        seeds.stream(seed, block, seeds.TIP),
        seeds.stream(seed, block, seeds.FLOOR),
        stage=2 if later is None else 3,
        fouls_out=False,
        later=later,
        stage3=seeds.stream(seed, block, seeds.STAGE3) if later is not None else None,
    )
    return sims, roster, plan


def compare(
    league: LeagueRates,
    played: Sequence[Played],
    box: Sequence[tuple],
    sims_each: int,
    base_seed: int,
    *,
    seconds_played: dict[tuple[str, int], int] | None = None,
    later: Stage3 | None = None,
    progress: Callable[[int], None] | None = None,
    timer: Callable[[], float] | None = None,
) -> Compared:
    """Replay each real game ``sims_each`` times at the league's rates and set the simulated league
    against the real one.

    ``box`` is the team lines of the games the rates were counted from, as ``box_scores`` gives
    them, and the real side is all of them. ``played`` may be only some of those games: at the
    league's rates a team does the same whoever is on the floor, so some of the season's rotations
    stand for all of them, with more noise. With ``later`` the games are played at stage 3.

    A game whose stints can't be replayed raises SimulatorError and names the game.
    """
    timer = timer or time.perf_counter
    began = timer()
    actual = box_totals(box)
    scores: dict[str, dict[bool, float]] = defaultdict(dict)
    for game_id, _team_id, is_home, _periods, *line in box:
        scores[game_id][bool(is_home)] = float(line[0] or 0)
    simulated: defaultdict[str, float] = defaultdict(float)
    failed: defaultdict[str, int] = defaultdict(int)
    apart: list[float] = []
    sim_margins: list[np.ndarray] = []
    sim_totals: list[np.ndarray] = []
    for place, game in enumerate(played):
        try:
            sims, roster, plan = replay(
                game, league, sims_each, seeds.run_seed(base_seed, game.game_id), later=later
            )
        except SimulatorError as error:
            raise SimulatorError(f"Game {game.game_id} can't be replayed. {error}") from None
        for name, number in totals_of(sims).items():
            simulated[name] += number
        for one in check(sims):
            failed[one.name] += one.failed
        sim_margins.append(sims.margin)
        sim_totals.append(sims.total)
        if seconds_played is not None:
            planned = plan.seconds(roster.places)
            real_steps = REGULATION_STEPS + max(game.periods - QUARTERS, 0) * OVERTIME_STEPS
            if plan.steps == real_steps:
                for team in (0, 1):
                    for at, player_id in enumerate(roster.player_ids[team]):
                        real = seconds_played.get((game.game_id, int(player_id)))
                        if player_id and real is not None:
                            apart.append(abs(float(planned[team, at]) - real))
        if progress is not None:
            progress(place + 1)
    gaps = tuple(
        Gap(figure.name, figure.words, figure.of(actual), figure.of(simulated), figure.within)
        for figure in FIGURES
    )
    both = [pair for pair in scores.values() if len(pair) == 2]
    real_margins = np.array([pair[True] - pair[False] for pair in both])
    real_totals = np.array([pair[True] + pair[False] for pair in both])
    spreads = {}
    if len(real_margins) > 1 and sim_margins:
        spreads = {
            "margin": (float(real_margins.std()), float(np.concatenate(sim_margins).std())),
            "total": (float(real_totals.std()), float(np.concatenate(sim_totals).std())),
        }
    return Compared(
        games=len(played),
        simulated=len(played) * sims_each,
        gaps=gaps,
        checks=tuple(Check(name, count) for name, count in failed.items()),
        seconds_apart=float(np.mean(apart)) if apart else None,
        spreads=spreads,
        seconds=timer() - began,
    )
