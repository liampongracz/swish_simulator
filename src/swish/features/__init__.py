"""The feature builder, with one module for each feature group of the catalog.

Other components may call what is listed here. ``build_context`` is the one entry point: a game and a
cutoff in, the game's context out. ``live_context`` is the same for a live run, with the week's fits
read from where the daily update kept them.
"""

from swish.features.builder import STAGES, build_context, context_from, live_context
from swish.features.context import Context, Game, Value
from swish.features.errors import FeatureError
from swish.features.kept import week_folder
from swish.features.known import refit_day
from swish.features.registry import Declared, Registry, feature_set_id, read_registry, record_feature_set

__all__ = [
    "STAGES",
    "Context",
    "Declared",
    "FeatureError",
    "Game",
    "Registry",
    "Value",
    "build_context",
    "context_from",
    "feature_set_id",
    "live_context",
    "read_registry",
    "record_feature_set",
    "refit_day",
    "week_folder",
]
