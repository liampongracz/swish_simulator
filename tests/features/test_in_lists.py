"""No statement of the reader or of a backtest has a long list of constants after IN.

DuckDB 2.0 turns such a list, five constants or more, into a join against the list wherever it can't
push it into a table's scan, and in some plans it then loses the join and stops with "Failed to bind
column reference "IN (...)"". It did so on a full season for C6's statement and not on any database
made here, so the lists are spelled out with ``one_of`` and ``none_of``, and this holds them out.
"""

import re

import duckdb

from swish.backtest import queries as backtest_queries
from swish.features import queries

_CONSTANT = r"(?:'[^']*'|-?\d+(?:\.\d+)?)"
_LONG_LIST = re.compile(rf"\bIN\s*\(\s*{_CONSTANT}(?:\s*,\s*{_CONSTANT}){{4,}}\s*\)", re.IGNORECASE)


def _statements() -> dict[str, str]:
    found: dict[str, str] = {}
    for module in (queries, backtest_queries):
        for name, value in vars(module).items():
            if isinstance(value, str):
                found[f"{module.__name__}.{name}"] = value
    for view in queries.KNOWN_VIEWS:
        found[view.name] = view.sql
    return found


def test_the_pattern_finds_a_long_list_and_lets_a_short_one_be() -> None:
    assert _LONG_LIST.search("WHERE kind IN ('a', 'b', 'c', 'd', 'e')")
    assert _LONG_LIST.search("WHERE kind NOT IN (1, 2, 3, 4, 5)")
    assert not _LONG_LIST.search("WHERE kind IN ('a', 'b', 'c', 'd')")
    assert not _LONG_LIST.search("WHERE team_id IN (game.home_team_id, game.away_team_id)")


def test_no_statement_has_a_list_of_five_constants_or_more() -> None:
    statements = _statements()
    assert "known_fouls" in statements
    assert "swish.features.queries.OTHER_FOULS_OF_ROSTERS" in statements
    long = sorted(name for name, sql in statements.items() if _LONG_LIST.search(sql))
    assert long == []


def test_a_list_spelled_out_keeps_what_in_keeps() -> None:
    codes = ("a", "b", "c", "d", "e", "f")
    with duckdb.connect() as db:
        db.execute(
            "CREATE TABLE kinds AS SELECT * FROM (VALUES ('a'), ('c'), ('f'), ('g'), (NULL)) AS t(kind)"
        )
        listed = ", ".join(f"'{code}'" for code in codes)
        for spelled, written in (
            (queries.one_of("kind", codes), f"kind IN ({listed})"),
            (queries.none_of("kind", codes), f"kind NOT IN ({listed})"),
        ):
            assert not _LONG_LIST.search(spelled)
            ours = db.execute(f"SELECT kind, {spelled} FROM kinds ORDER BY kind NULLS LAST").fetchall()
            theirs = db.execute(f"SELECT kind, {written} FROM kinds ORDER BY kind NULLS LAST").fetchall()
            assert ours == theirs
