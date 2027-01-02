"""The reader of the NBA's second play-by-play, PlayByPlayV3 from stats.nba.com.

The live play-by-play is what the scorers typed during the game. This file is kept with the box score,
and it has what was changed after the game: a steal moved to another player, a rebound moved from a
player to his team, a three-point miss ruled a two, a shot and its rebound that were taken out. It
gives each action the number the live feed gives it, so the two can be laid side by side.

It has less in it than the live feed: no fouled player, no official, no tags, and one player a row. A
steal or a block is a second row under the number of the turnover or the shot, and the player who
assisted is only a name in the description. So is the player who blocked a heave. The reader puts each on
the action it belongs to.

Nothing here opens a file or the database.
"""

import json
import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Any

from swish.parsers.errors import ParserError
from swish.parsers.sources import events
from swish.parsers.sources.events import clock_seconds, code

SOURCE = "nba_stats"
PLAY_BY_PLAY = "playbyplayv3"
FILES = ((SOURCE, PLAY_BY_PLAY),)

# The file's word for each action type. A type it names otherwise is kept as a code of its words.
_TYPES = {
    "Made Shot": events.SHOT,
    "Missed Shot": events.SHOT,
    "Free Throw": events.FREE_THROW,
    "Heave": events.HEAVE,
    "Rebound": events.REBOUND,
    "Turnover": events.TURNOVER,
    "Foul": events.FOUL,
    "Substitution": events.SUBSTITUTION,
    "Timeout": events.TIMEOUT,
    "Jump Ball": events.JUMP_BALL,
    "Violation": events.VIOLATION,
    "Instant Replay": events.INSTANT_REPLAY,
    "Ejection": events.EJECTION,
    "period": events.PERIOD,
}
_MADE = "Made Shot"
# A missed shot or free throw starts its description this way.
_MISS = "MISS"
# The NBA's team IDs start here, far above any player's ID. The file writes a team's ID where a
# player's would be on an action credited to the team.
FIRST_TEAM_ID = 1610612737

_ASSIST = re.compile(r"\(([^()]+?) \d+ AST\)")
_STEAL = re.compile(r"\bSTEAL\b")
_BLOCK = re.compile(r"\bBLOCK\b")
_BLOCKED_BY = re.compile(r"^(.+?) BLOCK\b")
_FREE_THROW = re.compile(r"^Free Throw\s*")


@dataclass(frozen=True)
class StatsEvent:
    """One action as the second play-by-play has it."""

    action_number: int
    period: int
    clock_seconds: float
    team_id: int | None
    # None for an action credited to the team.
    player_id: int | None
    action_type: str
    # The file's own words for the kind of shot, turnover or foul, as a code.
    sub_type: str | None
    is_made: bool | None
    shot_value: int | None
    # The name of the player who assisted, as the description has it, and who that is where the file
    # says. Two teammates can share a name.
    assist_name: str | None
    assist_player_id: int | None
    steal_player_id: int | None
    block_player_id: int | None
    x_ft: float | None
    y_ft: float | None
    shot_distance_ft: float | None
    description: str | None

    @property
    def points(self) -> int:
        if not self.is_made:
            return 0
        return 1 if self.action_type == events.FREE_THROW else self.shot_value or 0


@dataclass(frozen=True)
class StatsLog:
    """The actions of one game, in the file's order."""

    game_id: str
    events: tuple[StatsEvent, ...]
    # Action types the reader doesn't know, as they arrived.
    unknown: tuple[str, ...] = ()

    @property
    def periods(self) -> int:
        return max((event.period for event in self.events), default=0)

    def points_by_team(self) -> dict[int, int]:
        """The points each team's made shots and free throws add up to."""
        found: dict[int, int] = {}
        for event in self.events:
            if event.points and event.team_id is not None:
                found[event.team_id] = found.get(event.team_id, 0) + event.points
        return found


def plain(name: str) -> str:
    """A name without its accents, as the descriptions write it: Dončić is Doncic."""
    return "".join(mark for mark in unicodedata.normalize("NFKD", name) if not unicodedata.combining(mark))


def _player(person_id: Any) -> int | None:
    number = int(person_id or 0)
    return number if 0 < number < FIRST_TEAM_ID else None


def _team(action: dict[str, Any]) -> int | None:
    team_id, person_id = int(action.get("teamId") or 0), int(action.get("personId") or 0)
    if team_id:
        return team_id
    return person_id if person_id >= FIRST_TEAM_ID else None


