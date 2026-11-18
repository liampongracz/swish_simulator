"""The errors the database code raises on purpose. Each message is written for a person to read."""

from swish.common import SwishError


class DatabaseError(SwishError):
    """The database can't be opened or used as asked."""


class MigrationError(DatabaseError):
    """The migration files and the database disagree, or a migration failed."""


class SeedError(DatabaseError):
    """A seed file can't be loaded."""


class DictionaryError(DatabaseError):
    """The data dictionary file can't be read."""
