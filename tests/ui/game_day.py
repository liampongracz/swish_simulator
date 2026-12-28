"""A made-up game day for the tests of the Slate, Game and Edges pages.

Its runs are games the simulator's loop played, kept by the simulator's own writer and priced by the
pricer against odds in the database, so what the pages show here has the shape of what the system
stores. The clock stands at 6:40 PM on the day:

- ``TONIGHT``, Boston at New York at 7:30 PM, has all there is: a run for the morning whose files are
  gone, one for the afternoon with an override and its shadow, and a run the injury report caused.
- ``STARTED``, Miami at Chicago at 6:00 PM, has tipped.
- ``LATER``, Denver at Houston at 9:30 PM, has a stale morning run and a newer one that failed its checks.
- ``NO_RUN``, Golden State at the Lakers at 10:00 PM, has odds and no run.
- ``FINISHED``, New York at Boston the night before, is over.
"""

from dataclasses import replace
from datetime import date, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import tests.helpers
from swish.common import Paths
from swish.db import run_queue, visit
from swish.pricer.model import Model
from swish.pricer.price import price_run, reprice, update
from swish.pricer.store import write_run
from swish.simulator import files
from swish.simulator.output import Simulations
from swish.simulator.record import RunRecord
from swish.simulator.rotation import roster_of
from tests.features.helpers import (
    add_game,
    add_injury_row,
    add_lineup_row,
    add_override,
    add_player,
    add_referee,
    add_roster_spell,
    batch,
    eastern,
)
from tests.helpers import copy_of
from tests.pricer.helpers import (
    AWAY_PLAYERS,
    HOME_PLAYERS,
    MARKETS,
    MODEL_ALONE,
    US_BOOKS,
    played,
    two_sided,
    write_snapshot,
)
from tests.ui.helpers import CELTICS, DAY, KNICKS, NOW, NUGGETS, ROCKETS, quiet_evening

TONIGHT, STARTED, LATER, NO_RUN = "0022500301", "0022500302", "0022500303", "0022500304"
FINISHED = "0022500290"
YESTERDAY = DAY - timedelta(days=1)
BULLS, HEAT, LAKERS, WARRIORS = 1610612741, 1610612748, 1610612747, 1610612744
# Each game's visitors and home team.
TEAMS = {
    TONIGHT: (CELTICS, KNICKS), STARTED: (HEAT, BULLS), LATER: (NUGGETS, ROCKETS),
    NO_RUN: (WARRIORS, LAKERS), FINISHED: (KNICKS, CELTICS),
}  # fmt: skip
# The players of the simulated matchup: the home team's and the visitors'.
STAR, VISITING_STAR = HOME_PLAYERS[0], AWAY_PLAYERS[0]
DOUBTFUL = AWAY_PLAYERS[4]
NAMES = {
    STAR: "Jalen Brunson", 102: "Mikal Bridges", 103: "OG Anunoby", 104: "Karl-Anthony Towns",
    105: "Josh Hart", 106: "Miles McBride", 107: "Mitchell Robinson", 108: "Landry Shamet",
    109: "Tyler Kolek", 110: "Pacome Dadiet", VISITING_STAR: "Jaylen Brown", 202: "Derrick White",
    203: "Payton Pritchard", 204: "Neemias Queta", DOUBTFUL: "Sam Hauser", 206: "Anfernee Simons",
    207: "Jordan Walsh", 208: "Baylor Scheierman", 209: "Hugo Gonzalez", 210: "Luka Garza",
}  # fmt: skip
# On the visitors' roster and in no run.
OUT = 211

MORNING_RUN, AFTERNOON_RUN, SHADOW_RUN, NEWS_RUN = (
    "tonight-am",
    "tonight-pm",
    "tonight-shadow",
    "tonight-news",
)
STARTED_RUN, STALE_RUN, FAILED_RUN, FINISHED_RUN = "started", "later-am", "later-failed", "finished"


def at(hour: int, minute: int = 0) -> datetime:
    """A moment of the day on the Eastern clock."""
    return eastern(DAY, hour, minute)


