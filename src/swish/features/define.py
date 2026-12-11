"""How a feature's code is written down.

Each feature of the catalog is one function in its group's module, marked with ``feature``:

    @feature("G1")
    def rest(asked: Asked) -> Iterator[Value]:
        for team_id, days in asked.known.rows(queries.REST, [asked.game.game_id]):
            yield asked.value("rest_days", days, team_id=team_id)

The function is handed an ``Asked`` and gives the feature's values for one game. It reads history only
through ``asked.known``, takes its half-life, k and tuned numbers from ``asked.settings``, which is
the feature's entry in the registry, and never reads a clock or a file. The same game, cutoff and
registry then always give the same values.

What a feature fits across the league, and a model needs whole, it gives as a table and not as
values (``swish.features.tables``):

    yield asked.table(MinutesMisses(bands))
"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import SupportsFloat, SupportsIndex

from swish.common import FeatureSettings
from swish.features.context import Game, Value, make_value
from swish.features.errors import FeatureError
from swish.features.known import Known
from swish.features.tables import Given, Table, given


@dataclass(frozen=True)
class Asked:
    """What a feature's function is handed: the game, the cutoff, the reader and its own settings."""

    feature_id: str
    game: Game
    cutoff: datetime
    known: Known
    settings: FeatureSettings
    # The values of the features this one said it needs, by feature ID.
    built: Mapping[str, tuple[Value, ...]]
    # The tables those features gave, by feature ID.
    tables: Mapping[str, tuple[Given, ...]] = field(default_factory=dict)

    def tuned(self, name: str) -> float:
        """One of the feature's tuned numbers, from its entry in the registry."""
        if name not in self.settings.tuned:
            raise FeatureError(
                f"The code of {self.feature_id} asks for the tuned number {name}, which it didn't list "
                f'when it was marked. Write @feature("{self.feature_id}", tuned=("{name}",)), so the '
                "registry is checked for it before anything is built."
            )
        return self.settings.tuned[name]

    def value(
        self,
        name: str,
        number: SupportsFloat | None = None,
        *,
        team_id: SupportsIndex | None = None,
        player_id: SupportsIndex | None = None,
        text: str | None = None,
        sample: SupportsFloat | None = None,
    ) -> Value:
        """One value of this feature. Leave out the number and the text for a value that is missing.

        A number may be Python's or numpy's. One that isn't finite is refused here, where the
        feature's own code is still at hand.
        """
        return make_value(self.feature_id, name, team_id, player_id, number, text, sample)

    def table(self, table: Table) -> Given:
        """One table of this feature: what it fitted across the league, for the models to read whole.

        Raises FeatureError for what isn't a table or holds what a table can't.
        """
        return given(self.feature_id, table)

    def table_of[Kind: Table](self, feature_id: str, kind: type[Kind]) -> Kind | None:
        """One table of a feature this one said it needs, by its class. None if that feature gave
        no such table."""
        for one in self.tables.get(feature_id, ()):
            if type(one.table) is kind:
                return one.table
        return None


def tuning_of(settings: FeatureSettings) -> tuple[object, ...]:
    """Everything in a feature's entry that can change a value it gives: its version, half-life, k and
    tuned numbers. Two entries with the same tuning give the same values from the same rows."""
    return (settings.version, settings.half_life_games, settings.k, tuple(sorted(settings.tuned.items())))


Build = Callable[[Asked], Iterable[Value | Given]]


@dataclass(frozen=True)
class Definition:
    """One feature as the code has it: its function, the features it needs built first and the tuned
    numbers it asks the registry for."""

    feature_id: str
    build: Build
    needs: tuple[str, ...]
    tuned: tuple[str, ...]


_DEFINED: dict[str, Definition] = {}


def feature(
    feature_id: str, *, needs: tuple[str, ...] = (), tuned: tuple[str, ...] = ()
) -> Callable[[Build], Build]:
    """Mark a function as the code of one feature of the catalog.

    ``needs`` names the features whose values it reads from ``asked.built``, and ``tuned`` the numbers
    it asks ``asked.tuned`` for. Both are checked against the registry before anything is built.
    """

    def mark(build: Build) -> Build:
        if feature_id in _DEFINED:
            raise FeatureError(f"Two functions say they are the code of {feature_id}.")
        _DEFINED[feature_id] = Definition(feature_id, build, needs, tuned)
        return build

    return mark


def defined() -> dict[str, Definition]:
    """Every feature the code has, by its ID."""
    return dict(_DEFINED)
