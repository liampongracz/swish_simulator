"""The feature cache: a Parquet file for each game, cutoff, feature set and stage.

A context that has been built once is read back from its file. The files of one feature set sit in one
folder, the one its row in model.feature_sets names, with a folder for each season and each game. A
file also names its game and its cutoff on every row, so many files can be read as one table.

A file holds what the database gave when it was built. A game loaded again later, as after a stat
correction, doesn't change it: build with ``cached=False`` to work the values out afresh and replace
the file.
"""

import os
from datetime import datetime
from pathlib import Path

import duckdb
import numpy as np

from swish.common import Paths
from swish.features import queries
from swish.features.context import Context, Game, Value, checked


def _file(paths: Paths, feature_set_id: str, game: Game, cutoff: datetime, stage: int) -> Path:
    return paths.feature_file(feature_set_id, game.season, game.game_id, cutoff, stage)


def write(paths: Paths, context: Context) -> Path:
    """Save a context's values. The file appears whole or not at all."""
    target = paths.writable(_file(paths, context.feature_set_id, context.game, context.cutoff, context.stage))
    target.parent.mkdir(parents=True, exist_ok=True)
    values = context.values
    # Missing is a mask on a whole number, not-a-number on a fraction and None on a word. DuckDB reads
    # each of the three as a missing value.
    rows = {  # noqa: F841  The statement reads it by name.
        "game_id": np.array([context.game.game_id] * len(values), dtype=object),
        "cutoff": np.array([context.cutoff] * len(values), dtype=object),
        "feature": np.array([value.feature for value in values], dtype=object),
        "name": np.array([value.name for value in values], dtype=object),
        "team_id": np.ma.masked_equal(np.array([value.team_id or 0 for value in values], dtype=np.int64), 0),
        "player_id": np.ma.masked_equal(
            np.array([value.player_id or 0 for value in values], dtype=np.int64), 0
        ),
        "number": np.array([np.nan if value.number is None else value.number for value in values]),
        "text": np.array([value.text for value in values], dtype=object),
        "sample": np.array([np.nan if value.sample is None else value.sample for value in values]),
    }
    temporary = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        with duckdb.connect() as scratch:
            scratch.execute(queries.SET_UTC)
            scratch.execute(queries.write_values(str(temporary)))
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def read(paths: Paths, feature_set_id: str, game: Game, cutoff: datetime, stage: int) -> Context | None:
    """The saved context of a game at a cutoff, or None if it hasn't been built."""
    file = _file(paths, feature_set_id, game, cutoff, stage)
    if not file.is_file():
        return None
    with duckdb.connect() as scratch:
        found = scratch.execute(queries.READ_VALUES, [str(file)]).fetchall()
    return Context(game, cutoff, feature_set_id, stage, checked(Value(*row) for row in found))
