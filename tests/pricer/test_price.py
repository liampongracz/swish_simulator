"""A run priced through the database, and priced again against later snapshots from its kept games."""

import time
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.pricer import store
from swish.pricer.blend import blend_at
from swish.pricer.checks import PricingCheck
from swish.pricer.compare import MARKET_MOVED, SCORING_ONLY, STARTERS_UNCONFIRMED
from swish.pricer.consensus import Price
from swish.pricer.model import Model
from swish.pricer.price import (
    build_consensus,
    price_reference,
    price_run,
    reference_snapshots,
    reprice,
    starters_unconfirmed,
    update,
)
from swish.simulator import files
from swish.simulator.output import Simulations, join
from swish.simulator.record import RunRecord
from tests.helpers import seeded_database
from tests.pricer.helpers import (
    AWAY_PLAYERS,
    AWAY_TEAM,
    CUTOFF,
    GAME_ID,
    HOME_PLAYERS,
    HOME_TEAM,
    MARKETS,
    MODEL_ALONE,
    US_BOOKS,
    played,
    price,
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
        priced = price_run(db, paths, MODEL_ALONE, sims, record, NOW, "abc123")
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
        # What each flag was decided on is stored, and is the blend worked out from the stored row.
        kept = db.execute(
            "SELECT best_blend_prob, blend_ev, best_model_prob, model_prob, market_prob, best_price_decimal "
            "FROM output.market_edges WHERE run_id = ?",
            [record.run_id],
        ).fetchall()
        assert len(kept) > 100
        for best_blend, blend_ev, best, at_market, market, price_taken in kept:
            assert best_blend == blend_at(best, at_market, market, 1.0)
            assert (blend_ev > 0) == (best_blend * price_taken > 1)


def test_a_stored_run_is_priced_again_from_its_files_without_the_simulator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = setup(paths, sims, record_of(sims))
    with visit(paths) as db:
        price_run(db, paths, MODEL_ALONE, sims, record, NOW)
    first = edges_of(paths, record.run_id)

    def refused(*_: object, **__: object) -> None:
        raise AssertionError("Pricing again must not simulate.")

    monkeypatch.setattr("swish.simulator.run.simulate", refused)
    monkeypatch.setattr("swish.simulator.loop.play", refused)
    with visit(paths) as db:
        priced = reprice(db, paths, MODEL_ALONE, record.run_id, [4], NOW + timedelta(minutes=5))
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
        reprice(db, paths, MODEL_ALONE, record.run_id, [2, 3], NOW)
    assert [row for row in edges_of(paths, record.run_id) if row[0] != 4] == first


def test_a_new_snapshot_is_read_and_the_newest_live_run_priced_against_it(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = setup(paths, sims, record_of(sims))
    with visit(paths) as db:
        price_run(db, paths, MODEL_ALONE, sims, record, NOW)
        done = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
    assert done.snapshots == 1 and [one.run_id for one in done.priced] == [record.run_id]
    with visit(paths) as db:
        assert store.priced_snapshots(db, record.run_id) == {1, 2, 3, 4}
        again = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
    assert again.snapshots == 0 and again.priced == []


def test_a_snapshot_with_no_market_to_price_is_read_once_and_prices_nothing(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = setup(paths, sims, record_of(sims))
    with visit(paths) as db:
        price_run(db, paths, MODEL_ALONE, sims, record, NOW)
        # First baskets alone, which the pricer doesn't price.
        first_baskets = [price(book, "player_first_basket", "yes", None, 900, player_id=101, snapshot_id=5)
                         for book in US_BOOKS[:3]]  # fmt: skip
        write_snapshot(db, 5, first_baskets, LATER, "props")
        done = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
        assert done.snapshots == 2 and store.priced_snapshots(db, record.run_id) == {1, 2, 3, 4}
        reads = db.execute(
            "SELECT snapshot_id, consensus_rows FROM market.consensus_reads ORDER BY 1"
        ).fetchall()
        assert reads[-1] == (5, 0)
        # The minute after, there is nothing new to read.
        again = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
    assert again.snapshots == 0 and again.priced == []


def test_the_latest_edges_show_each_market_from_the_newest_snapshot_that_priced_it(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = setup(paths, sims, record_of(sims))
    with visit(paths) as db:
        db.execute(
            """
            INSERT INTO core.games (game_id, season, season_type, is_cup, game_date, home_team_id,
                away_team_id, is_neutral_site, status, schedule_known_at, source, source_file_id,
                parser_version, loaded_at)
            VALUES (?, 2025, 'regular', false, ?, ?, ?, false, 'scheduled', ?, 'nba_live', 0, 1, ?)
            """,
            [GAME_ID, CUTOFF.date(), HOME_TEAM, AWAY_TEAM, CUTOFF, CUTOFF],
        )
        price_run(db, paths, MODEL_ALONE, sims, record, NOW)
        # A later call of the same pull of props, with points alone.
        everyone = props(Model(sims), HOME_PLAYERS[:5] + AWAY_PLAYERS[:5])
        points = [replace(one, snapshot_id=5) for one in everyone if one.market_key == "player_points"]
        write_snapshot(db, 5, points, LATER, "props")
        update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
        shown = db.execute(
            "SELECT market_key, list(DISTINCT snapshot_id) FROM api.latest_edges WHERE game_id = ? "
            "GROUP BY ALL",
            [GAME_ID],
        ).fetchall()
    assert dict(shown) == {
        "h2h": [4],
        "spreads": [4],
        "totals": [4],
        "player_points": [5],
        "player_rebounds": [3],
        "player_assists": [3],
        "player_points_rebounds_assists": [3],
        "player_points_alternate": [3],
    }


_WRITTEN = (
    "output.projection_runs", "output.projections", "output.market_projections", "output.market_edges",
    "market.consensus", "market.consensus_reads",
)  # fmt: skip


def written(paths: Paths) -> dict[str, int]:
    """How many rows each table a pricing writes to has."""
    with visit(paths) as db:
        rows = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone() for table in _WRITTEN}
    return {table: int(count[0]) for table, count in rows.items() if count is not None}


def broken_check(*_: object) -> list[PricingCheck]:
    return [PricingCheck("made up", ("broken",))]


def test_a_pricing_that_fails_its_checks_writes_nothing_and_the_run_has_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a row that says it passed, a run nobody could price was its game's newest."""
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = setup(paths, sims, record_of(sims))
    with monkeypatch.context() as patched, visit(paths) as db:
        patched.setattr("swish.pricer.price.check_projections", broken_check)
        priced = price_run(db, paths, MODEL_ALONE, sims, record, NOW)
    assert [one.name for one in priced.failed] == ["made up"]
    assert set(written(paths).values()) == {0}

    # Once the fault is mended, the run is priced from its folder.
    with visit(paths) as db:
        assert price_run(db, paths, MODEL_ALONE, sims, record, NOW).failed == []
    first = written(paths)
    assert min(first.values()) > 0 and first["output.projection_runs"] == 1
    # And one that is priced again and fails keeps the prices it had.
    with monkeypatch.context() as patched, visit(paths) as db:
        patched.setattr("swish.pricer.price.check_projections", broken_check)
        assert price_run(db, paths, MODEL_ALONE, sims, record, LATER).failed != []
    assert written(paths) == first


def test_a_pricing_that_breaks_off_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = setup(paths, sims, record_of(sims))
    write_edges = store.write_edges
    asked: list[Sequence[int]] = []

    def stopped(db: Any, run_id: str, snapshot_ids: Sequence[int], *more: Any) -> None:
        """The second snapshot's edges can't be written."""
        asked.append(snapshot_ids)
        if len(asked) == 2:
            raise OSError("No space left on device")
        write_edges(db, run_id, snapshot_ids, *more)

    with monkeypatch.context() as patched, visit(paths) as db:
        patched.setattr(store, "write_edges", stopped)
        with pytest.raises(OSError, match="No space"):
            price_run(db, paths, MODEL_ALONE, sims, record, NOW)
    assert len(asked) == 2 and set(written(paths).values()) == {0}

    # Nor does pricing a stored run again.
    with visit(paths) as db:
        price_run(db, paths, MODEL_ALONE, sims, record, NOW)
    first = written(paths)
    asked.clear()
    with monkeypatch.context() as patched, visit(paths) as db:
        patched.setattr(store, "write_edges", stopped)
        with pytest.raises(OSError, match="No space"):
            reprice(db, paths, MODEL_ALONE, record.run_id, [3, 4], NOW)
    assert written(paths) == first


def test_a_news_run_is_priced_against_the_newest_snapshots_at_its_cutoff(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    # Made 20 minutes after the afternoon cutoff, at no slot of its own.
    news = replace(record_of(sims, label=None), cutoff_at=CUTOFF + timedelta(minutes=20))
    record = setup(paths, sims, news)
    with visit(paths) as db:
        priced = price_run(db, paths, MODEL_ALONE, sims, record, NOW)
    # The newest game lines and props at its cutoff, both from 15 minutes after the afternoon's.
    assert set(priced.edges) == {2, 3}
    assert SCORING_ONLY not in priced.edges[2] and SCORING_ONLY not in priced.edges[3]
    with visit(paths) as db:
        later = reprice(db, paths, MODEL_ALONE, record.run_id, [4], NOW)
    # Priced again an hour on, it sees the spread move since snapshot 2.
    assert later.edges[4][MARKET_MOVED] >= 1


def test_a_what_if_run_is_priced_against_the_snapshots_of_the_run_it_is_compared_with(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    base = setup(paths, sims, record_of(sims))
    what_if = replace(
        record_of(sims, label=None, run_type="what_if"), run_id="what_if_test", base_run_id=base.run_id
    )
    kept = files.read_record(files.keep(paths, sims, what_if))
    with visit(paths) as db:
        first = price_run(db, paths, MODEL_ALONE, sims, base, NOW)
        # The run it is compared with is priced again an hour on.
        since = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW).priced[0]
        second = price_run(db, paths, MODEL_ALONE, sims, kept, NOW)
    assert set(second.edges) == {1, 2, 3, 4}
    assert second.edges == {**first.edges, **since.edges}


def lines_at(snapshot_id: int, model: Model, shift: float = 0.0) -> list[Price]:
    return [replace(one, snapshot_id=snapshot_id) for one in game_lines(model, shift)]


def test_a_lagged_run_flags_nothing_before_its_lag_is_up_and_takes_the_next_pull_where_none_was_made_for_it(
    tmp_path: Path,
) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = files.read_record(files.keep(paths, sims, record_of(sims)))
    model = Model(sims)
    with visit(paths) as db:
        write_snapshot(db, 1, lines_at(1, model), CUTOFF, label="afternoon")
        # A tip off the 15-minute grid: a pull 5 minutes after the cutoff, with the spread five points
        # off, and none made for the pricing time 15 minutes after it.
        write_snapshot(db, 2, lines_at(2, model, 5.0), CUTOFF + timedelta(minutes=5))
        write_snapshot(db, 3, lines_at(3, model), CUTOFF + timedelta(minutes=20))
        write_snapshot(db, 4, lines_at(4, model, 5.0), CUTOFF + timedelta(minutes=35))
        priced = price_run(db, paths, MODEL_ALONE, sims, record, NOW)
        done = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
    # The first pull after the pricing time decides the flags.
    assert set(priced.edges) == {1, 3} and SCORING_ONLY not in priced.edges[3]
    later = done.priced[0].edges
    # The pull before the lag is up is priced for scoring alone, far off as it is, and the one after
    # the stand-in is held back as the market having moved since it.
    assert set(later) == {2, 4} and set(later[2]) == {SCORING_ONLY}
    assert later[4][MARKET_MOVED] >= 1


def test_a_scored_run_a_news_run_has_overtaken_is_still_priced_at_its_pricing_time(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    scored = files.read_record(files.keep(paths, sims, record_of(sims)))
    # A news run of the same game, five minutes after the afternoon cutoff.
    news = replace(
        record_of(sims, label=None),
        run_id="news_test",
        cutoff_at=CUTOFF + timedelta(minutes=5),
        run_at=CUTOFF + timedelta(minutes=6),
    )
    news = files.read_record(files.keep(paths, sims, news))
    model = Model(sims)
    with visit(paths) as db:
        write_snapshot(db, 1, lines_at(1, model), CUTOFF, label="afternoon")
        price_run(db, paths, MODEL_ALONE, sims, scored, NOW)
        price_run(db, paths, MODEL_ALONE, sims, news, NOW)
        # The pull made for the afternoon run's pricing time, and one an hour after its cutoff.
        write_snapshot(db, 2, lines_at(2, model), CUTOFF + timedelta(minutes=15), label="afternoon")
        write_snapshot(db, 3, lines_at(3, model, 5.0), LATER)
        done = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
        again = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
    priced = {one.run_id: one.edges for one in done.priced}
    # The newest run is priced against both. The scored run takes the one that decides its flags.
    assert set(priced[news.run_id]) == {2, 3}
    assert set(priced[scored.run_id]) == {2} and SCORING_ONLY not in priced[scored.run_id][2]
    assert again.priced == []


def test_a_pre_tip_run_a_news_run_has_overtaken_is_priced_by_the_pull_for_its_cutoff_read_late(
    tmp_path: Path,
) -> None:
    """The pull made for a pre-tip run's cutoff is mostly read before the run is priced. Here it is read
    after, and a news run was made in between. The shadow of the pre-tip run is priced by that pull
    too, so the two can be scored side by side."""
    paths = seeded_database(tmp_path)
    sims = played(400)
    scored = files.read_record(files.keep(paths, sims, record_of(sims, label="pre_tip")))
    made = replace(record_of(sims, "pre_tip", "shadow"), run_id="shadow_test", base_run_id=scored.run_id)
    shadow = files.read_record(files.keep(paths, sims, made))
    after = CUTOFF + timedelta(minutes=5)
    news = replace(
        record_of(sims, label=None), run_id="news_test", cutoff_at=after, run_at=after + timedelta(minutes=1)
    )
    news = files.read_record(files.keep(paths, sims, news))
    model = Model(sims)
    with visit(paths) as db:
        for record in (scored, shadow, news):
            price_run(db, paths, MODEL_ALONE, sims, record, NOW)
        write_snapshot(db, 1, lines_at(1, model), CUTOFF, label="pre_tip")
        write_snapshot(db, 2, lines_at(2, model), CUTOFF + timedelta(minutes=10))
        done = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
        again = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
    # The pre-tip run takes no stand-in, so the pull ten minutes on is the news run's alone.
    assert {one.run_id: set(one.edges) for one in done.priced} == {
        news.run_id: {2},
        scored.run_id: {1},
        shadow.run_id: {1},
    }
    assert again.priced == []


def test_a_shadow_run_is_priced_when_the_pull_that_decides_its_scored_runs_flags_arrives(
    tmp_path: Path,
) -> None:
    """A scored run is made again with its overrides left out, moments after its cutoff. The pull that
    decides the flags of both is made 15 minutes later, and a shadow run is in no view of the newest
    runs, so it has to be found for itself."""
    paths = seeded_database(tmp_path)
    sims = played(400)
    scored = files.read_record(files.keep(paths, sims, record_of(sims)))
    shadow = files.read_record(
        files.keep(
            paths,
            sims,
            replace(record_of(sims, run_type="shadow"), run_id="shadow_test", base_run_id=scored.run_id),
        )
    )
    failed = replace(shadow, run_id="shadow_failed", checks_passed=False)
    model = Model(sims)
    with visit(paths) as db:
        write_snapshot(db, 1, lines_at(1, model), CUTOFF, label="afternoon")
        for record in (scored, shadow, failed):
            price_run(db, paths, MODEL_ALONE, sims, record, NOW)
        write_snapshot(db, 2, lines_at(2, model), CUTOFF + timedelta(minutes=15), label="afternoon")
        write_snapshot(db, 3, lines_at(3, model, 5.0), LATER)
        done = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
        again = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
        newest = db.execute("SELECT run_id FROM api.latest_runs").fetchall()
    priced = {one.run_id: one.edges for one in done.priced}
    # The scored run is the game's newest, so it is priced against the later pull too.
    assert set(priced) == {scored.run_id, shadow.run_id}
    assert set(priced[scored.run_id]) == {2, 3} and set(priced[shadow.run_id]) == {2}
    assert SCORING_ONLY not in priced[shadow.run_id][2]
    assert again.priced == [] and newest == [(scored.run_id,)]
    # The same simulated games against the same prices give the same edges.
    of_two = [
        [row for row in edges_of(paths, run_id) if row[0] == 2] for run_id in (scored.run_id, "shadow_test")
    ]
    assert of_two[0] == of_two[1] != []


def test_a_shadow_of_a_scored_run_that_was_made_again_is_priced_no_more(tmp_path: Path) -> None:
    """A scored run made again by hand, with its overrides withdrawn, has no shadow of its own. The old
    one's shadow is still the newest of its cutoff, and has nothing to be scored beside."""
    paths = seeded_database(tmp_path)
    sims = played(400)
    first = files.read_record(files.keep(paths, sims, record_of(sims)))
    made = replace(record_of(sims, run_type="shadow"), run_id="shadow_test", base_run_id=first.run_id)
    shadow = files.read_record(files.keep(paths, sims, made))
    second = replace(first, run_id="made_again", run_at=first.run_at + timedelta(minutes=5))
    second = files.read_record(files.keep(paths, sims, second))
    model = Model(sims)
    with visit(paths) as db:
        for record in (first, shadow, second):
            price_run(db, paths, MODEL_ALONE, sims, record, NOW)
        write_snapshot(db, 1, lines_at(1, model), CUTOFF + timedelta(minutes=15), label="afternoon")
        done = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
        assert [one.run_id for one in done.priced] == [second.run_id]
        # With a shadow of its own, that one is priced and the old one still isn't.
        own = replace(made, run_id="shadow_again", base_run_id=second.run_id)
        own = files.read_record(files.keep(paths, sims, own))
        price_run(db, paths, MODEL_ALONE, sims, own, NOW)
        write_snapshot(db, 2, lines_at(2, model), CUTOFF + timedelta(minutes=16), label="afternoon")
        done = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
    assert {one.run_id for one in done.priced} == {second.run_id, own.run_id}


def test_a_pre_tip_runs_shadow_takes_the_pull_made_for_its_cutoff_and_no_stand_in(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    scored = files.read_record(files.keep(paths, sims, record_of(sims, label="pre_tip")))
    made = replace(record_of(sims, "pre_tip", "shadow"), run_id="shadow_test", base_run_id=scored.run_id)
    shadow = files.read_record(files.keep(paths, sims, made))
    model = Model(sims)
    with visit(paths) as db:
        for record in (scored, shadow):
            price_run(db, paths, MODEL_ALONE, sims, record, NOW)
        # The pull for the cutoff is read after both runs were made, and another ten minutes on.
        write_snapshot(db, 1, lines_at(1, model), CUTOFF, label="pre_tip")
        write_snapshot(db, 2, lines_at(2, model), CUTOFF + timedelta(minutes=10))
        done = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
    assert {one.run_id: set(one.edges) for one in done.priced} == {scored.run_id: {1, 2}, "shadow_test": {1}}


@pytest.mark.parametrize(
    ("label", "props_after"),
    [
        # A morning run: in live no props are pulled at 10:15, and the next pull is the afternoon's.
        ("morning", timedelta(hours=7)),
        # An afternoon run of a game that tips before 5:00 PM: no afternoon props pull, and the next is
        # the pre-tip pull 30 minutes after the pricing time.
        ("afternoon", timedelta(minutes=45)),
    ],
)
def test_a_run_with_no_props_pulled_near_its_pricing_time_never_takes_another_cutoffs_props(
    tmp_path: Path, label: str, props_after: timedelta
) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = files.read_record(files.keep(paths, sims, record_of(sims, label)))
    model = Model(sims)
    with visit(paths) as db:
        write_snapshot(db, 1, lines_at(1, model), CUTOFF, label=label)
        write_snapshot(db, 2, lines_at(2, model), CUTOFF + timedelta(minutes=15), label=label)
        later = [replace(one, snapshot_id=3) for one in props(model, HOME_PLAYERS[:5] + AWAY_PLAYERS[:5])]
        write_snapshot(db, 3, later, CUTOFF + props_after, "props")
        priced = price_run(db, paths, MODEL_ALONE, sims, record, NOW)
        done = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
    assert set(priced.edges) == {1, 2}
    # Priced when the later pull comes in, its props are for scoring alone.
    assert set(done.priced[0].edges) == {3} and set(done.priced[0].edges[3]) == {SCORING_ONLY}


def test_without_a_pull_to_decide_its_flags_a_market_set_is_priced_for_scoring_alone(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = files.read_record(files.keep(paths, sims, record_of(sims)))
    model = Model(sims)
    with visit(paths) as db:
        write_snapshot(db, 1, lines_at(1, model), CUTOFF, label="afternoon")
        # The pulls at 15 and 30 minutes after the cutoff were both missed.
        write_snapshot(db, 2, lines_at(2, model, 5.0), CUTOFF + timedelta(minutes=45))
        priced = price_run(db, paths, MODEL_ALONE, sims, record, NOW)
        done = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
    assert set(priced.edges) == {1}
    # With nothing to tell whether the market has moved since the pricing time, nothing is flagged.
    assert set(done.priced[0].edges[2]) == {SCORING_ONLY}


def test_a_pull_fetched_late_still_decides_the_flags(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = files.read_record(files.keep(paths, sims, record_of(sims)))
    model = Model(sims)
    with visit(paths) as db:
        write_snapshot(db, 1, lines_at(1, model), CUTOFF, label="afternoon")
        # Made for the pricing time, fetched 6 minutes after it.
        reference = CUTOFF + timedelta(minutes=15)
        write_snapshot(
            db, 2, lines_at(2, model), reference, label="afternoon", taken_after=timedelta(minutes=6)
        )
        priced = price_run(db, paths, MODEL_ALONE, sims, record, NOW)
    assert set(priced.edges) == {1, 2} and SCORING_ONLY not in priced.edges[2]


def test_a_live_run_flags_nothing_from_a_close(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = setup(paths, sims, record_of(sims))
    with visit(paths) as db:
        price_run(db, paths, MODEL_ALONE, sims, record, NOW)
        # A close bought back the morning after, five points off the run's spread.
        write_snapshot(db, 5, lines_at(5, Model(sims), 5.0), LATER + timedelta(minutes=30), label="closing")
        done = update(db, paths, MODEL_ALONE, CUTOFF - timedelta(days=1), NOW)
    assert set(done.priced[0].edges[5]) == {SCORING_ONLY}


def test_a_what_if_run_is_held_as_the_run_it_is_compared_with_is(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    base = files.read_record(files.keep(paths, sims, record_of(sims, "pre_tip")))
    what_if = replace(
        record_of(sims, label=None, run_type="what_if"), run_id="what_if_test", base_run_id=base.run_id
    )
    kept = files.read_record(files.keep(paths, sims, what_if))
    with visit(paths) as db:
        # No starters confirmed, and a spread five points off the model's.
        write_snapshot(db, 1, lines_at(1, Model(sims), 5.0), CUTOFF, label="pre_tip")
        first = price_run(db, paths, MODEL_ALONE, sims, base, NOW)
        second = price_run(db, paths, MODEL_ALONE, sims, kept, NOW)
    assert first.edges[1][STARTERS_UNCONFIRMED] >= 1
    assert second.edges == first.edges


def test_a_stage_1_run_flags_no_prop(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = stage_one(2000)
    record = setup(paths, sims, record_of(sims))
    with visit(paths) as db:
        priced = price_run(db, paths, MODEL_ALONE, sims, record, NOW)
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
        priced = price_run(db, paths, MODEL_ALONE, sims, record, NOW)
    # A pre-tip run is priced at its cutoff, and takes no props pull made after it, as there is no time
    # left before the tip; and against the close for scoring alone.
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
        build_consensus(db, [6], store.market_data(db), MODEL_ALONE, None)
        price_run(db, paths, MODEL_ALONE, sims, record, NOW)
    with visit(paths) as db:
        began = time.perf_counter()
        priced = reprice(db, paths, MODEL_ALONE, record.run_id, [4, 6], NOW)
        took = time.perf_counter() - began
    assert sum(priced.edges[6].values()) > 150
    assert took < 1.0, f"Pricing a game again took {took:.2f} seconds."
    assert np.isfinite(took)


def test_a_run_is_set_beside_the_snapshots_that_decide_its_flags_with_nothing_written(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = setup(paths, sims, record_of(sims, run_type="backtest"))
    with visit(paths) as db:
        reference = price_reference(db, MODEL_ALONE, sims, record)
        # The pulls made 15 minutes after the cutoff: the game lines and the props. Not the cutoff's
        # own snapshot, and not the one an hour later.
        assert reference.snapshot_ids == [2, 3] == reference_snapshots(db, record, MODEL_ALONE)
        assert {edge.snapshot_id for edge in reference.edges} == {2, 3}
        assert {row.snapshot_id for row in reference.rows} == {2, 3}
        assert SCORING_ONLY not in {edge.status for edge in reference.edges}
        assert not reference.starters_unconfirmed and not starters_unconfirmed(db, record)
        # Nothing is written: no run, no market and no edge.
        for table in ("output.projection_runs", "market.consensus", "output.market_edges"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchall() == [(0,)], table
        # They are the edges a priced run stores against those snapshots.
        price_run(db, paths, MODEL_ALONE, sims, replace(record, run_type="live"), NOW)
    stored = [row for row in edges_of(paths, record.run_id) if row[0] in (2, 3)]
    assert [
        (edge.snapshot_id, edge.market_key, edge.player_id, edge.outcome, edge.line, edge.status)
        for edge in sorted(
            reference.edges,
            key=lambda edge: (
                edge.snapshot_id,
                edge.market_key,
                edge.player_id or 0,
                edge.outcome,
                edge.line or 0,
            ),
        )
    ] == [(row[0], row[1], row[2], row[3], row[4], row[10]) for row in stored]


def test_a_run_is_blended_by_the_weights_of_the_stage_it_was_made_at(tmp_path: Path) -> None:
    # So a stage 2 run that is priced again after live runs have moved to stage 3 keeps its own.
    paths = seeded_database(tmp_path)
    sims = played(400)
    made_at_2 = setup(paths, sims, record_of(sims, run_type="backtest"))
    config = MODEL_ALONE.model_copy(update={"blend_stage_2": dict.fromkeys(MARKETS, 0.0)})
    with visit(paths) as db:
        for record, weight in ((made_at_2, 0.0), (replace(made_at_2, stage="possession"), 1.0)):
            edges = price_reference(db, config, sims, record).edges
            assert edges and {
                edge.blend_prob == pytest.approx(edge.model_prob if weight else edge.market_prob)
                for edge in edges
            } == {True}


def test_a_pre_tip_run_is_set_beside_the_pull_made_for_its_cutoff_and_held_without_starters(
    tmp_path: Path,
) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = setup(paths, sims, record_of(sims, "pre_tip", "backtest"))
    with visit(paths) as db:
        reference = price_reference(db, MODEL_ALONE, sims, record)
    # No pull is waited for before the tip, and the props pulled 15 minutes on are another run's.
    assert reference.snapshot_ids == [1]
    assert reference.starters_unconfirmed
    assert "flagged" not in {edge.status for edge in reference.edges}
