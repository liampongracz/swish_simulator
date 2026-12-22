"""A game context: one game's features as they stood at one cutoff.

It is what the feature builder hands over. The models take their training rows from it, and the
simulator plays a game from it.

A context holds the game's own values, and with them the tables its features fitted across the
league as of the latest Monday (``swish.features.tables``). A table is the same for every game of
its week, so a saved context names it and doesn't hold it.
"""

import hashlib
import json
import math
from collections.abc import Callable, Hashable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from functools import cached_property
from itertools import pairwise
from numbers import Integral, Real
from typing import Any, SupportsFloat, SupportsIndex

from swish.features.errors import FeatureError
from swish.features.tables import Given, Table


@dataclass(frozen=True)
class Game:
    """The game a context is for, as the schedule has it. Nothing here is a result."""

    game_id: str
    season: int
    season_type: str
    game_date: date
    tip_at: datetime | None
    home_team_id: int
    away_team_id: int
    venue_id: int | None
    is_neutral_site: bool


@dataclass(frozen=True)
class Value:
    """One number or word a feature gives, about the game, one of its teams or one player.

    ``feature`` is the feature's ID in the catalog, such as G1, and ``name`` says which of its values
    this is, such as rest_days. A value about the whole game names no team and no player. A rate has
    its ``sample`` beside it: the effective number of opportunities behind the estimate. A value with
    neither a number nor a word is missing, and says so by being there: a feature never fills a gap
    with zero.
    """

    feature: str
    name: str
    team_id: int | None = None
    player_id: int | None = None
    number: float | None = None
    text: str | None = None
    sample: float | None = None

    @property
    def subject(self) -> tuple[str, str, int, int]:
        """What the value is of and about. No two values of a context share one."""
        return (self.feature, self.name, self.team_id or 0, self.player_id or 0)


def _finite(feature: str, name: str, number: object, what: str) -> float | None:
    """A value's number as a plain float. What a statement or numpy hands back is checked here, since
    a count can arrive as a whole number and a wrong column as anything at all."""
    if number is None:
        return None
    if isinstance(number, bool) or not isinstance(number, (int, float, Real)) or not math.isfinite(number):
        raise FeatureError(
            f"{feature} gave {number!r} as the {what} of {name}. A {what} is a finite number, or is left "
            "out when there is nothing to say."
        )
    # Minus zero prints differently from zero and means the same.
    return float(number) + 0.0


def _whole(feature: str, name: str, number: object, what: str) -> int | None:
    """A team's or a player's ID as a plain whole number."""
    if number is None:
        return None
    if isinstance(number, bool) or not isinstance(number, (int, Integral)):
        raise FeatureError(f"{feature} gave {number!r} as the {what} of {name}. An ID is whole.")
    return int(number)


def make_value(
    feature: str,
    name: str,
    team_id: SupportsIndex | None = None,
    player_id: SupportsIndex | None = None,
    number: SupportsFloat | None = None,
    text: str | None = None,
    sample: SupportsFloat | None = None,
) -> Value:
    """A value with plain numbers and words in it, whatever kind of number it was made from.

    Raises FeatureError for a number that isn't finite, an ID that isn't whole and a text that isn't
    text.
    """
    if text is not None and not isinstance(text, str):
        raise FeatureError(
            f"{feature} gave {text!r} as the text of {name}. A text is a word or a phrase. Write a time "
            "or a date out as text before giving it."
        )
    return Value(
        feature,
        name,
        _whole(feature, name, team_id, "team"),
        _whole(feature, name, player_id, "player"),
        _finite(feature, name, number, "number"),
        text,
        _finite(feature, name, sample, "sample"),
    )


def checked(values: Iterable[Value]) -> tuple[Value, ...]:
    """The values in the one order a context keeps them in, each with plain numbers and words.

    Raises FeatureError for what ``make_value`` refuses, and for two values of the same thing.
    """
    kept = sorted(
        (make_value(v.feature, v.name, v.team_id, v.player_id, v.number, v.text, v.sample) for v in values),
        key=lambda value: value.subject,
    )
    for one, other in pairwise(kept):
        if one.subject == other.subject:
            raise FeatureError(
                f"{one.feature} gave {one.name} twice for the same team and player "
                f"(team {one.team_id}, player {one.player_id})."
            )
    return tuple(kept)


# The values that say how old what was read is at the cutoff, by feature and name. They move with
# the clock alone and no model reads them, so they are no part of what a context gives a run.
CLOCK_VALUES = frozenset({("A1", "report_age_hours")})

