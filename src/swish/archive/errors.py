"""The errors the archive raises on purpose. Each message is written for a person to read."""

from swish.common import SwishError


class ArchiveError(SwishError):
    """A file can't be saved to or read from the raw archive as asked."""
