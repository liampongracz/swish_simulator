"""Tables: what a feature fits across the league, kept once and not in every game's context.

A feature gives two kinds of thing. A **value** is about tonight's game, one of its teams or one of
its players, and goes in the game's context. A **table** is what the feature fitted across the
league as of the latest Monday: how far minutes fall from what was expected, the chance of entering
by rank, the spread of each count. It is the same for every game of its week, so it is not written
into each of them. It is a typed object, one class for each kind, that a model asks the context for
by its feature and its class:

    misses = context.table("B1", MinutesMisses)

A table's class is a frozen dataclass that names ``Table`` as its base. Its fields hold plain
numbers, words, dates, and tuples, sets and dictionaries of them, or other frozen dataclasses of the
same. A feature gives one with ``yield asked.table(...)``.

**A table has a digest**, a name for exactly what it holds. Two tables have the same one only if
they are of the same class and every number in them is the same. A context's hash takes in the
digest of each of its tables, so the hash still names everything a projection was made from.

**A table is kept in one file**, under its feature set's folder and named by its digest. A game's
saved context names its tables by their digests and holds none of them, so a week's games share one
copy. The files are written and read with pickle: they are this program's own, below its own
environment's data folder, and nothing else writes there.
"""

import dataclasses
import hashlib
import json
import math
import os
import pickle
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from itertools import pairwise
from typing import Any

from swish.common import Paths
from swish.features.errors import FeatureError


@dataclass(frozen=True)
class Table:
    """What one feature fitted across the league as of a Monday. Each kind of table is a frozen
    dataclass with this as its base."""


def _plain(what: object, where: str) -> Any:
    """One thing a table holds, in the one form its digest is made from: a tuple as a list, and a
    date, a set, a dictionary and a dataclass each as an object that says which it is.

    Raises FeatureError for anything that has no such form: a number that isn't finite, numpy's
    numbers, which a feature rounds to plain ones before it gives them, and any other object.
    """
    if what is None or isinstance(what, (bool, str, int)):
        return what
    if isinstance(what, float):
        if not math.isfinite(what):
            raise FeatureError(f"A table holds {what!r} at {where}. A number in a table is finite.")
        # Minus zero prints differently from zero and means the same.
        return what + 0.0
    if isinstance(what, date):
        return {"date": what.isoformat()}
    if dataclasses.is_dataclass(what) and not isinstance(what, type):
        fields = [
            [field.name, _plain(getattr(what, field.name), f"{where}.{field.name}")]
            for field in dataclasses.fields(what)
        ]
        return {"class": type(what).__name__, "fields": fields}
    if isinstance(what, (tuple, list)):
        return [_plain(one, f"{where}[{place}]") for place, one in enumerate(what)]
    if isinstance(what, (set, frozenset)):
        return {"set": sorted((_plain(one, where) for one in what), key=_text)}
    if isinstance(what, dict):
        pairs = [[_plain(key, where), _plain(one, f"{where}[{key!r}]")] for key, one in what.items()]
        return {"dict": sorted(pairs, key=lambda pair: _text(pair[0]))}
    raise FeatureError(
        f"A table holds {what!r} at {where}, a {type(what).__name__}. A table holds plain numbers, "
        "words and dates, and tuples, sets, dictionaries and frozen dataclasses of them."
    )


def _text(plain: Any) -> str:
    # json writes a float as the shortest text that reads back as the same float, so the same
    # numbers always give the same text.
    return json.dumps(plain, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _leaves(plain: Any, where: str) -> Iterator[tuple[str, Any]]:
    """Each number and word of a plain form, under the place it is at."""
    if isinstance(plain, list):
        for place, one in enumerate(plain):
            yield from _leaves(one, f"{where}[{place}]")
    elif not isinstance(plain, dict):
        yield where, plain
    elif "date" in plain:
        yield where, plain["date"]
    elif "set" in plain:
        for one in plain["set"]:
            yield f"{where}{{{_text(one)}}}", True
    elif "dict" in plain:
        for key, one in plain["dict"]:
            yield from _leaves(one, f"{where}[{_text(key)}]")
    else:
        for name, one in plain["fields"]:
            yield from _leaves(one, f"{where}.{name}" if where else name)


@dataclass(frozen=True)
class Given:
    """One table as a feature gave it: the feature's ID in the catalog and the table."""

    feature: str
    table: Table

    @property
    def name(self) -> str:
        """The table's kind: the name of its class."""
        return type(self.table).__name__

    @cached_property
    def _plain(self) -> Any:
        return _plain(self.table, self.name)

    @cached_property
    def digest(self) -> str:
        """A name for exactly this table: its feature, its kind and everything it holds."""
        text = _text([self.feature, self._plain])
        return hashlib.sha256(text.encode("ascii")).hexdigest()

    @cached_property
    def entries(self) -> dict[str, Any]:
        """Every number and word the table holds, each under the place it is at, such as
        ``chances[[3,"new"]].rate``. It is what the leak check holds two builds' tables against, so
        that it can say which number changed."""
        return dict(_leaves(self._plain, ""))

    @property
    def subject(self) -> tuple[str, str]:
        """What the table is of. No two tables of a context share one."""
        return (self.feature, self.name)

    def __hash__(self) -> int:
        # A table may hold dictionaries, which have no hash of their own. Its digest stands for it.
        return hash((self.feature, self.digest))


def given(feature: str, table: object) -> Given:
    """A table as one feature gave it.

    Raises FeatureError for something that isn't a table, and for a table that holds what a digest
    can't be made from.
    """
    if not isinstance(table, Table) or not dataclasses.is_dataclass(table):
        raise FeatureError(
            f"{feature} gave {table!r} as a table. A table is a frozen dataclass with Table as its base."
        )
    made = Given(feature, table)
    made.digest  # noqa: B018  Refuses here, in the feature's own code, what it can't be made from.
    return made


def checked(tables: Iterable[Given]) -> tuple[Given, ...]:
    """The tables in the one order a context keeps them in.

    Raises FeatureError for two tables of the same kind from one feature.
    """
    kept = sorted(tables, key=lambda one: one.subject)
    for one, other in pairwise(kept):
        if one.subject == other.subject:
            raise FeatureError(f"{one.feature} gave the table {one.name} twice.")
    return tuple(kept)


def keep(paths: Paths, feature_set_id: str, table: Given) -> None:
    """Save a table under its feature set, unless it is there already. The file appears whole or
    not at all."""
    target = paths.table_file(feature_set_id, table.feature, table.name, table.digest)
    if target.is_file():
        return
    target = paths.writable(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("wb") as file:
            pickle.dump((table.feature, table.table), file, protocol=pickle.HIGHEST_PROTOCOL)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def kept(paths: Paths, feature_set_id: str, feature: str, name: str, digest: str) -> Given | None:
    """A saved table, or None if it can't be had: no file, a file that can't be read as the code
    now stands, or one that no longer holds what its name says."""
    try:
        with paths.table_file(feature_set_id, feature, name, digest).open("rb") as file:
            of, table = pickle.load(file)
        found = given(of, table)
    except (OSError, pickle.UnpicklingError, AttributeError, ImportError, EOFError, ValueError, FeatureError):
        # A class that was renamed or moved since the file was written can't be read back. The
        # context that named it is then built again.
        return None
    if (found.feature, found.name, found.digest) != (feature, name, digest):
        return None
    return found
