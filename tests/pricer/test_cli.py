"""The swish pricer commands, on a made-up run kept in its folder."""

from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.common import Paths, SwishError
from swish.common.jobs import collecting_report
from swish.db import visit
from swish.pricer.checks import PricingCheck
from swish.pricer.model import Model
from tests.helpers import seeded_database
from tests.pricer.helpers import HOME_PLAYERS, MARKETS, US_BOOKS, played, two_sided, write_snapshot
from tests.pricer.test_price import LATER, record_of, setup


@pytest.fixture
def paths(home: Path) -> Paths:
    return seeded_database(home)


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
    # An hour on the spread has moved five points. A game line has no blend weight in
    # config/pricer.toml, so it is never flagged and nothing is there to hold back.
    lines = run("pricer", "reprice", record.run_id, "--snapshot", "4").splitlines()
    assert lines[1] == "  Snapshot 4: 6 no edge."
    # A prop has one. A player's points line eight points over the model's makes its under a bet
    # on the blend, and the move since the run's snapshot holds it back.
    model = Model(sims)
    fair = model.fair(MARKETS["player_points"], HOME_PLAYERS[0])
    assert fair is not None
    moved = two_sided("player_points", fair + 8.0, -115, -105, US_BOOKS[:5], player_id=HOME_PLAYERS[0])
    with visit(paths) as db:
        write_snapshot(db, 5, [replace(one, snapshot_id=5) for one in moved], LATER, "props")
    lines = run("pricer", "reprice", record.run_id, "--snapshot", "5").splitlines()
    assert lines[1].startswith("  Snapshot 5: ") and "market moved" in lines[1]
    assert "There is no run nope" in run("pricer", "reprice", "nope", code=1)
    assert "There is no run nope kept" in run("pricer", "price", "nope", code=1)


def test_the_consensus_is_read_again_whole_and_new_snapshots_only_once(paths: Paths) -> None:
    sims = played(400)
    setup(paths, sims, record_of(sims))
    # The snapshots are a year old: --missing reads every one not read yet, whatever its age, once.
    assert run("pricer", "consensus", "--missing").splitlines()[0] == "Reading 4 snapshots."
    assert run("pricer", "consensus", "--missing").splitlines()[0] == "Reading 0 snapshots."
    lines = run("pricer", "consensus", "--all").splitlines()
    assert lines[0] == "Reading 4 snapshots."
    with visit(paths) as db:
        [(snapshots,)] = db.execute("SELECT count(DISTINCT snapshot_id) FROM market.consensus").fetchall()
    assert snapshots == 4
    assert run("pricer", "consensus", "--game", "0022500999").splitlines()[0] == "Reading 0 snapshots."
    # The snapshots are a year old: the last two days have none new, and the minute's job is quiet.
    assert run("pricer", "consensus").splitlines()[0] == "Reading 0 snapshots."
    assert run("pricer", "update") == ""


def test_a_minute_with_new_odds_leaves_a_row_and_a_failed_pricing_makes_it_partial(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    sims = played(400)
    record = setup(paths, sims, record_of(sims))
    run("pricer", "price", record.run_id)
    # The snapshot an hour on is new, and the run's lines priced from it fail a check.
    monkeypatch.setattr(
        "swish.pricer.price.check_shares", lambda *_: [PricingCheck("shares sum to one", ("made up",))]
    )
    with collecting_report() as report:
        shown = run("pricer", "update", "--days", "1000")
    assert f"Run {record.run_id} failed the pricing checks: shares sum to one." in shown
    assert report.partial and report.message == (
        f"1 snapshot read, 0 runs priced; failed the pricing checks: {record.run_id} (shares sum to one)"
    )
    # A quiet minute leaves nothing.
    with collecting_report() as quiet:
        assert run("pricer", "update", "--days", "1000") == ""
    assert (quiet.rows, quiet.message, quiet.partial) == (None, None, False)
