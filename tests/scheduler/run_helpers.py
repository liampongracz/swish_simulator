"""What the run queue's tests share: a game day on the schedule, and stand-ins for the feature
builder, the league's rates and the simulator, so a test of the queue doesn't wait for a real run."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb

from swish.common import Paths, Runtime, SimulatorSettings
from swish.features import Context, Game, Value
from swish.features.errors import FeatureError
from swish.simulator import LeagueRates, Run, RunRecord, RunSettings
from swish.simulator.rates import stand_in
from swish.simulator.record import STAGE_NAMES, run_id_of
from tests.features.helpers import CELTICS, KNICKS, LAKERS, NUGGETS, add_game, database, eastern
from tests.helpers import FakeClock
from tests.pricer.helpers import played
from tests.scheduler.helpers import jobs_of, minute, runtime_with

DAY = date(2026, 12, 18)
# The early game tips at 7:30 in the evening and the late one at 10:30.
EARLY, LATE = "0022600401", "0022600402"
EARLY_TEAMS, LATE_TEAMS = (KNICKS, CELTICS), (LAKERS, NUGGETS)

# The two jobs of the run queue, as the jobs file has them.
JOBS = jobs_of(
    {
        "request_runs": minute("react", "request-runs"),
        "projection_runs": minute("run", "run-projections"),
    }
)


def at(hour: int, minute: int = 0, second: int = 0) -> datetime:
    """A moment of the game day on the Eastern clock."""
    return eastern(DAY, hour, minute, second)


def game_day(home: Path) -> Runtime:
    """A database with the day's two games on the schedule, and a runtime with the queue's jobs."""
    paths = database(home)
    add_game(paths, EARLY, DAY, *EARLY_TEAMS, status="scheduled", score=None, season=2026)
    add_game(paths, LATE, DAY, *LATE_TEAMS, status="scheduled", score=None, season=2026, tip_hour=22)
    return runtime_with(home, JOBS)


def requests(paths: Paths) -> list[tuple[str, str, str]]:
    """Every request's game, kind and status, in the order they were made."""
    from swish.db import visit

    with visit(paths) as db:
        found = db.execute(
            "SELECT game_id, kind, status FROM ops.run_requests ORDER BY request_id"
        ).fetchall()
    return [(str(game), str(kind), str(status)) for game, kind, status in found]


