"""The overrides component's error."""

from swish.common import SwishError


class OverrideError(SwishError):
    """An override can't be saved or withdrawn, and says why in words the form can show."""
