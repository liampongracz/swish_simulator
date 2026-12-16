"""A run priced through the database, and priced again against later snapshots from its kept games."""

import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.pricer import store
from swish.pricer.compare import MARKET_MOVED, SCORING_ONLY
from swish.pricer.consensus import Price
from swish.pricer.model import Model
from swish.pricer.price import build_consensus, price_run, reprice, update
from swish.simulator import files
from swish.simulator.output import Simulations, join
from swish.simulator.record import RunRecord
from tests.helpers import seeded_database
from tests.pricer.helpers import (
    AWAY_PLAYERS,
    CONFIG,
    CUTOFF,
    GAME_ID,
    HOME_PLAYERS,
    MARKETS,
    US_BOOKS,
    played,
    stage_one,
    two_sided,
    write_snapshot,
)

NOW = datetime(2025, 11, 20, 23, 30, tzinfo=UTC)
LATER = CUTOFF + timedelta(minutes=60)


def record_of(sims: Simulations, label: str | None = "afternoon", run_type: str = "live") -> RunRecord:
    return RunRecord(
        run_id=f"{GAME_ID}_s{sims.stage}_test",
        game_id=GAME_ID,
        run_type=run_type,
        cutoff_at=CUTOFF,
        run_at=CUTOFF + timedelta(minutes=2),
        feature_set_id="fs_test",
        n_sims=sims.games,
        seed=1,
        stage={1: "baseline", 2: "stint"}[sims.stage],
        context_hash="context",
        runtime_seconds=1.0,
        checks_passed=True,
        checks={"overtime_ties": 0},
        cutoff_label=label,
    )


def game_lines(model: Model, shift: float = 0.0) -> list[Price]:
    """Four books at the model's own fair spread and total, moved by ``shift`` points."""
    spread, total = model.fair(MARKETS["spreads"]), model.fair(MARKETS["totals"])
    assert spread is not None and total is not None
    return [
        *two_sided("h2h", None, -150, 130, US_BOOKS[:4]),
        *two_sided("spreads", spread + shift, -110, -110, US_BOOKS[:4]),
        *two_sided("totals", total, -110, -110, US_BOOKS[:4]),
    ]


def props(model: Model, players: tuple[int, ...]) -> list[Price]:
    found: list[Price] = []
    for player_id in players:
        for market in (
            "player_points",
            "player_rebounds",
            "player_assists",
            "player_points_rebounds_assists",
        ):
            fair = model.fair(MARKETS[market], player_id)
            if fair is not None:
                found.extend(two_sided(market, fair, -115, -105, US_BOOKS[:5], player_id=player_id))
        found.extend(two_sided("player_points_alternate", 9.5, 150, -190, US_BOOKS[:3], player_id=player_id))
    return found


def setup(paths: Paths, sims: Simulations, record: RunRecord) -> RunRecord:
    """Keep the run, and write its snapshots: game lines at the cutoff and 15 minutes after it, props
    15 minutes after it, and game lines an hour after it with the spread moved five points."""
    folder = files.keep(paths, sims, record)
    model = Model(sims)
    with visit(paths) as db:
        write_snapshot(db, 1, [replace(one, snapshot_id=1) for one in game_lines(model)], CUTOFF)
        reference = CUTOFF + timedelta(minutes=15)
        write_snapshot(
            db, 2, [replace(one, snapshot_id=2) for one in game_lines(model)], reference, label="afternoon"
        )
        prop_prices = props(model, HOME_PLAYERS[:5] + AWAY_PLAYERS[:5])
        write_snapshot(
            db, 3, [replace(one, snapshot_id=3) for one in prop_prices], reference, "props", "afternoon"
        )
        write_snapshot(db, 4, [replace(one, snapshot_id=4) for one in game_lines(model, 5.0)], LATER)
    return files.read_record(folder)


def edges_of(paths: Paths, run_id: str) -> list[tuple[Any, ...]]:
    with visit(paths) as db:
        return db.execute(
            """
            SELECT snapshot_id, market_key, player_id, outcome, line, model_prob, market_prob, best_book_key,
                best_line, ev, status
            FROM output.market_edges WHERE run_id = ?
            ORDER BY snapshot_id, market_key, player_id NULLS FIRST, outcome, line
            """,
            [run_id],
        ).fetchall()


