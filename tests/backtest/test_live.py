"""The live runs scored the next morning against the close and against what happened."""

import json
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pytest

from swish.backtest import live
from swish.backtest.bets import HISTORY, NO_HISTORY, SAME_LINE, UNSETTLED, VOID, Around, Score
from swish.backtest.errors import BacktestError
from swish.backtest.live import LIVE_ID, projection_scores, score_day, score_to_date
from swish.backtest.record import (
    DEVELOPMENT,
    BacktestRun,
    check_tables,
    read_bets,
    read_rows,
    record,
    relative,
    write_rows,
)
from swish.backtest.scoring import in_middle, placed
from swish.common import Paths, Settings
from swish.common.settings import load_settings
from swish.db import read_copy, visit
from swish.pricer.model import Model
from swish.pricer.price import price_run
from swish.simulator.output import Simulations
from tests.backtest.test_baseline import run
from tests.features.helpers import add_box_line, add_game
from tests.helpers import seeded_database
from tests.pricer.helpers import (
    AWAY_PLAYERS,
    AWAY_TEAM,
    BOOKS,
    CONFIG,
    CUTOFF,
    GAME_ID,
    HOME_PLAYERS,
    HOME_TEAM,
    MARKETS,
    played,
    write_snapshot,
)
from tests.pricer.test_price import game_lines, props, record_of, setup

DAY = date(2025, 11, 20)
NOW = datetime(2025, 11, 21, 11, 5, tzinfo=UTC)
CLOSE = CUTOFF + timedelta(hours=2, minutes=39)


@pytest.fixture
def paths(home: Path) -> Paths:
    return seeded_database(home)


def live_game(paths: Paths, sims: Simulations, shift: float = 0.0, finished: bool = True) -> str:
    """A game with a live afternoon run priced against its snapshots, its close, and its result:
    the home team by 10, 210 points in all, and a line for four of the home team's players. The
    close's spread is ``shift`` points from the one the run was priced against."""
    kept = setup(paths, sims, record_of(sims))
    model = Model(sims)
    with visit(paths) as db:
        price_run(db, paths, CONFIG, sims, kept, CUTOFF + timedelta(minutes=16), "abc123")
        write_snapshot(
            db, 5, [replace(one, snapshot_id=5) for one in game_lines(model, shift)], CLOSE, label="closing"
        )
        closing_props = props(model, HOME_PLAYERS[:5] + AWAY_PLAYERS[:5])
        write_snapshot(
            db, 6, [replace(one, snapshot_id=6) for one in closing_props], CLOSE, "props", "closing"
        )
    add_game(
        paths, GAME_ID, DAY, AWAY_TEAM, HOME_TEAM, score=(100, 110) if finished else None,
        status="final" if finished else "scheduled", season=2025,
    )  # fmt: skip
    if finished:
        for place, player_id in enumerate(HOME_PLAYERS[:4]):
            add_box_line(
                paths, GAME_ID, player_id, HOME_TEAM, 30 - 2 * place, points=20 - 3 * place,
                rebounds=6, assists=5, threes=2, steals=1, blocks=1, turnovers=2,
            )  # fmt: skip
    return kept.run_id


def stored(paths: Paths, statement: str, *values: Any) -> list[tuple[Any, ...]]:
    with visit(paths) as db:
        return db.execute(statement, list(values)).fetchall()


