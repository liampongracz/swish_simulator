"""The NBA's later fixes, put on the actions of the live play-by-play.

The live play-by-play is what the scorers typed during the game, and it is never changed afterward.
The box score is: a steal is moved to another player, a rebound goes from a player to his team, a
three-point miss is ruled a two, a tip and its rebound are taken out. The second play-by-play,
PlayByPlayV3, has those changes, under the action numbers the live feed uses.

``apply_fixes`` lays the two side by side and changes the live actions where the second file differs
on something a box score counts:

- who took a shot or a free throw, got a rebound, lost the ball or fouled, and for which team
- who stole the ball, blocked the shot or assisted
- whether a shot was a two or a three, and whether a shot or a free throw went in
- a heave the league later gave to the player who threw it becomes his missed shot, and the other way
- a shot, free throw, rebound or turnover the second file doesn't have is taken out
- one only the second file has is put in, after the action it follows there

Everything else stays as the live feed has it: the order, the times, the fouls and who drew them, the
officials, the substitutions and the tags. Every change is listed, so a game's load can log them.

Nothing here opens a file or the database.
"""

from collections.abc import Collection
from dataclasses import dataclass, replace
from typing import Any

from swish.parsers.sources import events, stats_events
from swish.parsers.sources.events import Event, EventLog, period_seconds, period_start_seconds
from swish.parsers.sources.stats_events import StatsEvent, StatsLog

# The kinds of fix.
PLAYER = "player"
TEAM = "team"
REBOUND_KIND = "rebound_kind"
STEAL = "steal"
BLOCK = "block"
ASSIST = "assist"
SHOT_VALUE = "shot_value"
MADE = "made"
DROPPED = "dropped"
ADDED = "added"
HEAVE = "heave"
KINDS = (PLAYER, TEAM, REBOUND_KIND, STEAL, BLOCK, ASSIST, SHOT_VALUE, MADE, DROPPED, ADDED, HEAVE)

# The actions a box score counts, which are put in and taken out. A foul is only moved to another
# player: the second file lists double fouls and technicals its own way.
COUNTED = frozenset({events.SHOT, events.FREE_THROW, events.REBOUND, events.TURNOVER})
_CREDITED = COUNTED | {events.FOUL}
# The live feed's four kinds of shot, and the word in the second file's that tells each.
_SHOT_KINDS = ("dunk", "layup", "hook")
JUMP_SHOT = "jump_shot"
_HEAVE_OR_SHOT = {events.HEAVE, events.SHOT}
# What is written on an action that came from the second file.
ADDED_FROM = "added_from"


@dataclass(frozen=True)
class Fix:
    """One change to the live feed's actions."""

    action_number: int
    kind: str
    was: Any = None
    now: Any = None

    def as_json(self) -> dict[str, Any]:
        return {"action": self.action_number, "fix": self.kind, "was": self.was, "now": self.now}


@dataclass(frozen=True)
class Fixed:
    """A game's actions with the later fixes on them, and the fixes."""

    log: EventLog
    fixes: tuple[Fix, ...]
    # Assists the second file gives only a name for that two teammates share. The live feed's player
    # is kept for them.
    unsure_assists: int = 0


