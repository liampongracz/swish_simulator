"""The one door to the database, the migration runner and the seed loader.

Other components may call what is listed here. They open the database only through ``visit``.
"""

from swish.db.connection import transaction
from swish.db.copies import copy_database
from swish.db.dictionary import TableEntry, check_dictionary, read_dictionary
from swish.db.door import visit
from swish.db.errors import DatabaseError, DictionaryError, MigrationError, SeedError
from swish.db.migrations import Migration, migrate
from swish.db.schema import schema_snapshot
from swish.db.seeds import Seed, load_seeds, read_seed
from swish.db.viewer import open_viewer, viewing_copy

__all__ = [
    "DatabaseError",
    "DictionaryError",
    "Migration",
    "MigrationError",
    "Seed",
    "SeedError",
    "TableEntry",
    "check_dictionary",
    "copy_database",
    "load_seeds",
    "migrate",
    "open_viewer",
    "read_dictionary",
    "read_seed",
    "schema_snapshot",
    "transaction",
    "viewing_copy",
    "visit",
]
