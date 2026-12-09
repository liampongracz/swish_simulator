"""Trying a feature's numbers: the registry's entry for one feature changed in every way a grid
says, each change a registry of its own.

A half-life, a k and a feature's other tuned numbers are settings: chosen once on the development
seasons, then changed only by a commit to ``config/features.toml``. This makes the registries to
choose among. Walking the baseline under each, in one ``walk_each``, says which projects best. Nothing
here writes the registry: the choice is a person's, with the scores in front of them.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import product

from pydantic import ValidationError

from swish.backtest.errors import BacktestError
from swish.common import FeatureSettings, FeaturesSettings
from swish.features import Registry, read_registry

HALF_LIFE, K = "half_life_games", "k"
# A grid larger than this is more likely a mistake than a plan: each setting is a fit a week.
MOST_SETTINGS = 100


@dataclass(frozen=True)
class Setting:
    """One way of setting a feature's numbers: each number by its name, the registry it makes, and
    whether it is the one the registry file has now."""

    numbers: tuple[tuple[str, float | None], ...]
    registry: Registry
    is_registered: bool


def _now(entry: FeatureSettings, name: str) -> float | None:
    if name == HALF_LIFE:
        return entry.half_life_games
    return entry.k if name == K else entry.tuned[name]


def _changed(entry: FeatureSettings, numbers: Mapping[str, float | None]) -> FeatureSettings:
    fields = {name: value for name, value in numbers.items() if name in (HALF_LIFE, K)}
    tuned = {name: value for name, value in numbers.items() if name not in fields}
    return FeatureSettings.model_validate(entry.model_dump() | fields | {"tuned": entry.tuned | tuned})


def settings_to_try(
    features: FeaturesSettings, feature_id: str, grid: Mapping[str, Sequence[float | None]]
) -> list[Setting]:
    """Every combination of the grid's values for one feature, each as a registry, with the
    registry's own setting among them whether or not the grid has it.

    ``grid`` gives the values to try for ``half_life_games``, for ``k`` and for any of the feature's
    tuned numbers, by name. A half-life may be None, which is no decay. A number the grid leaves out
    stays as the registry has it.

    Raises BacktestError for a feature the registry doesn't build, a name that isn't one of its
    numbers, a value its entry refuses, an empty grid and one of more than 100 settings.
    """
    entry = features.features.get(feature_id)
    if entry is None or entry.status == "dropped":
        raise BacktestError(f"The registry builds no feature {feature_id}.")
    # A feature whose entry has no k isn't pulled by one, so trying values of it would change nothing.
    its_own = {HALF_LIFE} | ({K} if entry.k is not None else set()) | set(entry.tuned)
    unknown = sorted(set(grid) - its_own)
    if unknown:
        has = ", ".join([HALF_LIFE, *([K] if entry.k is not None else []), *sorted(entry.tuned)])
        raise BacktestError(f"{feature_id} has no number called {', '.join(unknown)}. It has {has}.")
    if not grid or any(not values for values in grid.values()):
        raise BacktestError(f"Give at least one value to try for a number of {feature_id}.")
    names = sorted(grid)
    registered = tuple((name, _now(entry, name)) for name in names)
    tried = {tuple(zip(names, values, strict=True)) for values in product(*(grid[name] for name in names))}
    ordered = sorted(
        tried | {registered}, key=lambda numbers: [(value is None, value or 0.0) for _, value in numbers]
    )
    if len(ordered) > MOST_SETTINGS:
        raise BacktestError(
            f"That is {len(ordered):,} settings of {feature_id}, and each is a walk of its own. Try at most "
            f"{MOST_SETTINGS} at a time."
        )
    found: list[Setting] = []
    for numbers in ordered:
        try:
            changed = _changed(entry, dict(numbers))
        except ValidationError as error:
            said = "; ".join(
                f"{'.'.join(map(str, problem['loc']))}: {problem['msg']}" for problem in error.errors()
            )
            raise BacktestError(f"{feature_id} can't be set that way. {said}") from None
        registry = read_registry(
            features.model_copy(update={"features": features.features | {feature_id: changed}})
        )
        found.append(Setting(numbers, registry, numbers == registered))
    return found
