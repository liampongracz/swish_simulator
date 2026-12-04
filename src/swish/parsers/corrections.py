"""The corrections kept by hand: step 4 of a game's nine.

``database/corrections.toml`` is a short list. Each line names a game, what to do there and why:

- ``reorder`` moves an action before or after another;
- ``set`` changes one field of an action;
- ``drop`` removes an action;
- ``add`` inserts an action;
- ``waive`` accepts one named difference in the box score test.

``read_corrections`` reads the file, and a ``Hand`` puts one game's lines on its actions:

1. ``reorder`` works on the live feed as it arrives, before its running score is checked, since that
   check reads the actions in order.
2. ``change`` makes the set, drop and add lines, after the NBA's own later fixes are on the actions,
   so those can't undo them.
3. ``waive`` is asked by each check that found a difference, and takes away the ones a line names.

A line must still fit the game. One that names an action by its number also gives the feed's words
for it, and is used only while the action reads so. A waiver is used only while the test finds
exactly the difference it names. A line that no longer fits is used for nothing and holds the game,
so a line the NBA has made needless gets removed and never patches the wrong thing.

Nothing here opens a file or the database.
"""

import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from swish.parsers import event_fixes
from swish.parsers.errors import ParserError
from swish.parsers.sources import events
from swish.parsers.sources.events import Event, EventLog

# Where a logged change is from, beside the second play-by-play's own name.
FROM = "corrections"

REORDER = "reorder"
SET = "set"
DROP = "drop"
ADD = "add"
WAIVE = "waive"
KINDS = (REORDER, SET, DROP, ADD, WAIVE)

# The checks a line can waive a difference in, and what names the difference.
ON_FLOOR = "on_floor"
ALTERNATION = "alternation"
EVENT_COUNTS = "event_counts"
TEAM_REBOUNDS = "team_rebounds"
TEAM_TURNOVERS = "team_turnovers"
_AT_AN_ACTION = (ON_FLOOR, ALTERNATION)
_OF_A_TEAM = (TEAM_REBOUNDS, TEAM_TURNOVERS)
WAIVED_CHECKS = (*_AT_AN_ACTION, EVENT_COUNTS, *_OF_A_TEAM)

# The fields of an action a line can set or give to a new action, and what each holds.
_PLAYERS = ("player_id", "assist_player_id", "block_player_id", "steal_player_id", "foul_drawn_player_id")
_FIELDS: dict[str, type] = {
    "action_type": str,
    "sub_type": str,
    "team_id": int,
    **dict.fromkeys(_PLAYERS, int),
    "shot_value": int,
    "is_made": bool,
    "qualifiers": list,
}

_ALWAYS = {"game": str, "kind": str, "why": str}
_NAMED = {"action": int, "says": str}
_KEYS: dict[str, tuple[dict[str, type], dict[str, type]]] = {
    # For each kind: the keys a line must have, and the ones it may have.
    REORDER: (_NAMED, {"before": int, "after": int}),
    SET: (_NAMED | {"field": str, "to": object}, {}),
    DROP: (_NAMED, {}),
    ADD: ({"action": int, "new": dict}, {"before": int, "after": int}),
    WAIVE: (
        {"check": str},
        {"action": int, "player": int, "team": int, "count": str, "box": int, "actions": int},
    ),
}
_WAIVE_KEYS = {
    **dict.fromkeys(_AT_AN_ACTION, ("action",)),
    EVENT_COUNTS: ("player", "count", "box", "actions"),
    **dict.fromkeys(_OF_A_TEAM, ("team", "box", "actions")),
}

GAME_ID_LENGTH = 10

# What names one difference a check found, and the two numbers that differ where it has them.
Subject = tuple[Any, ...]
Numbers = tuple[int, int] | None


@dataclass(frozen=True)
class Correction:
    """One line of the corrections file."""

    game_id: str
    kind: str
    why: str
    # The line as it is written, without the game.
    said: Mapping[str, Any]

    def __getitem__(self, key: str) -> Any:
        return self.said.get(key)

    @property
    def name(self) -> str:
        """The line in a few words, for a message."""
        if self.kind == WAIVE:
            keys = _WAIVE_KEYS[self["check"]]
            what = ", ".join(f"{key} {self[key]}" for key in keys if key not in ("box", "actions"))
            return f"the waive line for {self['check']}, {what}"
        return f"the {self.kind} line for action {self['action']}"

    def as_json(self) -> dict[str, Any]:
        return {"kind": self.kind, **self.said, "why": self.why}