# The features that hold what the user entered by hand: a chance of playing (A6), and a cap or a target
# on minutes (B12). No other feature may be built from them, so that a context with them left out is
# what the game's features say with no word of the user's in them.
OVERRIDE_FEATURES = frozenset({"A6", "B12"})


@dataclass(frozen=True)
class Context:
    """One game's features at one cutoff, from one feature set, for one stage: the game's own
    values, and the tables its features fitted across the league."""

    game: Game
    cutoff: datetime
    feature_set_id: str
    stage: int
    values: tuple[Value, ...]
    tables: tuple[Given, ...] = ()
    # What has been worked out from this context and is asked for again, by ``once``. It is no part
    # of the context: two contexts with the same values and tables are the same context.
    _worked_out: dict[Hashable, Any] = field(default_factory=dict, init=False, compare=False, repr=False)

    @cached_property
    def hash(self) -> str:
        """A name for exactly this context. Two contexts have the same one only if they are for the
        same game and cutoff and every value and every table in them is the same.

        A run records the hash of the context it read, and the saved context file is named by it.
        """
        return self._digest({"cutoff": self.cutoff.astimezone(UTC).isoformat()}, self.values)

    @cached_property
    def inputs_hash(self) -> str:
        """A name for what the context gives a run, whatever its cutoff. Two contexts of a game built
        at different moments have the same one only if every value and every table a run reads is
        the same in both: nothing the game depends on changed between them.

        The scheduler holds a game's new context against its last run's by this, and runs the game
        again only if it differs. ``hash`` can't say that, since it names the cutoff, and nor can the
        values of ``CLOCK_VALUES``, which move with the clock alone.
        """
        return self._digest({}, [v for v in self.values if (v.feature, v.name) not in CLOCK_VALUES])

    def _digest(self, more: dict[str, Any], values: Iterable[Value]) -> str:
        game = self.game
        whole = {
            "feature_set_id": self.feature_set_id,
            "stage": self.stage,
            **more,
            "game": [
                game.game_id,
                game.season,
                game.season_type,
                game.game_date.isoformat(),
                game.tip_at.astimezone(UTC).isoformat() if game.tip_at else None,
                game.home_team_id,
                game.away_team_id,
                game.venue_id,
                game.is_neutral_site,
            ],
            "values": [
                [v.feature, v.name, v.team_id, v.player_id, v.number, v.text, v.sample] for v in values
            ],
            "tables": [[given.feature, given.name, given.digest] for given in self.tables],
        }
        # json writes a float as the shortest text that reads back as the same float, so the same
        # numbers always give the same text.
        text = json.dumps(whole, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
        return hashlib.sha256(text.encode("ascii")).hexdigest()

    def without_overrides(self) -> "Context":
        """The same context with what the user entered by hand left out, for the shadow run a scored
        run is compared with. It is still of the same feature set, whose tables and kept fits it
        reads: a feature that gives nothing for a game is no change to the set."""
        return replace(
            self, values=tuple(value for value in self.values if value.feature not in OVERRIDE_FEATURES)
        )

    def of(self, feature: str) -> tuple[Value, ...]:
        """The values one feature gave."""
        return tuple(value for value in self.values if value.feature == feature)

    def number(
        self, feature: str, name: str, *, team_id: int | None = None, player_id: int | None = None
    ) -> float | None:
        """One value's number, or None if the context lacks the value or the value is missing."""
        subject = (feature, name, team_id or 0, player_id or 0)
        return next((value.number for value in self.values if value.subject == subject), None)

    def table[Kind: Table](self, feature: str, kind: type[Kind]) -> Kind | None:
        """One table a feature fitted across the league, by the feature and the table's class. None
        if the context has no such table, as where the registry has the fit switched off or the
        league has no game yet."""
        for given in self.tables:
            if given.feature == feature and type(given.table) is kind:
                return given.table
        return None

    def once[Worked](self, key: Hashable, work: Callable[[], Worked]) -> Worked:
        """What ``work`` gives, worked out the first time it is asked for under ``key`` and
        remembered with this context.

        It is for what several readers make of one context, such as a game's minutes, which the
        scores, the lines and the ranges all start from. The key names everything the work depends
        on besides the context, and the work must give something that is never changed afterwards.
        """
        if key not in self._worked_out:
            self._worked_out[key] = work()
        worked: Worked = self._worked_out[key]
        return worked
