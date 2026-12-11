"""Random numbers: one seed for each game, one for each block, and a stream for each kind of draw.

The design is in the Simulator tab, under "Random numbers and repeating a run" and "How many
simulations".

- **One seed for each game.** A run's seed is worked out from the base seed in
  ``config/simulator.toml`` and the game's ID. The morning, afternoon and pre-tip runs of a game,
  every model version and every what-if run share it, so a change in the output comes from a change
  in the inputs.
- **One seed for each block.** Simulations run in blocks, each with random numbers of its own, made
  from the run's seed and the block's number. A 2,000 run is then exactly the first block of a
  10,000 run, and blocks can be played on separate cores in any order.
- **Named streams.** Each kind of draw has a stream of its own within a block, so a change to one
  model leaves the other streams' draws as they were. A stream is known by its place in ``STREAMS``,
  so a new one is added at the end and none is ever moved.
"""

import hashlib

import numpy as np

from swish.simulator.errors import SimulatorError

# Who is active and who starts.
ROSTER = "roster"
# Each player's minutes for the night and the rotation template.
BUDGETS = "budgets"
# The swings of a night: each player's, each team's and the game's pace.
NIGHTS = "nights"
# Who has the ball first, in the game and in each overtime.
TIP = "tip"
# Play on the floor: every draw of every chance.
FLOOR = "floor"
# Stage 1's drawn scores and its drawn lines, which later stages play out instead.
SCORES = "scores"
LINES = "lines"
# Never reorder: a stream is seeded by its place here.
STREAMS = (ROSTER, BUDGETS, NIGHTS, TIP, FLOOR, SCORES, LINES)

# A seed is a whole number that fits the BIGINT of output.projection_runs.
_SEED_BITS = 63


def run_seed(base_seed: int, game_id: str) -> int:
    """The seed of every run of one game, from the base seed and the game's ID."""
    if base_seed < 0:
        raise SimulatorError(f"The base seed is {base_seed}. A seed is zero or more.")
    written = f"{base_seed}:{game_id}".encode()
    return int.from_bytes(hashlib.sha256(written).digest()[:8], "big") >> (64 - _SEED_BITS)


def stream(seed: int, block: int, name: str) -> np.random.Generator:
    """One kind of draw's random numbers for one block of one run."""
    if name not in STREAMS:
        raise SimulatorError(f"There is no stream called {name}. The streams are {', '.join(STREAMS)}.")
    if seed < 0 or block < 0:
        raise SimulatorError(f"A seed and a block's number are zero or more: {seed} and {block} were given.")
    sequence = np.random.SeedSequence(entropy=seed, spawn_key=(block, STREAMS.index(name)))
    return np.random.Generator(np.random.PCG64(sequence))


def block_sizes(sims: int, block_size: int) -> list[int]:
    """How many simulated games each block of a run holds: whole blocks, and what is left over in a
    last one. The first blocks of a longer run are the blocks of a shorter one."""
    if sims < 1 or block_size < 1:
        raise SimulatorError(
            f"A run has at least one game, in blocks of at least one: {sims} in {block_size}."
        )
    whole, left = divmod(sims, block_size)
    return [block_size] * whole + ([left] if left else [])
