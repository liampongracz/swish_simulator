"""The NBA's later fixes, put on the actions of the live play-by-play.

The live play-by-play is what the scorers typed during the game, and it is never changed afterward.
The box score is: a steal is moved to another player, a rebound goes from a player to his team, a
three-point miss is ruled a two, a tip and its rebound are taken out. The second play-by-play,
PlayByPlayV3, has those changes, under the action numbers the live feed uses. ``renumbered`` puts right the
few it has under another number.

``apply_fixes`` lays the two side by side and changes the live actions where the second file differs
on something a box score counts:

- who took a shot or a free throw, got a rebound, lost the ball or fouled, and for which team
- who stole the ball, blocked the shot or assisted
- whether a shot was a two or a three, and whether a shot or a free throw went in
- a heave the league later gave to the player who threw it becomes his missed shot, and the other way
- a shot, free throw, rebound or turnover the second file doesn't have is taken out
- one only the second file has is put in, right after the action it follows there

Everything else stays as the live feed has it: the order, the times, the fouls and who drew them, the
officials, the substitutions and the tags. Only the feed's order numbers can change: where they leave no
room for an action that is put in, those after it move up. Every change is listed, so a game's load can
log them.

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
_CREDITED = COUNTED | {events.FOUL, events.HEAVE}
# The live feed's four kinds of shot, and the word in the second file's that tells each.
_SHOT_KINDS = ("dunk", "layup", "hook")
JUMP_SHOT = "jump_shot"
_HEAVE_OR_SHOT = {events.HEAVE, events.SHOT}
# How far apart the two files can put one action, when the second has written it again.
SAME_SECONDS = 2.0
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
        # The actions only the second file has, by the live feed's order number they go after.
        self.added: dict[int, list[Event]] = {}
        # The team that missed the shot or free throw before each rebound of the second file.
        self.missed_before = _missed_before(stats)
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
        counted = tuple(rescored(self._in_order(), home_team_id, away_team_id))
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
        if event.action_type in _HEAVE_OR_SHOT:
            self.to_move.pop(events.BLOCK, None)
        # Who, and for which team. A shot, a free throw and a foul always have a player, and a heave is
        # the team's, whoever threw it.
        to_team = theirs.player_id is None
        if (
            event.action_type != events.HEAVE
            and theirs.team_id is not None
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
        # The second file can lack the block on a heave that the box score counts, so a heave keeps its own.
        blocked_by = theirs.block_player_id or (
            event.block_player_id if event.action_type == events.HEAVE else None
        )
        if event.action_type in _HEAVE_OR_SHOT and blocked_by != event.block_player_id:
            changes["block_player_id"] = blocked_by
            self.fix(number, BLOCK, event.block_player_id, blocked_by)
            self._credit_moves(events.BLOCK, event.block_player_id, blocked_by)
        if event.action_type == events.FREE_THROW and theirs.is_made != event.is_made:
            changes["is_made"] = theirs.is_made
            self.fix(number, MADE, event.is_made, theirs.is_made)
        return replace(event, **changes) if changes else event

    def _heave(self, event: Event, theirs: StatsEvent) -> Event:
        """A heave is the team's, and in no player's line. The league sometimes rules afterward that a
        throw was an ordinary shot, or that a shot was a heave."""
        self.fix(event.action_number, HEAVE, event.action_type, theirs.action_type)
        # The live feed's words name the shooter on a shot, and the team on a heave.
        event = replace(event, description=theirs.description)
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
        """A rebound that moves to the other team is of the other kind. So says the team that missed: by
        the miss the live feed names, or by the second file where the league took that one out or the live
        feed never had it."""
        shot = self.by_number.get(event.extra.get("shot_action_number", -1))
        missed_by = shot.team_id if shot is not None else self.missed_before.get(event.action_number)
        if missed_by is None:
            return
        kind = events.OFFENSIVE if missed_by == team_id else events.DEFENSIVE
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
        if not theirs.is_made:
            if event.assist_player_id is not None:
                # Nobody assists a miss.
                changes["assist_player_id"] = None
                self.fix(number, ASSIST, event.assist_player_id, None)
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
        """Find the counted actions only the second file has, each with the action it follows."""
        order_of = {event.action_number: event.order_number for event in self.log.events}
        after = 0
        for theirs in self.stats.events:
            number = theirs.action_number
            if number in order_of:
                after = order_of[number]
            elif theirs.action_type in COUNTED:
                put_in = _added(theirs, after + 1, self.missed_before.get(number))
                self.added.setdefault(after, []).append(put_in)
                self.fix(number, ADDED, None, theirs.description)

    def _in_order(self) -> list[Event]:
        """The live feed's actions in its order, with each one put in right after the one it follows.

        Seasons before 2026-27 leave room between two order numbers. Since then many actions have the
        number right after the one before, and one put in between them needs that number. So every action
        after it is moved up as far as it takes to keep the numbers in order.
        """
        kept = sorted(self.kept, key=lambda event: (event.order_number, event.action_number))
        in_order: list[Event] = []
        # The lowest number the next action can have.
        free = 0
        waiting = sorted(self.added.items(), reverse=True)
        for event in [*kept, None]:
            while waiting and (event is None or waiting[-1][0] < event.order_number):
                for put_in in waiting.pop()[1]:
                    in_order.append(replace(put_in, order_number=max(put_in.order_number, free)))
                    free = in_order[-1].order_number + 1
            if event is None:
                break
            if event.order_number < free:
                event = replace(event, order_number=free)
                free += 1
            in_order.append(event)
        return in_order


def _missed_before(stats: StatsLog) -> dict[int, int]:
    """The team that missed the last shot or free throw before each rebound, by the rebound's number."""
    found: dict[int, int] = {}
    missed_by: int | None = None
    for event in stats.events:
        if event.action_type in (events.SHOT, events.HEAVE, events.FREE_THROW):
            missed_by = None if event.is_made else event.team_id
        elif event.action_type == events.REBOUND and missed_by is not None:
            found[event.action_number] = missed_by
    return found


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


def renumbered(stats: StatsLog, log: EventLog) -> StatsLog:
    """The second play-by-play under the live feed's action numbers, where it has an action of the live feed
    under another one.

    The NBA sometimes writes an action again after the game, such as a foul and its free throws, and it
    then has a new number in the second file alone. Taken for two actions, the free throws would lose what
    only the live feed says of them, and come before their foul. Two are the same where each has a number
    the other file lacks, and they are of one kind, by one player or team, within ``SAME_SECONDS``.
    """

    def what(event: Event | StatsEvent) -> tuple[Any, ...]:
        return event.action_type, event.period, event.team_id, event.player_id

    theirs = {event.action_number for event in stats.events}
    ours = {event.action_number for event in log.events}
    unmatched: dict[tuple[Any, ...], list[Event]] = {}
    for event in log.events:
        if event.action_type in _CREDITED and event.action_number not in theirs:
            unmatched.setdefault(what(event), []).append(event)
    numbered = []
    for other in stats.events:
        if other.action_number not in ours:
            among = unmatched.get(what(other), [])
            same = next(
                (one for one in among if abs(one.clock_seconds - other.clock_seconds) <= SAME_SECONDS), None
            )
            if same is not None:
                among.remove(same)
                other = replace(other, action_number=same.action_number)
        numbered.append(other)
    return replace(stats, events=tuple(numbered))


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
