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
- **A whole run's streams.** What is drawn once for a run, as stage 2's rosters are, has streams
  of its own, made from the run's seed alone (``whole_run``), so a 2,000 run still draws them as a
  10,000 run does.
"""

import hashlib

import numpy as np

from swish.simulator.errors import SimulatorError

# Who is active and who starts.
ROSTER = "roster"
# Each player's minutes for the night and the rotation template.
BUDGETS = "budgets"
# The swings of a night: each team's, the game's pace and the game's night.
NIGHTS = "nights"
# Who has the ball first, in the game and in each overtime.
TIP = "tip"
# Play on the floor: every draw of every chance.
FLOOR = "floor"
# Stage 1's drawn scores and its drawn lines, which later stages play out instead.
SCORES = "scores"
LINES = "lines"
# Drawn once for a whole run, not for a block: stage 2's rosters and the templates they are given.
SCENARIOS = "scenarios"
# How long each player may stay on the floor before he leaves the game for good (B14).
EXITS = "exits"
# A player's usage on the night: how much more or less of the ball he has in one simulated game.
USAGE = "usage"
# A player's rebounding on the night.
BOARDS = "boards"
# Every draw stage 3 adds to the loop, so that none of the streams above gives other numbers for it.
STAGE3 = "stage3"
# Never reorder: a stream is seeded by its place here.
STREAMS = (ROSTER, BUDGETS, NIGHTS, TIP, FLOOR, SCORES, LINES, SCENARIOS, EXITS, USAGE, BOARDS, STAGE3)
# What sets a whole run's streams apart from every block's: no run has this many blocks.
_WHOLE_RUN = 2**32
# The block every pilot plays, the reconciliation's and the anchor's: random numbers of its own, so a
# pilot shares none with the run's blocks, and the same for each pilot, so two pilots differ only by
# what was moved between them.
PILOT = _WHOLE_RUN + 1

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


def whole_run(seed: int, name: str, *keys: int) -> np.random.Generator:
    """One kind of draw's random numbers for a whole run, the same whatever the run's size and
    whatever order its blocks are played in. ``keys`` name one thing within the stream, such as one
    team's template, so each has numbers of its own however many others are asked for first."""
    if name not in STREAMS:
        raise SimulatorError(f"There is no stream called {name}. The streams are {', '.join(STREAMS)}.")
    if seed < 0 or any(key < 0 for key in keys):
        raise SimulatorError(f"A seed and a stream's keys are zero or more: {seed} and {keys} were given.")
    sequence = np.random.SeedSequence(entropy=seed, spawn_key=(_WHOLE_RUN, STREAMS.index(name), *keys))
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