@cache
def simulated() -> Simulations:
    """The simulated games every run here is made of. The loop plays them once for all tests."""
    return played(400)


def record(run_id: str, game_id: str, cutoff: datetime, label: str | None = None, **more: Any) -> RunRecord:
    sims = simulated()
    made = RunRecord(
        run_id=run_id, game_id=game_id, run_type="live", cutoff_at=cutoff,
        run_at=cutoff + timedelta(minutes=3), feature_set_id="fs_test", n_sims=sims.games, seed=7,
        stage="stint", context_hash=run_id, runtime_seconds=41.0, checks_passed=True,
        checks={"scoring": 0, "overtime_ties": 0}, cutoff_label=label, code_commit="abc1234def",
        model_versions={"stage_2": "stage_2_w47"},
    )  # fmt: skip
    return replace(made, **more)


def make_run(paths: Paths, asked: RunRecord) -> RunRecord:
    """Keep a run's games in its folder and price it against the odds there are."""
    away, home = TEAMS[asked.game_id]
    sims = replace(
        simulated(), game_id=asked.game_id, roster=roster_of(home, away, HOME_PLAYERS, AWAY_PLAYERS)
    )
    kept = files.read_record(files.keep(paths, sims, asked))
    with visit(paths) as db:
        priced = price_run(db, paths, MODEL_ALONE, sims, kept, asked.run_at, "abc1234def")
    assert priced.failed == []
    return kept


def _write_odds(paths: Paths, game_id: str, first: int, *moments: tuple[datetime, float]) -> int:
    """Game lines at each moment, the spread and the total off the model's own by some points, and the
    players' props at the last. Every fifth prop is posted a point under the model's line, where the over
    is worth a flag. BetMGM has every other one of those half a point lower still, and DraftKings the
    best price of the rest."""
    model = Model(simulated())
    fair = {key: model.fair(MARKETS[key]) for key in ("spreads", "totals")}
    assert fair["spreads"] is not None and fair["totals"] is not None
    snapshot_id = first
    with visit(paths) as db:
        for moment, off in moments:
            lines = [
                *two_sided("h2h", None, -150, 130, US_BOOKS[:4]),
                *two_sided("spreads", fair["spreads"] + off, -110, -110, US_BOOKS[:4]),
                *two_sided("totals", fair["totals"] - off, -110, -110, US_BOOKS[:4]),
            ]
            lines = [replace(one, snapshot_id=snapshot_id) for one in lines]
            write_snapshot(db, snapshot_id, lines, moment, game_id=game_id)
            snapshot_id += 1
        props = []
        for number, (player_id, market) in enumerate(
            (player_id, market)
            for player_id in (*HOME_PLAYERS[:6], *AWAY_PLAYERS[:6])
            for market in ("player_points", "player_rebounds", "player_points_rebounds_assists")
        ):
            line = model.fair(MARKETS[market], player_id)
            if line is None:
                continue
            low = number % 5 == 0 and line > 4
            line = line - 1 if low else line
            props += two_sided(market, line, -115, -105, US_BOOKS[2:6], player_id=player_id)
            if low and number % 2:
                props += two_sided(market, line - 0.5, -125, 105, ["betmgm"], player_id=player_id)
            elif low:
                props += two_sided(market, line, 100, -120, ["draftkings"], player_id=player_id)
        for player_id in (STAR, VISITING_STAR):
            for line in (14.5, 19.5, 24.5):
                props += two_sided(
                    "player_points_alternate", line, 150, -190, US_BOOKS[:3], player_id=player_id
                )
        props = [replace(one, snapshot_id=snapshot_id) for one in props]
        write_snapshot(db, snapshot_id, props, moments[-1][0], "props", game_id=game_id)
    return snapshot_id + 1


