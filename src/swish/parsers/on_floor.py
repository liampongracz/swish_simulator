"""Who is on the floor: the ten players for every action.

Two things say who was on the floor. The rotation file gives each player's spells, to a tenth of a
second. The play-by-play has a row for each substitution, and lists the changes between two periods as
substitutions at the start of the second, so the box score's starters and the feed's substitutions give
every spell too.

Over six seasons the two agree to the second in 98 games of 100. Where they differ, the rotation is the
one that adds up to the box score's minutes, so **the rotation decides who was on the floor**. The
play-by-play decides the order: several substitutions share a clock time with the foul and the free
throws around them, and only the feed's order says which actions came before the change.

So each change in the spells takes effect at the substitution in the feed that matches it: the same
player, the same direction, within two seconds. A change the feed has no substitution for takes effect
after the last action at its clock time. For a game whose rotation can't be used, the spells are worked
out from the feed alone, and must then add up to the box score's minutes.

A player who shoots, rebounds, fouls or loses the ball while the spells have him off the floor is
listed. One case is let through: a turnover logged right after a jump ball is timed at the jump ball.
On a held ball the scorer charges the turnover once the jump ball is lost, to the player who was tied
up, and he can have gone off at that stoppage.

A stretch is a part of the game with the same ten players. A new one starts at every change and at the
start of every period, so the stretches are the game's stints before anything is counted in them.

Nothing here opens a file or the database.
"""

from dataclasses import dataclass
from itertools import pairwise

from swish.parsers.sources import events
from swish.parsers.sources.box_scores import BoxScore
from swish.parsers.sources.events import Event, EventLog
from swish.parsers.sources.rotation import Rotation, Spell

# The feed's two kinds of substitution.
IN = "in"
OUT = "out"

# How far a substitution in the feed may be from the change it matches, in seconds.
SLACK = 2.0

# The actions a player can only make from the floor. A technical foul can be called on the bench, and
# a free throw can be shot by a player sent on for it.
_ON_FLOOR_ONLY = (events.SHOT, events.REBOUND, events.TURNOVER, events.FOUL)


@dataclass(frozen=True)
class Stretch:
    """A part of the game with the same ten players, in seconds of game time from the tip."""

    period: int
    start_seconds: float
    end_seconds: float
    # Each team's five, in order of player ID.
    home: tuple[int, ...]
    away: tuple[int, ...]

    @property
    def seconds(self) -> float:
        return self.end_seconds - self.start_seconds


@dataclass(frozen=True)
class Floor:
    """The stretches of one game, and the stretch each action belongs to."""

    stretches: tuple[Stretch, ...]
    # For each action of the log, in the log's order, the place of its stretch in ``stretches``.
    stretch_of: tuple[int, ...]
    # Changes in the spells that the feed has no substitution for.
    unmatched: int
    # Action numbers of the shots, rebounds, turnovers and fouls made by a player who wasn't on the
    # floor.
    off_floor: tuple[int, ...]


def feed_spells(log: EventLog, box: BoxScore) -> Rotation:
    """The spells the feed's substitutions give, starting from the box score's starters.

    A substitution that doesn't fit, a player sent off who isn't on or sent on who is, is passed over.
    The spells then fail to put five a side on the floor, which is how the caller finds out.
    """
    home, away = box.home.team_id, box.away.team_id
    end = float(box.game_seconds or 0)
    on: dict[int, tuple[int, float]] = {
        player.player_id: (player.team_id, 0.0) for player in box.players if player.is_starter
    }
    spells: list[Spell] = []
    for event in log.events:
        player_id = event.player_id
        if event.action_type != events.SUBSTITUTION or player_id is None or event.team_id is None:
            continue
        if event.sub_type == OUT and player_id in on:
            team_id, since = on.pop(player_id)
            spells.append(Spell(player_id, team_id, since, event.elapsed_seconds, None, None))
        elif event.sub_type == IN and player_id not in on:
            on[player_id] = (event.team_id, event.elapsed_seconds)
    spells += [
        Spell(player_id, team_id, since, end, None, None) for player_id, (team_id, since) in on.items()
    ]
    kept = sorted(
        (spell for spell in spells if spell.out_seconds > spell.in_seconds),
        key=lambda spell: (spell.team_id != away, spell.in_seconds, spell.player_id),
    )
    return Rotation(log.game_id, away, home, tuple(kept))


def seconds_apart(one: Rotation, other: Rotation) -> float:
    """The most time any one player spends on the floor in one set of spells and off it in the other."""
    worst = 0.0
    players = {spell.player_id for spell in one.spells} | {spell.player_id for spell in other.spells}
    for player_id in players:
        mine = [(s.in_seconds, s.out_seconds) for s in one.spells if s.player_id == player_id]
        theirs = [(s.in_seconds, s.out_seconds) for s in other.spells if s.player_id == player_id]
        edges = sorted({edge for spell in mine + theirs for edge in spell})
        apart = 0.0
        for start, end in pairwise(edges):
            middle = (start + end) / 2
            in_mine = any(low <= middle < high for low, high in mine)
            in_theirs = any(low <= middle < high for low, high in theirs)
            if in_mine != in_theirs:
                apart += end - start
        worst = max(worst, apart)
    return round(worst, 1)


def _period_of(seconds: float, periods: int) -> int:
    """The period a moment is in. A moment between two periods is in the one that starts there."""
    period = 1
    while period < periods and seconds >= events.period_start_seconds(period + 1):
        period += 1
    return period


