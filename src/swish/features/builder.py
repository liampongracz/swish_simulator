"""The one entry point: a game and a cutoff in, the game's context out.

Training, live runs and backtests all call ``build_context``, so a feature is worked out by the same
code whoever asks, from what was known at the cutoff and nothing later.
"""

import time
from collections.abc import Hashable, MutableMapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from typing import Any

import duckdb

from swish.common import Paths
from swish.features import cache, tables
from swish.features.context import OVERRIDE_FEATURES, Context, Game, Value, checked
from swish.features.define import Asked, tuning_of
from swish.features.errors import FeatureError
from swish.features.kept import KeptFits
from swish.features.known import Known
from swish.features.registry import Declared, Registry
from swish.features.tables import Given

STAGES = (1, 2, 3)

# A live build goes on to the other games it was told of until it has taken this long, which is how
# long it may keep the other programs from the database for them.
ALONGSIDE_SECONDS = 10.0


@dataclass(frozen=True)
class _Built:
    """What one feature gave for one game: the game's own values, and the tables it fitted across
    the league."""

    values: tuple[Value, ...]
    tables: tuple[Given, ...]


def _build_one(declared: Declared, asked: Asked) -> _Built:
    """What one feature gives, checked: it is its own, and it read only what it declares."""
    asked.known.read.clear()
    gave = tuple(declared.definition.build(asked))
    strays = sorted({one.feature for one in gave} - {declared.feature_id})
    if strays:
        raise FeatureError(f"The code of {declared.feature_id} gave values of {', '.join(strays)}.")
    undeclared = sorted(asked.known.read - set(declared.settings.sources))
    if undeclared:
        raise FeatureError(
            f"{declared.feature_id} read {', '.join(undeclared)}, which its entry in the registry doesn't "
            "list as a source. Add it there, so the registry says everything the feature reads."
        )
    return _Built(
        tuple(one for one in gave if isinstance(one, Value)),
        tables.checked(one for one in gave if isinstance(one, Given)),
    )


def _game_before_its_tip(known: Known, game_id: str) -> Game:
    """The game as the schedule has it. Raises FeatureError if the cutoff is at or after its tip."""
    game = known.game(game_id)
    if game.tip_at is not None and known.cutoff >= game.tip_at:
        raise FeatureError(
            f"The cutoff {known.cutoff.isoformat()} is at or after the tip of game {game_id}, "
            f"{game.tip_at.astimezone(UTC).isoformat()}. A game is projected before it starts."
        )
    return game


def _work_out(known: Known, registry: Registry, game: Game, stage: int) -> Context:
    """Every feature of one stage, each after the ones it needs."""
    built: dict[str, _Built] = {}
    for declared in registry.at_stage(stage):
        needs = declared.definition.needs
        asked = Asked(
            feature_id=declared.feature_id,
            game=game,
            cutoff=known.cutoff,
            known=known,
            settings=declared.settings,
            built={needed: built[needed].values for needed in needs},
            tables={needed: built[needed].tables for needed in needs},
        )
        # Through one reader, the same feature of the same game under the same tuning gives the same
        # values, so they are worked out once. A backtest that tries several registries on one night
        # builds only what differs between them.
        before = tuple(
            (built[needed].values, tuple(given.digest for given in built[needed].tables)) for needed in needs
        )
        key = ("values", declared.feature_id, game.game_id, tuning_of(declared.settings), before)
        built[declared.feature_id] = known.once(key, partial(_build_one, declared, asked))
    values = checked(value for one in built.values() for value in one.values)
    given = tables.checked(table for one in built.values() for table in one.tables)
    return Context(game, known.cutoff, registry.feature_set_id, stage, values, given)


def _checked_stage(stage: int) -> None:
    if stage not in STAGES:
        raise FeatureError(f"There is no stage {stage}. The stages are 1, 2 and 3.")