class _Fixer:
    def __init__(self, log: EventLog, stats: StatsLog) -> None:
        self.log = log
        self.stats = stats
        self.theirs = {event.action_number: event for event in stats.events}
        self.fixes: list[Fix] = []
        self.unsure_assists = 0
        self.kept: list[Event] = []
        self.by_number: dict[int, Event] = {}
        # The feed's own steal or block row comes after its turnover or shot. When that credit moves,
        # the row is still to change: the player it has, and the player it gets or None to drop it.
        self.to_move: dict[str, tuple[int, int | None]] = {}

    def fix(self, number: int, kind: str, was: Any, now: Any) -> None:
        self.fixes.append(Fix(number, kind, was, now))

    def run(self, home_team_id: int, away_team_id: int) -> Fixed:
        for event in self.log.events:
            if event.action_type in (events.STEAL, events.BLOCK):
                self._own_row(event)
                continue
            theirs = self.theirs.get(event.action_number)
            if event.action_type in COUNTED and theirs is None:
                self.fix(event.action_number, DROPPED, event.description, None)
                self._credit_moves(events.STEAL, event.steal_player_id, None)
                self._credit_moves(events.BLOCK, event.block_player_id, None)
                continue
            if theirs is not None and {event.action_type, theirs.action_type} == _HEAVE_OR_SHOT:
                event = self._heave(event, theirs)
            if (
                theirs is not None
                and event.action_type in _CREDITED
                and theirs.action_type == event.action_type
            ):
                event = self._side_by_side(event, theirs)
            self._keep(event)
        self._add()
        if not self.fixes:
            return Fixed(self.log, (), self.unsure_assists)
        in_order = sorted(self.kept, key=lambda event: (event.order_number, event.action_number))
        counted = tuple(rescored(in_order, home_team_id, away_team_id))
        return Fixed(replace(self.log, events=counted), tuple(self.fixes), self.unsure_assists)

    def _keep(self, event: Event) -> None:
        self.kept.append(event)
        self.by_number[event.action_number] = event

    def _credit_moves(self, row: str, was: int | None, now: int | None) -> None:
        if was is not None:
            self.to_move[row] = (was, now)

    def _own_row(self, event: Event) -> None:
        was, now = self.to_move.get(event.action_type, (None, None))
        if was is None or was != event.player_id:
            self._keep(event)
            return
        del self.to_move[event.action_type]
        if now is not None:
            # The feed's words name the player it had, so they go.
            self._keep(replace(event, player_id=now, description=None))

    def _side_by_side(self, event: Event, theirs: StatsEvent) -> Event:
        number = event.action_number
        changes: dict[str, Any] = {}
        if event.action_type == events.TURNOVER:
            self.to_move.pop(events.STEAL, None)
        if event.action_type == events.SHOT:
            self.to_move.pop(events.BLOCK, None)
        # Who, and for which team. A shot, a free throw and a foul always have a player.
        to_team = theirs.player_id is None
        if (
            theirs.team_id is not None
            and theirs.player_id != event.player_id
            and (not to_team or event.action_type in (events.REBOUND, events.TURNOVER))
        ):
            changes["player_id"] = theirs.player_id
            # The feed's words name the player it had. The second file's name the right one.
            changes["description"] = theirs.description
            self.fix(number, PLAYER, event.player_id, theirs.player_id)
            if theirs.team_id != event.team_id:
                changes["team_id"] = theirs.team_id
                self.fix(number, TEAM, event.team_id, theirs.team_id)
                if event.action_type == events.REBOUND:
                    self._rebound_kind(event, theirs.team_id, changes)
        elif (
            to_team
            and event.player_id is None
            and theirs.team_id is not None
            and theirs.team_id != event.team_id
            and event.action_type in (events.REBOUND, events.TURNOVER)
        ):
            # A team's own rebound or turnover that moved to the other team.
            changes["team_id"] = theirs.team_id
            changes["description"] = theirs.description
            self.fix(number, TEAM, event.team_id, theirs.team_id)
            if event.action_type == events.REBOUND:
                self._rebound_kind(event, theirs.team_id, changes)
        if event.action_type == events.TURNOVER and theirs.steal_player_id != event.steal_player_id:
            changes["steal_player_id"] = theirs.steal_player_id
            self.fix(number, STEAL, event.steal_player_id, theirs.steal_player_id)
            self._credit_moves(events.STEAL, event.steal_player_id, theirs.steal_player_id)
        if event.action_type == events.SHOT:
            self._shot(event, theirs, changes)
        if event.action_type == events.FREE_THROW and theirs.is_made != event.is_made:
            changes["is_made"] = theirs.is_made
            self.fix(number, MADE, event.is_made, theirs.is_made)
        return replace(event, **changes) if changes else event

    def _heave(self, event: Event, theirs: StatsEvent) -> Event:
        """A heave is the team's, and in no player's line. The league sometimes rules afterward that a
        throw was an ordinary shot, or that a shot was a heave."""
        self.fix(event.action_number, HEAVE, event.action_type, theirs.action_type)
        if theirs.action_type == events.HEAVE:
            return replace(event, action_type=events.HEAVE, is_made=None, x_ft=None, y_ft=None, area=None)
        return replace(
            event,
            action_type=events.SHOT,
            sub_type=_shot_kind(theirs),
            player_id=theirs.player_id,
            is_made=theirs.is_made,
            shot_value=theirs.shot_value,
            x_ft=theirs.x_ft,
            y_ft=theirs.y_ft,
        )

    def _rebound_kind(self, event: Event, team_id: int, changes: dict[str, Any]) -> None:
        """A rebound that moves to the other team is of the other kind."""
        shot = self.by_number.get(event.extra.get("shot_action_number", -1))
        if shot is None or shot.team_id is None:
            return
        kind = events.OFFENSIVE if shot.team_id == team_id else events.DEFENSIVE
        if kind != event.sub_type:
            changes["sub_type"] = kind
            self.fix(event.action_number, REBOUND_KIND, event.sub_type, kind)

    def _shot(self, event: Event, theirs: StatsEvent, changes: dict[str, Any]) -> None:
        number = event.action_number
        if theirs.is_made != event.is_made:
            changes["is_made"] = theirs.is_made
            self.fix(number, MADE, event.is_made, theirs.is_made)
        if theirs.shot_value is not None and theirs.shot_value != event.shot_value:
            changes["shot_value"] = theirs.shot_value
            self.fix(number, SHOT_VALUE, event.shot_value, theirs.shot_value)
        if theirs.block_player_id != event.block_player_id:
            changes["block_player_id"] = theirs.block_player_id
            self.fix(number, BLOCK, event.block_player_id, theirs.block_player_id)
            self._credit_moves(events.BLOCK, event.block_player_id, theirs.block_player_id)
        if not theirs.is_made:
            return
        assist = theirs.assist_player_id
        if theirs.assist_name is not None and assist is None:
            # Two teammates share the name. The live feed's player stays.
            self.unsure_assists += 1
            return
        if assist != event.assist_player_id:
            changes["assist_player_id"] = assist
            self.fix(number, ASSIST, event.assist_player_id, assist)

    def _add(self) -> None:
        """Put in the counted actions only the second file has, each after the action it follows."""
        order_of = {event.action_number: event.order_number for event in self.log.events}
        after = 0
        missed_by: int | None = None
        for theirs in self.stats.events:
            number = theirs.action_number
            if number in order_of:
                after = order_of[number]
            elif theirs.action_type in COUNTED:
                after += 1
                self._keep(_added(theirs, after, missed_by))
                self.fix(number, ADDED, None, theirs.description)
            if theirs.action_type in (events.SHOT, events.FREE_THROW):
                missed_by = None if theirs.is_made else theirs.team_id