def _names(actions: list[dict[str, Any]]) -> dict[tuple[int, str], set[int]]:
    """Who each name on each team can be, from the rows that have a player's ID beside his name."""
    found: dict[tuple[int, str], set[int]] = {}
    for action in actions:
        player_id, team_id = _player(action.get("personId")), int(action.get("teamId") or 0)
        if player_id is None or not team_id:
            continue
        for name in (action.get("playerName"), action.get("playerNameI")):
            if name:
                found.setdefault((team_id, plain(str(name))), set()).add(player_id)
    return found


def _blocker(description: str, names: dict[tuple[int, str], set[int]]) -> int | None:
    """Who blocked a heave. Its row has neither his ID nor his team, so his name has to be one player's
    alone in the whole game."""
    found = _BLOCKED_BY.search(description)
    if found is None:
        return None
    name = plain(found.group(1))
    who = set().union(*(players for (_, other), players in names.items() if other == name))
    return next(iter(who)) if len(who) == 1 else None


def _event(action: dict[str, Any], names: dict[tuple[int, str], set[int]], unknown: set[str]) -> StatsEvent:
    words = str(action["actionType"])
    action_type = _TYPES.get(words) or code(words) or words
    if words not in _TYPES:
        unknown.add(words)
    description = str(action.get("description") or "")
    left = clock_seconds(action.get("clock"))
    if left is None:
        raise ValueError(f"action {action['actionNumber']} has the clock {action.get('clock')!r}")
    team_id = _team(action)
    is_shot = action_type == events.SHOT
    is_made: bool | None = None
    if is_shot:
        is_made = words == _MADE
    elif action_type == events.FREE_THROW:
        is_made = not description.startswith(_MISS)
    sub_words = str(action.get("subType") or "")
    if action_type == events.FREE_THROW:
        # "Free Throw 1 of 2" is 1_of_2, as the live feed has it.
        sub_words = _FREE_THROW.sub("", sub_words)
    assist = _ASSIST.search(description) if is_shot and is_made else None
    assist_name = assist.group(1) if assist else None
    who = names.get((team_id or 0, plain(assist_name)), set()) if assist_name else set()
    x, y, distance = action.get("xLegacy"), action.get("yLegacy"), action.get("shotDistance")
    value = action.get("shotValue")
    return StatsEvent(
        action_number=int(action["actionNumber"]),
        period=int(action["period"]),
        clock_seconds=left,
        team_id=team_id,
        player_id=_player(action.get("personId")),
        action_type=action_type,
        sub_type=code(sub_words),
        is_made=is_made,
        shot_value=int(value) if is_shot and value else None,
        assist_name=assist_name,
        assist_player_id=next(iter(who)) if len(who) == 1 else None,
        steal_player_id=None,
        block_player_id=None,
        x_ft=x / 10 if is_shot and isinstance(x, int | float) else None,
        y_ft=y / 10 if is_shot and isinstance(y, int | float) else None,
        shot_distance_ft=float(distance) if is_shot and isinstance(distance, int | float) else None,
        description=description or None,
    )


def read_stats_events(content: bytes) -> StatsLog:
    """Every action of a game, as the second play-by-play has it."""
    what = "second play-by-play"
    try:
        game = json.loads(content)["game"]
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ParserError(f"The {what} is not valid JSON.") from None
    except (KeyError, TypeError):
        raise ParserError(f'The {what} has no "game" part.') from None
    if not isinstance(game, dict) or not game.get("gameId"):
        raise ParserError(f"The {what} doesn't say which game it is for.")
    actions = game.get("actions")
    if not isinstance(actions, list) or not actions:
        raise ParserError(f"The {what} lists no actions.")
    unknown: set[str] = set()
    found: dict[int, StatsEvent] = {}
    try:
        names = _names(actions)
        for action in actions:
            number = int(action["actionNumber"])
            if action["actionType"]:
                if number in found:
                    raise ParserError(f"The {what} has action {number} more than once.")
                found[number] = _event(action, names, unknown)
                continue
            # A row with no type of its own is the steal or the block of the action above it.
            description, credited = str(action.get("description") or ""), _player(action.get("personId"))
            if number not in found:
                continue
            if credited is None and found[number].action_type == events.HEAVE:
                credited = _blocker(description, names)
            if credited is None:
                continue
            if _STEAL.search(description):
                found[number] = replace(found[number], steal_player_id=credited)
            elif _BLOCK.search(description):
                found[number] = replace(found[number], block_player_id=credited)
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ParserError(
            f"The {what} isn't laid out as expected: {type(error).__name__}: {error}."
        ) from None
    return StatsLog(str(game["gameId"]), tuple(found.values()), tuple(sorted(unknown)))
