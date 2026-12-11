"""The leak check: does any feature change when the database forgets what came after the cutoff?

A feature is worked out from what was known at a cutoff. The reader's views apply that rule, and a
view can be written wrong, or a feature's code can find a way round the reader. So the rule is said a
second time here, table by table, as what a database would not have held yet, and the two are held
against each other. Each game's features are worked out three times on a scratch copy of the database:

1. as the copy came;
2. with every odds table emptied. A feature that differs now reads the market;
3. with everything learned after the cutoff taken out as well: results, box scores, reports, lineups
   and roster moves. A feature that differs now reads past the cutoff.

A feature that passes gives the same values all three times, and the same tables: a table a feature
fitted across the league is held to the same rule, number by number.

The check runs on every feature the registry builds, and on any database: the made-up one of the tests,
and dev's own, where ``swish features leaks`` runs it on real games. It only ever changes its scratch
copy, which is deleted when it ends.
"""

import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import duckdb

from swish.common import EASTERN, Environment, Paths
from swish.db import copy_database, visit
from swish.features import queries
from swish.features.builder import work_out_context
from swish.features.context import Context, Value
from swish.features.errors import FeatureError
from swish.features.known import Known, results_through
from swish.features.registry import Registry

THE_MARKET = "the market"
PAST_THE_CUTOFF = "past the cutoff"

_TABLE = re.compile(r"\b(ops|ref|core|pregame|market|model|output|api)\s*\.\s*(\w+)", re.IGNORECASE)


@dataclass(frozen=True)
class Leak:
    """One value of one game that changed when it shouldn't have. ``reads`` says what the feature
    must have read for it to change: the market, or past the cutoff. A side is None where the value
    was there one time and not the other. For a number of a table, ``name`` is the table's kind and
    the number's place in it."""

    game_id: str
    feature: str
    name: str
    team_id: int | None
    player_id: int | None
    reads: str
    before: Value | None
    after: Value | None


@dataclass(frozen=True)
class Forgotten:
    """What the scratch copy forgot of one table: the rows deleted, and the rows that stayed with
    less in them. A row that had nothing to lose isn't counted."""

    table: str
    gone: int
    emptied: int


@dataclass(frozen=True)
class Checked:
    """One run of the check."""

    cutoff: datetime
    stage: int
    games: tuple[str, ...]
    features: tuple[str, ...]
    values: int
    odds_rows: int
    forgotten: tuple[Forgotten, ...]
    leaks: tuple[Leak, ...]

    @property
    def rows_forgotten(self) -> int:
        """How many rows the database had learned after the cutoff. With none, the check could not
        have shown a feature reading past it."""
        return sum(table.gone + table.emptied for table in self.forgotten)

    def forgot(self, table: str) -> int:
        """How many rows of one table the database had learned after the cutoff. A test of one
        feature asks for the table its feature reads: with none of its rows forgotten, the check
        could not have shown that feature reading past the cutoff."""
        return sum(one.gone + one.emptied for one in self.forgotten if one.table == table)


def tables_behind(db: duckdb.DuckDBPyConnection) -> dict[str, set[str]]:
    """The tables each view of the reader reads, through any view of the database in between."""
    statements = {view.name: view.sql for view in queries.KNOWN_VIEWS}
    statements |= {
        f"{schema}.{name}".lower(): sql or ""
        for schema, name, sql in db.execute(queries.VIEWS_AND_THEIR_STATEMENTS).fetchall()
    }
    statements = {name: sql.replace('"', "") for name, sql in statements.items()}

    def behind(view: str, seen: frozenset[str]) -> set[str]:
        sql = statements[view]
        named = {f"{schema}.{name}".lower() for schema, name in _TABLE.findall(sql)}
        named |= {other.name for other in queries.KNOWN_VIEWS if _names(sql, other.name)}
        tables: set[str] = set()
        # A view's statement starts with its own name, which is in ``seen``.
        for name in named - seen:
            tables |= behind(name, seen | {name}) if name in statements else {name}
        return tables

    return {view.name: behind(view.name, frozenset({view.name})) for view in queries.KNOWN_VIEWS}


def _names(sql: str, name: str) -> bool:
    return re.search(rf"\b{re.escape(name)}\b", sql) is not None


def not_covered(db: duckdb.DuckDBPyConnection) -> list[str]:
    """Each table a view of the reader reads that the check has no rule for, as a sentence.

    A table needs a rule in ``queries.FORGET`` saying what of it is learned after a cutoff, or a line
    in ``queries.TIMELESS`` saying why nothing is. Without one, the check would pass a feature that
    reads the table's later rows.
    """
    ruled = {rule.table for rule in queries.FORGET} | set(queries.TIMELESS)
    problems: list[str] = []
    for view, tables in tables_behind(db).items():
        for table in sorted(tables - ruled):
            if table.startswith("market."):
                problems.append(f"{view} reads {table}. No feature reads a betting line.")
            else:
                problems.append(
                    f"{view} reads {table}, and the leak check has no rule for that table. Add one to "
                    "FORGET in swish.features.queries, saying what of it is learned after a cutoff, or "
                    "list it in TIMELESS with the reason nothing is."
                )
    return problems


def _empty_the_odds(db: duckdb.DuckDBPyConnection) -> int:
    """Delete every row of every odds table. Returns how many there were."""
    rows = 0
    for schema, table in db.execute(queries.ODDS_TABLES).fetchall():
        rows += db.execute(queries.empty_table(schema, table)).fetchall()[0][0]
    return rows


