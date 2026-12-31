"""Every SQL statement the database code runs. The schema itself is in database/migrations."""

import re

# Connections.

SET_UTC = "SET TimeZone = 'UTC'"

# The viewer: DuckDB's browser UI, which is an extension.

INSTALL_UI = "INSTALL ui"
LOAD_UI = "LOAD ui"
SET_UTC_FOR_EVERY_CONNECTION = "SET GLOBAL TimeZone = 'UTC'"
START_UI = "CALL start_ui()"

# The migration log.

# Fold what DuckDB keeps beside the file into it.
CHECKPOINT = "CHECKPOINT"

APPLIED_MIGRATIONS = """
    SELECT version, name, checksum, applied_at FROM ops.schema_migrations ORDER BY version
"""

RECORD_MIGRATION = """
    INSERT INTO ops.schema_migrations (version, name, checksum, applied_at)
    VALUES (?, ?, ?, current_timestamp)
"""

# The catalog: what the database holds, for the data dictionary and for comparing two databases.
# `NOT internal` leaves out what DuckDB itself defines.

SCHEMAS = """
    SELECT schema_name FROM duckdb_schemas()
    WHERE database_name = current_database() AND NOT internal
    ORDER BY schema_name
"""

TABLES = """
    SELECT schema_name, table_name FROM duckdb_tables()
    WHERE database_name = current_database() AND NOT internal
    ORDER BY schema_name, table_name
"""

COLUMNS = """
    SELECT schema_name, table_name, column_index, column_name, data_type, is_nullable, column_default
    FROM duckdb_columns()
    WHERE database_name = current_database() AND NOT internal
    ORDER BY schema_name, table_name, column_index
"""

TABLE_COLUMNS = """
    SELECT column_name FROM duckdb_columns()
    WHERE database_name = current_database() AND schema_name = ? AND table_name = ?
    ORDER BY column_index
"""

CONSTRAINTS = """
    SELECT schema_name, table_name, constraint_type, constraint_text
    FROM duckdb_constraints()
    WHERE database_name = current_database()
    ORDER BY schema_name, table_name, constraint_type, constraint_text
"""

VIEWS = """
    SELECT schema_name, view_name, sql FROM duckdb_views()
    WHERE database_name = current_database() AND NOT internal
    ORDER BY schema_name, view_name
"""

MACROS = """
    SELECT schema_name, function_name, function_type, parameters, macro_definition
    FROM duckdb_functions()
    WHERE database_name = current_database() AND NOT internal
    ORDER BY schema_name, function_name, parameters
"""

SEQUENCES = """
    SELECT schema_name, sequence_name, start_value, min_value, max_value, increment_by, cycle
    FROM duckdb_sequences()
    WHERE database_name = current_database()
    ORDER BY schema_name, sequence_name
"""

INDEXES = """
    SELECT schema_name, table_name, index_name, is_unique, sql FROM duckdb_indexes()
    WHERE database_name = current_database()
    ORDER BY schema_name, table_name, index_name
"""

# Seeds. Table and column names can't be passed as parameters, so they are checked and quoted here.

_NAME = re.compile(r"[a-z][a-z0-9_]*")


def _quoted(name: str) -> str:
    if not _NAME.fullmatch(name):
        raise ValueError(f'"{name}" is not a lowercase snake_case name.')
    return f'"{name}"'


def delete_all_rows(schema: str, table: str) -> str:
    return f"DELETE FROM {_quoted(schema)}.{_quoted(table)}"


def insert_row(schema: str, table: str, columns: list[str]) -> str:
    names = ", ".join(_quoted(column) for column in columns)
    marks = ", ".join("?" for _ in columns)
    return f"INSERT INTO {_quoted(schema)}.{_quoted(table)} ({names}) VALUES ({marks})"


# The weekly export, and bringing one back. A file name can't be passed to COPY as a parameter, so it
# is written into the statement with its quotes doubled.


def _file(path: str) -> str:
    return "'" + path.replace("'", "''") + "'"


def fingerprint(schema: str, table: str) -> str:
    """How many rows a table has, and a number worked out from every value in it. Two tables with the
    same rows give the same pair, whatever order the rows are in."""
    name = f"{_quoted(schema)}.{_quoted(table)}"
    return f"SELECT count(*), CAST(bit_xor(hash(each_row)) AS VARCHAR) FROM {name} AS each_row"


def export_table(schema: str, table: str, file: str) -> str:
    return f"COPY {_quoted(schema)}.{_quoted(table)} TO {_file(file)} (FORMAT PARQUET)"


def import_table(schema: str, table: str) -> str:
    """Fill a table from an exported file, whose name is the one parameter."""
    return f"INSERT INTO {_quoted(schema)}.{_quoted(table)} BY NAME SELECT * FROM read_parquet(?)"


# The run queue, as far as the components that ask for runs share it. The rest of its statements are
# the scheduler's.

REQUEST_COLUMNS = (
    "request_id", "game_id", "kind", "reason", "cutoff_at", "due_at", "requested_at", "requested_by",
    "override_ids", "base_run_id", "status", "run_id", "finished_at", "message",
)  # fmt: skip

NEXT_REQUEST_ID = "SELECT coalesce(max(request_id), 0) + 1 FROM ops.run_requests"

INSERT_REQUEST = f"""
    INSERT INTO ops.run_requests ({", ".join(REQUEST_COLUMNS)})
    VALUES ({", ".join("?" for _ in REQUEST_COLUMNS)})
"""

REPLACE_WAITING_NEWS = """
    UPDATE ops.run_requests
    SET status = 'replaced', finished_at = ?, message = ?
    WHERE game_id = ? AND kind = 'news' AND status = 'waiting'
"""

# What a person says of a flagged miss. Every other column of the row is the audit's.
NOTE_FLAG = """
    UPDATE output.residual_flags
    SET is_reviewed = ?, note = ?
    WHERE run_id = ? AND entity_id = ? AND stat_name = ?
    RETURNING run_id
"""