def test_a_days_live_runs_are_scored_against_the_close_and_what_happened(paths: Paths) -> None:
    run_id = live_game(paths, played(400))
    day = score_day(paths, DAY, CONFIG, Around([]), NOW, "abc123")
    again = score_day(paths, DAY, CONFIG, Around([]), NOW, "abc123")

    # The game has an afternoon run and no other: the other two cutoffs are counted as missing.
    assert (day.games, dict(day.runs), day.stale, day.unsettled) == (1, {"afternoon": 1}, 0, 0)
    assert (day.missing["morning"], day.missing["pre_tip"], day.missing["afternoon"]) == (1, 1, 0)
    assert day.unpriced["afternoon"] == 0
    # The bets are the run's stored edges against the pulls made 15 minutes after its cutoff, each
    # with a price: not the cutoff's own snapshot, priced for scoring alone, nor the close.
    [(edges,)] = stored(
        paths,
        "SELECT count(*) FROM output.market_edges WHERE run_id = ? AND snapshot_id IN (2, 3) "
        "AND best_price_decimal IS NOT NULL",
        run_id,
    )
    table = day.table
    assert table is not None and len(table) == edges > 0
    assert set(table.rows()["cutoff"]) == {"afternoon"}
    # The close was read into the market on the way: the game lines' and the props'.
    assert stored(
        paths, "SELECT DISTINCT snapshot_id FROM market.consensus WHERE snapshot_id > 4 ORDER BY 1"
    ) == [
        (5,),
        (6,),
    ]
    rows = table.rows()
    lines = rows["market_key"] == "spreads"
    assert set(rows["close_how"][lines]) == {SAME_LINE}
    # The close has the prices the run was priced against, so nothing beat it or lost to it but by
    # the best price's distance from the market.
    assert np.allclose(rows["close_prob"][lines], rows["market_prob"][lines])
    # The home team won by 10 with 210 points in all.
    home = lines & (rows["outcome"] == "home")
    assert set(rows["result"][home]) == {"win" if -rows["best_line"][home][0] < 10 else "loss"}
    # A prop of a player with no line in the box score is void. The four who played are settled.
    props_of = {player: rows["result"][rows["player_id"] == player] for player in HOME_PLAYERS[:5]}
    assert set(props_of[HOME_PLAYERS[4]]) == {VOID}
    assert all(VOID not in set(props_of[player]) and len(props_of[player]) for player in HOME_PLAYERS[:4])
    assert VOID in set(rows["result"][rows["player_id"] == AWAY_PLAYERS[0]])

    # The day's bets are kept as a file, and its row and scores are written once however often.
    assert day.file is not None and day.file.name == "2025-11-20.bets.parquet"
    back = read_bets(day.file, MARKETS, list(BOOKS))
    assert len(back) == len(table) and np.array_equal(back.columns["price"], table.columns["price"])
    assert stored(
        paths,
        "SELECT backtest_run_id, start_date, split, level, cutoff_rule, n_sims, scores_path, code_commit, "
        "layers->>'$.missing.morning' FROM output.backtest_runs",
    ) == [
        ("live_2025-11-20", DAY, "live", "market", "afternoon", 400, relative(paths, day.file), "abc123", "1")
    ]
    scores = {
        (segment, metric): (value, n)
        for segment, metric, value, n in stored(
            paths, "SELECT segment, metric, value, n FROM output.backtest_scores WHERE backtest_run_id = ?",
            "live_2025-11-20",
        )
    }  # fmt: skip
    assert len(scores) == len(day.scores) == len(again.scores)
    assert ("cutoff=afternoon|market=spreads", "clv") in scores
    assert ("cutoff=afternoon|market=spreads", "roi") in scores
    # The projections of the four who played, and of the game, are scored too.
    assert scores["cutoff=afternoon|stat=points", "mae"][1] == 4
    assert scores["cutoff=afternoon|stat=margin", "bias"][1] == 1
    assert 0 <= scores["cutoff=afternoon|stat=minutes", "coverage_80"][0] <= 1


def test_every_live_day_so_far_is_scored_as_one(paths: Paths) -> None:
    live_game(paths, played(400))
    assert score_to_date(paths, NOW) == (None, [])
    day = score_day(paths, DAY, CONFIG, Around([]), NOW)
    table, scores = score_to_date(paths, NOW, "abc123")
    # Scored again, the row of every day as one isn't taken for a day of its own, though on the
    # first day it starts and ends on one date as a day's row does.
    assert score_to_date(paths, NOW, "abc123")[1] == scores

    assert table is not None and day.table is not None and len(table) == len(day.table)
    assert stored(
        paths,
        "SELECT start_date, end_date, split FROM output.backtest_runs WHERE backtest_run_id = ?",
        LIVE_ID,
    ) == [(DAY, DAY, "live")]
    [(count,)] = stored(
        paths, "SELECT count(*) FROM output.backtest_scores WHERE backtest_run_id = ?", LIVE_ID
    )
    assert count == len(scores) == len(day.scores)


