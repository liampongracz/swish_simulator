"""The errors the models raise on purpose."""

from swish.common import SwishError


class RotationError(SwishError):
    """No rotation can be made for a team: too few of its players are in uniform, or it has no
    rotation of its own to start from."""