# The second file's kinds of free throw, as the live feed's word for each.
_FREE_THROW_WORDS = {"flagrant": "flagrant", "clear_path": "clear-path", "technical": "technical"}


def _shot_kind(theirs: StatsEvent) -> str:
    """The live feed's kind of shot, from the second file's longer name for it."""
    return next((kind for kind in _SHOT_KINDS if kind in (theirs.sub_type or "")), JUMP_SHOT)


def _free_throw_kind(sub_type: str | None) -> tuple[str, str | None]:
    """The live feed's number and word for a free throw, from the second file's name for it:
    flagrant_1_of_2 is 1_of_2 of a flagrant foul, and technical is 1_of_1 of a technical foul."""
    words, _, number = (sub_type or "").rpartition("_of_")
    if not words:
        return "1_of_1", _FREE_THROW_WORDS.get(sub_type or "")
    kind, _, which = words.rpartition("_")
    return f"{which}_of_{number}", _FREE_THROW_WORDS.get(kind)


def _added(theirs: StatsEvent, order_number: int, missed_by: int | None) -> Event:
    """An action of the second file as a row of the live feed's. It has no real time and no tags."""
    sub_type = theirs.sub_type
    extra: dict[str, Any] = {ADDED_FROM: stats_events.PLAY_BY_PLAY}
    if theirs.action_type == events.FREE_THROW:
        sub_type, word = _free_throw_kind(sub_type)
        if word is not None:
            extra["descriptor"] = word
    if theirs.action_type == events.SHOT:
        sub_type = _shot_kind(theirs)
    elif theirs.action_type == events.REBOUND:
        sub_type = events.OFFENSIVE if theirs.team_id == missed_by else events.DEFENSIVE
    period = theirs.period
    return Event(
        action_number=theirs.action_number,
        order_number=order_number,
        period=period,
        clock_seconds=theirs.clock_seconds,
        elapsed_seconds=period_start_seconds(period) + period_seconds(period) - theirs.clock_seconds,
        wall_clock_at=None,
        team_id=theirs.team_id,
        action_type=theirs.action_type,
        sub_type=sub_type,
        qualifiers=(),
        player_id=theirs.player_id,
        assist_player_id=theirs.assist_player_id,
        block_player_id=theirs.block_player_id,
        steal_player_id=theirs.steal_player_id,
        foul_drawn_player_id=None,
        official_id=None,
        x_ft=theirs.x_ft,
        y_ft=theirs.y_ft,
        area=None,
        shot_distance_ft=theirs.shot_distance_ft,
        shot_value=theirs.shot_value,
        is_made=theirs.is_made,
        home_score=0,
        away_score=0,
        description=theirs.description,
        extra=extra,
    )


