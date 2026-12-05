"""The one entry point: a game and a cutoff in, the game's context out.

Training, live runs and backtests all call ``build_context``, so a feature is worked out by the same
code whoever asks, from what was known at the cutoff and nothing later.
"""

from datetime import UTC, datetime

import duckdb

from swish.common import Paths
from swish.features import cache
from swish.features.context import Context, Value, checked
from swish.features.define import Asked
from swish.features.errors import FeatureError
from swish.features.known import Known
from swish.features.registry import Declared, Registry

STAGES = (1, 2, 3)


def _build_one(declared: Declared, asked: Asked) -> tuple[Value, ...]:
    """One feature's values, checked: they are its own, and it read only what it declares."""
    asked.known.read.clear()
    values = tuple(declared.definition.build(asked))
    strays = sorted({value.feature for value in values} - {declared.feature_id})
    if strays:
        raise FeatureError(f"The code of {declared.feature_id} gave values of {', '.join(strays)}.")
    undeclared = sorted(asked.known.read - set(declared.settings.sources))
    if undeclared:
        raise FeatureError(
            f"{declared.feature_id} read {', '.join(undeclared)}, which its entry in the registry doesn't "
            "list as a source. Add it there, so the registry says everything the feature reads."
        )
    return values


def build_context(
    db: duckdb.DuckDBPyConnection,
    paths: Paths,
    registry: Registry,
    game_id: str,
    cutoff: datetime,
    *,
    stage: int = 1,
    cached: bool = True,
) -> Context:
    """Every feature of one game at one cutoff, from rows known at or before it.

    ``db`` is a connection from ``swish.db.visit`` for one game, or from ``swish.db.read_copy`` for
    many. With ``cached``, a context built before is read back from its file, and a new one is saved.
    Without it, the values are worked out afresh and the file is replaced.

    Raises FeatureError for a game the schedule lacks, a cutoff with no time zone and a cutoff at or
    after the game's tip: a game is projected before it starts.
    """
    if stage not in STAGES:
        raise FeatureError(f"There is no stage {stage}. The stages are 1, 2 and 3.")
    with Known(db, cutoff) as known:
        cutoff = known.cutoff
        game = known.game(game_id)
        if game.tip_at is not None and cutoff >= game.tip_at:
            raise FeatureError(
                f"The cutoff {cutoff.isoformat()} is at or after the tip of game {game_id}, "
                f"{game.tip_at.astimezone(UTC).isoformat()}. A game is projected before it starts."
            )
        if cached:
            saved = cache.read(paths, registry.feature_set_id, game, cutoff, stage)
            if saved is not None:
                return saved
        built: dict[str, tuple[Value, ...]] = {}
        for declared in registry.at_stage(stage):
            asked = Asked(
                feature_id=declared.feature_id,
                game=game,
                cutoff=cutoff,
                known=known,
                settings=declared.settings,
                built={needed: built[needed] for needed in declared.definition.needs},
            )
            built[declared.feature_id] = _build_one(declared, asked)
    values = checked(value for values in built.values() for value in values)
    context = Context(game, cutoff, registry.feature_set_id, stage, values)
    cache.write(paths, context)
    return context
