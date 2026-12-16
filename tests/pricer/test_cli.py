"""The swish pricer commands, on a made-up run kept in its folder."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.common import Paths, SwishError
from swish.db import visit
from tests.helpers import repo_paths
from tests.pricer.helpers import played
from tests.pricer.test_price import record_of, setup


@pytest.fixture
def paths(home: Path) -> Paths:
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    return repo_paths(home)


def run(*arguments: str, code: int = 0) -> str:
    result = CliRunner().invoke(app, list(arguments))
    assert result.exit_code == code, result.output
    if isinstance(result.exception, SwishError):
        return result.output + str(result.exception)
    return result.output


def test_a_kept_run_is_priced_and_priced_again(paths: Paths) -> None:
    sims = played(400)
    record = setup(paths, sims, record_of(sims))
    folder = paths.run_folder(record.game_id, record.run_id)
    lines = run("pricer", "price", record.run_id).splitlines()
    assert lines[0].startswith(f"Run {record.run_id}: ") and lines[0].endswith("priced lines.")
    # The cutoff's snapshot for comparison, the one 15 minutes later for the flags, and its props.
    assert [line.split(":")[0] for line in lines[1:]] == ["  Snapshot 1", "  Snapshot 2", "  Snapshot 3"]
    assert "scoring only" in lines[1]
    # By its folder too, with the posted lines alone.
    assert run("pricer", "price", str(folder), "--only-posted").startswith(f"Run {record.run_id}: ")
    lines = run("pricer", "reprice", record.run_id, "--snapshot", "4").splitlines()
    assert lines[1].startswith("  Snapshot 4: ") and "market moved" in lines[1]
    assert "There is no run nope" in run("pricer", "reprice", "nope", code=1)
    assert "There is no run nope kept" in run("pricer", "price", "nope", code=1)


def test_the_consensus_is_read_again_whole_and_new_snapshots_only_once(paths: Paths) -> None:
    sims = played(400)
    setup(paths, sims, record_of(sims))
    lines = run("pricer", "consensus", "--all").splitlines()
    assert lines[0] == "Reading 4 snapshots."
    with visit(paths) as db:
        [(snapshots,)] = db.execute("SELECT count(DISTINCT snapshot_id) FROM market.consensus").fetchall()
    assert snapshots == 4
    assert run("pricer", "consensus", "--game", "0022500999").splitlines()[0] == "Reading 0 snapshots."
    # The snapshots are a year old: the last two days have none new, and the minute's job is quiet.
    assert run("pricer", "consensus").splitlines()[0] == "Reading 0 snapshots."
    assert run("pricer", "update") == ""