def rescored(in_order: list[Event], home_team_id: int, away_team_id: int) -> list[Event]:
    """The actions with the score after each counted again, since a fix can move it."""
    scored = {home_team_id: 0, away_team_id: 0}
    found = []
    for event in in_order:
        if event.points and event.team_id in scored:
            scored[event.team_id] += event.points
        score = (scored[home_team_id], scored[away_team_id])
        if (event.home_score, event.away_score) != score:
            event = replace(event, home_score=score[0], away_score=score[1])
        found.append(event)
    return found


def credited_to_players(stats: StatsLog, log: EventLog, players: Collection[int]) -> StatsLog:
    """The second play-by-play with every steal and block it credits to somebody who isn't one of
    ``players``, those of the box score, as the live feed has it.

    On 2026-12-26 it gave a block to the referee who had called the foul before the shot. That is no fix
    of the NBA's to follow, and no box score counts it."""
    live = {event.action_number: event for event in log.events}

    def checked(theirs: StatsEvent) -> StatsEvent:
        ours = live.get(theirs.action_number)
        if theirs.steal_player_id is not None and theirs.steal_player_id not in players:
            theirs = replace(theirs, steal_player_id=ours.steal_player_id if ours else None)
        if theirs.block_player_id is not None and theirs.block_player_id not in players:
            theirs = replace(theirs, block_player_id=ours.block_player_id if ours else None)
        return theirs

    return replace(stats, events=tuple(checked(event) for event in stats.events))


def apply_fixes(log: EventLog, stats: StatsLog, home_team_id: int, away_team_id: int) -> Fixed:
    """The live feed's actions with the second play-by-play's fixes on them.

    Call it for a game whose live running score follows its actions, with a second file that is whole:
    one that ends on the box score's final score.
    """
    return _Fixer(log, stats).run(home_team_id, away_team_id)
