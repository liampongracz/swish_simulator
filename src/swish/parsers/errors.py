"""The errors the parsers raise on purpose. Each message is written for a person to read."""

from swish.common import SwishError


class ParserError(SwishError):
    """A file can't be read as what it should be, or a parser can't do what was asked."""