def test_a_close_that_moved_is_scored_from_the_history_of_results(paths: Paths) -> None:
    # The spread closed two points from where the run was priced against it.
    live_game(paths, played(400), shift=2.0)
    # Past home margins fell a point or three points from their closing spread, half each way.
    history = Around(
        [
            ("spreads", line, line + apart)
            for line in (-4.5, 2.5, 7.5)
            for apart in (1.0, -1.0, 3.0, -3.0) * 20
        ]
    )
    day = score_day(paths, DAY, CONFIG, history, NOW)

    assert day.table is not None
    rows = day.table.rows()
    home = (rows["market_key"] == "spreads") & (rows["outcome"] == "home")
    away = (rows["market_key"] == "spreads") & (rows["outcome"] == "away")
    assert set(rows["close_how"][home | away]) == {HISTORY}
    # The close asks the home team for two points fewer than the bet did, at even odds. Half of the
    # past margins above their spread were above it by more than two, so at the bet's line the home
    # side covers a quarter of the time.
    assert rows["close_prob"][home].tolist() == pytest.approx([0.25])
    assert rows["close_prob"][away].tolist() == pytest.approx([0.75])
    assert rows["clv"][away][0] == pytest.approx(0.75 - 1 / rows["price"][away][0])
    # A history that never fell as far as the bet's line is from the close says nothing of it.
    near = Around([("spreads", 2.5, 2.5 + apart) for apart in (1.0, -1.0, 1.5, -1.5) * 60])
    unread = score_day(paths, DAY, CONFIG, near, NOW)
    assert unread.table is not None
    again = unread.table.rows()
    assert set(again["close_how"][again["market_key"] == "spreads"]) == {NO_HISTORY}
    assert np.isnan(again["clv"][again["market_key"] == "spreads"]).all()


def test_a_game_with_no_result_yet_is_scored_again_the_next_morning(paths: Paths) -> None:
    live_game(paths, played(400), finished=False)
    early = score_day(paths, DAY, CONFIG, Around([]), NOW)
    assert early.unsettled == 1 and early.table is not None
    assert set(early.table.rows()["result"]) == {UNSETTLED}
    assert not len(early.projections["projected"])

    # The box score arrives, and the day is scored again in its place.
    with visit(paths) as db:
        db.execute(
            "UPDATE core.games SET status = 'final', home_score = 110, away_score = 100 WHERE game_id = ?",
            [GAME_ID],
        )
    add_box_line(paths, GAME_ID, HOME_PLAYERS[0], HOME_TEAM, 30, points=20, rebounds=6, assists=5)
    late = score_day(paths, DAY, CONFIG, Around([]), NOW + timedelta(days=1))
    assert late.unsettled == 0 and late.table is not None
    assert UNSETTLED not in set(late.table.rows()["result"][late.table.rows()["market_key"] == "totals"])
    assert stored(paths, "SELECT count(*), max(created_at) FROM output.backtest_runs") == [
        (1, NOW + timedelta(days=1))
    ]


def test_a_run_whose_inputs_were_out_of_date_is_scored_apart(paths: Paths) -> None:
    run_id = live_game(paths, played(400))
    with visit(paths) as db:
        db.execute(
            "UPDATE output.projection_runs SET stale_inputs = ? WHERE run_id = ?",
            [json.dumps({"features": "The morning update of 2025-11-20 hadn't finished."}), run_id],
        )
    day = score_day(paths, DAY, CONFIG, Around([]), NOW)

    assert day.stale == 1 and day.table is not None and day.table.columns["stale"].all()
    segments = {score.segment for score in day.scores}
    assert segments and all(segment.startswith("stale") for segment in segments)


def test_a_day_with_no_live_run_scores_nothing(paths: Paths) -> None:
    day = score_day(paths, DAY, CONFIG, Around([]), NOW)

    assert (day.games, day.table, day.file) == (0, None, None)
    assert stored(paths, "SELECT count(*) FROM output.backtest_runs") == [(0,)]


