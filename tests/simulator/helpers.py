"""What the simulator's tests share: a matchup nobody played, contexts for stages 1 and 2, and a
season written into a database from the loop's own trace."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import duckdb
import numpy as np

from swish.common import Paths, SimulatorSettings
from swish.db import transaction, visit
from swish.features import Context, Value, tables
from swish.features.box_rates import rate_of
from swish.features.rotations import Rotation, Rotations, spells_of
from swish.features.tables import Given
from swish.simulator import loop, output, seeds
from swish.simulator.loop import END_TYPES, NOBODY, Trace
from swish.simulator.output import Simulations
from swish.simulator.rates import (
    REBOUND_OUTCOMES,
    START_TYPES,
    ZONES,
    LeagueRates,
    Rates,
    at_league_rates,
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
) -> Simulations:
    """One block of the made-up matchup."""
    players, usual, league_rates = matchup()
    return loop.play(
        game_id, rates or league_rates, players, plan or usual, games,
        seeds.stream(seed, block, seeds.TIP), seeds.stream(seed, block, seeds.FLOOR),
        traced=traced, fouls_out=fouls_out,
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
                FALSE, FALSE, 'nba_stats', 1, 1, ?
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
