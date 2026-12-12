"""The errors the models raise on purpose."""

from swish.common import SwishError


class RotationError(SwishError):
    """No rotation can be made for a team: too few of its players are in uniform, or it has no
    rotation of its own to start from."""


class ModelError(SwishError):
    """A model was handed numbers it can't use, such as an array of the wrong shape."""
