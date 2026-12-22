"""A run from start to finish: its settings, its record, and the folder it is kept in."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from swish.common import Paths
from swish.simulator import files
from swish.simulator.errors import SimulatorError
from swish.simulator.rates import stand_in
from swish.simulator.record import ACTUAL_ROTATION, PLAYERS, RunRecord, RunSettings, run_id_of
from swish.simulator.rotation import Stint
from swish.simulator.run import Actual, Run, simulate
from swish.simulator.seeds import run_seed
from tests.helpers import FakeClock, repo_paths
from tests.models.test_baseline import GAME
from tests.simulator.helpers import AWAY_PLAYERS, CONFIG, HOME_PLAYERS, stage_1_context, stage_2_context

SMALL = CONFIG.model_copy(update={"block_size": 100, "sims": 300})
ACTUAL = Actual(
    (
        Stint(0.0, 1440.0, HOME_PLAYERS[:5], AWAY_PLAYERS[:5]),
        Stint(1440.0, 2880.0, HOME_PLAYERS[5:], AWAY_PLAYERS[5:]),
    )
)
REPLAY = RunSettings(stage=2, roster_mode=ACTUAL_ROTATION, run_type="backtest", layers_off=(PLAYERS,))


def stage_1(**settings: Any) -> Run:
    return simulate(stage_1_context(), RunSettings(**settings), SMALL, clock=FakeClock())


def replay(**how: Any) -> Run:
    return simulate(
        stage_1_context(), replace(REPLAY, **how), SMALL, league=stand_in(), actual=ACTUAL, clock=FakeClock()
    )


def test_a_stage_1_run_hands_over_its_games_and_a_record_of_itself() -> None:
    made = stage_1_context()
    run = simulate(made, RunSettings(), SMALL, code_commit="abc123", clock=FakeClock())
    record = run.record
    assert run.simulations.games == 300 and run.simulations.stage == 1
    assert record.seed == run_seed(SMALL.base_seed, GAME.game_id) and record.n_sims == 300
    assert (record.game_id, record.stage, record.run_type) == (GAME.game_id, "baseline", "live")
    assert (record.cutoff_at, record.feature_set_id, record.context_hash) == (
        made.cutoff,
        "fs_test",
        made.hash,
    )
    assert record.run_at == datetime(2025, 11, 19, 11, 5, 12, tzinfo=UTC) and record.code_commit == "abc123"
    assert record.run_id == run_id_of(GAME.game_id, 1, record.run_at, record.seed)
    assert record.run_id.startswith(f"{GAME.game_id}_s1_20251119T110512")
    assert record.checks_passed and record.checks == {"players": 0, "result": 0} and record.sims_path is None


def test_the_same_run_repeats_and_a_short_one_is_the_first_block_of_a_long_one() -> None:
    whole, again, short = stage_1(), stage_1(), stage_1(sims=100)
    assert whole.simulations.digest() == again.simulations.digest()
    assert (whole.simulations.lines[:100] == short.simulations.lines).all()
    assert (whole.simulations.points[:100] == short.simulations.points).all()
    # Another seed is another run, and the record says which it was.
    other = stage_1(seed=5)
    assert other.record.seed == 5 and other.simulations.digest() != whole.simulations.digest()


def test_a_replay_plays_the_real_rotation_at_the_leagues_rates() -> None:
    run = replay()
    sims, record = run.simulations, run.record
    assert sims.stage == 2 and sims.games == 300 and record.stage == "stint" and record.run_type == "backtest"
    assert sims.roster.player_ids.tolist() == [list(HOME_PLAYERS), list(AWAY_PLAYERS)]
    assert record.checks_passed and set(record.checks) == {
        "minutes", "scoring", "counts", "possessions", "players", "result", "rates",
    }  # fmt: skip
    assert record.checks["rates"] == stand_in().source
    # Each five plays its half, in every game that ended in regulation.
    in_regulation = sims.overtimes == 0
    assert (sims.stat("seconds")[in_regulation] == 1440).all() and sims.stat("pf").max() <= 5
    assert replay().simulations.digest() == sims.digest()
    short = replay(sims=100).simulations
    assert (sims.lines[:100] == short.lines).all() and (sims.points[:100] == short.points).all()
    # Only the first block's first games are traced, and tracing changes none of them.
    traced = replay(traced=3).simulations
    assert traced.trace is not None and set(traced.trace.column("game").tolist()) == {0, 1, 2}  # type: ignore[attr-defined]
    assert traced.digest() == sims.digest()


def test_a_replay_plays_the_players_own_rates_from_a_stage_2_context() -> None:
    run = simulate(stage_2_context(), replace(REPLAY, layers_off=()), SMALL, league=stand_in(), actual=ACTUAL)
    assert run.record.checks_passed and run.simulations.digest() != replay().simulations.digest()
    in_regulation = run.simulations.overtimes == 0
    assert (run.simulations.stat("seconds")[in_regulation] == 1440).all()


def test_a_run_that_lacks_what_its_stage_needs_is_refused() -> None:
    with pytest.raises(SimulatorError, match="no rates of a chance"):
        simulate(stage_1_context(), replace(REPLAY, layers_off=()), SMALL, league=stand_in(), actual=ACTUAL)
    with pytest.raises(SimulatorError, match="needs the league's rates and the game's stints"):
        simulate(stage_1_context(), REPLAY, SMALL, league=stand_in())
    with pytest.raises(SimulatorError, match=f"Stage 3 of game {GAME.game_id} needs"):
        simulate(stage_2_context(), RunSettings(stage=3), SMALL)


@pytest.mark.parametrize(
    ("settings", "said"),
    [
        ({"stage": 4}, "no stage 4"),
        ({"roster_mode": "guessed"}, "no roster mode guessed"),
        ({"run_type": "dry"}, "no dry run"),
        ({"sims": 0}, "at least one game"),
        ({"seed": -3}, "seed is zero or more"),
        ({"traced": -1}, "traces no games or some"),
    ],
)
def test_settings_that_name_nothing_are_refused(settings: dict[str, Any], said: str) -> None:
    with pytest.raises(SimulatorError, match=said):
        RunSettings(**settings)


def test_a_record_reads_back_from_its_file_as_it_was_written() -> None:
    record = replace(stage_1().record, override_ids=(4, 9), model_versions={"minutes": "m3"}, request_id=12)
    assert RunRecord.read(record.written()) == record
    assert record.written().endswith("\n") and '"stage": "baseline"' in record.written()


@pytest.fixture
def paths(home: Path) -> Paths:
    return repo_paths(home)


@pytest.mark.parametrize("stage", [1, 2])
def test_a_kept_run_reads_back_number_for_number(paths: Paths, stage: int) -> None:
    run = stage_1() if stage == 1 else replay()
    folder = files.keep(paths, run.simulations, run.record)
    assert folder == paths.runs / GAME.game_id / run.record.run_id
    names = {"players.parquet", "teams.parquet", "run.json"} | ({"on_floor.parquet"} if stage == 2 else set())
    assert {file.name for file in folder.iterdir()} == names
    # The record on disk says where the run is kept, and is otherwise the run's own.
    assert files.read_record(folder) == replace(run.record, sims_path=str(folder))
    back = files.read_simulations(folder)
    assert back.digest() == run.simulations.digest() and back.stats == run.simulations.stats
    assert (back.active == run.simulations.active).all() and (back.started == run.simulations.started).all()
    if stage == 2:
        assert back.on_floor is not None and run.simulations.on_floor is not None
        assert back.on_floor == pytest.approx(run.simulations.on_floor)
        assert np.array_equal(back.fouled_out_at, run.simulations.fouled_out_at)  # type: ignore[arg-type]
        assert np.array_equal(back.short_handed, run.simulations.short_handed)  # type: ignore[arg-type]
    else:
        assert back.on_floor is None and back.periods is None and back.team_lines is None


def test_a_run_is_kept_once_and_a_folder_that_isnt_a_run_is_no_run(paths: Paths) -> None:
    run = stage_1(sims=50)
    folder = files.keep(paths, run.simulations, run.record)
    with pytest.raises(SimulatorError, match="already kept"):
        files.keep(paths, run.simulations, run.record)
    # Nothing half-written is left beside it.
    assert [one.name for one in folder.parent.iterdir()] == [folder.name]
    with pytest.raises(SimulatorError, match="no run kept"):
        files.read_record(folder.parent)
    assert files.period_name(0) == "q1" and files.period_name(3) == "q4" and files.period_name(5) == "ot2"