def _news(paths: Paths) -> None:
    """The rosters, the injury reports, the lineups and the referees."""
    for player_id in (*HOME_PLAYERS, *AWAY_PLAYERS, OUT):
        add_player(paths, player_id)
        team = KNICKS if player_id in HOME_PLAYERS else CELTICS
        add_roster_spell(paths, player_id, team, eastern(YESTERDAY, 9))
    with visit(paths) as db:
        for player_id, name in {**NAMES, OUT: "Jayson Tatum"}.items():
            db.execute("UPDATE ref.players SET full_name = ? WHERE player_id = ?", [name, player_id])
    for report_at, hauser in ((at(16, 30), "questionable"), (at(18, 0), "doubtful")):
        add_injury_row(paths, report_at, TONIGHT, CELTICS, "Tatum, Jayson", "out", player_id=OUT)
        add_injury_row(paths, report_at, TONIGHT, CELTICS, "Hauser, Sam", hauser, player_id=DOUBTFUL)
        add_injury_row(paths, report_at, TONIGHT, KNICKS, "Somebody, New", "questionable")
        add_injury_row(paths, report_at, NO_RUN, LAKERS, "Lakers", "not_submitted")
    # In the first report alone, so the second takes him off it.
    add_injury_row(paths, at(16, 30), TONIGHT, KNICKS, "Hart, Josh", "probable", player_id=105)
    for team, players in ((KNICKS, HOME_PLAYERS), (CELTICS, AWAY_PLAYERS)):
        for player_id in players:
            starts = player_id in players[:5]
            add_lineup_row(paths, at(18, 35), TONIGHT, team, player_id, "confirmed", starter=starts)
    for number, role in enumerate(("umpire", "crew_chief", "referee")):
        add_referee(
            paths, at(9, 5), TONIGHT, None, role, name=("Zach Zarba", "Scott Foster", "Ed Malloy")[number]
        )


def _requests(paths: Paths) -> dict[str, int]:
    """What asked for tonight's runs, and one that found nothing new."""
    asked: dict[str, int] = {}

    def add(
        kind: str, reason: str | None, when: datetime, status: str, run_id: str | None, said: str | None
    ) -> None:
        with visit(paths) as db:
            by = run_queue.UI if reason == run_queue.MANUAL else run_queue.SCHEDULER
            made = run_queue.add(db, TONIGHT, kind, reason, when, when, when, by)
            db.execute(
                "UPDATE ops.run_requests SET status = ?, run_id = ?, finished_at = ?, message = ? "
                "WHERE request_id = ?",
                [status, run_id, when + timedelta(minutes=4), said, made.request_id],
            )
        asked[run_id or status] = made.request_id

    add("morning", None, at(10), "done", MORNING_RUN, None)
    add("afternoon", None, at(17), "done", AFTERNOON_RUN, None)
    add("news", run_queue.INJURY_REPORT, at(18, 2), "done", NEWS_RUN, None)
    nothing = f"Nothing the game depends on has changed since run {NEWS_RUN}."
    add("news", run_queue.MANUAL, at(18, 20), "skipped", None, nothing)
    return asked


# The last day the live bets have been scored for. The test of the flag rule starts from a day in
# config/pricer.toml that is after this one and moves with every change of the rule, so the scores say
# they are of a day long after it.
SCORED_THROUGH = date(2027, 6, 30)


def _live_scores(paths: Paths) -> None:
    """What the morning's scoring wrote of the flagged bets so far."""
    with visit(paths) as db:
        db.execute(
            """
            INSERT INTO output.backtest_runs (
                backtest_run_id, description, start_date, end_date, level, split, roster_mode, created_at
            ) VALUES ('live', 'Every live day so far.', ?, ?, 'game', 'live', 'live', ?)
            """,
            [SCORED_THROUGH - timedelta(days=3), SCORED_THROUGH, NOW],
        )
        for segment, bets in (("rule=flagged|group=props", 34), ("rule=flagged", 36)):
            for metric, value, low, high in (
                ("clv", 0.0124, -0.0041, 0.0287), ("clv_dates", 4.0, None, None),
                ("clv_above_zero", 0.89, None, None), ("roi", -0.031, -0.21, 0.15),
                ("model_edge", 0.052, None, None),
            ):  # fmt: skip
                db.execute(
                    "INSERT INTO output.backtest_scores VALUES ('live', ?, ?, ?, ?, ?, ?)",
                    [segment, metric, value, bets, low, high],
                )