def _forget(db: duckdb.DuckDBPyConnection, cutoff: datetime) -> tuple[Forgotten, ...]:
    """Take out of every table with a rule what was learned after the cutoff."""
    db.execute(queries.SET_FORGET_AFTER, [cutoff])
    db.execute(queries.SET_FORGET_RESULTS_AFTER, [results_through(cutoff)])
    forgotten: list[Forgotten] = []
    for rule in queries.FORGET:
        schema, table = rule.table.split(".")
        gone = emptied = 0
        if rule.gone is not None:
            gone = db.execute(queries.forget_rows(rule)).fetchall()[0][0]
        if rule.emptied is not None:
            columns = [name for (name,) in db.execute(queries.COLUMNS_OF, [schema, table]).fetchall()]
            missing = sorted({*rule.kept, *rule.worked_out} - set(columns))
            if missing:
                raise FeatureError(
                    f"The leak check's rule for {rule.table} names {', '.join(missing)}, which the table "
                    "doesn't have."
                )
            emptied = db.execute(queries.empty_columns(rule, columns)).fetchall()[0][0]
            if rule.worked_out:
                db.execute(queries.empty_worked_out(rule))
        forgotten.append(Forgotten(rule.table, gone, emptied))
    return tuple(forgotten)


def _held(context: Context) -> dict[tuple[str, str, int, int], Value]:
    """Everything a context holds, by what it is of: its values, and each number and word of its
    tables as a value named by the table's kind and the place in it."""
    held = {value.subject: value for value in context.values}
    for given in context.tables:
        for place, what in given.entries.items():
            is_number = isinstance(what, (int, float)) and not isinstance(what, bool)
            value = Value(
                given.feature,
                f"{given.name} {place}",
                number=float(what) if is_number else None,
                text=None if is_number or what is None else str(what),
            )
            held[value.subject] = value
    return held


def _differences(reads: str, before: Sequence[Context], after: Sequence[Context]) -> list[Leak]:
    leaks: list[Leak] = []
    for one, other in zip(before, after, strict=True):
        was, now = _held(one), _held(other)
        for subject in sorted(set(was) | set(now)):
            if was.get(subject) != now.get(subject):
                value = was.get(subject) or now[subject]
                leaks.append(
                    Leak(
                        one.game.game_id,
                        value.feature,
                        value.name,
                        value.team_id,
                        value.player_id,
                        reads,
                        was.get(subject),
                        now.get(subject),
                    )
                )
    return leaks


def check_scratch(
    scratch: Paths,
    registry: Registry,
    cutoff: datetime,
    game_ids: Sequence[str] | None = None,
    *,
    stage: int = 1,
) -> Checked:
    """Run the check on a database that may be destroyed: its odds and its later rows are deleted.

    ``scratch`` must be paths of the test environment, which only a test's database and a copy made by
    ``check`` have. With no games named, the check takes the games of the cutoff's Eastern day that
    hadn't tipped by it.

    Raises FeatureError if a view of the reader reads a table the check has no rule for.
    """
    if scratch.environment is not Environment.TEST:
        raise FeatureError(
            f"The leak check deletes rows, so it runs only on a scratch copy and never on the "
            f"{scratch.environment.value} database. Call check, which makes the copy."
        )
    with visit(scratch) as db:
        with Known(db, cutoff) as known:
            cutoff = known.cutoff
            problems = not_covered(db)
            if problems:
                raise FeatureError("\n".join(problems))
            if game_ids is None:
                day = cutoff.astimezone(EASTERN).date()
                game_ids = [game_id for (game_id,) in known.rows(queries.GAMES_STILL_TO_TIP, [day, cutoff])]
        games = tuple(game_ids)

        def work_out() -> list[Context]:
            return [work_out_context(db, registry, game_id, cutoff, stage=stage) for game_id in games]

        as_it_came = work_out()
        odds_rows = _empty_the_odds(db)
        without_odds = work_out()
        forgotten = _forget(db, cutoff)
        without_later = work_out()
    leaks = _differences(THE_MARKET, as_it_came, without_odds)
    leaks += _differences(PAST_THE_CUTOFF, without_odds, without_later)
    return Checked(
        cutoff=cutoff,
        stage=stage,
        games=games,
        features=tuple(declared.feature_id for declared in registry.at_stage(stage)),
        values=sum(len(_held(context)) for context in as_it_came),
        odds_rows=odds_rows,
        forgotten=forgotten,
        leaks=tuple(leaks),
    )


def check(
    paths: Paths,
    registry: Registry,
    cutoff: datetime,
    game_ids: Sequence[str] | None = None,
    *,
    stage: int = 1,
) -> Checked:
    """Run the check on a scratch copy of this environment's database, and delete the copy.

    The database itself is only copied. On the Mac's file system the copy takes moments and no space
    beyond what the check then changes.
    """
    with tempfile.TemporaryDirectory(prefix="swish-leak-check-") as folder:
        scratch = Paths(environment=Environment.TEST, home=Path(folder) / "NBA_SIM", checkout=paths.checkout)
        for data_folder in scratch.data_folders:
            data_folder.mkdir(parents=True)
        if not copy_database(paths, scratch.writable(scratch.database_file)):
            raise FeatureError(
                f"There is no {paths.environment.value} database at {paths.database_file} to check. "
                "Run `swish db migrate`."
            )
        return check_scratch(scratch, registry, cutoff, game_ids, stage=stage)