def test_the_database_is_closed_while_a_day_is_scored_and_its_files_written(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    live_game(paths, played(400))
    open_now: list[str] = []
    visits: list[str] = []

    @contextmanager
    def counted(paths: Paths) -> Iterator[duckdb.DuckDBPyConnection]:
        with visit(paths) as db:
            open_now.append("open")
            visits.append("visit")
            try:
                yield db
            finally:
                open_now.pop()

    def with_it_closed(name: str) -> None:
        real = getattr(live, name)

        def checked(*given: Any, **named: Any) -> Any:
            assert not open_now, f"{name} ran with the database held"
            visits.append(name)
            return real(*given, **named)

        monkeypatch.setattr(live, name, checked)

    monkeypatch.setattr(live, "visit", counted)
    # The work that takes time: scoring each bet against the close, resampling the dates of every
    # segment, and writing and reading the files.
    for name in (
        "scored",
        "scores_of",
        "projection_scores",
        "write_bets",
        "write_rows",
        "read_bets",
        "read_rows",
    ):
        with_it_closed(name)
    score_day(paths, DAY, CONFIG, Around([]), NOW)
    # One visit to read the day and one to write its scores, with the work between them.
    assert visits[0] == "visit" and visits[-1] == "visit" and visits.count("visit") == 2
    assert {"scored", "scores_of", "projection_scores", "write_bets", "write_rows"} <= set(visits[1:-1])
    visits.clear()
    score_to_date(paths, NOW)
    assert visits[0] == "visit" and visits[-1] == "visit" and visits.count("visit") == 2
    assert {"read_bets", "read_rows", "scores_of", "projection_scores"} <= set(visits[1:-1])


def test_a_day_with_projections_and_no_bet_still_counts_and_leaves_no_old_file(paths: Paths) -> None:
    run_id = live_game(paths, played(400))
    first = score_day(paths, DAY, CONFIG, Around([]), NOW)
    assert first.file is not None and first.file.is_file()
    projections = first.file.with_name("2025-11-20.projections.parquet")
    assert projections.is_file()

    # The odds turn out to have been missed: the run has no edge left, and its projections stand.
    with visit(paths) as db:
        db.execute("DELETE FROM output.market_edges WHERE run_id = ?", [run_id])
    again = score_day(paths, DAY, CONFIG, Around([]), NOW)
    assert again.file is None and again.unpriced["afternoon"] == 1
    # The file of the bets it no longer has is gone, so nothing reads them back.
    assert not first.file.exists() and projections.is_file()
    assert stored(paths, "SELECT scores_path FROM output.backtest_runs") == [(None,)]

    # The day has no bet and still counts toward the projections' scores of every day so far.
    table, scores = score_to_date(paths, NOW)
    assert table is None
    assert {score.metric for score in scores} == {"mae", "bias", "coverage_50", "coverage_80"}
    [(count,)] = stored(
        paths, "SELECT count(*) FROM output.backtest_scores WHERE backtest_run_id = ?", LIVE_ID
    )
    assert count == len(scores) > 0

    # With its box score taken back too, the day has nothing, and neither file is left.
    with visit(paths) as db:
        db.execute("UPDATE core.games SET status = 'scheduled', home_score = NULL, away_score = NULL")
    score_day(paths, DAY, CONFIG, Around([]), NOW)
    assert not projections.exists()
    assert score_to_date(paths, NOW) == (None, [])


def test_the_bets_of_days_before_the_rule_are_left_out_of_every_day_as_one(paths: Paths) -> None:
    live_game(paths, played(400))
    day = score_day(paths, DAY, CONFIG, Around([]), NOW)
    assert day.table is not None and len(day.table)

    # Counted from its own day, the day's bets are in.
    table, scores = score_to_date(paths, NOW, bets_from=DAY)
    assert table is not None and len(table) == len(day.table)
    assert any(score.segment.startswith("cutoff=") for score in scores)

    # Counted from the day after, they are another rule's. Its projections still count, and the
    # day keeps its own row and file.
    table, scores = score_to_date(paths, NOW, bets_from=DAY + timedelta(days=1))
    assert table is None
    assert {score.metric for score in scores} == {"mae", "bias", "coverage_50", "coverage_80"}
    assert day.file is not None and day.file.is_file()
    assert stored(paths, "SELECT count(*) FROM output.backtest_runs WHERE backtest_run_id <> ?", LIVE_ID) == [
        (1,)
    ]


def test_a_range_of_percentiles_counts_an_end_as_half_in_and_no_width_as_no_answer() -> None:
    # Nine games in ten without a block: every stored percentile is 0, and the range is a point.
    assert np.isnan(live._inside(0.0, 0.0, 0.0)) and np.isnan(live._inside(1.0, 0.0, 0.0))
    assert np.isnan(live._inside(3.0, None, 4.0))
    assert live._inside(1.0, 0.0, 2.0) == 1.0
    assert live._inside(0.0, 0.0, 2.0) == 0.5 and live._inside(2.0, 0.0, 2.0) == 0.5
    assert live._inside(3.0, 0.0, 2.0) == 0.0


# The simulated games of a statistic, a hundred of each: how many have 0 of it, 1, 2 and so on.
COUNTS = {
    "assists of a reserve": (40, 30, 17, 8, 3, 2),
    "blocks": (95, 4, 1),
    "one number": (100,),
    "points of a starter": (0, 1, 2, 4, 7, 11, 15, 17, 15, 11, 8, 5, 3, 1),
}


@pytest.mark.parametrize("counts", COUNTS.values(), ids=COUNTS)
def test_a_calibrated_run_holds_half_and_four_fifths_whatever_the_statistic(counts: tuple[int, ...]) -> None:
    simulated = np.repeat(np.arange(len(counts)), counts)
    assert len(simulated) == 100
    # What happens is as likely as the simulated games have it.
    for low, high in ((0.25, 0.75), (0.1, 0.9)):
        held = [live._pit_inside(simulated, float(real), low, high) for real in simulated]
        assert np.mean(held) == pytest.approx(high - low)


def test_the_percentiles_alone_read_a_calibrated_small_count_low() -> None:
    simulated = np.repeat(np.arange(6), COUNTS["assists of a reserve"])
    p10, p90 = np.percentile(simulated, (10, 90))
    held = np.mean([live._inside(float(real), p10, p90) for real in simulated])
    # Past what the drift alarm fails at, with nothing wrong with the run.
    assert p10 == 0 and held == pytest.approx(0.71)


@pytest.mark.parametrize("counts", COUNTS.values(), ids=COUNTS)
def test_a_results_place_is_what_drawing_one_comes_to_on_average(counts: tuple[int, ...]) -> None:
    simulated = np.repeat(np.arange(len(counts)), counts)
    draws = (np.arange(2000) + 0.5) / 2000
    # The last two are above every simulated number, and between two of them.
    for real in (*range(len(counts)), len(counts) + 3, 0.5):
        inside = np.array([in_middle(placed(float(real), simulated, uniform)) for uniform in draws])
        half, most = inside.mean(axis=0)
        assert live._pit_inside(simulated, float(real), 0.25, 0.75) == pytest.approx(half, abs=1e-3)
        assert live._pit_inside(simulated, float(real), 0.1, 0.9) == pytest.approx(most, abs=1e-3)


def test_a_days_results_are_placed_among_the_runs_kept_games(paths: Paths) -> None:
    sims = played(400)
    run_id = live_game(paths, sims)
    day = score_day(paths, DAY, CONFIG, Around([]), NOW)
    held = {
        (entity, stat): (half, most)
        for entity, stat, half, most in zip(
            *(day.projections[name] for name in ("entity", "stat", "inside_50", "inside_80")), strict=True
        )
    }
    team, place = Model(sims).places[HOME_PLAYERS[0]]
    on_the_floor = sims.stat("seconds")[:, team, place] > 0

    def among(numbers: np.ndarray, actual: float) -> tuple[float, float]:
        return (
            live._pit_inside(numbers, actual, 0.25, 0.75),
            live._pit_inside(numbers, actual, 0.1, 0.9),
        )

    # He had 20 points, 5 assists and a block, and the home team won by 10 with 210 points in all.
    player = str(HOME_PLAYERS[0])
    for stat, column, actual in (("points", "points", 20.0), ("assists", "ast", 5.0), ("blocks", "blk", 1.0)):
        assert held[player, stat] == among(sims.stat(column)[on_the_floor, team, place], actual)
    assert held["game", "margin"] == among(sims.margin, 10.0)
    assert held["game", "total"] == among(sims.total, 210.0)
    # Every result has a place, a statistic whose percentiles are all 0 too.
    assert day.unkept == 0 and not any(np.isnan(one).any() for one in held.values())

    # With the run's folder gone, or its path, the ranges are read from the stored percentiles.
    [(p10, p25, p75, p90)] = stored(
        paths,
        "SELECT p10, p25, p75, p90 FROM output.projections WHERE run_id = ? AND entity_id = ? "
        "AND stat_name = 'points' AND period = 'full_game'",
        run_id, player,
    )  # fmt: skip
    shutil.rmtree(paths.run_folder(GAME_ID, run_id))
    for forget in (False, True):
        if forget:
            with visit(paths) as db:
                db.execute("UPDATE output.projection_runs SET sims_path = NULL")
        again = score_day(paths, DAY, CONFIG, Around([]), NOW)
        mine = (again.projections["entity"] == player) & (again.projections["stat"] == "points")
        assert again.unkept == 1
        assert again.projections["inside_50"][mine] == [live._inside(20.0, p25, p75)]
        assert again.projections["inside_80"][mine] == [live._inside(20.0, p10, p90)]
        # The rest of the row is the same.
        for name in ("entity", "stat", "projected", "actual"):
            assert np.array_equal(again.projections[name], day.projections[name])
    shown = run("backtest", "live", "2025-11-21", "--days", "1")
    assert "  1 runs no longer have their simulated games." in shown


def test_the_morning_command_scores_the_last_days_and_every_day_so_far(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    live_game(paths, played(400))
    # The settings count the live test from a day after this game's: the day is scored, and its
    # bets are left out of every day as one.
    assert load_settings(paths).pricer.live_test_from == date(2026, 12, 22)
    lines = run("backtest", "live", "2025-11-21", "--days", "2").splitlines()
    assert lines[1].startswith("2025-11-20: 1 games. Runs scored: 0 morning, 1 afternoon, 0 pre_tip. ")
    assert not any(line.startswith("Every live day") for line in lines)
    assert stored(
        paths, "SELECT DISTINCT metric FROM output.backtest_scores WHERE backtest_run_id = 'live' ORDER BY 1"
    ) == [("bias",), ("coverage_50",), ("coverage_80",), ("mae",)]

    # Counted from the game's own day, they are in.
    def counted_from_the_day(paths: Paths) -> Settings:
        read = load_settings(paths)
        pricer = read.pricer.model_copy(update={"live_test_from": DAY})
        changed: Settings = read.model_copy(update={"pricer": pricer})
        return changed

    monkeypatch.setattr("swish.common.runtime.load_settings", counted_from_the_day)
    shown = run("backtest", "live", "2025-11-21", "--days", "2")

    lines = shown.splitlines()
    assert lines[0] == "2025-11-19: no game with a live run at a cutoff."
    assert lines[1].startswith("2025-11-20: 1 games. Runs scored: 0 morning, 1 afternoon, 0 pre_tip. ")
    assert "  1 games had no morning run." in lines and "  1 games had no pre_tip run." in lines
    assert "Every live day from 2025-11-20, the first flagged by the rule in config/pricer.toml:" in lines
    assert any(line.startswith("The edge confirmation test, part 3, live:") for line in lines)
    assert sorted(stored(paths, "SELECT backtest_run_id FROM output.backtest_runs")) == [
        ("live",),
        ("live_2025-11-20",),
    ]
    # The day's misses are audited, the last 30 days are looked over, and the pages' copy of the database
    # is made again with all of it in.
    assert any(line.startswith("Audited 1 finished games: ") for line in lines)
    assert "The last 30 days, from 2025-10-22 to 2025-11-20: ok." in lines
    assert json.loads(paths.drift_file.read_text(encoding="utf-8"))["day"] == "2025-11-21"
    with read_copy(paths) as copy:
        assert copy.execute("SELECT count(*) FROM output.backtest_runs").fetchone() == (2,)
        flagged = copy.execute("SELECT count(*) FROM output.residual_flags").fetchall()
    assert flagged == stored(paths, "SELECT count(*) FROM output.residual_flags") != [(0,)]
    assert "--days is 1 or more" in run("backtest", "live", "2025-11-21", "--days", "0", code=1)
    # A morning with nothing to score says so and ends well.
    assert run("backtest", "live", "2025-12-25").splitlines()[0] == (
        "2025-12-22: no game with a live run at a cutoff."
    )


def test_projections_are_scored_by_cutoff_and_statistic() -> None:
    rows = {
        "cutoff": np.array(["morning", "morning", "pre_tip"], dtype=object),
        "stat": np.array(["points", "points", "margin"], dtype=object),
        "projected": np.array([20.0, 10.0, 4.0]),
        "actual": np.array([26.0, 8.0, -3.0]),
        "inside_50": np.array([0.0, 1.0, np.nan]),
        "inside_80": np.array([1.0, 0.5, 0.0]),
    }
    scores = {(score.segment, score.metric): (score.value, score.n) for score in projection_scores(rows)}

    assert scores["cutoff=morning|stat=points", "mae"] == (4.0, 2)
    assert scores["cutoff=morning|stat=points", "bias"] == (-2.0, 2)
    assert scores["cutoff=morning|stat=points", "coverage_50"] == (0.5, 2)
    assert scores["cutoff=morning|stat=points", "coverage_80"] == (0.75, 2)
    assert scores["cutoff=pre_tip|stat=margin", "bias"] == (7.0, 1)
    assert ("cutoff=pre_tip|stat=margin", "coverage_50") not in scores
    assert projection_scores({}) == []


def test_a_backtest_is_recorded_in_place_of_what_its_id_had(paths: Paths) -> None:
    first = BacktestRun(
        "edges_test", "A test.", date(2023, 10, 24), date(2025, 4, 13), DEVELOPMENT, NOW,
        cutoff_rule="morning, afternoon, pre_tip", layers={"stage": 2}, hypothesis="It holds.", n_sims=2000,
    )  # fmt: skip
    with visit(paths) as db:
        check_tables(db)
        record(
            db, first, [Score("rule=flagged", "clv", 0.012, 340, 0.004, 0.02), Score("stale", "void", 2.0, 2)]
        )
        record(db, replace(first, verdict="pass"), [Score("rule=flagged", "clv", 0.015, 350, 0.005, 0.025)])
    assert stored(
        paths,
        "SELECT split, level, roster_mode, n_sims, layers->>'$.stage', verdict FROM output.backtest_runs",
    ) == [("development", "market", "as_known", 2000, "2", "pass")]
    assert stored(paths, "SELECT segment, metric, value, n, ci_low, ci_high FROM output.backtest_scores") == [
        ("rule=flagged", "clv", 0.015, 350, 0.005, 0.025)
    ]
    # A database from before the tables says how to get them, before a long run starts.
    with duckdb.connect() as empty, pytest.raises(BacktestError, match="Run `swish db migrate`"):
        check_tables(empty)


def test_rows_are_written_to_a_file_and_read_back_the_same(tmp_path: Path) -> None:
    rows = {
        "game_date": np.array(["2025-11-20", "2025-11-21"], dtype="datetime64[D]"),
        "name": np.array(["a", "b"], dtype=object),
        "value": np.array([0.5, np.nan]),
        "flag": np.array([True, False]),
        "count": np.array([3, -1], dtype=np.int64),
    }
    file = tmp_path / "rows.parquet"
    write_rows(rows, file)
    back = read_rows(file)

    assert not file.with_name("rows.parquet.partial").exists()
    assert back["game_date"].dtype == np.dtype("datetime64[D]")
    assert back["game_date"].tolist() == rows["game_date"].tolist()
    assert back["name"].tolist() == ["a", "b"] and back["flag"].tolist() == [True, False]
    assert back["value"][0] == 0.5 and np.isnan(back["value"][1])
    assert back["count"].tolist() == [3, -1]
