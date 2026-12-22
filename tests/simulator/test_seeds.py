"""Seeds, blocks and streams: what makes a run repeat."""

import pytest

from swish.simulator import seeds
from swish.simulator.errors import SimulatorError


def test_a_games_seed_comes_from_the_base_seed_and_its_id_and_fits_the_database() -> None:
    first = seeds.run_seed(20261211, "0022500615")
    assert first == seeds.run_seed(20261211, "0022500615")
    assert first != seeds.run_seed(20261211, "0022500616") and first != seeds.run_seed(1, "0022500615")
    # A BIGINT holds 63 bits and a sign.
    assert 0 <= first < 2**63
    with pytest.raises(SimulatorError, match="zero or more"):
        seeds.run_seed(-1, "0022500615")


def test_a_stream_repeats_and_is_its_own_for_each_block_and_each_kind_of_draw() -> None:
    drawn = seeds.stream(7, 0, seeds.FLOOR).random(5).tolist()
    assert drawn == seeds.stream(7, 0, seeds.FLOOR).random(5).tolist()
    others = [
        seeds.stream(7, 1, seeds.FLOOR),
        seeds.stream(7, 0, seeds.TIP),
        seeds.stream(8, 0, seeds.FLOOR),
    ]
    assert all(other.random(5).tolist() != drawn for other in others)
    with pytest.raises(SimulatorError, match="no stream called dice"):
        seeds.stream(7, 0, "dice")
    with pytest.raises(SimulatorError, match="zero or more"):
        seeds.stream(7, -1, seeds.FLOOR)


def test_a_whole_runs_stream_is_its_own_for_each_key_and_never_a_blocks() -> None:
    drawn = seeds.whole_run(7, seeds.SCENARIOS, 1, 2).random(5).tolist()
    assert drawn == seeds.whole_run(7, seeds.SCENARIOS, 1, 2).random(5).tolist()
    others = [
        seeds.whole_run(7, seeds.SCENARIOS, 2, 1),
        seeds.whole_run(7, seeds.SCENARIOS),
        seeds.whole_run(8, seeds.SCENARIOS, 1, 2),
        # A block's stream is keyed by the block and the stream's place, and never collides.
        seeds.stream(7, seeds.STREAMS.index(seeds.SCENARIOS), seeds.SCENARIOS),
    ]
    assert all(other.random(5).tolist() != drawn for other in others)
    with pytest.raises(SimulatorError, match="zero or more"):
        seeds.whole_run(7, seeds.SCENARIOS, -1)


def test_the_streams_keep_their_places() -> None:
    # A stream is seeded by its place in this list. Moving one changes every run ever kept, so a
    # new stream goes at the end.
    assert seeds.STREAMS == (
        "roster",
        "budgets",
        "nights",
        "tip",
        "floor",
        "scores",
        "lines",
        "scenarios",
        "exits",
        "usage",
        "boards",
        "stage3",
    )


def test_a_run_is_whole_blocks_and_what_is_left() -> None:
    assert seeds.block_sizes(10_000, 2_000) == [2_000] * 5
    assert seeds.block_sizes(2_000, 2_000) == [2_000]
    assert seeds.block_sizes(2_500, 2_000) == [2_000, 500]
    assert seeds.block_sizes(3, 2_000) == [3]
    for sims, size in ((0, 2_000), (10, 0)):
        with pytest.raises(SimulatorError, match="at least one"):
            seeds.block_sizes(sims, size)
