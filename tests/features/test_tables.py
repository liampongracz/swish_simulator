"""Tables: what a feature fits across the league, given whole, kept once and named by each context."""

import pickle
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, FeatureError, Game, Value, build_context, cache, read_registry, tables
from swish.features.arithmetic import Estimate
from swish.features.define import Asked, Build
from swish.features.leaks import PAST_THE_CUTOFF, check
from swish.features.tables import Given, Table
from tests.features.helpers import (
    CELTICS,
    KNICKS,
    LAKERS,
    NUGGETS,
    add_game,
    database,
    eastern,
    entry,
    one_value,
    plant,
    registry_with,
)

GAME, OTHER_GAME = "0022500615", "0022500616"
GAME_DAY = date(2026, 1, 20)
AFTERNOON = eastern(GAME_DAY, 17)


@dataclass(frozen=True)
class Chances(Table):
    """A test's table: a chance by rank and band, and the day it is as of."""

    by_rank: dict[tuple[int, str], Estimate]
    as_of: date | None = None
    bands: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Scored(Table):
    """Another: how many games have been played to their end."""

    games: int


@dataclass(frozen=True)
class Counted(Table):
    """A third, which holds what ``Scored`` does under another name."""

    games: int


@dataclass(frozen=True)
class Loose:
    """Not a table: it lacks the base."""

    games: int


CHANCES = Chances({(1, "often"): Estimate(0.9, 40.0), (2, "often"): Estimate(0.5, 12.0)})


@pytest.fixture
def paths(home: Path, monkeypatch: pytest.MonkeyPatch) -> Paths:
    """Two games on 20 January, with one finished before them. No feature has code but the ones a
    test plants."""
    monkeypatch.setattr("swish.features.define._DEFINED", {})
    paths = database(home)
    add_game(paths, "0022500601", date(2026, 1, 17), LAKERS, KNICKS)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    add_game(paths, OTHER_GAME, GAME_DAY, KNICKS, CELTICS, status="scheduled")
    return paths


def build(paths: Paths, game_id: str = GAME, *, cached: bool = True, **features: object) -> Context:
    settings = registry_with({"A9": entry(**features)}, keep=False)
    with visit(paths) as db:
        return build_context(db, paths, read_registry(settings), game_id, AFTERNOON, cached=cached)


def giving(*tables_given: Table) -> Build:
    """The code of a feature that gives one value and these tables."""

    def code(asked: Asked) -> Iterable[Value | Given]:
        yield asked.value("number", 1.0)
        for table in tables_given:
            yield asked.table(table)

    return code


# A table by itself.


def test_a_tables_digest_is_of_its_feature_its_kind_and_everything_it_holds() -> None:
    one = tables.given("A9", CHANCES)
    # The same numbers put in in another order are the same table.
    backwards = Chances(dict(reversed(list(CHANCES.by_rank.items()))))
    assert tables.given("A9", backwards).digest == one.digest and len(one.digest) == 64
    assert tables.given("A8", CHANCES).digest != one.digest
    moved = Chances(CHANCES.by_rank | {(2, "often"): Estimate(0.5, 13.0)})
    assert tables.given("A9", moved).digest != one.digest
    assert tables.given("A9", replace(CHANCES, as_of=GAME_DAY)).digest != one.digest
    assert tables.given("A9", replace(CHANCES, bands=frozenset({"often"}))).digest != one.digest
    # Another kind that holds the same is another table.
    assert tables.given("A9", Scored(3)).digest != tables.given("A9", Counted(3)).digest
    assert (one.name, one.subject) == ("Chances", ("A9", "Chances"))
    # A table can be a key, though what it holds can't.
    assert {one: 1}[tables.given("A9", backwards)] == 1


def test_every_number_and_word_of_a_table_has_a_place() -> None:
    table = replace(CHANCES, as_of=GAME_DAY, bands=frozenset({"often", "seldom"}))
    assert tables.given("A9", table).entries == {
        'by_rank[[1,"often"]].rate': 0.9,
        'by_rank[[1,"often"]].sample': 40.0,
        'by_rank[[2,"often"]].rate': 0.5,
        'by_rank[[2,"often"]].sample': 12.0,
        "as_of": "2026-01-20",
        'bands{"often"}': True,
        'bands{"seldom"}': True,
    }
    assert tables.given("A9", Scored(3)).entries == {"games": 3}