def test_a_run_is_priced_against_its_snapshots_and_written(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = setup(paths, sims, record_of(sims))
    with visit(paths) as db:
        priced = price_run(db, paths, CONFIG, sims, record, NOW, "abc123")
        assert priced.failed == [] and priced.projections > 0 and priced.lines > 0
        # The cutoff's snapshot is for comparison, and the one 15 minutes later decides the flags.
        assert set(priced.edges) == {1, 2, 3}
        assert set(priced.edges[1]) == {SCORING_ONLY}
        assert SCORING_ONLY not in priced.edges[2] and SCORING_ONLY not in priced.edges[3]
        run = db.execute(
            "SELECT sims_path, model_versions->>'pricer', stage FROM output.projection_runs WHERE run_id = ?",
            [record.run_id],
        ).fetchone()
        assert (
            run is not None and run[0] == f"runs/{GAME_ID}/{record.run_id}" and run[1].startswith("pricer_")
        )
        [(versions,)] = db.execute(
            "SELECT count(*) FROM model.model_versions WHERE component = 'pricer'"
        ).fetchall()
        assert versions == 1
        [(consensus,)] = db.execute("SELECT count(DISTINCT snapshot_id) FROM market.consensus").fetchall()
        assert consensus == 3
        [(bimodal, players)] = db.execute(
            "SELECT count(*) FILTER (WHERE is_bimodal), count(DISTINCT entity_id) FROM output.projections "
            "WHERE run_id = ? AND entity_type = 'player'",
            [record.run_id],
        ).fetchall()
        assert players == 20 and bimodal >= 0
        alternate = db.execute(
            "SELECT count(*) FROM output.market_edges WHERE market_key = 'player_points_alternate'"
        ).fetchone()
        assert alternate is not None and alternate[0] == 20


def test_a_stored_run_is_priced_again_from_its_files_without_the_simulator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = setup(paths, sims, record_of(sims))
    with visit(paths) as db:
        price_run(db, paths, CONFIG, sims, record, NOW)
    first = edges_of(paths, record.run_id)

    def refused(*_: object, **__: object) -> None:
        raise AssertionError("Pricing again must not simulate.")

    monkeypatch.setattr("swish.simulator.run.simulate", refused)
    monkeypatch.setattr("swish.simulator.loop.play", refused)
    with visit(paths) as db:
        priced = reprice(db, paths, CONFIG, record.run_id, [4], NOW + timedelta(minutes=5))
    later = [row for row in edges_of(paths, record.run_id) if row[0] == 4]
    statuses = {(row[1], row[3]): row[10] for row in later}
    # The spread moved five points since the run's snapshot. The model favors the side that got the
    # five points, by more than three sampling errors of 400 games, and the move holds it back.
    model = Model(sims)
    spread = model.fair(MARKETS["spreads"])
    assert spread is not None
    shares = model.shares(MARKETS["spreads"], None, "home", spread + 5.0)
    assert shares is not None and shares.no_push is not None and shares.sampling_error is not None
    assert shares.no_push - 1 / 1.9091 > 3 * shares.sampling_error
    assert statuses["spreads", "home"] == MARKET_MOVED
    assert priced.edges[4][MARKET_MOVED] >= 1
    # Same run, same snapshot, same answer.
    assert [row for row in edges_of(paths, record.run_id) if row[0] != 4] == first
    with visit(paths) as db:
        reprice(db, paths, CONFIG, record.run_id, [2, 3], NOW)
    assert [row for row in edges_of(paths, record.run_id) if row[0] != 4] == first


def test_a_new_snapshot_is_read_and_the_newest_live_run_priced_against_it(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = setup(paths, sims, record_of(sims))
    with visit(paths) as db:
        price_run(db, paths, CONFIG, sims, record, NOW)
        done = update(db, paths, CONFIG, CUTOFF - timedelta(days=1), NOW)
    assert done.snapshots == 1 and [one.run_id for one in done.priced] == [record.run_id]
    with visit(paths) as db:
        assert store.priced_snapshots(db, record.run_id) == {1, 2, 3, 4}
        again = update(db, paths, CONFIG, CUTOFF - timedelta(days=1), NOW)
    assert again.snapshots == 0 and again.priced == []


def test_a_stage_1_run_flags_no_prop(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = stage_one(2000)
    record = setup(paths, sims, record_of(sims))
    with visit(paths) as db:
        priced = price_run(db, paths, CONFIG, sims, record, NOW)
        statuses = db.execute(
            "SELECT DISTINCT status FROM output.market_edges WHERE snapshot_id = 3 AND run_id = ?",
            [record.run_id],
        ).fetchall()
    assert priced.failed == [] and statuses == [(SCORING_ONLY,)]


def test_a_backtest_run_is_scored_against_the_close_and_flags_nothing_from_it(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = setup(paths, sims, record_of(sims, "pre_tip", "backtest"))
    with visit(paths) as db:
        write_snapshot(
            db, 5, [replace(one, snapshot_id=5) for one in game_lines(Model(sims))], LATER, label="closing"
        )
        priced = price_run(db, paths, CONFIG, sims, record, NOW)
    # A pre-tip run is priced at its cutoff, and against the close for scoring alone.
    assert set(priced.edges) == {1, 5}
    assert set(priced.edges[5]) == {SCORING_ONLY}


def test_a_game_is_priced_again_in_under_a_second(tmp_path: Path) -> None:
    """Build step P4's bar, on a run of 10,000 games and a props snapshot of every player."""
    paths = seeded_database(tmp_path)
    block = played(500)
    sims = join([block] * 20)
    record = setup(paths, sims, record_of(sims))
    model = Model(sims)
    with visit(paths) as db:
        many = [replace(one, snapshot_id=6) for one in props(model, HOME_PLAYERS + AWAY_PLAYERS)]
        write_snapshot(db, 6, many, LATER, "props")
        build_consensus(db, [6], store.market_data(db), CONFIG, None)
        price_run(db, paths, CONFIG, sims, record, NOW)
    with visit(paths) as db:
        began = time.perf_counter()
        priced = reprice(db, paths, CONFIG, record.run_id, [4, 6], NOW)
        took = time.perf_counter() - began
    assert sum(priced.edges[6].values()) > 150
    assert took < 1.0, f"Pricing a game again took {took:.2f} seconds."
    assert np.isfinite(took)
