"""The models never see betting lines.

The feature builder, the models, the simulator and the overrides read nothing from the market schema:
not a table, and not a view or a macro that is built on one. The market enters only in the pricer,
after the simulation. A view such as `api.game_context` is easy to widen with a closing spread for the
UI's sake, and the feature builder reads that view, so the check follows views through other views.

Names are matched as they are written in SQL, with their schema, which is how every migration and
every `queries.py` writes them. A Python object called `market` with an attribute would match too, and
nothing on the model's side has a reason to hold one.
"""

import re
from pathlib import Path

import duckdb

from swish.db import migrate, visit
from tests.helpers import LOG_MIGRATION, REPO_ROOT, repo_paths, scratch_paths

# The components on the model's side of the wall.
MODEL_SIDE = ("features", "models", "simulator", "overrides")

_MARKET = re.compile(r"\bmarket\.\w+", re.IGNORECASE)
_VIEWS = "SELECT schema_name, view_name, sql FROM duckdb_views() WHERE NOT internal"
_MACROS = "SELECT schema_name, function_name, macro_definition FROM duckdb_functions() WHERE NOT internal"


def _names(sql: str, name: str) -> bool:
    return re.search(rf"\b{re.escape(name)}\b", sql, re.IGNORECASE) is not None


def market_fed(db: duckdb.DuckDBPyConnection) -> set[str]:
    """Every view and macro built on the market schema, directly or through another one, by its
    name with its schema."""
    defined = {
        f"{schema}.{name}": (sql or "").replace('"', "")
        for query in (_VIEWS, _MACROS)
        for schema, name, sql in db.execute(query).fetchall()
    }
    fed = {name for name, sql in defined.items() if _MARKET.search(sql)}
    while True:
        more = {
            name
            for name, sql in defined.items()
            if name not in fed and any(_names(sql, other) for other in fed)
        }
        if not more:
            return fed
        fed |= more


def reads_of_the_market(folder: Path, fed: set[str]) -> list[str]:
    """Each place the code in a folder names a market table or one of the views built on them."""
    found: list[str] = []
    for file in sorted([*folder.rglob("*.py"), *folder.rglob("*.sql")]):
        text = file.read_text().replace('"', "")
        named = {match.group(0).lower() for match in _MARKET.finditer(text)}
        named |= {name for name in fed if _names(text, name)}
        found += [f"{file.relative_to(folder)} names {name}" for name in sorted(named)]
    return found


def test_every_component_on_the_model_side_is_a_folder() -> None:
    folders = [REPO_ROOT / "src" / "swish" / component for component in MODEL_SIDE]
    assert all(folder.is_dir() for folder in folders), "A component was renamed. Update MODEL_SIDE."


def test_no_code_on_the_model_side_names_the_market(tmp_path: Path) -> None:
    paths = repo_paths(tmp_path)
    migrate(paths)
    with visit(paths) as db:
        fed = market_fed(db)

    for component in MODEL_SIDE:
        found = reads_of_the_market(REPO_ROOT / "src" / "swish" / component, fed)
        assert found == [], (
            f"swish.{component} must not read betting lines, and these would let it: {found}. "
            "The market enters only in the pricer. See the Features tab, under market lines as inputs."
        )


WALL = """
CREATE SCHEMA core;
CREATE SCHEMA market;
CREATE SCHEMA api;
CREATE TABLE core.games (game_id VARCHAR, rest_days INTEGER);
CREATE TABLE market.odds (game_id VARCHAR, spread DOUBLE);
CREATE VIEW api.closing_lines AS SELECT * FROM market.odds;
CREATE VIEW api.game_context AS
    SELECT games.game_id, games.rest_days, closing.spread
    FROM core.games AS games LEFT JOIN api.closing_lines AS closing USING (game_id);
CREATE VIEW api.game_card AS SELECT * FROM api.game_context;
CREATE VIEW api.rest AS SELECT game_id, rest_days FROM core.games;
CREATE MACRO api.odds_asof(game) AS TABLE SELECT * FROM "market"."odds" WHERE game_id = game;
CREATE MACRO api.rest_asof(game) AS TABLE SELECT * FROM api.rest WHERE game_id = game;
"""


def test_a_view_built_on_the_market_is_found_through_other_views(tmp_path: Path) -> None:
    paths = scratch_paths(tmp_path, {"0001_log.sql": LOG_MIGRATION, "0002_wall.sql": WALL})
    migrate(paths)

    with visit(paths) as db:
        fed = market_fed(db)

    # The game context of finding 9: a view the feature builder reads, widened with a closing spread.
    assert fed == {"api.closing_lines", "api.game_context", "api.game_card", "api.odds_asof"}


def test_code_that_names_a_market_table_or_such_a_view_is_caught(tmp_path: Path) -> None:
    fed = {"api.closing_lines", "api.game_context"}
    folder = tmp_path / "features"
    (folder / "rest").mkdir(parents=True)
    (folder / "queries.py").write_text('CONTEXT = "SELECT * FROM api.game_context WHERE game_id = ?"\n')
    (folder / "rest" / "queries.py").write_text(
        'REST = "SELECT * FROM api.rest"\nLINES = "SELECT * FROM Market.Odds_Snapshots"\n'
    )
    (folder / "rest" / "builder.py").write_text("market_weight = 0.0  # not a table\n")

    assert reads_of_the_market(folder, fed) == [
        "queries.py names api.game_context",
        "rest/queries.py names market.odds_snapshots",
    ]
