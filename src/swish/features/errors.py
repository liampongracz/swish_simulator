"""The errors the feature builder raises on purpose."""

from swish.common import SwishError


class FeatureError(SwishError):
    """A feature can't be built, or the registry and the code disagree."""
