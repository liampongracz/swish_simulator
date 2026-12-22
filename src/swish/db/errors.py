"""The errors the database code raises on purpose. Each message is written for a person to read."""

from swish.common import SwishError


class DatabaseError(SwishError):
    """The database can't be opened or used as asked."""


class DatabaseBusyError(DatabaseError):
    """Another program or thread kept the database for longer than this visit was ready to wait.

    ``holder`` is what the one that had it said of itself, and None where it said nothing.
    """

    def __init__(self, waited: float, holder: str | None) -> None:
        self.waited = waited
        self.holder = holder
        super().__init__(
            f"The database is busy. This visit gave up after {waited:.1f} seconds, and the database is "
            f"held by {holder or 'a program that did not say what it is'}."
        )


class MigrationError(DatabaseError):
    """The migration files and the database disagree, or a migration failed."""


class SeedError(DatabaseError):
    """A seed file can't be loaded."""


class DictionaryError(DatabaseError):
    """The data dictionary file can't be read."""
