"""The registry: every feature declared once, and the feature set its declarations make.

``config/features.toml`` declares each feature: what it is, what it reads, its half-life, prior and k,
the models that use it and its stage. The settings loader has already refused a key it doesn't know.
``read_registry`` then holds the file against the code, and stops on any difference: a feature
declared with no code behind it, code with no declaration, a source the reader doesn't have, a tuned
number the code doesn't ask for or one it asks for that the file lacks.

A **feature set** is one version of the definitions. Its ID is worked out from everything in the
registry that can change a value, so a change to a half-life or to a feature's version is a new
feature set without anyone remembering to name one, and a change to a sentence is not.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import duckdb

from swish.common import FeatureSettings, FeaturesSettings, Paths
from swish.features import availability as availability  # Each group's module marks its features.
from swish.features import box_rates as box_rates
from swish.features import closing as closing
from swish.features import coaches as coaches
from swish.features import defenders as defenders
from swish.features import depth as depth
from swish.features import exits as exits
from swish.features import familiarity as familiarity
from swish.features import flow as flow
from swish.features import fouls as fouls
from swish.features import game_context as game_context
from swish.features import game_state as game_state
from swish.features import game_type as game_type
from swish.features import handling as handling
from swish.features import late_game as late_game
from swish.features import lineup_pace as lineup_pace
from swish.features import lineups as lineups
from swish.features import matchups as matchups
from swish.features import minutes as minutes
from swish.features import offense as offense
from swish.features import other_fouls as other_fouls
from swish.features import penalty as penalty
from swish.features import player_profile as player_profile
from swish.features import queries
from swish.features import referees as referees
from swish.features import rotations as rotations
from swish.features import shares as shares
from swish.features import sizes as sizes
from swish.features import swings as swings
from swish.features import team_strength as team_strength
from swish.features import tendencies as tendencies
from swish.features.define import Definition, defined
from swish.features.errors import FeatureError
from swish.features.known import VIEWS

DROPPED = "dropped"
_FILE = "config/features.toml"


@dataclass(frozen=True)
class Declared:
    """One feature that is built: its entry in the registry and its code."""

    feature_id: str
    settings: FeatureSettings
    definition: Definition


@dataclass(frozen=True)
class Registry:
    """The registry held against the code: the features that are built, in the order they are built."""

    feature_set_id: str
    description: str
    features: tuple[Declared, ...]

    def at_stage(self, stage: int) -> tuple[Declared, ...]:
        """The features a context for one stage holds: those that enter at it or before."""
        return tuple(declared for declared in self.features if declared.settings.stage <= stage)


def _by_catalog(feature_id: str) -> tuple[str, int]:
    return (feature_id[0], int(feature_id[1:]))


def _in_order(features: dict[str, Declared]) -> tuple[Declared, ...]:
    """The features with each after the ones it needs, and otherwise in the catalog's order."""
    ordered: list[Declared] = []
    placed: set[str] = set()
    waiting = sorted(features, key=_by_catalog)
    while waiting:
        ready = [name for name in waiting if set(features[name].definition.needs) <= placed]
        if not ready:
            raise FeatureError(
                f"{_FILE}: these features need each other in a circle, so none can be built first: "
                f"{', '.join(waiting)}."
            )
        ordered.append(features[ready[0]])
        placed.add(ready[0])
        waiting.remove(ready[0])
    return tuple(ordered)


def feature_set_id(settings: FeaturesSettings) -> str:
    """The ID of the feature set a registry makes: fs_ and 12 characters of a hash.

    The hash takes in each built feature's ID, stage, version, half-life, k and tuned numbers. It
    leaves out the words: names, definitions, purposes, windows, priors, sources and models, and
    whether a feature is a candidate or kept. A feature's code isn't in it either, which is why its
    version is raised whenever the code changes what it gives.
    """
    what: dict[str, Any] = {
        feature_id: [entry.stage, entry.version, entry.half_life_games, entry.k, sorted(entry.tuned.items())]
        for feature_id, entry in settings.features.items()
        if entry.status != DROPPED
    }
    text = json.dumps(what, sort_keys=True, separators=(",", ":"))
    return "fs_" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def read_registry(settings: FeaturesSettings) -> Registry:
    """Hold the registry against the code. Raises FeatureError listing every difference."""
    code = defined()
    problems: list[str] = []
    built: dict[str, Declared] = {}
    for feature_id, entry in settings.features.items():
        if entry.status == DROPPED:
            continue
        definition = code.get(feature_id)
        if definition is None:
            problems.append(f"{feature_id} is declared, and swish.features has no code for it.")
            continue
        built[feature_id] = Declared(feature_id, entry, definition)
        problems.extend(
            f"{feature_id} lists the source {source}, which the reader doesn't have."
            for source in entry.sources
            if source not in VIEWS
        )
        asked_for, given = set(definition.tuned), set(entry.tuned)
        problems.extend(
            f"{feature_id}: its code asks for the tuned number {name}, which its entry lacks."
            for name in sorted(asked_for - given)
        )
        problems.extend(
            f"{feature_id}: its entry has the tuned number {name}, which its code never asks for."
            for name in sorted(given - asked_for)
        )
    problems.extend(
        f"{feature_id} has code in swish.features and no entry."
        for feature_id in sorted(set(code) - set(settings.features), key=_by_catalog)
    )
    for feature_id, declared in built.items():
        for needed in declared.definition.needs:
            other = settings.features.get(needed)
            if other is None or other.status == DROPPED:
                problems.append(f"{feature_id} needs {needed}, which isn't declared or was dropped.")
            elif other.stage > declared.settings.stage:
                problems.append(
                    f"{feature_id} enters at stage {declared.settings.stage} and needs {needed}, which "
                    f"enters only at stage {other.stage}."
                )
    if problems:
        raise FeatureError("\n".join(f"{_FILE}: {problem}" for problem in problems))
    return Registry(feature_set_id(settings), settings.description, _in_order(built))


def record_feature_set(
    db: duckdb.DuckDBPyConnection, paths: Paths, registry: Registry, commit: str | None, now: datetime
) -> None:
    """Write the feature set's row in model.feature_sets, unless it is there already."""
    folder = paths.feature_set_folder(registry.feature_set_id).relative_to(paths.data).as_posix()
    db.execute(
        queries.RECORD_FEATURE_SET, [registry.feature_set_id, commit, registry.description, folder, now]
    )
