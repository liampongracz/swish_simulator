"""What can be entered, and what the user is warned of. Nothing here reads a database or a clock.

The design is in the UI and overrides tab, under "Override rules".

- **Before the tip.** An override for one game is refused once the game has tipped or isn't on the
  schedule as coming.
- **An end.** One for a game ends at its tip. One with no game of its own ends at the date given, at
  most 30 days away.
- **Limits.** A chance of playing is from 0 to 1, minutes are above 0 and at most 48, a starter
  override is 1 or 0, and a note has words. Every entry has a reason and one of the four sources.
- **One subject.** An override is for one player. Only a note may be for a team instead.
- **Warnings** never stop an entry: it took an older one's place, another one outranks it, a target
  is above the same player's cap, a team's targets add up to more minutes than a game holds, or more
  than five of a team are said to start.
"""

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from swish.overrides.errors import OverrideError
from swish.overrides.types import (
    AVAILABILITY,
    ENABLED_TYPES,
    KNOWN_TYPES,
    MAX_DATED_DAYS,
    MAX_MINUTES,
    MINUTES_CAP,
    MINUTES_TARGET,
    NOTE,
    OFF_THE_BENCH,
    STARTER,
    STARTS,
    VALID_SOURCES,
    ActiveOverride,
    CoveredGame,
    Override,
    OverrideInput,
    OverrideWarning,
)

__all__ = [
    "OUT",
    "PLAYS",
    "SCHEDULED",
    "TEAM_MINUTES",
    "TEAM_STARTERS",
    "GameState",
    "check_entry",
    "check_game",
    "check_withdrawal",
    "end_of",
    "is_caught_up",
    "looked_at",
    "warnings_before",
    "warnings_of",
]

SCHEDULED = "scheduled"
# The players a team starts, and the minutes it has to give in regulation, five players at a time.
TEAM_STARTERS = 5
TEAM_MINUTES = TEAM_STARTERS * MAX_MINUTES
# What the injury report says of a player that settles whether he plays, and the chance that says it.
OUT, PLAYS = "out", "available"
_SETTLED = {OUT: 0.0, PLAYS: 1.0}


@dataclass(frozen=True)
class GameState:
    """What the rules need to know of the game an entry names."""

    game_id: str
    status: str
    tip_at: datetime | None
    home_team_id: int
    away_team_id: int


def _number(entry: OverrideInput, what: str) -> float:
    value = entry.value
    if value is None or isinstance(value, bool) or not math.isfinite(value):
        raise OverrideError(f"An override of this type needs {what}.")
    return float(value)


def _check_value(entry: OverrideInput) -> None:
    if entry.override_type == NOTE:
        if not (entry.value_text or "").strip():
            raise OverrideError("A note needs some words.")
        if entry.value is not None:
            raise OverrideError("A note has words and no number.")
        return
    if entry.override_type == AVAILABILITY:
        chance = _number(entry, "a chance of playing")
        if not 0 <= chance <= 1:
            raise OverrideError(f"A chance of playing is from 0 to 1, and {chance:g} isn't.")
        return
    if entry.override_type == STARTER:
        said = _number(entry, "whether the player starts")
        if said not in (STARTS, OFF_THE_BENCH):
            raise OverrideError(
                f"A starter override is {STARTS:g} for starts or {OFF_THE_BENCH:g} for off the bench, and "
                f"{said:g} is neither."
            )
        return
    minutes = _number(entry, "a number of minutes")
    if not 0 < minutes <= MAX_MINUTES:
        raise OverrideError(
            f"A minutes cap or target is above 0 and at most {MAX_MINUTES:g}, and {minutes:g} isn't. For a "
            "player who won't play, enter a chance of playing of 0."
        )