def place(log: EventLog, spells: Rotation, periods: int) -> Floor:
    """Put the ten players on the floor on every action of the log.

    ``spells`` must put five players a side on the floor for the whole game: the caller checks that
    with ``Rotation.problems`` first.
    """
    actions = log.events
    game_seconds = events.period_start_seconds(periods) + events.period_seconds(periods)
    starts = {float(events.period_start_seconds(period)): period for period in range(2, periods + 1)}

    # Every moment the ten players change, with the changes made at it.
    changes: dict[float, list[tuple[int, str]]] = {start: [] for start in starts}
    for spell in spells.spells:
        if spell.in_seconds > 0:
            changes.setdefault(spell.in_seconds, []).append((spell.player_id, IN))
        if spell.out_seconds < game_seconds:
            changes.setdefault(spell.out_seconds, []).append((spell.player_id, OUT))
    moments = sorted(changes)

    # The feed's substitutions, by player and direction, as places in the log.
    subs: dict[tuple[int, str], list[int]] = {}
    for place_, event in enumerate(actions):
        if event.action_type == events.SUBSTITUTION and event.player_id is not None and event.sub_type:
            subs.setdefault((event.player_id, event.sub_type), []).append(place_)
    used: set[int] = set()

    # Where each moment falls in the log: the place of the first action that comes after it.
    unmatched = 0
    takes_effect: list[int] = []
    for moment in moments:
        matched = []
        for player_id, direction in changes[moment]:
            near = [
                place_
                for place_ in subs.get((player_id, direction), [])
                if place_ not in used and abs(actions[place_].elapsed_seconds - moment) <= SLACK
            ]
            if near:
                best = min(near, key=lambda place_: (abs(actions[place_].elapsed_seconds - moment), place_))
                used.add(best)
                matched.append(best)
            else:
                unmatched += 1
        if moment in starts:
            # Between two periods: every action of the new period comes after the change.
            period = starts[moment]
            at = next((i for i, event in enumerate(actions) if event.period >= period), len(actions))
        elif matched:
            # The feed can list a substitution after plays made well after it. The change never waits
            # for a play made more than the slack after its time.
            period = _period_of(moment, periods)
            late = next(
                (
                    i
                    for i, event in enumerate(actions)
                    if event.action_type in _ON_FLOOR_ONLY
                    and (
                        event.period > period
                        or (event.period == period and event.elapsed_seconds > moment + SLACK)
                    )
                ),
                len(actions),
            )
            at = min(max(matched) + 1, late)
        else:
            period = _period_of(moment, periods)
            at = next(
                (
                    i
                    for i, event in enumerate(actions)
                    if event.period > period or (event.period == period and event.elapsed_seconds > moment)
                ),
                len(actions),
            )
        takes_effect.append(max(at, takes_effect[-1] if takes_effect else 0))

    edges = [0.0, *moments, float(game_seconds)]
    home, away = spells.home_team_id, spells.away_team_id
    stretches = []
    for start, end in pairwise(edges):
        on = [spell for spell in spells.spells if spell.in_seconds <= start < spell.out_seconds]
        stretches.append(
            Stretch(
                period=_period_of(start, periods),
                start_seconds=start,
                end_seconds=end,
                home=tuple(sorted(spell.player_id for spell in on if spell.team_id == home)),
                away=tuple(sorted(spell.player_id for spell in on if spell.team_id == away)),
            )
        )

    stretch_of = []
    stretch = 0
    for place_ in range(len(actions)):
        while stretch < len(takes_effect) and takes_effect[stretch] <= place_:
            stretch += 1
        stretch_of.append(stretch)

    sent_on: dict[int, list[float]] = {}
    for (player_id, direction), places in subs.items():
        if direction == IN:
            sent_on[player_id] = [actions[place_].elapsed_seconds for place_ in places]
    off_floor = tuple(
        event.action_number
        for place_, (event, at) in enumerate(zip(actions, stretch_of, strict=True))
        if _is_off_floor(event, at, stretches, sent_on, actions[place_ - 1] if place_ else None)
    )
    return Floor(tuple(stretches), tuple(stretch_of), unmatched, off_floor)


def _is_off_floor(
    event: Event, at: int, stretches: list[Stretch], sent_on: dict[int, list[float]], before: Event | None
) -> bool:
    player_id, now = event.player_id, event.elapsed_seconds
    if event.action_type not in _ON_FLOOR_ONLY or player_id is None:
        return False
    if (
        event.action_type == events.TURNOVER
        and before is not None
        and before.action_type == events.JUMP_BALL
        and before.period == event.period
    ):
        # A held ball: the scorer charges the turnover once the jump ball is lost, a few seconds on,
        # to the player who was tied up. He lost the ball before the stoppage, and can have gone off
        # in it.
        now = before.elapsed_seconds
    if event.action_type == events.FOUL and event.sub_type not in events.PERSONAL_FOULS:
        return False

    def has(stretch: Stretch) -> bool:
        return player_id in stretch.home or player_id in stretch.away

    stretch = stretches[at]
    if has(stretch):
        return False
    # At a stoppage where players change, the feed can list an action on the wrong side of the change.
    if at > 0 and abs(now - stretch.start_seconds) <= SLACK and has(stretches[at - 1]):
        return False
    if at + 1 < len(stretches) and abs(now - stretch.end_seconds) <= SLACK and has(stretches[at + 1]):
        return False
    # A player sent on and taken off again at one stoppage has no spell, and can still foul in it.
    return not any(abs(now - seconds) <= SLACK for seconds in sent_on.get(player_id, ()))
