"""A run's settings and its record.

The design is in the Simulator tab, under "Inputs" and "Outputs", and the record's fields are the
columns of output.projection_runs in the Database schema tab. What was chosen here is in
docs/decisions/2026-12-11-the-simulators-shell.md.

``RunSettings`` is the fourth input of a run: how to run, as the scheduler, the backtest or the UI
asks. ``RunRecord`` is what a run writes down of itself: enough to say what it read and to run it
again. It is kept as a file beside the run's simulated games. The row in output.projection_runs is
written from it by whoever starts runs and keeps them, since a run itself never writes to the
database.
"""

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from swish.simulator.errors import SimulatorError

BASELINE, STINT, POSSESSION = "baseline", "stint", "possession"
# A stage's number and its name in output.projection_runs.
STAGE_NAMES = {1: BASELINE, 2: STINT, 3: POSSESSION}
STAGE_NUMBERS = {name: number for number, name in STAGE_NAMES.items()}

LIVE, SHADOW, BACKTEST, WHAT_IF = "live", "shadow", "backtest", "what_if"
RUN_TYPES = (LIVE, SHADOW, BACKTEST, WHAT_IF)

# What a what-if run's record keeps among its checks: true for the first look, one block of games shown
# while the rest are played, and false for the whole run.
PRELIMINARY = "preliminary"

# How much of a run is drawn and how much is what really happened, for the backtest's runs that
# split the error: everything drawn, the actual roster, the actual minutes too, and the actual
# rotation, with which only play on the floor is simulated.
DRAWN, ACTUAL_ROSTER, ACTUAL_MINUTES, ACTUAL_ROTATION = (
    "drawn", "actual_roster", "actual_minutes", "actual_rotation",
)  # fmt: skip
ROSTER_MODES = (DRAWN, ACTUAL_ROSTER, ACTUAL_MINUTES, ACTUAL_ROTATION)

# The layers of stage 2 a run can switch off. ``PLAYERS`` puts every player at the league's rates,
# which is what step S2's replays play at.
PLAYERS = "players"
# The game's events that change a team's rotation at stage 2, each of which a run can switch off: a
# close finish played by the closing five, a bench emptied in a blowout, a player sat for his
# fouls, and a player who leaves the game for good early (B14). Fouling out is a rule of the game
# and is never switched off.
CLOSING, BENCHING, FOUL_TROUBLE, EARLY_EXITS = "closing", "benching", "foul_trouble", "early_exits"
EVENTS = (CLOSING, BENCHING, FOUL_TROUBLE, EARLY_EXITS)
# The game state (H1, H2): the margin and the time left moving the makes of the team with the ball.
GAME_STATE = "game_state"
# Garbage time (H1): once both benches are emptied, every attempt's makes and every chance's length
# moved by the league's adjustment for those stretches.
GARBAGE_TIME = "garbage_time"
# The reconciliation (S5): each team's makes and the length of its chances moved, the same in every
# game of a run, so that the run's scoring and pace land on a blend of its own and the team anchors'.
RECONCILIATION = "reconciliation"
# The players' anchor: each player's minutes and draws moved, the same in every game of a run, so that
# what he does a game he enters lands on stage 1's line (his minutes and points on a blend of the two).
ANCHOR = "anchor"
# Step 2.6b's draws for each simulated game: the team's night, shared by a team's players, the
# game's pace and the game's night, shared by both teams, and each player's usage and rebounding on
# the night.
NIGHTS = "nights"
# The shot profile a defense allows (E4): how much more often the attempts against it are threes,
# and its twos at the rim, than its five on the floor give.
SHOT_PROFILE = "shot_profile"
# The rest of stage 2's features that move a chance and were kept on one season, each switched off by
# the backward pass of stage 3: crashing the glass (E3), the usage load, spacing and creation of the
# five on offense (F1 to F3), lineup pace (F8) and the referees (G5).
CRASHING, LINEUP_PACE, REFEREES = "crashing", "lineup_pace", "referees"
USAGE_LOAD, SPACING, CREATION = "usage_load", "spacing", "creation"
FEATURE_SWITCHES = (CRASHING, USAGE_LOAD, SPACING, CREATION, LINEUP_PACE, REFEREES)
# What stage 3 adds to stage 2, each a layer a stage 3 run can switch off. With all of them off a
# stage 3 run is stage 2's, number for number. Changes of the five held until the ball is dead:
HELD_SUBS = "held_subs"
# How a possession began and the shot clock (H6), second-chance shots (E8), the end of a period (H7), the
# penalty (H3), late-game tactics (E7) and who guards whom (D8). The size mismatch (F6) and familiarity (F7)
# were dropped, and their names move nothing.
FLOW, SECOND_CHANCES, END_OF_PERIOD = "flow", "second_chances", "end_of_period"
PENALTY, LATE_GAME = "penalty", "late_game"
MATCHUPS, MISMATCH, FAMILIARITY = "matchups", "mismatch", "familiarity"
STAGE3_LAYERS = (
    HELD_SUBS, FLOW, SECOND_CHANCES, END_OF_PERIOD, PENALTY, LATE_GAME, MATCHUPS, MISMATCH, FAMILIARITY,
)  # fmt: skip
# What the backtest switches off one at a time, to see what each does: at stage 2, and at stage 3 all
# of ``SWITCHES``.
STAGE2_SWITCHES = (RECONCILIATION, ANCHOR, NIGHTS, GAME_STATE, GARBAGE_TIME, SHOT_PROFILE, *EVENTS)
SWITCHES = (*STAGE2_SWITCHES, *FEATURE_SWITCHES, *STAGE3_LAYERS)
LAYERS = (PLAYERS, *SWITCHES)