def test_what_is_not_a_table_or_cannot_be_named_is_refused() -> None:
    with pytest.raises(FeatureError, match="Table as its base"):
        tables.given("A9", Loose(3))
    with pytest.raises(FeatureError, match="Table as its base"):
        tables.given("A9", {"games": 3})
    # A number that isn't finite, and one of numpy's own that isn't a plain number, have no one text.
    for held in (float("nan"), float("inf"), np.int32(3), object()):
        with pytest.raises(FeatureError):
            tables.given("A9", Scored(held))  # type: ignore[arg-type]
    # A fraction of numpy's is a plain fraction, and none and nothing are one number.
    assert tables.given("A9", Scored(np.float64(3.5))).entries == {"games": 3.5}  # type: ignore[arg-type]
    assert tables.given("A9", Chances({(1, "a"): Estimate(-0.0, 1.0)})).digest == (
        tables.given("A9", Chances({(1, "a"): Estimate(0.0, 1.0)})).digest
    )


# A table in a context.


def test_a_context_holds_a_features_tables_beside_its_values(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    plant(monkeypatch, "A9", giving(CHANCES, Scored(3)))
    context = build(paths)
    assert context.table("A9", Chances) == CHANCES and context.table("A9", Scored) == Scored(3)
    assert [given.name for given in context.tables] == ["Chances", "Scored"]
    # A table is no value, and a table the context lacks is None.
    assert context.of("A9") == (Value("A9", "number", number=1.0),)
    assert context.table("A8", Chances) is None and context.table("A9", Table) is None


def test_a_table_is_part_of_what_a_context_is(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    plant(monkeypatch, "A9", giving(CHANCES))
    one = build(paths, cached=False)
    assert build(paths, cached=False).hash == one.hash
    plant(monkeypatch, "A9", giving(Chances(CHANCES.by_rank | {(3, "often"): Estimate(0.2, 5.0)})))
    other = build(paths, cached=False)
    assert other.hash != one.hash and other != one and other.values == one.values
    plant(monkeypatch, "A9", one_value(1.0))
    assert build(paths, cached=False).hash != one.hash


def test_two_tables_of_one_kind_and_a_table_of_another_feature_stop_the_build(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    plant(monkeypatch, "A9", giving(Scored(3), Scored(4)))
    with pytest.raises(FeatureError, match="A9 gave the table Scored twice"):
        build(paths)

    def stray(asked: Asked) -> Iterable[Given]:
        return [tables.given("A8", Scored(3))]

    plant(monkeypatch, "A9", stray)
    with pytest.raises(FeatureError, match="A9 gave values of A8"):
        build(paths)

    def loose(asked: Asked) -> Iterable[Given]:
        return [asked.table(Loose(3))]  # type: ignore[arg-type]

    plant(monkeypatch, "A9", loose)
    with pytest.raises(FeatureError, match="Table as its base"):
        build(paths)


def test_a_feature_is_handed_the_tables_of_the_ones_it_needs(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    def halved(asked: Asked) -> Iterable[Value]:
        assert set(asked.tables) == {"A8"}
        scored = asked.table_of("A8", Scored)
        assert scored is not None and asked.table_of("A8", Chances) is None
        assert asked.table_of("A7", Scored) is None
        yield asked.value("half", scored.games / 2)

    plant(monkeypatch, "A8", giving(Scored(3)))
    plant(monkeypatch, "A9", halved, needs=("A8",))
    settings = registry_with({"A8": entry(), "A9": entry()}, keep=False)
    with visit(paths) as db:
        context = build_context(db, paths, read_registry(settings), GAME, AFTERNOON)
    assert context.number("A9", "half") == 1.5 and context.table("A8", Scored) == Scored(3)


def test_what_is_made_of_a_context_is_worked_out_once() -> None:
    game = Game(GAME, 2025, "regular", GAME_DAY, eastern(GAME_DAY, 21), NUGGETS, LAKERS, 1, False)
    context = Context(game, AFTERNOON, "fs_test", 1, ())
    worked: list[str] = []

    def work() -> tuple[int, ...]:
        worked.append("again")
        return (1, 2, 3)

    assert context.once("minutes", work) is context.once("minutes", work)
    assert context.once(("minutes", False), work) == (1, 2, 3) and len(worked) == 2
    # What was worked out is no part of the context, and a changed copy starts with none of it.
    same = Context(game, AFTERNOON, "fs_test", 1, ())
    assert same == context and same.hash == context.hash
    changed = replace(context, values=(Value("A9", "number", number=1.0),))
    changed.once("minutes", work)
    assert len(worked) == 3


# A table in the cache.


def test_a_saved_context_names_its_tables_and_reads_them_back(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    plant(monkeypatch, "A9", giving(CHANCES, Scored(3)))
    built = build(paths)
    # The code now gives another table. Until its version is raised the saved context stands.
    plant(monkeypatch, "A9", giving(Scored(4)))
    read_back = build(paths)
    assert read_back == built and read_back.hash == built.hash
    assert read_back.table("A9", Chances) == CHANCES and read_back.table("A9", Scored) == Scored(3)


def test_a_table_is_kept_once_for_every_game_that_names_it(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    plant(monkeypatch, "A9", giving(CHANCES))
    one, other = build(paths), build(paths, OTHER_GAME)
    folder = paths.feature_set_folder(one.feature_set_id)
    [kept] = sorted((folder / "tables").iterdir())
    [given] = one.tables
    assert kept == paths.table_file(one.feature_set_id, "A9", "Chances", given.digest)
    assert kept.name == f"A9.Chances.{given.digest[:32]}.pickle"
    assert other.tables == one.tables and len(list(folder.rglob("*.parquet"))) == 2
    assert not list(folder.rglob("*.tmp"))
    # Another table of the same kind, as after the next Monday, is kept beside it.
    plant(monkeypatch, "A9", giving(Chances({(1, "often"): Estimate(0.8, 44.0)})))
    build(paths, cached=False)
    assert len(list((folder / "tables").iterdir())) == 2
    assert build(paths, OTHER_GAME).table("A9", Chances) == CHANCES


def test_a_context_whose_table_cannot_be_read_is_built_again(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    plant(monkeypatch, "A9", giving(CHANCES))
    built = build(paths)
    [given] = built.tables
    file = paths.table_file(built.feature_set_id, "A9", "Chances", given.digest)
    plant(monkeypatch, "A9", giving(Scored(4)))
    # A file that holds something else than its name says, one that is no pickle, and none at all.
    for spoil in (
        lambda: file.write_bytes(pickle.dumps(("A9", Scored(3)))),
        lambda: file.write_bytes(b"not a pickle"),
        file.unlink,
    ):
        spoil()
        assert cache.read(paths, built.feature_set_id, built.game, AFTERNOON, 1) is None
    assert build(paths).table("A9", Scored) == Scored(4)


# A table in the leak check.


def test_a_table_that_reads_past_the_cutoff_is_caught_by_the_place_that_changed(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A game that ends after the cutoff, and a table that counts the finished games round the reader.
    add_game(paths, "0022500620", date(2026, 1, 21), LAKERS, CELTICS)

    def counting(asked: Asked) -> Iterable[Given]:
        [(games,)] = asked.known._db.execute(
            "SELECT count(*) FROM core.games WHERE status = 'final'"
        ).fetchall()
        return [asked.table(Scored(games))]

    plant(monkeypatch, "A9", counting)
    settings = registry_with({"A9": entry()}, keep=False)
    found = check(paths, read_registry(settings), AFTERNOON, [GAME])
    [leak] = found.leaks
    assert (leak.game_id, leak.feature, leak.name) == (GAME, "A9", "Scored games")
    assert leak.reads == PAST_THE_CUTOFF
    assert leak.before is not None and leak.before.number == 2.0
    assert leak.after is not None and leak.after.number == 1.0
    # A table that reads nothing later is counted with the values that came out the same.
    plant(monkeypatch, "A9", giving(CHANCES))
    clean = check(paths, read_registry(settings), AFTERNOON, [GAME])
    assert clean.leaks == () and clean.values == 1 + len(tables.given("A9", CHANCES).entries)