def check_entry(entry: OverrideInput) -> None:
    """Raises OverrideError for an entry that can't be saved whatever the schedule says."""
    if entry.override_type not in KNOWN_TYPES:
        raise OverrideError(f"There is no override type {entry.override_type!r}.")
    if entry.override_type not in ENABLED_TYPES:
        raise OverrideError(
            f"The {entry.override_type.replace('_', ' ')} override isn't read by the model yet, so saving "
            "one would do nothing."
        )
    if not entry.reason.strip():
        raise OverrideError("An override needs a reason.")
    if entry.source not in VALID_SOURCES:
        raise OverrideError(f"The source is one of {', '.join(VALID_SOURCES)}, and {entry.source!r} isn't.")
    if entry.player_id is None and entry.team_id is None:
        raise OverrideError("An override is for a player, or for a team if it is a note.")
    if entry.player_id is not None and entry.team_id is not None:
        raise OverrideError("An override is for a player or for a team, and not for both.")
    if entry.player_id is None and entry.override_type != NOTE:
        raise OverrideError("Only a note can be for a whole team. This one needs a player.")
    _check_value(entry)


def check_game(game: GameState, now: datetime) -> datetime:
    """Raises OverrideError for a game nothing more can be entered for. Gives the game's tip."""
    if game.status != SCHEDULED:
        raise OverrideError(
            f"Game {game.game_id} is {game.status.replace('_', ' ')}, so nothing can be entered for it."
        )
    if game.tip_at is None:
        raise OverrideError(
            f"Game {game.game_id} has no tip time yet, so an override for it has no end. Enter one until "
            "a date instead."
        )
    if now >= game.tip_at:
        raise OverrideError(f"Game {game.game_id} has tipped. An override counts only if entered before.")
    return game.tip_at


def end_of(entry: OverrideInput, tip_at: datetime | None, now: datetime) -> datetime:
    """When an entry stops applying: the tip of the game it names, or the date it gives."""
    if entry.game_id is not None:
        if tip_at is None:
            raise OverrideError(f"Game {entry.game_id} has no tip time yet.")
        if entry.expires_at is not None and entry.expires_at != tip_at:
            raise OverrideError("An override for one game ends at its tip, and takes no other end.")
        return tip_at
    if entry.expires_at is None:
        raise OverrideError("An override with no game of its own needs a date it ends at.")
    if entry.expires_at.tzinfo is None:
        raise OverrideError("The date an override ends at needs a time zone.")
    if entry.expires_at <= now:
        raise OverrideError("The date an override ends at is still to come.")
    if entry.expires_at > now + timedelta(days=MAX_DATED_DAYS):
        raise OverrideError(f"An override lasts at most {MAX_DATED_DAYS} days.")
    return entry.expires_at


def check_withdrawal(override: Override, now: datetime) -> None:
    """Raises OverrideError for an override there is nothing left to withdraw of."""
    if override.is_draft:
        raise OverrideError(f"Override {override.override_id} is a draft, which was never in force.")
    if not override.is_active or override.withdrawn_at is not None:
        raise OverrideError(f"Override {override.override_id} has been withdrawn already.")
    if override.expires_at <= now:
        raise OverrideError(f"Override {override.override_id} has ended already.")


def is_caught_up(override: Override, reported: str | None) -> bool:
    """Whether the injury report now says what an override says: that the player is out, for a
    chance of 0, or that he plays, for a chance of 1. The report gives no chance in between, so an
    override that does is never caught up."""
    return (
        override.override_type == AVAILABILITY
        and reported in _SETTLED
        and override.value == _SETTLED[reported]
    )


def _words(override: Override | ActiveOverride) -> str:
    kind = override.override_type.replace("_", " ")
    if override.override_type == NOTE:
        return kind
    if override.override_type == STARTER:
        return f"starter override ({'starts' if override.value == STARTS else 'off the bench'})"
    return f"{kind} of {override.value:g}"


def looked_at(games: Sequence[CoveredGame], now: datetime, news_days: int) -> list[CoveredGame]:
    """The games an entry's warnings are of, among those it covers, soonest first: the ones a run is asked
    for, or the next one where none is so near."""
    return [game for game in games if game.tip_at <= now + timedelta(days=news_days)] or list(games[:1])


