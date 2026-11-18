"""The data dictionary: database/data_dictionary.toml describes every table and column.

``check_dictionary`` compares it with a database. A test runs it against a database built from the
migrations, so a column can't be added without its line in the dictionary.
"""

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from swish.db import queries
from swish.db.errors import DictionaryError


@dataclass(frozen=True)
class TableEntry:
    """What the dictionary says about one table or view."""

    about: str
    key: list[str]
    columns: dict[str, str]


def _entry(name: str, raw: Any, problems: list[str]) -> TableEntry:
    if not isinstance(raw, dict):
        problems.append(f"{name}: must be a table with about, key and columns.")
        return TableEntry(about="", key=[], columns={})
    unknown = sorted(set(raw) - {"about", "key", "columns"})
    if unknown:
        problems.append(f"{name}: has {', '.join(unknown)}, which isn't about, key or columns.")
    about = raw.get("about", "")
    if not isinstance(about, str) or not about.strip():
        problems.append(f"{name}: needs an `about` line saying what one row means.")
        about = ""
    key = raw.get("key", [])
    if not isinstance(key, list) or not all(isinstance(column, str) for column in key):
        problems.append(f"{name}: `key` must be a list of column names.")
        key = []
    columns = raw.get("columns", {})
    if not isinstance(columns, dict):
        problems.append(f"{name}: `columns` must hold one line for each column.")
        columns = {}
    for column, description in columns.items():
        if not isinstance(description, str) or not description.strip():
            problems.append(f"{name}.{column}: needs a description.")
    problems.extend(
        f"{name}: its key names {column}, which isn't a column." for column in key if column not in columns
    )
    return TableEntry(about=about, key=key, columns={column: str(text) for column, text in columns.items()})


def read_dictionary(file: Path) -> dict[str, TableEntry]:
    """Read the dictionary. The result maps ``schema.table`` to its entry."""
    try:
        raw = tomllib.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise DictionaryError(f"{file}: can't be read as TOML: {error}") from error
    problems: list[str] = []
    entries: dict[str, TableEntry] = {}
    for schema, tables in raw.items():
        if not isinstance(tables, dict):
            problems.append(f"{schema}: must be a schema holding tables.")
            continue
        for table, entry in tables.items():
            entries[f"{schema}.{table}"] = _entry(f"{schema}.{table}", entry, problems)
    if problems:
        raise DictionaryError(f"{file}:\n" + "\n".join(problems))
    return entries


def check_dictionary(connection: duckdb.DuckDBPyConnection, dictionary: dict[str, TableEntry]) -> list[str]:
    """Every difference between the database and the dictionary. Empty when they agree."""
    in_database: dict[str, list[str]] = {}
    for schema, table, _index, column, *_ in connection.execute(queries.COLUMNS).fetchall():
        in_database.setdefault(f"{schema}.{table}", []).append(column)

    problems: list[str] = []
    for table, columns in in_database.items():
        entry = dictionary.get(table)
        if entry is None:
            problems.append(f"{table} is in the database and not in the data dictionary.")
            continue
        problems.extend(
            f"{table}.{column} is in the database and not in the data dictionary."
            for column in columns
            if column not in entry.columns
        )
        problems.extend(
            f"{table}.{column} is in the data dictionary and not in the database."
            for column in entry.columns
            if column not in columns
        )
    problems.extend(
        f"{table} is in the data dictionary and not in the database."
        for table in dictionary
        if table not in in_database
    )
    return problems
