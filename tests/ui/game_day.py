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

import numpy as np

import tests.helpers
from swish.backtest import drift
from swish.backtest.audit import audit_days
from swish.common import Paths
from swish.db import refresh_working_copy, run_queue, visit
from swish.overrides import OverrideInput, ask_what_if
from swish.pricer.model import Model
from swish.pricer.price import price_run, reprice, update
from swish.pricer.store import write_run
from swish.simulator import files
from swish.simulator.output import Simulations
from swish.simulator.record import PRELIMINARY, RunRecord
from swish.simulator.rotation import roster_of
from swish.ui import queries
from tests.features.helpers import (
    add_box_line,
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


def make_run(
    paths: Paths,
    asked: RunRecord,
    games: Simulations | None = None,
    adjustments: dict[str, Any] | None = None,
) -> RunRecord:
    """Keep a run's games in its folder and price it against the odds there are."""
    away, home = TEAMS[asked.game_id]
    sims = replace(
        games or simulated(),
        game_id=asked.game_id,
        roster=roster_of(home, away, HOME_PLAYERS, AWAY_PLAYERS),
    )
    kept = files.read_record(files.keep(paths, sims, asked, adjustments))
    with visit(paths) as db:
        priced = price_run(db, paths, MODEL_ALONE, sims, kept, asked.run_at, "abc1234def")
    assert priced.failed == []
    return kept


# The run of tonight's game that says why its projections moved, and the teammate they turn on.
TWO_CASES_RUN, IN_DOUBT = "tonight-two-cases", 104


def in_two_cases(of_five: int = 2) -> Simulations:
    """The simulated games with a home player out of two in every five, or of another number, in which the
    star plays eight minutes more and scores the points that were his."""
    sims = simulated()
    lines, active, started = sims.lines.copy(), sims.active.copy(), sims.started.copy()
    out = np.arange(sims.games) % 5 < of_five
    place, star = HOME_PLAYERS.index(IN_DOUBT), HOME_PLAYERS.index(STAR)
    seconds, points = sims.stats.index("seconds"), sims.stats.index("points")
    lines[out, 0, star, seconds] += 8 * 60
    lines[out, 0, star, points] += lines[out, 0, place, points]
    lines[out, 0, place], active[out, 0, place], started[out, 0, place] = 0, False, False
    return replace(sims, lines=lines, active=active, started=started)


def why_it_moved() -> dict[str, Any]:
    """What a run of tonight's game says of it, in the form ``swish.simulator.adjustments`` writes."""

    def steps(**by: float) -> list[dict[str, Any]]:
        return [{"step": name, "by": number} for name, number in by.items()]

    return {
        "version": 1,
        "stage": 3,
        "players": [
            {
                "team_id": KNICKS, "player_id": STAR, "simulated": 33.2,
                "minutes": steps(
                    usual=34.1, teammates=2.6, share=0.0, override=-4.0, team_total=-0.62, game_kind=0.0,
                    rotation=1.9, anchor=-0.9, played=0.12,
                ),
                "teammates": [{"player_id": IN_DOUBT, "by": 2.1}, {"player_id": 105, "by": 0.5}],
            },
            {
                "team_id": CELTICS, "player_id": VISITING_STAR, "simulated": 35.0,
                "minutes": steps(rotation=35.4, anchor=-0.4, played=0.0), "teammates": [],
            },
        ],
        "scoring": [
            {
                "team_id": team_id, "ratings": ratings,
                "steps": steps(
                    offense=offense, opponent=opponent, lineup=lineup, opponent_lineup=0.0, conditions=0.0,
                    opponent_conditions=0.0, home_edge=edge,
                ),
                "held": {"own": 112.9, "target": 114.1, "times": 1.0106, "landed": 114.0},
            }
            for team_id, ratings, offense, opponent, lineup, edge in (
                (KNICKS, 115.2, 117.3, -2.6, -0.7, 1.2), (CELTICS, 114.0, 118.0, -2.8, 0.0, -1.2),
            )
        ],
        "pace": {
            "steps": steps(league=99.4, home=-1.8, away=-2.1, length=0.9), "ratings": 96.4, "times": 0.9698,
            "held": {"own": 97.3, "target": 96.8, "times": 0.9949, "landed": 96.9},
        },
        "fouls": {"shooting": 1.0412, "other": 0.9871},
        "overrides": [{"team_id": KNICKS, "player_id": STAR, "kind": "minutes_cap", "value": 24.0}],
    }  # fmt: skip


def two_cases_run(paths: Paths) -> RunRecord:
    """Tonight's newest run: its star's projection turns on a teammate, and it says what moved it."""
    asked = record(TWO_CASES_RUN, TONIGHT, at(18, 32))
    return make_run(paths, asked, in_two_cases(), why_it_moved())


# The changes the tests try on tonight's newest run: the home centre ruled out, and the star's minutes capped.
RULED_OUT = OverrideInput(
    "availability", "What-if.", "own_read", player_id=IN_DOUBT, game_id=TONIGHT, value=0
)
CAPPED = OverrideInput("minutes_cap", "What-if.", "own_read", player_id=STAR, game_id=TONIGHT, value=28)


def try_out(paths: Paths, *entries: OverrideInput, when: datetime = NOW) -> run_queue.Request:
    """Ask for a what-if run of tonight's newest run, as the page does. With no change named it rules the
    centre out."""
    with visit(paths) as db:
        return ask_what_if(db, TONIGHT, NEWS_RUN, at(18, 2), entries or (RULED_OUT,), when)


def set_standing(paths: Paths, request: run_queue.Request, status: str, run_id: str | None = None,
                 message: str | None = None) -> None:  # fmt: skip
    """Leave a request as the run lane would."""
    with visit(paths) as db:
        db.execute(
            "UPDATE ops.run_requests SET status = ?, run_id = coalesce(?, run_id), message = ? "
            "WHERE request_id = ?",
            [status, run_id, message, request.request_id],
        )


def answer(paths: Paths, request: run_queue.Request, *, first_look: bool = False) -> RunRecord:
    """Make a request's what-if run, the first look of it or the whole, as the run lane does."""
    run_id = f"what-if-{request.request_id}{'-look' if first_look else ''}"
    made = record(
        run_id, TONIGHT, at(18, 2), run_type="what_if",
        run_at=NOW + timedelta(seconds=10 if first_look else 40), base_run_id=NEWS_RUN,
        request_id=request.request_id, override_ids=request.override_ids,
        checks={"scoring": 0, PRELIMINARY: first_look}, n_sims=2000 if first_look else 10000,
    )  # fmt: skip
    kept = make_run(paths, made, in_two_cases(of_five=5))
    set_standing(paths, request, "running" if first_look else "done", kept.run_id)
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
# config/pricer.toml that is a year after this one, so the scores say they are of a day after that.
SCORED_THROUGH = date(2026, 12, 30)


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


# What the days before left, which the Performance and Audit pages show.

DEVELOPMENT, REFERENCE = "2024-25-new", "2024-25-old"
# The flagged props of each live day scored so far: how many, and their closing line value.
LIVE_DAYS = ((10, 0.031), (6, -0.012), (12, 0.018), (8, 0.0125))
# A game nobody has a run of, two days before.
UNRUN = "0022500280"
type Row = tuple[str, str, float, int, float | None, float | None]


def _bet_scores(clv: float, bets: int) -> list[Row]:
    """The segments of the flagged bets that a backtest of bets stores."""
    segments = {
        "rule=flagged|cutoff=pre_tip|group=props": 1.0, "rule=best_price|cutoff=pre_tip|group=props": 0.2,
        "cutoff=pre_tip|status=flagged": 1.0, "cutoff=pre_tip|status=no_edge": -1.5,
        "cutoff=pre_tip|status=large_gap": 0.4, "cutoff=pre_tip|market=player_points|status=flagged": 1.3,
        "cutoff=pre_tip|market=player_rebounds|status=flagged": 0.7,
    }  # fmt: skip
    return [
        row
        for segment, times in segments.items()
        for row in (
            (segment, "clv", clv * times, bets, clv * times - 0.004, clv * times + 0.004),
            (segment, "roi", 2 * clv * times, bets, None, None),
            (segment, "win_rate", 0.53, bets, None, None),
        )
    ]


def _projection_scores(miss: float) -> list[Row]:
    """Those of the projections, which a backtest of whole games stores at each cutoff."""
    return [
        (f"cutoff={cutoff}|stat={stat}", metric, value, 1200, None, None)
        for cutoff in ("morning", "pre_tip")
        for stat, size in (("margin", 11.0), ("minutes", 4.6), ("points", 4.9))
        for metric, value in (
            ("mae", size + miss + (0.3 if cutoff == "morning" else 0)), ("bias", -0.21),
            ("coverage_50", 0.51), ("coverage_80", 0.79),
        )
    ]  # fmt: skip


def _override_scores() -> list[Row]:
    """The scores of 34 overrides, of which the availability ones are enough to read and the caps aren't."""
    made: list[Row] = []
    for segment, count, gain in (
        ("override=all", 34, 1.6), ("override_source=news_report", 34, 1.6),
        ("override_type=availability", 31, 1.9), ("override_type=minutes_cap", 3, -1.4),
    ):  # fmt: skip
        for stat, size in (("minutes", 1.0), ("points", 0.4), ("margin", 0.1)):
            made += [
                (f"{segment}|stat={stat}", "scored", count, count, None, None),
                (f"{segment}|stat={stat}", "gain", gain * size, count, gain * size - 0.8, gain * size + 0.8),
                (f"{segment}|stat={stat}", "win_rate", 0.647, count, None, None),
            ]
    return made


def _write_scores(paths: Paths, backtest_run_id: str, rows: list[Row], first: date, last: date, split: str,
                  reference: str | None = None) -> None:  # fmt: skip
    with visit(paths) as db:
        db.execute(
            """
            INSERT INTO output.backtest_runs (
                backtest_run_id, description, start_date, end_date, level, split, roster_mode, created_at,
                reference_run_id
            ) VALUES (?, ?, ?, ?, 'game', ?, 'as_of', ?, ?) ON CONFLICT DO NOTHING
            """,
            [backtest_run_id, f"What {backtest_run_id} did.", first, last, split, NOW, reference],
        )
        db.executemany(
            "INSERT INTO output.backtest_scores VALUES (?, ?, ?, ?, ?, ?, ?)",
            [[backtest_run_id, *row] for row in rows],
        )


def _last_night(paths: Paths) -> None:
    """The box score of the game that is over, and the audit of it. The star played nearly all of it, the
    visitors' star made his shots, and everybody else did about what was projected."""
    with visit(paths) as db:
        projected = {
            (int(player), stat): mean
            for player, stat, mean in db.execute(
                "SELECT entity_id, stat_name, mean FROM output.projections "
                "WHERE run_id = ? AND entity_type = 'player' AND period = 'full_game'",
                [FINISHED_RUN],
            ).fetchall()
        }
    for player_id in (*HOME_PLAYERS, *AWAY_PLAYERS):
        team = KNICKS if player_id in HOME_PLAYERS else CELTICS
        minutes, points, rebounds, assists, threes = (
            projected[player_id, stat] for stat in ("minutes", "points", "rebounds", "assists", "threes_made")
        )
        more = 28 if player_id in (STAR, VISITING_STAR) else 0
        his = player_id == VISITING_STAR
        played_for = 47 if player_id == STAR else max(round(minutes), 1)
        add_box_line(
            paths, FINISHED, player_id, team, played_for, points=round(points) + more,
            rebounds=round(rebounds), assists=round(assists), threes=round(threes),
            field_goals=22 if his else None, free_throws=6 if his else None,
        )  # fmt: skip
    audit_days(paths, YESTERDAY, YESTERDAY)


@cache
def _built_with_a_past() -> Paths:
    folder = tests.helpers.seeded_database_folder
    assert folder is not None
    paths = copy_of(_built(), folder / "past_days")
    with batch(paths):
        add_game(paths, UNRUN, YESTERDAY - timedelta(days=1), HEAT, BULLS, score=(99, 90))
    _last_night(paths)
    first = SCORED_THROUGH - timedelta(days=len(LIVE_DAYS) - 1)
    for number, (bets, clv) in enumerate(LIVE_DAYS):
        day = first + timedelta(days=number)
        _write_scores(
            paths, f"live_{day}", [(queries.FLAGGED_PROPS, "clv", clv, bets, None, None)], day, day, "live"
        )
    live = [*_bet_scores(0.0124, 36), *_projection_scores(0.4), *_override_scores()]
    _write_scores(paths, queries.LIVE, live, first, SCORED_THROUGH, "live")
    season = (date(2024, 10, 22), date(2025, 4, 13))
    for name, miss, reference in ((REFERENCE, 0.2, None), (DEVELOPMENT, 0.0, REFERENCE)):
        rows: list[Row] = [
            (queries.FLAGGED_PROPS, "clv", 0.0187 - miss / 100, 17257, 0.0177, 0.0197),
            *_bet_scores(0.0187, 17257), *_projection_scores(miss),
        ]  # fmt: skip
        _write_scores(paths, name, rows, *season, "development", reference)
    # The same player out again and again, and once more by mistake.
    for back in (3, 5, 9):
        entered = NOW - timedelta(days=back)
        add_override(paths, entered, VISITING_STAR, 0.0)
    add_override(paths, NOW - timedelta(days=4), VISITING_STAR, 0.0, withdrawn_at=NOW - timedelta(days=4))
    drift.update(paths, DAY, at(7, 1))
    refresh_working_copy(paths)
    return paths


def past_days(home: Path) -> Paths:
    """The game day with the days before it: last night's game audited, the live days scored, two backtests
    recorded and a player who is entered as out time after time."""
    return copy_of(_built_with_a_past(), home)
