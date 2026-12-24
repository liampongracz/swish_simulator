"""What the simulator's tests share: a matchup nobody played, contexts for stages 1 and 2, and a
season written into a database from the loop's own trace."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import duckdb
import numpy as np

from swish.common import Paths, SimulatorSettings
from swish.db import transaction, visit
from swish.features import Context, Value, flow, tables
from swish.features import penalty as features_penalty
from swish.features.box_rates import rate_of
from swish.features.flow import START_TYPES as FLOW_STARTS
from swish.features.flow import EndOfPeriod, PeriodEnd, StartShifts
from swish.features.late_game import LateGame
from swish.features.matchups import Assignments
from swish.features.penalty import Penalty
from swish.features.rotations import Rotation, Rotations, spells_of
from swish.features.tables import Given, given
from swish.simulator import loop, output, seeds
from swish.simulator.loop import END_TYPES, NOBODY, Trace
from swish.simulator.output import Simulations
from swish.simulator.rates import (
    QUARTER_SECONDS,
    REBOUND_OUTCOMES,
    START_TYPES,
    ZONES,
    LeagueRates,
    Rates,
    at_league_rates,
    chances_by,
    stand_in,
)
from swish.simulator.rotation import (
    AWAY,
    HOME,
    OVERTIME_STEPS,
    QUARTER_STEPS,
    QUARTERS,
    STEP_SECONDS,
    Plan,
    Roster,
    made_up,
    roster_of,
)
from swish.simulator.stage3 import Stage3
from tests.features.helpers import HOME_OF, LAKERS, NUGGETS
from tests.models.test_against import DEFENDERS
from tests.models.test_baseline import ANCHORS, GAME, context, roster
from tests.models.test_draws import LEAGUE as OFFENSE
from tests.models.test_draws import THROUGH_A_THREE
from tests.models.test_ranges import EVEN, league
from tests.models.test_rotation import night
from tests.models.test_shares import LEAGUE as CREDITS

SEED = 20261211
CONFIG = SimulatorSettings()
HOME_PLAYERS = tuple(range(101, 111))
AWAY_PLAYERS = tuple(range(201, 211))
LOADED = datetime(2026, 12, 1, 12, tzinfo=UTC)
SEASON = 2025


def matchup() -> tuple[Roster, Plan, Rates]:
    """Denver at home against the Lakers, ten players each, on the made-up plan at the made-up
    league's rates."""
    players = roster_of(NUGGETS, LAKERS, HOME_PLAYERS, AWAY_PLAYERS)
    return players, made_up(players.places), at_league_rates(stand_in(), players.places)


def played(
    games: int,
    *,
    block: int = 0,
    seed: int = SEED,
    traced: int = 0,
    fouls_out: bool = True,
    rates: Rates | None = None,
    plan: Plan | None = None,
    game_id: str = GAME.game_id,
    later: Stage3 | None = None,
) -> Simulations:
    """One block of the made-up matchup, with stage 3's layers where ``later`` has them."""
    players, usual, league_rates = matchup()
    return loop.play(
        game_id, rates or league_rates, players, plan or usual, games,
        seeds.stream(seed, block, seeds.TIP), seeds.stream(seed, block, seeds.FLOOR),
        traced=traced, fouls_out=fouls_out, later=later, stage=2 if later is None else 3,
        stage3=seeds.stream(seed, block, seeds.STAGE3),
    )  # fmt: skip


def with_stat(sims: Simulations, name: str, game: int, team: int, place: int, value: int) -> Simulations:
    """The same simulated games with one number of one player's line changed."""
    lines = sims.lines.copy()
    lines[game, team, place, sims.stats.index(name)] = value
    return replace(sims, lines=lines)


# Stage 1.

# Points a minute, and the rest, for the first player of each team: about a star's.
STAR = {"points": 0.75, "rebounds": 0.25, "assists": 0.2, "threes": 0.08, "turnovers": 0.09}
SPREADS: dict[str, tuple[float, ...]] = {
    "points": (2.2, 0.01),
    "rebounds": (1.4, 0.005),
    "assists": (1.3, 0.004),
    "threes": (1.1, 0.0),
    "turnovers": (1.0, 0.0),
}
# Each team's eight players, by their IDs.
LAKERS_EIGHT = tuple(range(1, 9))
NUGGETS_EIGHT = tuple(range(101, 109))


