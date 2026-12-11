"""The errors the simulator raises on purpose."""

from swish.common import SwishError


class SimulatorError(SwishError):
    """A run can't be made: something it needs is missing, or what it was handed doesn't fit."""