def warnings_of(
    saved: Override,
    replaced: Sequence[Override],
    standing: Mapping[CoveredGame, Sequence[ActiveOverride]],
) -> tuple[OverrideWarning, ...]:
    """What the user should know of an entry that was just saved. ``standing`` has the overrides that
    now apply to each of the coming games looked at, soonest first. Each kind is said once, of the
    first game it is true of."""
    found: dict[str, str] = {}
    if replaced:
        older = replaced[-1]
        found["replaced"] = f"It takes the place of the {_words(older)} entered before, which is withdrawn."
    for game, rows in standing.items():
        mine = next((row for row in rows if row.override_id == saved.override_id), None)
        if mine is None:
            above = next(
                (
                    row
                    for row in rows
                    if row.override_type == saved.override_type
                    and row.player_id == saved.player_id
                    and (saved.player_id is not None or row.team_id == saved.team_id)
                ),
                None,
            )
            if above is not None:
                found.setdefault(
                    "outranked",
                    f"The {_words(above)} entered for {game.matchup} alone outranks it, so it doesn't "
                    "apply to that game.",
                )
            continue
        if saved.override_type == STARTER and saved.value == STARTS:
            starting = sum(
                row.override_type == STARTER and row.value == STARTS and row.team_id == mine.team_id
                for row in rows
            )
            if starting > TEAM_STARTERS:
                found.setdefault(
                    "team_starters",
                    f"{starting} of the team's players are said to start in {game.matchup}, and "
                    f"{TEAM_STARTERS} do. The ones who have started most take the places.",
                )
        if saved.override_type not in (MINUTES_CAP, MINUTES_TARGET):
            continue
        both = {row.override_type: row.value for row in rows if row.player_id == saved.player_id}
        cap, target = both.get(MINUTES_CAP), both.get(MINUTES_TARGET)
        if cap is not None and target is not None and target > cap:
            found.setdefault(
                "target_over_cap",
                f"The minutes target of {target:g} is above the same player's cap of {cap:g} in "
                f"{game.matchup}.",
            )
        if saved.override_type == MINUTES_TARGET:
            total = sum(
                row.value or 0.0
                for row in rows
                if row.override_type == MINUTES_TARGET and row.team_id == mine.team_id
            )
            if total > TEAM_MINUTES:
                found.setdefault(
                    "team_minutes",
                    f"The team's minutes targets add up to {total:g} in {game.matchup}, and a game holds "
                    f"{TEAM_MINUTES:g}.",
                )
    return tuple(OverrideWarning(kind, message) for kind, message in found.items())


def warnings_before(
    entry: OverrideInput,
    team_id: int,
    expires_at: datetime,
    now: datetime,
    in_force: Iterable[Override],
    standing: Mapping[CoveredGame, Sequence[ActiveOverride]],
) -> tuple[OverrideWarning, ...]:
    """What ``warnings_of`` would say of an entry if it were saved now, for a form to show while it is being
    filled in. ``team_id`` is its player's team or its own. ``in_force`` has the saved overrides, and
    ``standing`` those that apply now to each game it would cover (``looked_at``)."""
    as_saved = Override(
        override_id=0,
        game_id=entry.game_id,
        team_id=entry.team_id,
        player_id=entry.player_id,
        override_type=entry.override_type,
        value=entry.value,
        value_text=entry.value_text,
        reason=entry.reason,
        entered_at=now,
        expires_at=expires_at,
        is_active=True,
        withdrawn_at=None,
        source=entry.source,
        is_draft=False,
    )
    subject = (entry.player_id, entry.team_id, entry.game_id, entry.override_type)
    replaced = [
        one for one in in_force if (one.player_id, one.team_id, one.game_id, one.override_type) == subject
    ]
    applying = ActiveOverride(
        0, entry.game_id, team_id, entry.player_id, entry.override_type, entry.value, entry.value_text,
        entry.reason, entry.source, now, expires_at, entry.override_type != NOTE, False,
    )  # fmt: skip
    after: dict[CoveredGame, list[ActiveOverride]] = {}
    for game, rows in standing.items():
        rivals = [
            row
            for row in rows
            if (row.override_type, row.player_id) == (entry.override_type, entry.player_id)
            and (entry.player_id is not None or row.team_id == team_id)
        ]
        # An entry for one game outranks one until a date, and otherwise the later one stands.
        if entry.game_id is None and any(row.game_id is not None for row in rivals):
            after[game] = list(rows)
        else:
            after[game] = [*(row for row in rows if row not in rivals), applying]
    return warnings_of(as_saved, replaced, after)