def stage_1_context(
    *more: Value | Given,
    chances: dict[int, float] | None = None,
    makes: tuple[float, ...] | None = None,
) -> Context:
    """A game's context with what stage 1 reads: the team anchors, how far a margin falls from
    them, eight players a team who have each been playing 30 minutes, the league's misses of
    minutes and spreads of each statistic, and rates for the first player of each team. ``chances``
    has a Laker's chance of playing where it isn't certain, and ``makes`` the shares of the league's
    makes worth one, two and three."""
    lakers = roster(full=30.0, chances=chances)
    nuggets = [
        replace(value, team_id=NUGGETS, player_id=(value.player_id or 0) + 100)
        for value in lakers
        if value.team_id == LAKERS and value.feature != "A2"
    ]
    rates = [
        Value("C12", rate_of(stat), team_id=team_id, player_id=player_id, number=number)
        for team_id, player_id in ((LAKERS, 1), (NUGGETS, 101))
        for stat, number in STAR.items()
    ]
    return context(
        *ANCHORS,
        Value("I1", "margin_spread", number=12.5),
        *lakers,
        *nuggets,
        *rates,
        *league(EVEN, "28_or_more", makes, **SPREADS),
        *more,
    )


# A season written from the loop's trace.

_TEAMS = (NUGGETS, LAKERS)
_ZONE_NAMES = np.array([*ZONES, None], dtype=object)
_REBOUND_NAMES = np.array([*REBOUND_OUTCOMES[:4], None], dtype=object)


def _or_none(values: np.ndarray, there: np.ndarray) -> np.ndarray:
    """The values where there is one, and None elsewhere."""
    found = values.astype(object)
    found[~there] = None
    return found


def _from_tip(period: np.ndarray, seconds: np.ndarray) -> np.ndarray:
    """Seconds of a period as seconds from the tip. ``period`` counts from one."""
    quarter = QUARTER_STEPS * STEP_SECONDS
    before = np.where(
        period <= QUARTERS,
        (period - 1) * quarter,
        QUARTERS * quarter + (period - QUARTERS - 1) * OVERTIME_STEPS * STEP_SECONDS,
    )
    return np.asarray(before + seconds)


def _stints(plan: Plan, players: Roster, steps: int) -> list[tuple[float, float, list[int], list[int]]]:
    """The plan's stretches of the same ten, as the stints of a game of ``steps`` steps."""
    found: list[tuple[float, float, list[int], list[int]]] = []
    for step in range(steps):
        fives = plan.at(step)
        home = [int(players.player_ids[HOME, place]) for place in fives[HOME]]
        away = [int(players.player_ids[AWAY, place]) for place in fives[AWAY]]
        start = float(step * STEP_SECONDS)
        if found and found[-1][2:] == (home, away):
            found[-1] = (found[-1][0], start + STEP_SECONDS, home, away)
        else:
            found.append((start, start + STEP_SECONDS, home, away))
    return found


def _insert(
    db: duckdb.DuckDBPyConnection, statement: str, rows: dict[str, np.ndarray], *given: object
) -> None:
    """Run an INSERT that reads the arrays handed over under the name ``rows``."""
    assert rows
    db.execute(statement, list(given))