@dataclass(frozen=True)
class RunSettings:
    """How to run: the stage, how many games, and what the caller wants kept.

    ``seed`` is left out for the game's own seed, made from the base seed in
    ``config/simulator.toml`` and the game's ID. ``sims`` is left out for the number a live run
    simulates. ``traced`` is how many of the first games have every chance written to a trace.
    """

    stage: int = 1
    sims: int | None = None
    seed: int | None = None
    roster_mode: str = DRAWN
    layers_off: tuple[str, ...] = ()
    traced: int = 0
    run_type: str = LIVE
    cutoff_label: str | None = None
    backtest_run_id: str | None = None
    base_run_id: str | None = None

    def __post_init__(self) -> None:
        if self.stage not in STAGE_NAMES:
            raise SimulatorError(f"There is no stage {self.stage}. The stages are 1, 2 and 3.")
        if self.roster_mode not in ROSTER_MODES:
            raise SimulatorError(
                f"There is no roster mode {self.roster_mode}. They are {', '.join(ROSTER_MODES)}."
            )
        unknown = [layer for layer in self.layers_off if layer not in LAYERS]
        if unknown:
            raise SimulatorError(
                f"There is no layer {', '.join(unknown)} to switch off. The layers are {', '.join(LAYERS)}."
            )
        if self.run_type not in RUN_TYPES:
            raise SimulatorError(f"There is no {self.run_type} run. A run is {', '.join(RUN_TYPES)}.")
        if self.sims is not None and self.sims < 1:
            raise SimulatorError(f"A run simulates at least one game, and {self.sims} were asked for.")
        if self.seed is not None and self.seed < 0:
            raise SimulatorError(f"A seed is zero or more, and {self.seed} was given.")
        if self.traced < 0:
            raise SimulatorError(f"A run traces no games or some, and {self.traced} were asked for.")


@dataclass(frozen=True)
class RunRecord:
    """One run, as a row of output.projection_runs. ``checks`` has each run check with the number
    of simulated games that broke it, and what the run measured of itself."""

    run_id: str
    game_id: str
    run_type: str
    cutoff_at: datetime
    run_at: datetime
    feature_set_id: str
    n_sims: int
    seed: int
    stage: str
    context_hash: str
    runtime_seconds: float
    checks_passed: bool
    checks: dict[str, Any]
    model_versions: dict[str, str] = field(default_factory=dict)
    override_ids: tuple[int, ...] = ()
    sims_path: str | None = None
    backtest_run_id: str | None = None
    base_run_id: str | None = None
    code_commit: str | None = None
    cutoff_label: str | None = None
    request_id: int | None = None
    stale_inputs: dict[str, Any] | None = None

    @property
    def stage_number(self) -> int:
        """The stage the run was made at, as a number."""
        return STAGE_NUMBERS[self.stage]

    def written(self) -> str:
        """The record as the text of its file."""
        whole = asdict(self)
        whole["cutoff_at"] = self.cutoff_at.isoformat()
        whole["run_at"] = self.run_at.isoformat()
        return json.dumps(whole, indent=2, sort_keys=True) + "\n"

    @classmethod
    def read(cls, text: str) -> "RunRecord":
        """The record a file's text holds."""
        whole = json.loads(text)
        whole["cutoff_at"] = datetime.fromisoformat(whole["cutoff_at"])
        whole["run_at"] = datetime.fromisoformat(whole["run_at"])
        whole["override_ids"] = tuple(whole["override_ids"])
        return cls(**whole)


def run_id_of(game_id: str, stage: int, run_at: datetime, seed: int) -> str:
    """A name for one run: its game, its stage, the moment it ran and the end of its seed."""
    return f"{game_id}_s{stage}_{run_at.strftime('%Y%m%dT%H%M%S%f')}_{seed % 10**6:06d}"