@dataclass(frozen=True)
class Corrections:
    """Every line of the file, by game and in the file's order."""

    by_game: Mapping[str, tuple[Correction, ...]] = field(default_factory=dict)

    def of(self, game_id: str) -> tuple[Correction, ...]:
        return self.by_game.get(game_id, ())

    def __len__(self) -> int:
        return sum(len(lines) for lines in self.by_game.values())


def _is(value: Any, kind: type) -> bool:
    if kind is object:
        return True
    if kind is int:
        # A bool is no number here.
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, kind)


def _field_problem(name: str, value: Any) -> str | None:
    """Why an action's field can't take a value, or None when it can."""
    if name not in _FIELDS:
        return f'"{name}" is not a field a line can set. They are: {", ".join(_FIELDS)}'
    if not _is(value, _FIELDS[name]):
        return f'"{name}" takes {_WORDS[_FIELDS[name]]}'
    if name == "action_type" and value not in events.ACTION_TYPES:
        return f'"{value}" is not a type of action'
    if name == "qualifiers" and not all(isinstance(word, str) for word in value):
        return '"qualifiers" takes a list of words'
    return None


def _new_action_problem(new: Mapping[str, Any]) -> str | None:
    """Why a line's new action can't be made, or None when it can."""
    if "action_type" not in new:
        return 'the new action has no "action_type"'
    for name, value in new.items():
        if name == "description":
            if not isinstance(value, str):
                return '"description" takes text'
        elif problem := _field_problem(name, value):
            return problem
    return None


_WORDS = {int: "a whole number", str: "text", bool: "true or false", list: "a list", dict: "a table"}


def _line(number: int, written: Any) -> Correction:
    where = f"Line {number} of the corrections file"
    if not isinstance(written, dict):
        raise ParserError(f"{where} is not a table.")
    for key, kind in _ALWAYS.items():
        if not _is(written.get(key), kind) or not written[key]:
            raise ParserError(f'{where} has no "{key}".')
    game_id, kind = written["game"], written["kind"]
    if len(game_id) != GAME_ID_LENGTH or not game_id.isdigit():
        raise ParserError(f'{where} names game "{game_id}", which is not a game ID.')
    if kind not in KINDS:
        raise ParserError(f'{where} is of kind "{kind}". The kinds are: {", ".join(KINDS)}.')
    needed, allowed = _KEYS[kind]
    said = {key: value for key, value in written.items() if key not in _ALWAYS}
    for key, value in said.items():
        if key not in needed and key not in allowed:
            raise ParserError(f'{where}, a {kind} line, has "{key}", which a {kind} line doesn\'t take.')
        wanted = (needed | allowed)[key]
        if not _is(value, wanted):
            raise ParserError(f'{where}: "{key}" takes {_WORDS[wanted]}.')
    missing = [key for key in needed if key not in said]
    if missing:
        raise ParserError(f'{where}, a {kind} line, has no "{missing[0]}".')
    if kind in (REORDER, ADD) and ("before" in said) == ("after" in said):
        raise ParserError(f'{where}, a {kind} line, needs one of "before" and "after".')
    problem = None
    if kind == SET:
        problem = _field_problem(said["field"], said["to"])
    elif kind == ADD:
        problem = _new_action_problem(said["new"])
    elif kind == WAIVE:
        check = said["check"]
        if check not in WAIVED_CHECKS:
            problem = f'"{check}" is not a check a line can waive. They are: {", ".join(WAIVED_CHECKS)}'
        elif set(said) - {"check"} != set(_WAIVE_KEYS[check]):
            problem = f"a waiver for {check} takes {', '.join(_WAIVE_KEYS[check])}"
    if problem:
        raise ParserError(f"{where}: {problem}.")
    return Correction(game_id, kind, written["why"], said)