def write_season(paths: Paths, sims: Simulations, plan: Plan, season: int = SEASON) -> list[str]:
    """Write simulated games into the database as a season of played ones: each simulated game is a
    game of its own, with its chances from the trace, its stints from the plan, and its box scores.
    Every game of ``sims`` must have been traced. It gives the games' IDs.

    A chance is written as the parser writes one: a fouled miss ends in free throws with its zone
    kept, the foul that sends a player to the line for no shot is among the chance's other fouls,
    and a chance the horn cut is a period_end.
    """
    trace = sims.trace
    assert isinstance(trace, Trace) and sims.possessions is not None
    game_ids = [f"00225{number:05d}" for number in range(1, sims.games + 1)]
    names = np.array(game_ids, dtype=object)
    ids = sims.roster.player_ids
    game = trace.column("game").astype(np.intp)
    # A game's chances are in the order they were played. The possession changes where a chance
    # starts one, and a chance's place in its possession counts from one.
    order = np.argsort(game, kind="stable")
    game = game[order]

    def of(name: str) -> np.ndarray:
        return trace.column(name)[order]

    fresh = of("starts_possession").astype(bool)
    first_of_game = np.r_[True, game[1:] != game[:-1]]
    opens = fresh | first_of_game
    possession = np.cumsum(opens)
    start_of = np.flatnonzero(opens)
    seq = np.arange(len(game)) - start_of[possession - 1] + 1
    offense = of("offense").astype(np.intp)
    defense = 1 - offense
    end = of("end_type").astype(np.intp)
    period = of("period").astype(np.int64)

    def player(name: str, team: np.ndarray) -> np.ndarray:
        place = of(name).astype(np.intp)
        found = ids[team, np.maximum(place, 0)].astype(object)
        found[place == NOBODY] = None
        return np.asarray(found)

    fouled = of("is_shooting_foul").astype(bool)
    made = of("is_made").astype(bool)
    is_shot = of("zone") != NOBODY
    trip = (np.array(END_TYPES, dtype=object)[end] == "free_throws") & ~fouled
    turnover = np.array(END_TYPES, dtype=object)[end] == "turnover"
    possession_ids = np.array(
        [f"{names[at]}-{number:05d}" for at, number in zip(game, possession, strict=True)], dtype=object
    )
    rows = {
        "chance_id": np.array(
            [f"{one}-{number}" for one, number in zip(possession_ids, seq, strict=True)], dtype=object
        ),
        "possession_id": possession_ids,
        "game_id": names[game],
        "seq": seq.astype(np.int32),
        "start_seconds": _from_tip(period, of("start_seconds")),
        "end_seconds": _from_tip(period, of("end_seconds")),
        "start_type": np.array(START_TYPES, dtype=object)[of("start_type").astype(np.intp)],
        "end_type": np.array(END_TYPES, dtype=object)[end],
        "player_id": player("player", offense),
        "zone": _ZONE_NAMES[of("zone").astype(np.intp)],
        "shot_value": _or_none(of("shot_value"), is_shot),
        "is_made": _or_none(made, is_shot),
        "is_shooting_foul": fouled,
        "turnover_type": _or_none(np.where(of("is_live_turnover").astype(bool), "live", "dead"), turnover),
        "assist_player_id": player("assist_player", offense),
        "block_player_id": player("block_player", defense),
        "steal_player_id": player("steal_player", defense),
        "foul_player_id": player("foul_player", defense),
        "other_fouls": (of("other_fouls") + trip).astype(np.int32),
        "fta": of("fta").astype(np.int32),
        "ftm": of("ftm").astype(np.int32),
        "rebound_type": _REBOUND_NAMES[np.where(of("rebound") == NOBODY, 4, of("rebound")).astype(np.intp)],
        "rebound_player_id": player("rebound_player", np.where(of("rebound") == 0, offense, defense)),
        "is_heave": of("is_heave").astype(bool),
    }
    assert len(rows["chance_id"]) == len(trace)
    box = {name: sims.stat(name).astype(np.int64) for name in sims.stats}
    periods = QUARTERS + sims.overtimes.astype(np.int64)
    each = np.arange(sims.games)
    games = {
        "game_id": names,
        "game_date": np.array(
            [date(2025, 10, 21) + timedelta(days=int(at) // 4) for at in each], dtype=object
        ),
        "home_score": sims.points[:, HOME].astype(np.int32),
        "away_score": sims.points[:, AWAY].astype(np.int32),
        "periods": periods.astype(np.int32),
    }
    at, team = np.divmod(np.arange(2 * sims.games), 2)
    team_lines = {
        "game_id": names[at],
        "team_id": np.asarray(_TEAMS, dtype=np.int64)[team],
        "opponent_team_id": np.asarray(_TEAMS, dtype=np.int64)[1 - team],
        "is_home": team == HOME,
        "possessions": sims.possessions.astype(np.int64).sum(axis=2)[at, team],
        **{name: box[name].sum(axis=2)[at, team] for name in output.LOOP_STATS[1:]},
    }
    of_game, of_team, place = np.nonzero(np.broadcast_to(sims.roster.held, sims.active.shape))
    player_lines = {
        "game_id": names[of_game],
        "player_id": ids[of_team, place],
        "team_id": np.asarray(_TEAMS, dtype=np.int64)[of_team],
        "is_starter": sims.started[of_game, of_team, place],
        "seconds": box[output.SECONDS][of_game, of_team, place],
    }
    stints: dict[str, list[object]] = {
        name: [] for name in ("game_id", "seq", "start_seconds", "end_seconds")
    }
    stints.update({f"{side}{spot}": [] for side in "ha" for spot in range(5)})
    for which, game_id in enumerate(game_ids):
        steps = QUARTERS * QUARTER_STEPS + int(sims.overtimes[which]) * OVERTIME_STEPS
        for nth, (start, stop, home, away) in enumerate(_stints(plan, sims.roster, steps), start=1):
            stints["game_id"].append(game_id)
            stints["seq"].append(nth)
            stints["start_seconds"].append(start)
            stints["end_seconds"].append(stop)
            for spot in range(5):
                stints[f"h{spot}"].append(home[spot])
                stints[f"a{spot}"].append(away[spot])
    stint_rows = {
        name: np.array(column, dtype=object if name == "game_id" else None) for name, column in stints.items()
    }
    with visit(paths) as db, transaction(db):
        _insert(
            db,
            """
            INSERT INTO core.chances
            SELECT
                chance_id, possession_id, game_id, game_id || '-s1', seq, start_seconds, end_seconds,
                start_type, end_type, player_id, zone, shot_value, is_made, is_shooting_foul,
                turnover_type, assist_player_id, block_player_id, steal_player_id, foul_player_id,
                CAST(range(other_fouls) AS INTEGER[]), fta, ftm, rebound_type, rebound_player_id,
                FALSE, is_heave, 'nba_stats', 1, 1, ?
            FROM rows
            """,
            rows,
            LOADED,
        )
        _insert(
            db,
            """
            INSERT INTO core.games (
                game_id, season, season_type, is_cup, game_date, home_team_id, away_team_id, venue_id,
                is_neutral_site, status, home_score, away_score, periods, schedule_known_at,
                load_status, source, source_file_id, parser_version, loaded_at
            )
            SELECT
                game_id, ?, 'regular', FALSE, game_date, ?, ?, ?, FALSE, 'final', home_score, away_score,
                periods, ?, 'full', 'nba_stats', 1, 1, ?
            FROM rows
            """,
            games,
            season,
            *_TEAMS,
            HOME_OF[NUGGETS],
            LOADED,
            LOADED,
        )
        _insert(
            db,
            """
            INSERT INTO core.team_games (
                game_id, team_id, opponent_team_id, is_home, possessions, points, fgm, fga, fg3m, fg3a,
                ftm, fta, oreb, dreb, ast, stl, blk, tov, pf, source, source_file_id, parser_version,
                loaded_at
            )
            SELECT *, 'nba_stats', 1, 1, ? FROM rows
            """,
            team_lines,
            LOADED,
        )
        _insert(
            db,
            """
            INSERT INTO core.player_games (
                game_id, player_id, team_id, is_starter, status, seconds, source, source_file_id,
                parser_version, loaded_at
            )
            SELECT game_id, player_id, team_id, is_starter, 'active', seconds, 'nba_stats', 1, 1, ?
            FROM rows
            """,
            player_lines,
            LOADED,
        )
        _insert(
            db,
            """
            INSERT INTO core.stints (
                stint_id, game_id, seq, start_seconds, end_seconds, home_player_ids, away_player_ids,
                home_lineup_key, away_lineup_key, home_possessions, away_possessions, home_points,
                away_points, start_margin, source, source_file_id, parser_version, loaded_at
            )
            SELECT
                game_id || '-s' || seq, game_id, seq, start_seconds, end_seconds, [h0, h1, h2, h3, h4],
                [a0, a1, a2, a3, a4], '', '', 0, 0, 0, 0, 0, 'nba_stats', 1, 1, ?
            FROM rows
            """,
            stint_rows,
            LOADED,
        )
    return game_ids


def season(paths: Paths, games: int, *, rates: LeagueRates | None = None, seed: int = SEED) -> Simulations:
    """Play ``games`` of the made-up matchup with nobody fouling out, as a replay has it, and
    write them into the database as a season. It gives the simulated games."""
    players, plan, usual = matchup()
    sims = played(
        games,
        seed=seed,
        traced=games,
        fouls_out=False,
        rates=at_league_rates(rates, players.places) if rates else usual,
    )
    write_season(paths, sims, plan)
    return sims


# Stage 2.


def library_rotation(game_id: str, team_id: int, offset: int = 0) -> Rotation:
    """A game a team played: its first five start each quarter, and three of its reserves come on
    in turn, as ``tests.models.test_rotation.night`` has it."""
    starters = tuple(player + offset for player in (1, 2, 3, 4, 5))
    bench = tuple(player + offset for player in (6, 7, 8))
    return Rotation(
        game_id, date(2026, 1, 10), SEASON, 5, spells_of(night(starters, bench)), (*starters, *bench)
    )


def library(*, lakers: bool = True, nuggets: bool = True) -> Given:
    """Each team's rotations: two of the Lakers' and one of the Nuggets', or none for a team left
    out."""
    teams: dict[int, tuple[Rotation, ...]] = {
        LAKERS: (library_rotation("a", LAKERS), library_rotation("b", LAKERS)) if lakers else (),
        NUGGETS: (library_rotation("c", NUGGETS, 100),) if nuggets else (),
    }
    return tables.given("B13", Rotations(teams, {LAKERS: {}, NUGGETS: {}}, {LAKERS: {}, NUGGETS: {}}))


def stage_2_context(
    *more: Value | Given, chances: dict[int, float] | None = None, rotations: Given | None = None
) -> Context:
    """Stage 1's context with the league's rates of a chance, its shares and its defenders, as the
    models' own tests have them, and each team's rotations: a context stage 2 can play."""
    held = stage_1_context(
        *OFFENSE, THROUGH_A_THREE, *CREDITS, *DEFENDERS, rotations or library(), *more, chances=chances
    )
    return replace(held, stage=2)


def write_possessions(paths: Paths, sims: Simulations) -> None:
    """Add the possessions of a season ``write_season`` wrote, which has chances without them: who had
    the ball in each, from the loop's trace, with nothing of its box score."""
    trace = sims.trace
    assert isinstance(trace, Trace)
    order = np.argsort(trace.column("game").astype(np.intp), kind="stable")
    offense = trace.column("offense")[order].astype(np.intp)
    teams = np.asarray(_TEAMS, dtype=np.int64)
    rows = {
        "place": np.arange(len(order)),
        "offense": teams[offense],
        "defense": teams[1 - offense],
        "period": trace.column("period")[order].astype(np.int64),
    }
    with visit(paths) as db:
        _insert(
            db,
            """
            INSERT INTO core.possessions (
                possession_id, game_id, stint_id, period, start_seconds, end_seconds, offense_team_id,
                defense_team_id, start_type, end_type, points, fga, fg3a, fta, oreb, tov, start_margin,
                is_defense_in_bonus, source, source_file_id, parser_version, loaded_at
            )
            SELECT
                chance.possession_id, chance.game_id, chance.stint_id, rows.period, chance.start_seconds,
                chance.end_seconds, rows.offense, rows.defense, chance.start_type, chance.end_type,
                0, 0, 0, 0, 0, 0, 0, FALSE, chance.source, chance.source_file_id, chance.parser_version,
                chance.loaded_at
            FROM (
                SELECT *, row_number() OVER (ORDER BY game_id, possession_id, seq) - 1 AS place
                FROM core.chances
            ) AS chance
            JOIN rows USING (place)
            WHERE chance.seq = 1
            """,
            rows,
        )


def write_fouls(paths: Paths) -> None:
    """Add the fouls of a season with its possessions written, and the margin each possession began with.
    A chance's fouls not on a shot come one second apart from its start on, but the one that ended it
    at the line, and a shooting foul, come as it ends. Each is charged to the chance's fouler or to a
    player of the defense's five, and numbered in its game by the order of the chances."""
    with visit(paths) as db, transaction(db):
        db.execute(
            """
            CREATE TEMP TABLE called AS
            WITH chance AS (
                SELECT
                    chance.*, possession.period, possession.defense_team_id,
                    row_number() OVER (PARTITION BY chance.game_id ORDER BY chance.chance_id) AS place,
                    chance.end_type = 'free_throws' AND NOT chance.is_shooting_foul AS is_trip,
                    CASE WHEN possession.defense_team_id = game.home_team_id THEN stint.home_player_ids[1]
                        ELSE stint.away_player_ids[1] END AS defender
                FROM core.chances AS chance
                JOIN core.possessions AS possession USING (possession_id)
                JOIN core.games AS game ON game.game_id = chance.game_id
                JOIN core.stints AS stint ON stint.stint_id = chance.stint_id
            )
            SELECT
                chance_id, game_id, 100 * place + which AS action_number, period, defense_team_id,
                CASE WHEN which = 0 THEN 'shooting' ELSE 'personal' END AS sub_type,
                coalesce(foul_player_id, defender) AS player_id, possession_id, stint_id,
                CASE WHEN which = 0 OR (is_trip AND which = len(other_foul_actions)) THEN end_seconds
                    ELSE least(start_seconds + which, end_seconds) END AS elapsed_seconds
            FROM chance, unnest(
                range(CASE WHEN is_shooting_foul THEN 0 ELSE 1 END, len(other_foul_actions) + 1)
            ) AS each_one(which)
            """
        )
        db.execute(
            """
            INSERT INTO core.events (
                game_id, action_number, order_number, period, clock_seconds, elapsed_seconds, team_id,
                action_type, sub_type, qualifiers, player_id, home_score, away_score, possession_id,
                stint_id, source, source_file_id, parser_version, loaded_at
            )
            SELECT
                game_id, action_number, action_number, period,
                CASE WHEN period <= 4 THEN 720 * period ELSE 2880 + 300 * (period - 4) END
                    - elapsed_seconds,
                elapsed_seconds, defense_team_id, 'foul', sub_type, [], player_id, 0, 0, possession_id,
                stint_id, 'nba_stats', 1, 1, ?
            FROM called
            """,
            [LOADED],
        )
        db.execute(
            """
            UPDATE core.chances SET other_foul_actions = coalesce(
                (
                    SELECT list(action_number ORDER BY action_number) FROM called
                    WHERE called.chance_id = chances.chance_id AND called.sub_type = 'personal'
                ),
                []
            )
            """
        )
        db.execute(
            """
            CREATE TEMP TABLE margins AS
            WITH scored AS (
                SELECT
                    chance.possession_id, any_value(possession.game_id) AS game_id,
                    any_value(possession.offense_team_id) AS offense,
                    any_value(game.home_team_id) AS home,
                    sum(chance.ftm + CASE WHEN chance.is_made THEN chance.shot_value ELSE 0 END) AS points
                FROM core.chances AS chance
                JOIN core.possessions AS possession USING (possession_id)
                JOIN core.games AS game ON game.game_id = chance.game_id
                GROUP BY chance.possession_id
            )
            SELECT
                possession_id,
                (CASE WHEN offense = home THEN 1 ELSE -1 END) * coalesce(
                    sum(CASE WHEN offense = home THEN points ELSE -points END) OVER (
                        PARTITION BY game_id ORDER BY possession_id
                        ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
                    ),
                    0
                ) AS margin
            FROM scored
            """
        )
        db.execute(
            """
            UPDATE core.possessions SET start_margin = margins.margin
            FROM margins WHERE margins.possession_id = possessions.possession_id
            """
        )
        db.execute("DROP TABLE called")
        db.execute("DROP TABLE margins")


# Stage 3's context.


def start_shifts(**moves: dict[str, tuple[float, ...]]) -> StartShifts:
    """What the start and the shot clock do in a made-up league. By outcome, ``moves`` has the shift of
    each of ``swish.features.flow.START_TYPES``; the rest is nothing, or the same for every start."""
    nothing = (0.0,) * len(FLOW_STARTS)
    outcomes = (flow.TURNOVER, flow.THREE, flow.RIM, flow.MAKE, flow.ASSISTED)
    late: dict[str, float] = {flow.TURNOVER: 0.3, flow.MAKE: -0.2, flow.ASSISTED: -0.2}
    won = ("defensive_rebound", "live_turnover")
    return StartShifts(
        starts=FLOW_STARTS,
        bands=flow.BANDS,
        early_share=1 / 3,
        late_share=5 / 6,
        by_start={one: moves.get("by_start", {}).get(one, nothing) for one in outcomes},
        by_band={one: dict.fromkeys(flow.CLOCKS, (0.0, 0.0, late.get(one, 0.0))) for one in outcomes},
        trials=dict.fromkeys(outcomes, (1000.0,) * len(FLOW_STARTS)),
        transition={flow.TURNOVER: -0.1, flow.THREE: 0.1, flow.RIM: 0.8},
        transition_by_zone={
            flow.MAKE: dict.fromkeys(ZONES, 0.15),
            flow.ASSISTED: dict.fromkeys(ZONES, -0.1),
        },
        team_turnovers=dict.fromkeys(FLOW_STARTS, (0.002, 0.004, 0.03)),
        chances={one: (400, 500, 100) if one in won else (100, 700, 200) for one in FLOW_STARTS},
    )


def end_of_period(*, after_change: bool = False) -> EndOfPeriod:
    """The end of a period in a made-up league: with under 4 seconds left most chances are cut by the
    horn and some end in a heave, and with more most are played, near the horn. After one in ten of those
    played no other begins. A tied game ends as the other periods do."""

    def band(horn: float, heave: float, share: float, left: float) -> PeriodEnd:
        """``share`` is how much of the seconds left a chance that is played takes."""
        seconds = (horn + heave) * left + (1 - horn - heave) * share * left
        # One in ten takes them all, some about 0.875 of them and the rest about 0.275.
        used = np.zeros(21)
        used[[5, 17, 20]] = 0.9 - (share - 0.3475) / 0.6, (share - 0.3475) / 0.6, 0.1
        return PeriodEnd(
            1000, horn, heave, 1 - horn - heave, 0.0, 0.0, 0.25, 0.4, seconds, left, 0.8,
            tuple(used.tolist()),
        )  # fmt: skip

    bands = (band(0.6, 0.3, 0.5, 2.0), band(0.2, 0.05, 0.7, 14.0))
    # A team behind shoots at once and one ahead lets the clock run out.
    behind = (band(0.2, 0.7, 0.5, 2.0), band(0.0, 0.05, 0.3, 14.0))
    ahead = (band(1.0, 0.0, 0.5, 2.0), band(0.6, 0.0, 0.8, 14.0))
    return EndOfPeriod(
        (0.0, 4.0), 24.0, after_change, bands, bands, ((-20, -1), (0, 0), (1, 20)), (behind, bands, ahead)
    )


def the_penalty(*, times: float = 1.5) -> Penalty:
    """The penalty of a made-up league, where every foul in it gives free throws and none outside it
    does. In it a defense fouls ``times`` as often as with a foul to give."""
    chances, rate = 1_000_000, 0.08

    def row(overtime: bool, late: bool, fouls: int, lately: int) -> tuple[object, ...]:
        into = features_penalty.to_give(overtime, late, fouls, lately) == 0
        charged = int(chances * rate * (times if into else 1.0))
        where = overtime, late, not overtime, fouls, lately, None
        return *where, chances, charged, charged * into, 2 * charged * into

    rows = [row(overtime, False, fouls, 0) for overtime in (False, True) for fouls in range(5)]
    rows += [row(overtime, True, fouls, fouls) for overtime in (False, True) for fouls in range(2)]
    table = features_penalty.penalty_table(rows, 0.0)
    assert table is not None
    return table


def late_game(
    *,
    fouled: float = 0.0,
    again: float = 0.0,
    later: float = 0.08,
    pace: tuple[float, float, float] = (1.0, 1.0, 1.0),
    fourth: tuple[float, float, float] = (1.0, 1.0, 1.0),
    quarters: tuple[float, float, float] = (1.0, 1.0, 1.0),
    two_for_one: float = 0.5,
) -> LateGame:
    """The late game of a made-up league: a defense behind by 1 to 6 fouls on purpose in ``fouled`` of
    the chances of a game's last minute. ``pace`` is that of a team behind, tied and ahead in the last
    five minutes, ``fourth`` the same earlier in the fourth quarter and ``quarters`` that of the first
    three. A first chance usually takes 14 seconds, however it begins."""
    return LateGame(
        foul_seconds=120.0, quick_seconds=6.0,
        foul_margins=((1, 6), (7, 15)), foul_left=(0.0, 60.0),
        fouled=((fouled, 0.0), (0.0, 0.0)), fouled_chances=((100, 100), (100, 100)),
        foul_after=(2.0, 3.0), again=(again, 0.0), later=((later, later), (later, later)),
        late_seconds=300.0, pace_margins=((-20, -1), (0, 0), (1, 20)), pace=pace, pace_chances=(100,) * 3,
        fourth_margins=((-20, -1), (0, 0), (1, 20)), fourth_pace=fourth, fourth_chances=(100,) * 3,
        quarter_pace=quarters, quarter_chances=(100,) * 3,
        usual_seconds=dict.fromkeys(FLOW_STARTS, 14.0),
        two_for_one_left=(28.0, 38.0), taken_left=26.0, two_for_one=(two_for_one, two_for_one),
        usual=(0.2, 0.6), two_for_one_chances=(100, 100),
    )  # fmt: skip


# What the features give of stage 3, for the two teams of ``stage_2_context``: Denver runs after a
# defensive rebound and is slow after a made shot, and shoots more at the rim after its own misses.
FLOW_VALUES: tuple[Value | Given, ...] = (
    *(
        Value("H6", f"league_seconds_{start}", number=seconds)
        for start, seconds in (
            ("made_shot", 16.0), ("defensive_rebound", 12.0), ("live_turnover", 10.0),
            ("dead_ball", 14.0), ("period_start", 14.0), ("offensive_rebound", 8.0),
        )
    ),
    Value("H6", "league_transition_share_defensive_rebound", number=0.3),
    Value("H6", "league_transition_share_live_turnover", number=0.5),
    Value("H6", "offense_seconds_defensive_rebound", team_id=NUGGETS, number=11.0),
    Value("H6", "offense_seconds_made_shot", team_id=NUGGETS, number=17.0),
    Value("H6", "offense_transition_share_defensive_rebound", team_id=NUGGETS, number=0.4),
    given("H6", start_shifts()),
)  # fmt: skip
SECOND_VALUES: tuple[Value | Given, ...] = (
    Value("E8", "offense_rim_shift", team_id=NUGGETS, number=0.4),
    Value("E8", "defense_make_shift", team_id=LAKERS, number=0.2),
)
END_VALUES: tuple[Value | Given, ...] = (given("H7", end_of_period()),)
PENALTY_VALUES: tuple[Value | Given, ...] = (given("H3", the_penalty()),)
LATE_VALUES: tuple[Value | Given, ...] = (
    given("E7", late_game(fouled=0.6, again=0.7, later=0.2, pace=(0.9, 1.0, 1.15))),
    Value("E7", "intentional_foul_ratio", team_id=NUGGETS, number=1.2),
    Value("E7", "clock_milk_ratio", team_id=LAKERS, number=1.05),
    Value("E7", "two_for_one_ratio", team_id=NUGGETS, number=1.4),
)


def who_guards_whom() -> Assignments:
    """Each of the two teams' eights guarded by the other's in his place: over a game for 0.65 of the
    possessions, and by each of the other seven for 0.05."""
    eights = LAKERS_EIGHT, NUGGETS_EIGHT
    alike = (1 / 3, 1 / 3, 1 / 3)
    return Assignments(
        roles=("guard", "wing", "big"),
        league=(alike, alike, alike),
        shares=dict.fromkeys((*LAKERS_EIGHT, *NUGGETS_EIGHT), alike),
        guarded_by={
            player_id: tuple((other, 0.65 if at == place else 0.05) for at, other in enumerate(others))
            for mine, others in (eights, eights[::-1])
            for place, player_id in enumerate(mine)
        },
        usual=((1 / 3, 78.0),) * 3,
    )


# Every player is 78 inches but the first Laker, who is 84 and has the edge on whoever guards him.
MATCHUP_VALUES: tuple[Value | Given, ...] = (
    given("D8", who_guards_whom()),
    Value("D8", "fouler_lean", number=0.8),
    Value("D8", "rim_lean", number=0.4),
    *(
        value
        for team_id, eight in ((LAKERS, LAKERS_EIGHT), (NUGGETS, NUGGETS_EIGHT))
        for player_id in eight
        for value in (
            Value("D8", "guarded_per_game", team_id=team_id, player_id=player_id, number=40.0),
            Value(
                "P2", "height_in", team_id=team_id, player_id=player_id, number=78.0 + 6 * (player_id == 1)
            ),
            Value("F6", "usual_expected_edge", team_id=team_id, player_id=player_id, number=0.0),
        )
    ),
    Value("F6", "three_per_inch", number=-0.1),
    Value("F6", "rim_make_per_inch", number=0.1),
    Value("F6", "other_make_per_inch", number=0.05),
)
STAGE_3_VALUES = (
    *FLOW_VALUES, *SECOND_VALUES, *END_VALUES, *PENALTY_VALUES, *LATE_VALUES, *MATCHUP_VALUES,
)  # fmt: skip


def by_start() -> LeagueRates:
    """The made-up league with its chance lengths counted by how a chance starts: after the ball is won
    in play they are shorter, and after an offensive rebound shorter still."""
    rates = stand_in()
    lengths = np.asarray(rates.lengths)
    tenths = np.arange(len(lengths))

    def quicker(times: float) -> tuple[float, ...]:
        """The league's lengths with every one multiplied by ``times``."""
        to = np.minimum(np.rint(tenths * times).astype(int), len(lengths) - 1)
        found = np.bincount(to, weights=lengths, minlength=len(lengths))
        return tuple(float(share) for share in found / found.sum())

    times = {"defensive_rebound": 0.85, "live_turnover": 0.7, "offensive_rebound": 0.6}
    return replace(rates, lengths_by_start=tuple(quicker(times.get(start, 1.1)) for start in START_TYPES))


def stretched(times: float = 1.09) -> LeagueRates:
    """The made-up league of ``by_start`` as the real one's feed has it: every chance takes whole
    seconds, and laid end to end they leave some of a quarter over, so that the loop stretches them all
    by about ``times`` to fill it."""
    rates = by_start()

    def whole(lengths: tuple[float, ...]) -> tuple[float, ...]:
        found = np.zeros(len(lengths))
        np.add.at(found, np.arange(len(lengths)) // 10 * 10, np.asarray(lengths))
        return tuple(float(share) for share in found / found.sum())

    lengths = whole(rates.lengths)
    return replace(
        rates,
        lengths=lengths,
        lengths_by_start=tuple(whole(one) for one in rates.lengths_by_start),
        chances_per_quarter=float(chances_by(lengths, QUARTER_SECONDS / times)[-1]),
    )
