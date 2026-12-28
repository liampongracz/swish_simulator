"""Past cutoffs replayed: a run's edges against the snapshots that decide its flags, as bets."""

from collections import Counter
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from swish.backtest import cli as backtest_cli
from swish.backtest import edges
from swish.backtest.bets import PROPS, RULES, SAME_LINE, VOID, Around, kin_of, scored, table_of
from swish.backtest.bets_report import report_lines
from swish.backtest.edges import Replayed, bets_of_run, joined_replays, walk_edges
from swish.backtest.errors import BacktestError
from swish.common import Paths, PricerSettings, PricingRules, SimulatorSettings
from swish.db import visit
from swish.features import read_registry
from swish.pricer import store
from swish.pricer.compare import FLAGGED, LARGE_GAP, STARTERS_UNCONFIRMED
from swish.pricer.model import Model
from swish.pricer.price import build_consensus, price_reference
from swish.simulator import Run, files
from swish.simulator.rates import stand_in
from tests.backtest.test_baseline import run
from tests.features.helpers import add_box_line, add_game, eastern, repo_registry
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
    MODEL_ALONE,
    US_BOOKS,
    played,
    two_sided,
    write_snapshot,
)
from tests.pricer.test_price import game_lines, props, record_of, setup
from tests.simulator.helpers import CONFIG as SIMULATOR

DAY = date(2025, 11, 20)


@pytest.fixture
def paths(home: Path) -> Paths:
    return seeded_database(home)


