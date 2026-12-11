"""The run steps, the three stages, run files and the run checks.

Other components may call what is listed here. ``simulate`` is the one entry point: a game's context
and how to run it in, the simulated games and the run's record out. The pricer and the UI read a
kept run through ``swish.simulator.files`` and import nothing else of this folder.
"""

from swish.simulator.checks import Check, check
from swish.simulator.errors import SimulatorError
from swish.simulator.files import keep, read_record, read_simulations
from swish.simulator.output import Simulations
from swish.simulator.rates import LeagueRates
from swish.simulator.record import RunRecord, RunSettings
from swish.simulator.rotation import Stint
from swish.simulator.run import Actual, Run, simulate

__all__ = [
    "Actual",
    "Check",
    "LeagueRates",
    "Run",
    "RunRecord",
    "RunSettings",
    "Simulations",
    "SimulatorError",
    "Stint",
    "check",
    "keep",
    "read_record",
    "read_simulations",
    "simulate",
]