def build_context(
    db: duckdb.DuckDBPyConnection,
    paths: Paths,
    registry: Registry,
    game_id: str,
    cutoff: datetime,
    *,
    stage: int = 1,
    cached: bool = True,
    fits: MutableMapping[Hashable, Any] | None = None,
) -> Context:
    """Every feature of one game at one cutoff, from rows known at or before it.

    ``db`` is a connection from ``swish.db.visit`` for one game, or from ``swish.db.read_copy`` for
    many. With ``cached``, a context built before is read back from its file, and a new one is saved.
    Without it, the values are worked out afresh and the file is replaced. ``fits`` is a place the
    week's fits are kept, as the reader takes it: with none, every fit is worked out here.

    Raises FeatureError for a game the schedule lacks, a cutoff with no time zone and a cutoff at or
    after the game's tip: a game is projected before it starts.
    """
    _checked_stage(stage)
    with Known(db, cutoff, fits) as known:
        game = _game_before_its_tip(known, game_id)
        if cached:
            saved = cache.read(paths, registry.feature_set_id, game, known.cutoff, stage)
            if saved is not None:
                return saved
        context = _work_out(known, registry, game, stage)
    cache.write(paths, context)
    return context


def live_context(
    db: duckdb.DuckDBPyConnection,
    paths: Paths,
    registry: Registry,
    game_id: str,
    cutoff: datetime,
    *,
    stage: int = 1,
    alongside: Sequence[str] = (),
    drafts: Sequence[int] = (),
) -> Context:
    """The context a live run asks for: ``build_context`` with the week's fits read from where the
    daily update kept them that morning, so a run doesn't fit the league again for every game.

    A fit the update didn't keep is worked out here and kept. The values are those a backtest gives
    at the same cutoff from the same database, since both fit the same games of before the Monday.

    ``alongside`` are other games to be run at the same cutoff. Most of a build reads the past games
    of every player rostered on the date, which one reader does once for all of them, as a backtest's
    does. So their contexts are built here too and saved, and each is read back when its own run asks
    for it. That ends at ``ALONGSIDE_SECONDS``, and one that can't be built is passed over: the run
    that asks for it is told why.

    ``drafts`` are the draft overrides of a what-if run, by ID. The context is then the one the run it is
    compared with had, read back where it is still kept, with the features of what the user entered by
    hand read again with the drafts among them. No other feature may read an override, so the two differ
    by the drafts alone. It is never saved: a file holds what a live run at that cutoff is given.
    """
    _checked_stage(stage)
    began = time.monotonic()
    built: list[Context] = []
    with Known(db, cutoff, KeptFits(paths, registry.feature_set_id)) as known:
        game = _game_before_its_tip(known, game_id)
        context = cache.read(paths, registry.feature_set_id, game, known.cutoff, stage)
        if context is None:
            context = _work_out(known, registry, game, stage)
            built.append(context)
        for other in alongside:
            if time.monotonic() - began > ALONGSIDE_SECONDS:
                break
            try:
                beside = _game_before_its_tip(known, other)
                if not cache.is_kept(paths, registry.feature_set_id, beside, known.cutoff, stage):
                    built.append(_work_out(known, registry, beside, stage))
            except FeatureError:
                continue
    for one in built:
        cache.write(paths, one)
    return with_drafts(db, registry, context, drafts) if drafts else context


def with_drafts(
    db: duckdb.DuckDBPyConnection, registry: Registry, context: Context, drafts: Sequence[int]
) -> Context:
    """A context with what the user entered by hand read again, some draft overrides among it."""
    with Known(db, context.cutoff, drafts=drafts) as known:
        entered = [
            value
            for declared in registry.at_stage(context.stage)
            if declared.feature_id in OVERRIDE_FEATURES
            for value in _build_one(
                declared,
                Asked(
                    feature_id=declared.feature_id, game=context.game, cutoff=known.cutoff, known=known,
                    settings=declared.settings, built={}, tables={},
                ),
            ).values
        ]  # fmt: skip
    return replace(context, values=checked((*context.without_overrides().values, *entered)))


def context_from(known: Known, registry: Registry, game_id: str, *, stage: int = 1) -> Context:
    """The context ``build_context`` gives, worked out afresh through a reader that is already open,
    with no file read and none written.

    This is for a backtest, which opens one reader for a date's games and builds each game's context
    through it.
    """
    _checked_stage(stage)
    return _work_out(known, registry, _game_before_its_tip(known, game_id), stage)


def work_out_context(
    db: duckdb.DuckDBPyConnection, registry: Registry, game_id: str, cutoff: datetime, *, stage: int = 1
) -> Context:
    """The context ``build_context`` gives, worked out afresh, with no file read and none written.

    This is for the leak check, which builds on a scratch copy of the database with rows taken out.
    What it builds there must never be saved as if it were the database's.
    """
    with Known(db, cutoff) as known:
        return context_from(known, registry, game_id, stage=stage)