class StandIns:
    """Stand in for the feature builder, the league's kept rates and the simulator.

    The context it builds holds what the database says of the game at the cutoff: its tip time, its
    newest injury listings, its posted lineups, its referees and the overrides entered for its players.
    So a game is "changed" exactly when one of those is, as with the real builder, and the hours since
    the report move with the clock.
    The simulator hands back games played once at the stand-in league's rates, under the game's own
    ID, with a record made as the real one makes it."""

    def __init__(self, clock: FakeClock, seconds: float = 20.0) -> None:
        self.clock = clock
        # How long a run takes on the test's clock.
        self.seconds = seconds
        self.simulations = played(200)
        self.built: list[tuple[str, datetime]] = []
        # The games each build was told of that wait at the same cutoff.
        self.alongside: list[list[str]] = []
        self.simulated: list[tuple[str, datetime, str | None]] = []
        # What each run was given: its context and how it was asked for.
        self.given: list[tuple[Context, RunSettings]] = []
        # The simulator's settings each run was played with.
        self.played_with: list[SimulatorSettings] = []
        # Games whose features can't be built, and games whose runs fail the run checks.
        self.unbuildable: set[str] = set()
        self.failing: set[str] = set()
        # What a shadow run is stopped by, if anything.
        self.shadow_stops_on: Exception | None = None
        # Each count of the league's rates: the season, its kind, whether afresh, and the database
        # file it read.
        self.counted: list[tuple[int, str, bool, str]] = []

    def build(
        self,
        db: duckdb.DuckDBPyConnection,
        paths: Paths,
        registry: Any,
        game_id: str,
        cutoff: datetime,
        *,
        stage: int = 1,
        alongside: Sequence[str] = (),
        drafts: Sequence[int] = (),
    ) -> Context:
        self.alongside.append(list(alongside))
        if game_id in self.unbuildable:
            raise FeatureError(f"Game {game_id} has no roster.")
        season, season_type, game_date, tip_at, home, away, venue, neutral = (
            db.execute(
                """
            SELECT season, season_type, game_date, tip_at, home_team_id, away_team_id, venue_id,
                is_neutral_site
            FROM core.games WHERE game_id = ?
            """,
                [game_id],
            ).fetchone()
            or (None,) * 8
        )
        game = Game(game_id, season, season_type, game_date, tip_at, home, away, venue, neutral)
        listed = db.execute(
            """
            SELECT team_id, player_name_raw, status FROM pregame.injury_reports
            WHERE game_id = $1 AND report_at = (
                SELECT max(report_at) FROM pregame.injury_reports WHERE game_id = $1 AND report_at <= $2
            )
            ORDER BY ALL
            """,
            [game_id, cutoff],
        ).fetchall()
        report = db.execute(
            "SELECT max(report_at) FROM pregame.injury_reports WHERE game_id = ? AND report_at <= ?",
            [game_id, cutoff],
        ).fetchone()
        lineups = db.execute(
            """
            SELECT team_id, player_id, lineup_type, is_starter, is_active FROM pregame.lineups
            WHERE game_id = ? AND known_at <= ? ORDER BY ALL
            """,
            [game_id, cutoff],
        ).fetchall()
        referees = db.execute(
            """
            SELECT official_name_raw, role FROM pregame.referee_assignments
            WHERE game_id = ? AND known_at <= ? ORDER BY ALL
            """,
            [game_id, cutoff],
        ).fetchall()
        values = [
            Value("G1", "tip", text=str(tip_at)),
            Value("A1", "listed", text=repr(listed)),
            Value("B1", "lineups", text=repr(lineups)),
            Value("E1", "referees", text=repr(referees)),
        ]
        entered = db.execute(
            """
            SELECT player_id, override_type, team_id, value FROM api.overrides_asof($1, $2)
            WHERE override_type IN ('availability', 'minutes_cap', 'minutes_target', 'starter')
              AND NOT is_overtaken
            UNION ALL
            SELECT drafts.player_id, drafts.override_type, rosters.team_id, drafts.value
            FROM model.overrides AS drafts
            JOIN ref.rosters AS rosters USING (player_id)
            WHERE list_contains($3::BIGINT[], drafts.override_id)
            """,
            [game_id, cutoff, list(drafts)],
        ).fetchall()
        # A draft comes last, and stands over the saved one of its player and type.
        overrides = {(player_id, kind): (team_id, value) for player_id, kind, team_id, value in entered}
        for (player_id, kind), (team_id, value) in sorted(overrides.items()):
            by_hand = {"availability": ("A6", "chance"), "starter": ("A6", "starts")}
            feature, name = by_hand.get(kind, ("B12", kind))
            values.append(Value(feature, name, team_id, player_id, number=value))
        if report and report[0] is not None:
            hours = (cutoff - report[0]).total_seconds() / 3600
            values.append(Value("A1", "report_age_hours", number=hours))
        self.built.append((game_id, cutoff))
        return Context(game, cutoff, "fs_test", stage, tuple(values))

    def rates(
        self,
        db: duckdb.DuckDBPyConnection,
        paths: Paths,
        season: int,
        season_type: str = "regular",
        *,
        afresh: bool = False,
    ) -> LeagueRates:
        (file,) = db.execute(
            "SELECT path FROM duckdb_databases() WHERE database_name = current_database()"
        ).fetchone() or ("",)
        self.counted.append((season, season_type, afresh, str(file)))
        return stand_in()

    def simulate(
        self,
        context: Context,
        settings: RunSettings,
        config: SimulatorSettings,
        *,
        league: LeagueRates | None = None,
        code_commit: str | None = None,
        clock: Any = None,
    ) -> Run:
        if settings.run_type == "shadow" and self.shadow_stops_on is not None:
            raise self.shadow_stops_on
        run_at = self.clock.now()
        game_id = context.game.game_id
        seed = 1 if settings.seed is None else settings.seed
        self.given.append((context, settings))
        self.played_with.append(config)
        self.simulated.append((game_id, context.cutoff, settings.cutoff_label))
        self.clock.advance(self.seconds)
        record = RunRecord(
            run_id=run_id_of(game_id, settings.stage, run_at, seed),
            game_id=game_id,
            run_type=settings.run_type,
            cutoff_at=context.cutoff,
            run_at=run_at,
            feature_set_id=context.feature_set_id,
            n_sims=self.simulations.games,
            seed=seed,
            stage=STAGE_NAMES[settings.stage],
            context_hash=context.hash,
            runtime_seconds=self.seconds,
            checks_passed=game_id not in self.failing,
            checks={"scoring": 3 if game_id in self.failing else 0},
            code_commit=code_commit,
            cutoff_label=settings.cutoff_label,
            base_run_id=settings.base_run_id,
        )
        return Run(replace(self.simulations, game_id=game_id), record)