@cache
def _built() -> Paths:
    folder = tests.helpers.seeded_database_folder
    assert folder is not None
    paths = quiet_evening(folder / "game_day")
    with batch(paths):
        for game_id in (TONIGHT, STARTED, LATER, NO_RUN):
            add_game(paths, game_id, DAY, *TEAMS[game_id], status="scheduled", score=None)
        add_game(paths, FINISHED, YESTERDAY, *TEAMS[FINISHED], score=(104, 113))
    with visit(paths) as db:
        for game_id, tip in ((STARTED, at(18)), (LATER, at(21, 30)), (NO_RUN, at(22))):
            db.execute("UPDATE core.games SET tip_at = ? WHERE game_id = ?", [tip, game_id])
    _news(paths)
    override_id = add_override(
        paths, at(16, 45), STAR, 24.0, game_id=TONIGHT, expires_at=at(19, 30), kind="minutes_cap"
    )
    add_override(
        paths, at(12), None, None, game_id=TONIGHT, team_id=CELTICS, expires_at=at(19, 30), kind="note",
        text="Boston flew in this morning.",
    )  # fmt: skip
    asked = _requests(paths)
    _live_scores(paths)

    after = _write_odds(paths, TONIGHT, 1, (at(10), 1.0), (at(10, 15), 1.0))
    after = _write_odds(paths, TONIGHT, after, (at(14), 0.5), (at(17), 0.5), (at(17, 15), 0.5))
    after = _write_odds(paths, STARTED, after, (at(17, 45), 0.0))
    after = _write_odds(paths, LATER, after, (at(10, 15), 0.0))
    after = _write_odds(paths, NO_RUN, after, (at(10, 15), 0.0), (at(17, 15), 1.5))
    after = _write_odds(paths, FINISHED, after, (eastern(YESTERDAY, 19, 15), 0.0))

    make_run(paths, record(MORNING_RUN, TONIGHT, at(10), "morning", request_id=asked[MORNING_RUN]))
    capped: dict[str, Any] = {"override_ids": (override_id,)}
    make_run(
        paths, record(AFTERNOON_RUN, TONIGHT, at(17), "afternoon", request_id=asked[AFTERNOON_RUN], **capped)
    )
    make_run(
        paths, record(SHADOW_RUN, TONIGHT, at(17), "afternoon", run_type="shadow", base_run_id=AFTERNOON_RUN)
    )
    make_run(paths, record(NEWS_RUN, TONIGHT, at(18, 2), request_id=asked[NEWS_RUN], **capped))
    make_run(paths, record(STARTED_RUN, STARTED, at(17, 45), "pre_tip"))
    stale = {"features": f"The morning update of {DAY} hadn't finished."}
    make_run(paths, record(STALE_RUN, LATER, at(10), "morning", stale_inputs=stale))
    make_run(paths, record(FINISHED_RUN, FINISHED, eastern(YESTERDAY, 19, 15), "pre_tip"))
    failed = record(FAILED_RUN, LATER, at(17), "afternoon", checks_passed=False, checks={"scoring": 3})
    _write_odds(paths, TONIGHT, after, (at(18, 30), 0.0))
    with visit(paths) as db:
        write_run(db, paths, failed)
        db.execute("UPDATE output.projection_runs SET sims_path = NULL WHERE run_id = ?", [MORNING_RUN])
        update(db, paths, MODEL_ALONE, eastern(YESTERDAY, 0), NOW)
        reprice(db, paths, MODEL_ALONE, NEWS_RUN, [after, after + 1], NOW)
    return paths


def game_day(home: Path) -> Paths:
    """A copy of the day in ``home``, for one test to change as it likes."""
    return copy_of(_built(), home)
