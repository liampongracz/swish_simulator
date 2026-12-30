"""What an override is: one statement about one player, or a note on one team.

The design is in the UI and overrides tab, under "Override types" and "Override rules". What was
chosen is in docs/decisions/2026-12-21-overrides-and-the-ui.md.
"""

from dataclasses import dataclass
from datetime import datetime

from swish.db.run_queue import Request

__all__ = [
    "AVAILABILITY",
    "ENABLED_TYPES",
    "KNOWN_TYPES",
    "MAX_DATED_DAYS",
    "MAX_MINUTES",
    "MINUTES_CAP",
    "MINUTES_TARGET",
    "MODEL_TYPES",
    "NOTE",
    "OFF_THE_BENCH",
    "STARTER",
    "STARTS",
    "USAGE_SHIFT",
    "VALID_SOURCES",
    "ActiveOverride",
    "CoveredGame",
    "InForceOverride",
    "Override",
    "OverrideInput",
    "OverrideWarning",
    "SavedOverride",
    "WithdrawnOverride",
]

AVAILABILITY, MINUTES_CAP, MINUTES_TARGET = "availability", "minutes_cap", "minutes_target"
STARTER, USAGE_SHIFT, NOTE = "starter", "usage_shift", "note"

# Every type the codes have.
KNOWN_TYPES = (AVAILABILITY, MINUTES_CAP, MINUTES_TARGET, STARTER, USAGE_SHIFT, NOTE)
# The types that can be saved. No model reads a usage shift yet, so an entry of one would look in
# force and do nothing.
ENABLED_TYPES = (AVAILABILITY, MINUTES_CAP, MINUTES_TARGET, STARTER, NOTE)
# The types that change a run, and so ask for one when they are saved or withdrawn.
MODEL_TYPES = (AVAILABILITY, MINUTES_CAP, MINUTES_TARGET, STARTER)
# Where the information came from. The scores are reported by it.
VALID_SOURCES = ("news_report", "team", "own_read", "other")

# The longest an override with no game of its own can last.
MAX_DATED_DAYS = 30
# The most minutes a cap or a target can give: a game's regulation.
MAX_MINUTES = 48.0
# What a starter override says: that the player starts, or that he comes off the bench.
STARTS, OFF_THE_BENCH = 1.0, 0.0


@dataclass(frozen=True)
class OverrideInput:
    """What the form sends. It has no entry time, since the time is stamped when the row is saved
    and can't be typed.

    An override is for one player, or for one team if it is a note. With a ``game_id`` it is for
    that game and ends at its tip. Without one it covers every game until ``expires_at``. A draft is
    for a what-if run alone and is never in force.
    """

    override_type: str
    reason: str
    source: str
    player_id: int | None = None
    team_id: int | None = None
    game_id: str | None = None
    value: float | None = None
    value_text: str | None = None
    expires_at: datetime | None = None
    is_draft: bool = False


@dataclass(frozen=True)
class Override:
    """One row of model.overrides."""

    override_id: int
    game_id: str | None
    team_id: int | None
    player_id: int | None
    override_type: str
    value: float | None
    value_text: str | None
    reason: str
    entered_at: datetime
    expires_at: datetime
    is_active: bool
    withdrawn_at: datetime | None
    source: str
    is_draft: bool


@dataclass(frozen=True)
class ActiveOverride:
    """One row of ``api.overrides_asof``: an override that applies to a game at a cutoff. The team
    is the one the player is on at the cutoff."""

    override_id: int
    game_id: str | None
    team_id: int
    player_id: int | None
    override_type: str
    value: float | None
    value_text: str | None
    reason: str
    source: str
    entered_at: datetime
    expires_at: datetime
    affects_model: bool
    is_overtaken: bool


@dataclass(frozen=True)
class CoveredGame:
    """A game that hasn't tipped and that an override covers."""

    game_id: str
    tip_at: datetime
    home_team_id: int
    away_team_id: int
    matchup: str


@dataclass(frozen=True)
class OverrideWarning:
    """Something the user should know about an entry that was saved all the same. ``kind`` is
    ``replaced``, ``outranked``, ``target_over_cap``, ``team_minutes`` or ``team_starters``."""

    kind: str
    message: str

    @property
    def is_of_team(self) -> bool:
        """Whether it is about a team's entries taken together, and not about the one that was saved."""
        return self.kind in ("team_minutes", "team_starters")


@dataclass(frozen=True)
class InForceOverride:
    """A saved override that hasn't been withdrawn and hasn't ended, as the Overrides page lists it.

    ``games`` are the games it covers that haven't tipped, soonest first, and may be none, as where a
    player has no game before it ends. The two marks are of the first of them. ``is_applied`` is false
    where another entry for that game outranks it, ``is_overtaken`` true where the lineups file has
    changed what it says of the player since the entry, or for a starter override has the team's five
    confirmed since, and ``caught_up_by_report`` true where the injury report now says what the
    override says.
    """

    override: Override
    player_name: str | None
    team_id: int | None
    team: str | None
    games: tuple[CoveredGame, ...]
    is_applied: bool
    is_overtaken: bool
    caught_up_by_report: bool


@dataclass(frozen=True)
class SavedOverride:
    """What saving an entry did: the row, the rows it took the place of, the runs it asked for and
    what the user should know about it."""

    override: Override
    replaced: tuple[Override, ...]
    requests: tuple[Request, ...]
    warnings: tuple[OverrideWarning, ...]


@dataclass(frozen=True)
class WithdrawnOverride:
    """What withdrawing an override did: the row as it is now, and the runs it asked for."""

    override: Override
    requests: tuple[Request, ...]