def read_corrections(content: bytes) -> Corrections:
    """The lines of the corrections file. Raises ParserError for a line that isn't written right, so
    a slip in the file stops the load and patches nothing."""
    try:
        whole = tomllib.loads(content.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ParserError(f"The corrections file can't be read: {error}.") from None
    written = whole.pop("correction", [])
    if whole or not isinstance(written, list):
        raise ParserError("The corrections file holds [[correction]] lines and nothing else.")
    by_game: dict[str, list[Correction]] = {}
    for number, one in enumerate(written, start=1):
        line = _line(number, one)
        lines = by_game.setdefault(line.game_id, [])
        if any(other.kind == line.kind and other.said == line.said for other in lines):
            raise ParserError(f"Line {number} of the corrections file is there twice.")
        lines.append(line)
    return Corrections({game_id: tuple(lines) for game_id, lines in by_game.items()})


def _subject(line: Correction) -> tuple[Subject, Numbers]:
    """The difference a waiver names."""
    check = line["check"]
    if check in _AT_AN_ACTION:
        return (line["action"],), None
    numbers = (line["box"], line["actions"])
    if check == EVENT_COUNTS:
        return (line["player"], line["count"]), numbers
    return (line["team"],), numbers


def _between(before: Event | None, after: Event | None, action_number: int) -> int | None:
    """An order number that puts an action between two others, as the feed's order sorts them, or None
    when the feed's numbers leave no room."""
    low = (before.order_number, before.action_number) if before is not None else (0, 0)
    if after is None:
        return low[0] + 1
    high = (after.order_number, after.action_number)
    middle = (low[0] + high[0]) // 2
    for order_number in (middle, low[0], high[0]):
        if low < (order_number, action_number) < high:
            return order_number
    return None


class Hand:
    """One game's lines, as they are put on its actions and asked by its checks."""

    def __init__(self, lines: Sequence[Correction] = ()) -> None:
        self.lines = tuple(lines)
        # What each line did, for the lines that were used, and why each of the others wasn't.
        self._did: dict[int, dict[str, Any]] = {}
        self._problems: dict[int, str] = {}
        # Whether every step that can use a line has run.
        self.finished = False

    def __bool__(self) -> bool:
        return bool(self.lines)

    # --- the actions

    def _find(self, actions: list[Event], line: Correction) -> int | str:
        """Where the action a line names is, or why the line no longer fits."""
        number = line["action"]
        place = _place(actions, number)
        if place is None:
            return f"action {number} is not in the play-by-play"
        reads = actions[place].description or ""
        if reads != line["says"]:
            return f'action {number} now reads "{reads}"'
        return place

    def _put(self, actions: list[Event], line: Correction, event: Event) -> Event | str:
        """Put an action before or after the one a line names, with an order number that keeps it
        there. Gives back the action as it was put in, or why it couldn't be."""
        other = line["before"] if line["before"] is not None else line["after"]
        place = _place(actions, other)
        if place is None:
            return f"action {other}, which it is placed by, is not in the play-by-play"
        at = place if line["before"] is not None else place + 1
        before = actions[at - 1] if at else None
        after = actions[at] if at < len(actions) else None
        order_number = _between(before, after, event.action_number)
        if order_number is None:
            return f"the feed's order numbers leave no room beside action {other}"
        placed = replace(event, order_number=order_number)
        actions.insert(at, placed)
        return placed

    def reorder(self, log: EventLog) -> EventLog:
        """The live feed's actions with the reorder lines made."""
        actions = list(log.events)
        for index, line in enumerate(self.lines):
            if line.kind != REORDER:
                continue
            place = self._find(actions, line)
            if isinstance(place, str):
                self._problems[index] = place
                continue
            moved = actions.pop(place)
            placed = self._put(actions, line, moved)
            if isinstance(placed, str):
                actions.insert(place, moved)
                self._problems[index] = placed
                continue
            self._did[index] = {"was": moved.order_number, "now": placed.order_number}
        if not any(line.kind == REORDER for line in self.lines):
            return log
        actions.sort(key=lambda event: (event.order_number, event.action_number))
        return replace(log, events=tuple(actions))

    def change(self, log: EventLog, home_team_id: int, away_team_id: int) -> EventLog:
        """The actions with the set, drop and add lines made, and the score after each action counted
        again."""
        actions = list(log.events)
        changed = False
        for index, line in enumerate(self.lines):
            if line.kind not in (SET, DROP, ADD):
                continue
            did = self._change(actions, line)
            if isinstance(did, str):
                self._problems[index] = did
            else:
                self._did[index] = did
                changed = True
        if not changed:
            return log
        actions.sort(key=lambda event: (event.order_number, event.action_number))
        return replace(log, events=tuple(event_fixes.rescored(actions, home_team_id, away_team_id)))

    def _change(self, actions: list[Event], line: Correction) -> dict[str, Any] | str:
        if line.kind == ADD:
            number = line["action"]
            if _place(actions, number) is not None:
                return f"action {number} is already in the play-by-play"
            other = line["before"] if line["before"] is not None else line["after"]
            beside = _place(actions, other)
            if beside is None:
                return f"action {other}, which it is placed by, is not in the play-by-play"
            placed = self._put(actions, line, _new(number, line["new"], actions[beside]))
            return placed if isinstance(placed, str) else {"was": None, "now": placed.description}
        place = self._find(actions, line)
        if isinstance(place, str):
            return place
        event = actions[place]
        if line.kind == DROP:
            del actions[place]
            return {"was": event.description, "now": None}
        name, value = line["field"], line["to"]
        was = getattr(event, name)
        change: dict[str, Any] = {name: tuple(value) if name == "qualifiers" else value}
        actions[place] = replace(event, **change)
        return {"was": list(was) if name == "qualifiers" else was, "now": value}

    # --- the checks

    def waive(self, check: str, found: Mapping[Subject, Numbers]) -> set[Subject]:
        """The differences a check found that a line accepts: the ones a waiver names, with the same
        two numbers."""
        waived: set[Subject] = set()
        for index, line in enumerate(self.lines):
            if line.kind != WAIVE or line["check"] != check:
                continue
            subject, numbers = _subject(line)
            if subject in found and found[subject] == numbers:
                waived.add(subject)
                self._did[index] = {"was": None, "now": None}
        return waived

    def waive_actions(self, check: str, numbers: Iterable[int]) -> list[int]:
        """The actions a check names that no line accepts."""
        found = list(numbers)
        waived = self.waive(check, {(number,): None for number in found})
        return [number for number in found if (number,) not in waived]

    # --- what became of the lines

    def unused(self) -> list[str]:
        """Why each line that wasn't used no longer fits the game. Call it once every step has run."""
        found = []
        for index, line in enumerate(self.lines):
            if index in self._problems:
                found.append(f"{line.name}: {self._problems[index]}")
            elif index not in self._did:
                found.append(f"{line.name}: the test no longer finds that difference")
        return found

    def log(self) -> list[dict[str, Any]]:
        """Every line as it is written in ops.game_loads: whether it was used, and what it changed."""
        entries = []
        for index, line in enumerate(self.lines):
            did = self._did.get(index)
            entry: dict[str, Any] = {"from": FROM, "action": line["action"], "fix": line.kind}
            entry |= {"used": did is not None}
            if did is not None and line.kind != WAIVE:
                entry |= did
            if did is None and self.finished:
                entry["problem"] = self._problems.get(index, "the test no longer finds that difference")
            entries.append(entry | {"line": line.as_json()})
        return entries

    @property
    def used(self) -> int:
        return len(self._did)


# A game with no lines in the file.
NO_LINES = Hand()


def _place(actions: list[Event], action_number: int) -> int | None:
    return next((place for place, event in enumerate(actions) if event.action_number == action_number), None)


def _new(action_number: int, new: Mapping[str, Any], beside: Event) -> Event:
    """A new action, at the moment of the action it is placed by."""
    said: dict[str, Any] = {
        name: tuple(value) if name == "qualifiers" else value for name, value in new.items()
    }
    return Event(
        action_number=action_number,
        order_number=beside.order_number,
        period=beside.period,
        clock_seconds=beside.clock_seconds,
        elapsed_seconds=beside.elapsed_seconds,
        wall_clock_at=beside.wall_clock_at,
        team_id=said.get("team_id"),
        action_type=said["action_type"],
        sub_type=said.get("sub_type"),
        qualifiers=said.get("qualifiers", ()),
        player_id=said.get("player_id"),
        assist_player_id=said.get("assist_player_id"),
        block_player_id=said.get("block_player_id"),
        steal_player_id=said.get("steal_player_id"),
        foul_drawn_player_id=said.get("foul_drawn_player_id"),
        official_id=None,
        x_ft=None,
        y_ft=None,
        area=None,
        shot_distance_ft=None,
        shot_value=said.get("shot_value"),
        is_made=said.get("is_made"),
        home_score=beside.home_score,
        away_score=beside.away_score,
        description=said.get("description"),
        extra={event_fixes.ADDED_FROM: FROM},
    )
