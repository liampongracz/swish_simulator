"""A snapshot of everything a database defines, so two databases can be compared."""

from typing import Any

import duckdb

from swish.db import queries

_PARTS = {
    "schemas": queries.SCHEMAS,
    "columns": queries.COLUMNS,
    "constraints": queries.CONSTRAINTS,
    "views": queries.VIEWS,
    "macros": queries.MACROS,
    "sequences": queries.SEQUENCES,
    "indexes": queries.INDEXES,
}


def schema_snapshot(connection: duckdb.DuckDBPyConnection) -> dict[str, list[tuple[Any, ...]]]:
    """Every schema, table, column, constraint, view, macro, sequence and index. No rows of data.

    Two databases with equal snapshots have the same schema.
    """
    return {part: connection.execute(query).fetchall() for part, query in _PARTS.items()}