def test_a_runs_bets_are_its_edges_at_the_snapshots_that_decide_its_flags(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = setup(paths, sims, record_of(sims, run_type="backtest"))
    replayed = Replayed(("afternoon",), 400)
    with visit(paths) as db:
        reference = price_reference(db, CONFIG, sims, record)
    bets = bets_of_run(DAY, GAME_ID, "afternoon", reference, CONFIG, replayed)

    # Every side the pricer set beside the market is counted, and each with a price is a bet.
    assert replayed.sides["afternoon"] == len(reference.edges)
    assert len(bets) == len(reference.edges) - replayed.unpriced["afternoon"] > 0
    assert {bet.cutoff for bet in bets} == {"afternoon"} and {bet.game_date for bet in bets} == {DAY}
    priced = {
        (edge.market_key, edge.player_id, edge.outcome, edge.line): edge
        for edge in reference.edges
        if edge.best_price_decimal is not None
    }
    for bet in bets:
        edge = priced[bet.market_key, bet.player_id, bet.outcome, bet.line]
        assert (bet.status, bet.price, bet.best_line, bet.model_prob, bet.market_prob) == (
            edge.status, edge.best_price_decimal, edge.best_line, edge.model_prob, edge.market_prob,
        )  # fmt: skip
    # Each bet carries whether the market it was set against was thin or had one side alone.
    market = {(row.market_key, row.player_id, row.outcome, row.line): row for row in reference.rows}
    for bet in bets:
        row = market[bet.market_key, bet.player_id, bet.outcome, bet.line]
        assert (bet.is_thin, bet.is_one_sided) == (row.is_thin, row.is_one_sided)
    assert not any(bet.starters_unconfirmed or bet.stale for bet in bets)

    # With no close and no result the bets still make a table and a report.
    kin = kin_of(MARKETS)
    table = table_of(
        [scored(bet, {}, None, MARKETS, kin, Around([]), CONFIG) for bet in bets], MARKETS, BOOKS
    )
    lines = report_lines(table, "part 1, development")
    assert lines[0].startswith(f"{len(bets):,} bets on 1 dates")
    assert any("no close" in line for line in lines)


def test_the_flagged_bets_are_the_blend_by_three_points_with_the_holds_kept(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = files.read_record(files.keep(paths, sims, record_of(sims, run_type="backtest")))
    model = Model(sims)
    # Points and rebounds have a blend weight, and assists, the alternate points and the game
    # lines have none. Each player's lines are a few points off the model's, by his place.
    config = PricerSettings(
        props=PricingRules(max_vig=0.15, moved_line=1.0, large_gap=0.30),
        blend={"player_points": 0.2, "player_rebounds": 0.3},
    )
    prices = []
    for place, player_id in enumerate(HOME_PLAYERS[:5] + AWAY_PLAYERS[:5]):
        for market in ("player_points", "player_rebounds", "player_assists"):
            fair = model.fair(MARKETS[market], player_id)
            if fair is not None:
                line = max(0.5, fair + place - 4)
                prices.extend(two_sided(market, line, -115, -105, US_BOOKS[:5], player_id=player_id))
        prices.extend(two_sided("player_points_alternate", 2.5, 150, -190, US_BOOKS[:3], player_id=player_id))
    at = CUTOFF + timedelta(minutes=15)
    with visit(paths) as db:
        lines = [replace(one, snapshot_id=1) for one in game_lines(model, 5.0)]
        write_snapshot(db, 1, lines, at, label="afternoon")
        write_snapshot(db, 2, [replace(one, snapshot_id=2) for one in prices], at, "props", "afternoon")
        reference = price_reference(db, config, sims, record)
    bets = bets_of_run(DAY, GAME_ID, "afternoon", reference, config)
    kin = kin_of(MARKETS)
    table = table_of(
        [scored(bet, {}, None, MARKETS, kin, Around([]), config) for bet in bets], MARKETS, BOOKS
    )

    flagged = RULES["flagged"](table)
    assert flagged.sum() >= 2
    assert (flagged == RULES["blend_by_3_unheld"](table)).all()
    # Some of them are over the old limit of 8 points on the model's own edge, and under the new.
    assert {bet.status for bet in bets} >= {FLAGGED, LARGE_GAP, "no_edge"}
    assert any(bet.status == FLAGGED and bet.model_prob - bet.market_prob > 0.08 for bet in bets)
    # Nothing without a blend weight is flagged or held, however far the model is from it: the
    # spread is five points off the model's.
    weighted = set(config.blend)
    assert {bet.status for bet in bets if bet.market_key not in weighted} == {"no_edge"}
    assert {bet.market_key for bet in bets if bet.market_key not in weighted} >= {
        "spreads", "player_assists", "player_points_alternate",
    }  # fmt: skip
    assert not (flagged & ~table.group(PROPS)).any()


def test_a_pre_tip_runs_bets_say_its_starters_werent_confirmed(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    sims = played(400)
    record = setup(paths, sims, record_of(sims, "pre_tip", "backtest"))
    # Priced on the model alone, so there are sides that would be flagged to hold back.
    with visit(paths) as db:
        reference = price_reference(db, MODEL_ALONE, sims, record)
    bets = bets_of_run(DAY, GAME_ID, "pre_tip", reference, MODEL_ALONE)

    assert bets and all(bet.starters_unconfirmed for bet in bets)
    assert FLAGGED not in {bet.status for bet in bets}
    assert STARTERS_UNCONFIRMED in {bet.status for bet in bets}
    assert {bet.status for bet in bets} <= {STARTERS_UNCONFIRMED, "no_edge", "thin_market", "one_sided"}


def test_replays_of_dates_apart_are_joined_into_one() -> None:
    first = Replayed(("morning", "pre_tip"), 500, games=3, dates=2, seconds=40.0)
    first.played.update(morning=3, pre_tip=2)
    first.priced["morning", "props"] = 3
    first.skipped["FeatureError"] = 1
    first.first_skip["FeatureError"] = "the first"
    second = Replayed(("morning", "pre_tip"), 500, games=2, dates=1, seconds=55.0)
    second.played.update(morning=2, pre_tip=2)
    second.unconfirmed["pre_tip"] = 2
    second.skipped["FeatureError"] = 2
    second.first_skip["FeatureError"] = "a later one"
    whole = joined_replays([first, second])

    assert (whole.games, whole.dates, whole.seconds) == (5, 3, 55.0)
    assert whole.played == Counter(morning=5, pre_tip=4)
    assert whole.priced["morning", "props"] == 3 and whole.unconfirmed["pre_tip"] == 2
    assert whole.skipped["FeatureError"] == 3 and whole.first_skip["FeatureError"] == "the first"
    assert whole.table is None


def test_a_replay_of_dates_with_no_game_plays_none(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        replayed = walk_edges(
            db, date(2024, 11, 1), date(2024, 11, 3), ("morning", "pre_tip"), registry, SIMULATOR, CONFIG,
            Around([]),
        )  # fmt: skip
        assert (replayed.games, replayed.dates, len(replayed.table or ())) == (0, 0, 0)
        with pytest.raises(
            BacktestError, match="The runs are morning, afternoon, pre_tip, and noon was asked"
        ):
            walk_edges(
                db, date(2024, 11, 1), date(2024, 11, 3), ("noon",), registry, SIMULATOR, CONFIG, Around([])
            )
    run("db", "copy")
    dates = ("--from", "2024-11-01", "--to", "2024-11-03")
    shown = run("backtest", "edges", *dates, code=1)
    assert shown.startswith(
        "Replayed 0 games on 0 dates, 2024-11-01 to 2024-11-03, at the morning, afternoon, pre_tip cutoffs, "
        "2,000 times each at stage 2"
    )
    # A flag needs the blend above the break-even by 3 points and by 3 of its sampling errors. The
    # blend's are at most 0.30 of the model's 1.1 points, so the 3 points decide.
    assert (
        "a chance near even has a sampling error of 1.1%, and its blend with the market at most 0.30" in shown
    )
    assert (
        "a prop is flagged from 3.0% above the break-even, where a live run's 10,000 flag from 3.0%" in shown
    )
    assert "No side had a price on offer, so there is no bet to score." in shown
    few = run("backtest", "edges", *dates, "--sims", "500", "--run", "pre_tip,morning", "--no-record", code=1)
    assert "at the morning, pre_tip cutoffs, 500 times each" in few and "flagged from 3.0% above" in few
    third = run("backtest", "edges", *dates, "--stage", "3", "--no-record", code=1)
    assert "2,000 times each at stage 3" in third
    assert "--stage is 2 or 3, and 1 was asked for" in run(
        "backtest", "edges", *dates, "--stage", "1", code=1
    )
    # With workers the dates are cut into pieces, and no game makes no piece.
    assert "Replayed 0 games on 0 dates" in run(
        "backtest", "edges", *dates, "--workers", "2", "--no-record", code=1
    )
    assert "--run is all, or some of morning, afternoon, pre_tip" in run(
        "backtest", "edges", *dates, "--run", "noon", code=1
    )
    assert "--sims, --every, --pilot and --workers are 1 or more" in run(
        "backtest", "edges", *dates, "--sims", "0", code=1
    )


def test_a_replay_at_stage_2_is_played_with_the_settings_it_was_signed_off_with(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    played_with: dict[int, SimulatorSettings] = {}
    priced_with: dict[int, PricerSettings] = {}

    def walked(*given: Any, stage: int, **_: Any) -> Replayed:
        played_with[stage] = next(one for one in given if isinstance(one, SimulatorSettings))
        priced_with[stage] = next(one for one in given if isinstance(one, PricerSettings))
        return Replayed(("morning",), 2000, stage)

    monkeypatch.setattr(backtest_cli, "walk_edges", walked)
    run("db", "copy")
    dates = ("--from", "2024-11-01", "--to", "2024-11-03", "--run", "morning", "--no-record")
    for stage in ("2", "3"):
        run("backtest", "edges", *dates, "--stage", stage, code=1)

    # The settings file holds stage 3's, and a replay's pilots are --pilot's at either stage.
    in_the_file = played_with[3]
    assert in_the_file.reconcile_sims == 200
    assert played_with[2] == in_the_file.at_stage(2) != in_the_file
    assert priced_with[2] == priced_with[3].at_stage(2) != priced_with[3]


def test_a_replay_refuses_dates_that_reach_into_the_season_held_back() -> None:
    class Games:
        """A database that has two games: one of 2024-25, then one of the season held back."""

        def execute(self, *_: Any) -> "Games":
            return self

        def fetchall(self) -> list[tuple[Any, ...]]:
            return [
                (date(2025, 4, 13), "0022401230", None, 2024),
                (date(2025, 10, 21), "0022500001", None, 2025),
            ]

    with pytest.raises(BacktestError, match="reaches into 2025-26, the season held back"):
        walk_edges(
            Games(), date(2025, 4, 13), date(2025, 10, 21), ("pre_tip",), {}, SIMULATOR, CONFIG,  # type: ignore[arg-type]
            Around([]), every=2,
        )  # fmt: skip


@pytest.mark.parametrize("stage", edges.STAGES)
def test_a_game_is_replayed_at_each_cutoff_and_its_priced_sides_scored(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, stage: int
) -> None:
    # A game of 2024-25 that tipped at 7:30 PM Eastern: the home team won 110 to 100, and four of
    # its players have a line in the box score.
    day = date(2024, 11, 20)
    add_game(paths, GAME_ID, day, AWAY_TEAM, HOME_TEAM, score=(100, 110), season=2024, possessions=(99, 99))
    for place, player_id in enumerate(HOME_PLAYERS[:4]):
        add_box_line(paths, GAME_ID, player_id, HOME_TEAM, 30, points=20 - 3 * place, rebounds=6, assists=5)
    sims = played(400)
    model = Model(sims)
    lines, player_props = game_lines(model), props(model, HOME_PLAYERS[:5] + AWAY_PLAYERS[:5])

    def pull(snapshot_id: int, slot: datetime, market_set: str, label: str) -> None:
        prices = lines if market_set == "game_lines" else player_props
        write_snapshot(
            db,
            snapshot_id,
            [replace(one, snapshot_id=snapshot_id) for one in prices],
            slot,
            market_set,
            label,
        )

    with visit(paths) as db:
        # The morning's pulls, 15 minutes after its cutoff. The afternoon's were missed. The pre-tip
        # run takes the pulls made for its cutoff, 15 minutes before the tip. Then the close.
        pull(1, eastern(day, 10), "game_lines", "morning")
        pull(2, eastern(day, 10, 15), "game_lines", "interval")
        pull(3, eastern(day, 10, 15), "props", "morning")
        pull(4, eastern(day, 19, 15), "game_lines", "pre_tip")
        pull(5, eastern(day, 19, 15), "props", "pre_tip")
        pull(6, eastern(day, 19, 39), "game_lines", "closing")
        pull(7, eastern(day, 19, 39), "props", "closing")
        # The close is read from the market as the pricer keeps it.
        build_consensus(db, [6, 7], store.market_data(db), CONFIG, None)

    # Stand-ins for the feature builder, the league's rates and the simulator: the walk's own work
    # is the cutoffs, the snapshots and the scoring.
    built: list[tuple[str, datetime]] = []

    asked = stage

    def context_from(known: Any, registry: Any, game_id: str, *, stage: int) -> Any:
        assert stage == asked
        built.append((game_id, known.cutoff))
        return SimpleNamespace(game_id=game_id, cutoff=known.cutoff)

    def simulate(context: Any, settings: Any, config: Any, *, league: Any) -> Run:
        assert (settings.stage, settings.sims, settings.run_type) == (stage, 400, "backtest")
        record = replace(
            record_of(sims, settings.cutoff_label, "backtest"),
            run_id=f"{context.game_id}_{settings.cutoff_label}",
            cutoff_at=context.cutoff,
            run_at=context.cutoff,
        )
        return Run(sims, record)

    monkeypatch.setattr(edges, "context_from", context_from)
    monkeypatch.setattr(edges, "simulate", simulate)
    monkeypatch.setattr(edges, "count_rates", lambda db, season: stand_in())
    told: list[tuple[int, int]] = []
    with visit(paths) as db:
        replayed = walk_edges(
            db, day, day, ("morning", "afternoon", "pre_tip"), read_registry(repo_registry()), SIMULATOR,
            CONFIG, Around([]), stage=stage, sims=400, progress=lambda done, of: told.append((done, of)),
        )  # fmt: skip
        nothing_written = db.execute("SELECT count(*) FROM output.projection_runs").fetchall()

    # Each run is built from what was known at its own cutoff.
    assert built == [
        (GAME_ID, eastern(day, 10)),
        (GAME_ID, eastern(day, 17)),
        (GAME_ID, eastern(day, 19, 15)),
    ]
    assert (replayed.stage, replayed.games, replayed.dates) == (stage, 1, 1)
    assert told == [(1, 3), (2, 3), (3, 3)]
    assert replayed.played == Counter(morning=1, afternoon=1, pre_tip=1) and not replayed.failed
    # The afternoon run has no pull to decide its flags, so it has no bet.
    assert replayed.priced == Counter(
        {
            ("morning", "game_lines"): 1,
            ("morning", "props"): 1,
            ("pre_tip", "game_lines"): 1,
            ("pre_tip", "props"): 1,
        }
    )
    assert replayed.sides["afternoon"] == 0
    # No lineup was confirmed by the pre-tip cutoff, so that run's flags are held back.
    assert replayed.unconfirmed == Counter(pre_tip=1)
    assert nothing_written == [(0,)]

    table = replayed.table
    assert table is not None and len(table) == sum(replayed.sides.values()) - sum(replayed.unpriced.values())
    rows = table.rows()
    assert set(rows["cutoff"]) == {"morning", "pre_tip"}
    assert not rows["starters_unconfirmed"][rows["cutoff"] == "morning"].any()
    assert rows["starters_unconfirmed"][rows["cutoff"] == "pre_tip"].all()
    # The game lines closed where they were priced, and settle on the 10-point win and 210 points.
    spread = (rows["market_key"] == "spreads") & (rows["cutoff"] == "morning")
    assert set(rows["close_how"][spread]) == {SAME_LINE} and spread.sum() == 2
    assert sorted(rows["result"][spread]) in (["loss", "win"], ["push", "push"])
    # Props of the players with no line in the box score are void.
    assert set(rows["result"][rows["player_id"] == AWAY_PLAYERS[0]]) == {VOID}
    assert VOID not in set(rows["result"][rows["player_id"] == HOME_PLAYERS[0]])
    # A replay of every other game, off this one's place, plays none.
    with visit(paths) as db:
        none = walk_edges(
            db, day + timedelta(days=1), day + timedelta(days=30), ("morning",),
            read_registry(repo_registry()), SIMULATOR, CONFIG, Around([]),
        )  # fmt: skip
    assert none.games == 0


def test_the_season_held_back_gives_nothing_to_its_own_moved_lines(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[date] = []

    def read_around(db: Any, through: date, markets: Any) -> Around:
        read.append(through)
        return Around([])

    monkeypatch.setattr(backtest_cli, "read_around", read_around)
    run("db", "copy")
    dates = ("--from", "2025-10-21", "--to", "2025-10-23", "--no-record")
    # In development the history of results around closing lines runs to the last date scored. With
    # --holdout it stops the day before the first, so the rule the moved lines are read by is the
    # one the development seasons left.
    run("backtest", "edges", *dates, code=1)
    run("backtest", "edges", *dates, "--holdout", code=1)
    assert read == [date(2025, 10, 23), date(2025, 10, 20)]
