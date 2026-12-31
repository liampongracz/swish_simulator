"""The errors the archive raises on purpose. Each message is written for a person to read."""

from swish.common import SwishError


class ArchiveError(SwishError):
    """A file can't be saved to or read from the raw archive as asked."""


class CompanionMissingError(ArchiveError):
    """A companion file that was listed a moment ago isn't there any more."""


class PendingError(ArchiveError):
    """Some files that wait for the manifest can't be given a row. Every other one has its row.

    ``handled`` is how many were loaded, and ``problems`` has a line for each that wasn't.
    """

    def __init__(self, handled: int, problems: list[str]) -> None:
        self.handled = handled
        self.problems = problems
        count = "1 saved file" if len(problems) == 1 else f"{len(problems):,} saved files"
        super().__init__(
            f"{count} can't be added to the database's list of files, and the rest were. {' '.join(problems)}"
        )
