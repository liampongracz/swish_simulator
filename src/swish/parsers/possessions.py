"""Possessions and chances, built from the actions of one game.

A possession runs until the defense gains the ball or the period ends. A chance is one attempt to
score: a possession has one, and one more each time the offense keeps the ball after an offensive
rebound or after the free throws of a foul that gives it the ball back.

The builder walks the actions in order and keeps its own view of which team has the ball. A made shot,
a made last free throw, a turnover, a defensive rebound and a jump ball the defense wins each pass the
ball to the other team, and so does the offense's own foul where the scorer charges no turnover for it.
Nothing else does. Where a team acts while the builder has the other team with the ball, and nothing
explains it, the action is listed as a break in alternation: by the definition, possessions can only
alternate within a period. The possession that lost the ball there ends as ``unlogged``, and the game
is loaded only where a line of the corrections file accepts the break.

Free throws are tied to their foul first, because what a trip to the line means depends on it:

- a technical foul's free throw is in no possession, and play goes on as it was, whether the feed
  marks it as one or only its foul says so;
- free throws that follow the team's own made shot or made last free throw in the same play, with the
  other team never on the ball in between, belong to the chance that scored;
- the free throws of a flagrant, clear-path or transition take foul, and the one free throw of a foul
  away from the play, end the chance, and the offense then starts a new one from a dead ball;
- any other trip ends the chance, and its last free throw ends the possession if it goes in or the
  defense rebounds it.

The feed doesn't always log a play in the order it happened, so a few rules read ahead:

- a jump ball the defense wins ends the possession only if the defense is the next to act, because the
  scorer often charges the turnover in the action that follows;
- a turnover by the team that just scored or just missed, logged at the same moment, is a turnover on
  that play, and the ball goes back to that team for it;
- a turnover logged before free throws the team still has to shoot ends the possession once they are
  shot, and a lane violation on a free throw that isn't the last costs that free throw only;
- a trip the feed numbers in two parts, 1 of 3 and then 2 of 2, is one trip.

The decision note has every rule and how many games pass with them:
docs/decisions/2026-12-03-possessions-chances-and-stints.md.

Nothing here opens a file or the database.
"""

from dataclasses import dataclass, field

from swish.parsers.game_state import TEAM_FOULS, Running, State
from swish.parsers.heaves import HEAVE_FEET, HEAVE_SECONDS
from swish.parsers.on_floor import Floor
from swish.parsers.sources import events
from swish.parsers.sources.events import Event, EventLog

# How a possession or a chance starts, as in ref.codes.
MADE_SHOT = "made_shot"
DEFENSIVE_REBOUND = "defensive_rebound"
LIVE_TURNOVER = "live_turnover"
DEAD_BALL = "dead_ball"
PERIOD_START = "period_start"
OFFENSIVE_REBOUND = "offensive_rebound"
START_TYPES = (MADE_SHOT, DEFENSIVE_REBOUND, LIVE_TURNOVER, DEAD_BALL, PERIOD_START, OFFENSIVE_REBOUND)

# How a possession or a chance ends, as in ref.codes.
MADE_FG = "made_fg"
MISSED_FG = "missed_fg"
TURNOVER = "turnover"
FREE_THROWS = "free_throws"
JUMP_BALL = "jump_ball"
PERIOD_END = "period_end"
# The offense's own foul gives the other team free throws or the ball, and the scorer charges no
# turnover: a flagrant foul by the team with the ball, or a foul in a fight for a loose ball.
OWN_FOUL = "foul"
# The other team has the ball next and no action says how it got there. A game with such a break in
# alternation is loaded only where a line of the corrections file accepts the break.
UNLOGGED = "unlogged"
END_TYPES = (MADE_FG, MISSED_FG, TURNOVER, FREE_THROWS, JUMP_BALL, PERIOD_END, OWN_FOUL, UNLOGGED)

# The two kinds of turnover, and the four of rebound.
LIVE = "live"
DEAD = "dead"
TURNOVER_TYPES = (LIVE, DEAD)
TEAM_OFFENSIVE = "team_offensive"
TEAM_DEFENSIVE = "team_defensive"
REBOUND_TYPES = (events.OFFENSIVE, events.DEFENSIVE, TEAM_OFFENSIVE, TEAM_DEFENSIVE)

# The feed's word on a free throw for the foul it follows, and its tags on a foul.
TECHNICAL = "technical"
_KEEPS_BALL = frozenset({"flagrant", "clear-path", "transition take", "away-from-play"})
_KEEPS_BALL_FOULS = frozenset({"flagrant_1", "flagrant_2", "clear_path", "transition_take", "away_from_play"})
SHOOTING = "shooting"
TAKE = "take"
AWAY_FROM_PLAY = "away-from-play"
AWAY_FROM_PLAY_FOUL = "away_from_play"
LOOSE_BALL = "loose_ball"
# How far apart in seconds the feed can put two parts of one play.
SAME_PLAY_SECONDS = 2.0
LANE_VIOLATION = "lane_violation"
IN_PENALTY = "inpenalty"
START_OF_PERIOD = "startperiod"

_BALL_ACTIONS = (events.SHOT, events.HEAVE, events.TURNOVER, events.REBOUND, events.FREE_THROW)


def is_heave(event: Event) -> bool:
    """Whether a shot is an end-of-period heave, by the one rule used in every season: an action the
    feed logs as a heave, or an attempt from 36 feet or more with 3 seconds or less left."""
    if event.action_type == events.HEAVE:
        return True
    return (
        event.action_type == events.SHOT
        and event.shot_distance_ft is not None
        and event.shot_distance_ft >= HEAVE_FEET
        and event.clock_seconds <= HEAVE_SECONDS
    )


@dataclass
class Trip:
    """The free throws one foul gave, as places in the log."""

    team_id: int | None
    period: int
    number: int
    shots: list[int]
    foul: int | None = None
    # The made shot the one free throw follows.
    shot: int | None = None
    is_technical: bool = False
    keeps_ball: bool = False
    # Whether the feed has the trip's last free throw.
    is_complete: bool = True


@dataclass
class Chance:
    """One attempt to score, as a row of core.chances."""

    start_seconds: float
    start_type: str
    end_seconds: float = 0.0
    end_type: str = ""
    # The place in the log of the action that ended it: the foul, for free throws. None where the
    # period ran out.
    end_place: int | None = None
    # The stretch on the floor at that action, as a place in the floor's stretches.
    stretch: int = 0
    player_id: int | None = None
    zone: str | None = None
    shot_value: int | None = None
    is_made: bool | None = None
    is_shooting_foul: bool = False
    turnover_type: str | None = None
    assist_player_id: int | None = None
    block_player_id: int | None = None
    steal_player_id: int | None = None
    foul_player_id: int | None = None
    other_foul_actions: list[int] = field(default_factory=list)
    fta: int = 0
    ftm: int = 0
    rebound_type: str | None = None
    rebound_player_id: int | None = None
    is_sub_during_fts: bool = False
    is_heave: bool = False
    points: int = 0
    # Fouls seen while the chance was open, as the action's number and the team that fouled.
    seen_fouls: list[tuple[int, int | None]] = field(default_factory=list)

    @property
    def is_shot(self) -> bool:
        return self.end_type in (MADE_FG, MISSED_FG)


@dataclass
class Possession:
    """One possession, as a row of core.possessions, with its chances."""

    period: int
    start_seconds: float
    start_type: str
    offense_team_id: int
    defense_team_id: int
    # The offense's margin and whether the defense is in the penalty, both at the start.
    start_margin: int
    is_defense_in_bonus: bool
    end_seconds: float = 0.0
    chances: list[Chance] = field(default_factory=list)

    @property
    def end_type(self) -> str:
        return self.chances[-1].end_type

    @property
    def stretch(self) -> int:
        return self.chances[-1].stretch

    @property
    def points(self) -> int:
        return sum(chance.points for chance in self.chances)

    @property
    def fga(self) -> int:
        """Field goal attempts as a box score counts them: a heave credited to the team is in none."""
        return sum(chance.is_shot and chance.player_id is not None for chance in self.chances)

    @property
    def fg3a(self) -> int:
        return sum(
            chance.is_shot and chance.player_id is not None and chance.shot_value == 3
            for chance in self.chances
        )

    @property
    def fta(self) -> int:
        return sum(chance.fta for chance in self.chances)

    @property
    def oreb(self) -> int:
        return sum(chance.rebound_type in (events.OFFENSIVE, TEAM_OFFENSIVE) for chance in self.chances)

    @property
    def tov(self) -> int:
        return sum(chance.end_type == TURNOVER for chance in self.chances)


@dataclass
class Built:
    """The possessions of one game, and what the builder counted on the way."""

    possessions: list[Possession]
    # For each action of the log, the place of its possession in ``possessions``. None for a technical
    # foul's free throw, which is in no possession, and for an action outside every possession.
    possession_of: list[int | None]
    # Points from technical fouls' free throws, by team.
    technical_points: dict[int, int]
    # Action numbers where a team acts while the other has the ball and nothing explains it.
    breaks: list[int] = field(default_factory=list)
    # Shots and turnovers on which the feed names another team with the ball than the builder has.
    feed_disagreements: int = 0
    # Missed shots and missed last free throws with no rebound in the feed.
    no_rebound: int = 0
    # Rebounds that follow no miss, and rebounds whose kind in the feed isn't the one the builder
    # works out.
    stray_rebounds: int = 0
    rebound_kind_disagreements: int = 0
    # Trips to the line with no foul found for them.
    trips_without_foul: int = 0
    # Fouls where the builder's count of team fouls and the feed's penalty tag disagree.
    penalty_disagreements: int = 0
    # Shots, turnovers and free throws credited to a team that isn't in the game.
    outside: list[int] = field(default_factory=list)
    trips: list[Trip] = field(default_factory=list)


def _of(sub_type: str | None) -> tuple[int, int]:
    """Which free throw of how many: 1_of_2 is the first of two."""
    which, _, number = (sub_type or "").partition("_of_")
    if which.isdigit() and number.isdigit():
        return int(which), int(number)
    return 1, 1


def find_trips(actions: tuple[Event, ...]) -> list[Trip]:
    """Group the free throws into trips, and tie each trip to its foul."""
    trips: list[Trip] = []
    unfinished: dict[int | None, list[Trip]] = {}
    for place, event in enumerate(actions):
        if event.action_type != events.FREE_THROW:
            continue
        which, number = _of(event.sub_type)
        waiting = unfinished.setdefault(event.team_id, [])
        trip = next(
            (
                one
                for one in reversed(waiting)
                if which > 1
                and one.number == number
                and len(one.shots) == which - 1
                and one.period == event.period
            ),
            None,
        )
        if trip is None and which > 1:
            trip = next((one for one in waiting if _goes_on(actions, one, event, which)), None)
            if trip is not None:
                # The feed numbers the rest of a trip another way: 1 of 3, then 2 of 2.
                trip.number = number
        if trip is None:
            trip = Trip(event.team_id, event.period, number, [])
            trips.append(trip)
            waiting.append(trip)
        trip.shots.append(place)
        if len(trip.shots) >= trip.number:
            waiting.remove(trip)

    linked: set[int] = set()
    claimed: set[int] = set()
    technical: set[int] = set()
    for trip in trips:
        which, number = _of(actions[trip.shots[-1]].sub_type)
        trip.is_complete = which >= number
        _link(actions, trip, linked, claimed, technical)
        if trip.is_technical:
            technical.update(trip.shots)
    return trips


def _goes_on(actions: tuple[Event, ...], trip: Trip, event: Event, which: int) -> bool:
    """Whether a free throw is the next one of an unfinished trip, by its number and its moment."""
    last = actions[trip.shots[-1]]
    return len(trip.shots) == which - 1 and (last.period, last.clock_seconds) == (
        event.period,
        event.clock_seconds,
    )


def _one_play(score: Event, first: Event, number: int, foul_type: str | None) -> bool:
    """Whether the free throws that start with ``first`` came on a score of the same team, with no shot,
    turnover or rebound in between, so that the other team never had the ball.

    A shooting foul says so itself: it gives one free throw on a made shot and more on a miss. For any
    other foul the clock says it. It stands still from a made free throw until the other team has the
    ball, and runs on after a made shot, so the feed can put the foul on one a moment later.
    """
    apart = score.clock_seconds - first.clock_seconds
    if foul_type == SHOOTING and number > 1:
        return False
    if score.action_type == events.FREE_THROW:
        return apart == 0
    return foul_type == SHOOTING or apart <= SAME_PLAY_SECONDS


def _link(
    actions: tuple[Event, ...], trip: Trip, linked: set[int], claimed: set[int], technical_shots: set[int]
) -> None:
    """Tie a trip to its foul, and to the score it follows where it follows one. ``technical_shots``
    is the places of the technical free throws of the trips before this one."""
    first = actions[trip.shots[0]]
    word = first.extra.get("descriptor")
    trip.is_technical = word == TECHNICAL

    # The fouls of the stoppage the free throws are shot in: back to the last time the ball was in play.
    fouls: list[int] = []
    for place in range(trip.shots[0] - 1, -1, -1):
        event = actions[place]
        if event.period != first.period:
            break
        if event.action_type in _BALL_ACTIONS and event.clock_seconds != first.clock_seconds:
            break
        if event.action_type == events.FOUL and place not in linked:
            fouls.append(place)
    technical = [place for place in fouls if actions[place].sub_type in events.TECHNICAL_FOULS]
    personal = [
        place
        for place in fouls
        if actions[place].sub_type not in events.TECHNICAL_FOULS and actions[place].team_id != trip.team_id
    ]
    tag = f"{trip.number}freethrow"
    if trip.is_technical:
        trip.foul = technical[0] if technical else None
    elif personal:
        trip.foul = max(
            personal,
            key=lambda place: (
                actions[place].has(tag),
                actions[place].foul_drawn_player_id == first.player_id,
                place,
            ),
        )
    elif technical and trip.number == 1 and word is None:
        # A technical foul's free throw that the feed doesn't mark as one.
        trip.is_technical = True
        trip.foul = technical[0]
    if trip.foul is not None:
        linked.add(trip.foul)
    if trip.is_technical:
        return
    foul_type = actions[trip.foul].sub_type if trip.foul is not None else None
    # A take foul that gives one free throw is a transition take foul, whatever the feed calls it.
    trip.keeps_ball = (
        word in _KEEPS_BALL or foul_type in _KEEPS_BALL_FOULS or (foul_type == TAKE and trip.number == 1)
    )
    away = word == AWAY_FROM_PLAY or foul_type == AWAY_FROM_PLAY_FOUL
    if trip.number != 1 and away:
        # Two free throws for a foul away from the play are an ordinary trip: a miss is rebounded.
        trip.keeps_ball = False

    # Free throws that follow the team's own made shot, or its own made last free throw, with the ball
    # not in play in between: the foul came on the score or right after it, and the free throws belong
    # to the chance that scored. Free throws that come later are another play: the other team had the
    # ball and lost it, or gave them by its own foul.
    for place in range(trip.shots[0] - 1, -1, -1):
        event = actions[place]
        kind = event.action_type
        if event.period != first.period:
            return
        if kind == events.REBOUND and event.player_id is None:
            # The rebound the feed logs after a missed technical free throw.
            continue
        if kind == events.FREE_THROW and (
            event.extra.get("descriptor") == TECHNICAL or place in technical_shots
        ):
            # A technical free throw, marked as one or not, is no part of the play.
            continue
        if (
            kind == events.TURNOVER
            and event.team_id == trip.team_id
            and event.clock_seconds == first.clock_seconds
        ):
            # A turnover the team is charged with while its free throws are still to come.
            continue
        if kind not in _BALL_ACTIONS:
            continue
        scored = bool(event.is_made) and event.team_id == trip.team_id
        if kind == events.FREE_THROW:
            which, number = _of(event.sub_type)
            scored = scored and which == number
        if (
            scored
            and kind in (events.SHOT, events.FREE_THROW)
            and place not in claimed
            and _one_play(event, first, trip.number, foul_type)
        ):
            claimed.add(place)
            trip.shot = place
            if away and kind == events.SHOT and event.clock_seconds == first.clock_seconds:
                # After a score, the one free throw is all the foul gives.
                trip.keeps_ball = False
        return


# What the open possession is waiting for.
_PLAY = "play"
_REBOUND = "rebound"
_FREE_THROWS = "free_throws"


@dataclass
class _Open:
    """The possession being built."""

    period: int
    start_seconds: float
    start_type: str
    offense: int | None
    # The game as the possession starts.
    state: State
    chances: list[Chance] = field(default_factory=list)
    # The chance in play. None while a miss waits for its rebound or free throws are being shot.
    chance: Chance | None = None
    waiting_for: str = _PLAY
    trip: Trip | None = None
    # A jump ball the defense won while the chance was in play, as its place in the log.
    jump: int | None = None
    # An offensive foul by the team with the ball while the chance was in play, as its place in the log.
    own_foul: int | None = None
    # Turnovers that wait for the free throws being shot, as places in the log.
    held: list[int] = field(default_factory=list)
    places: list[int] = field(default_factory=list)


class _Walk:
    def __init__(self, log: EventLog, floor: Floor, home_team_id: int, away_team_id: int) -> None:
        self.actions = log.events
        self.floor = floor
        self.other = {home_team_id: away_team_id, away_team_id: home_team_id}
        self.running = Running((home_team_id, away_team_id))
        trips = find_trips(self.actions)
        self.trip_of_shot = {place: trip for trip in trips for place in trip.shots}
        self.trip_of_foul = {trip.foul: trip for trip in trips if trip.foul is not None}
        self.and_one = {trip.shot: trip for trip in trips if trip.shot is not None}
        self.place_of = {event.action_number: place for place, event in enumerate(self.actions)}
        self.built = Built([], [None] * len(self.actions), dict.fromkeys(self.other, 0), trips=trips)
        self.built.trips_without_foul = sum(trip.foul is None for trip in trips)
        self.open: _Open | None = None
        self.owner: list[_Open | None] = [None] * len(self.actions)
        self.finished: list[tuple[_Open, Possession]] = []
        # The game just before each action walked so far, by place.
        self.before: list[State] = []

    # --- opening and closing

    def _start(self, period: int, seconds: float, state: State, start_type: str, offense: int | None) -> None:
        self.open = _Open(period, seconds, start_type, offense, state)
        self.open.chance = Chance(seconds, start_type)

    def _close_chance(self, chance: Chance, place: int | None, seconds: float, end_type: str) -> None:
        """End a chance at an action, or at the end of the period where ``place`` is None."""
        open_ = self.open
        assert open_ is not None
        chance.end_place, chance.end_seconds, chance.end_type = place, seconds, end_type
        last = place if place is not None else (open_.places[-1] if open_.places else None)
        chance.stretch = self.floor.stretch_of[last] if last is not None else self._stretch_before(seconds)
        chance.other_foul_actions = [
            number for number, team_id in chance.seen_fouls if team_id != open_.offense
        ]
        open_.chances.append(chance)
        open_.chance = None

    def _stretch_before(self, seconds: float) -> int:
        """The stretch that ends at a moment, or that the moment is in."""
        return next(
            (
                place
                for place, stretch in enumerate(self.floor.stretches)
                if stretch.start_seconds < seconds <= stretch.end_seconds
            ),
            len(self.floor.stretches) - 1,
        )

    def _finish(self, seconds: float) -> None:
        """Put the open possession among the finished ones, if it has a chance that ended."""
        open_ = self.open
        assert open_ is not None
        self.open = None
        if not open_.chances or open_.offense is None:
            return
        defense = self.other[open_.offense]
        possession = Possession(
            period=open_.period,
            start_seconds=open_.start_seconds,
            start_type=open_.start_type,
            offense_team_id=open_.offense,
            defense_team_id=defense,
            start_margin=open_.state.margin(open_.offense),
            is_defense_in_bonus=open_.state.in_penalty(defense),
            end_seconds=seconds,
            chances=open_.chances,
        )
        self.finished.append((open_, possession))

    def _pass_ball(self, event: Event, start_type: str, state: State | None = None) -> None:
        """End the open possession at an action and give the ball to the other team.

        ``state`` is the game as that team gained it, where that was before the action being walked: an
        action of its own shows that it has the ball, and the points and fouls since aren't in the game
        its possession started from. Without it, it is the game after the action.
        """
        open_ = self.open
        assert open_ is not None and open_.offense is not None
        offense = self.other[open_.offense]
        self._finish(event.elapsed_seconds)
        state = state or self.running.state(event.clock_seconds)
        self._start(event.period, event.elapsed_seconds, state, start_type, offense)

    def _as_gained(self, place: int, loser: int) -> State:
        """The game as a team gained the ball it acts with at ``place``, where nothing in the feed says
        when it did: just before the action, or before the first foul ``loser``, the team that had the ball,
        made on it as the defense. A foul in a fight for a loose ball isn't one of those."""
        state = self.before[place]
        for at in range(place - 1, -1, -1):
            event = self.actions[at]
            if event.period != state.period or (
                event.action_type in _BALL_ACTIONS and not self._is_technical(at)
            ):
                break
            if (
                event.action_type == events.FOUL
                and event.team_id == loser
                and event.sub_type in TEAM_FOULS
                and event.sub_type != LOOSE_BALL
            ):
                state = self.before[at]
        return state

    def _is_technical(self, place: int) -> bool:
        """Whether an action is the free throw of a technical foul, which is no part of the play."""
        trip = self.trip_of_shot.get(place)
        return trip is not None and trip.is_technical

    def _new_chance(self, seconds: float, start_type: str) -> Chance:
        open_ = self.open
        assert open_ is not None
        open_.chance = Chance(seconds, start_type)
        open_.waiting_for = _PLAY
        open_.trip = None
        open_.jump = None
        open_.own_foul = None
        return open_.chance

    def _lose_tip(self) -> None:
        """End the open possession at the jump ball the defense won, with no turnover charged."""
        open_ = self.open
        assert open_ is not None and open_.chance is not None and open_.jump is not None
        jump = open_.jump
        tip = self.actions[jump]
        self._close_chance(open_.chance, jump, tip.elapsed_seconds, JUMP_BALL)
        self._pass_ball(tip, DEAD_BALL, self.before[jump])

    def _give_ball(self, team_id: int, place: int, event: Event, foul: int | None = None) -> Chance:
        """Make sure the team has the ball and a chance in play, before an action of its own.

        ``foul`` is the place of the foul that gave the team the free throw it is about to shoot.
        """
        open_ = self.open
        assert open_ is not None
        if open_.offense is None:
            open_.offense = team_id
        if open_.offense != team_id and open_.jump is not None and open_.chance is not None:
            self._lose_tip()
            open_ = self.open
            assert open_ is not None
        elif open_.offense != team_id:
            state = self._as_gained(place, self.other[team_id])
            if open_.waiting_for == _REBOUND:
                # The defense came away with a miss, and the feed has no rebound for it.
                self.built.no_rebound += 1
                start_type = DEFENSIVE_REBOUND
            elif open_.waiting_for == _FREE_THROWS:
                # Free throws the feed never finished.
                start_type = DEAD_BALL
            else:
                if foul is None:
                    # An offensive foul the scorer charged no turnover for.
                    foul = open_.own_foul
                at, end_type = place, UNLOGGED
                if foul is not None and self.actions[foul].team_id == open_.offense:
                    at, end_type, state = foul, OWN_FOUL, self.before[foul + 1]
                else:
                    self.built.breaks.append(event.action_number)
                start_type = DEAD_BALL
                if open_.chance is not None:
                    self._close_chance(open_.chance, at, self.actions[at].elapsed_seconds, end_type)
            self._pass_ball(event, start_type, state)
            open_ = self.open
            assert open_ is not None
        # The offense acts: a jump ball it lost before this cost it nothing, or is in its turnover. So
        # with a foul of its own.
        open_.jump = None
        open_.own_foul = None
        if open_.chance is None:
            if open_.waiting_for == _REBOUND:
                # The offense kept a miss, and the feed has no rebound for it.
                self.built.no_rebound += 1
                self._new_chance(open_.chances[-1].end_seconds, OFFENSIVE_REBOUND)
            else:
                self._new_chance(
                    open_.chances[-1].end_seconds if open_.chances else open_.start_seconds, DEAD_BALL
                )
        assert open_.chance is not None
        return open_.chance

    def _feed_view(self, event: Event) -> None:
        """Count the action if the feed names another team with the ball than the builder has."""
        open_ = self.open
        said = event.extra.get("possession")
        if open_ is not None and open_.offense is not None and said and said != open_.offense:
            self.built.feed_disagreements += 1

    # --- the actions

    def run(self) -> Built:
        period = None
        for place, event in enumerate(self.actions):
            if event.period != period:
                if period is not None:
                    self._end_period(period)
                period = event.period
                start = float(events.period_start_seconds(period))
                self.running.start_period(period)
                state = self.running.state(float(events.period_seconds(period)))
                self._start(period, start, state, PERIOD_START, None)
            before = self.running.state(event.clock_seconds)
            self.before.append(before)
            # The rule's answer, before a foul is counted, against the feed's tag on the foul.
            if (
                event.action_type == events.FOUL
                and event.sub_type in TEAM_FOULS
                and event.team_id is not None
                and before.in_penalty(event.team_id) != event.has(IN_PENALTY)
            ):
                self.built.penalty_disagreements += 1
            self.running.add(event)
            self._act(place, event)
        if period is not None:
            self._end_period(period)
        places = {id(open_): place for place, (open_, _) in enumerate(self.finished)}
        self.built.possessions = [possession for _, possession in self.finished]
        self.built.possession_of = [
            places.get(id(owner)) if owner is not None else None for owner in self.owner
        ]
        return self.built

    def _mark(self, place: int) -> None:
        open_ = self.open
        if open_ is not None:
            self.owner[place] = open_
            open_.places.append(place)

    def _act(self, place: int, event: Event) -> None:
        kind = event.action_type
        if kind in _BALL_ACTIONS and event.team_id not in self.other:
            self.built.outside.append(event.action_number)
            self._mark(place)
            return
        if kind in (events.SHOT, events.HEAVE):
            self._shot(place, event)
        elif kind == events.TURNOVER:
            self._turnover(place, event)
        elif kind == events.FREE_THROW:
            self._free_throw(place, event)
        elif kind == events.REBOUND:
            self._rebound(place, event)
        elif kind == events.FOUL:
            self._foul(place, event)
        elif kind == events.JUMP_BALL:
            self._jump_ball(place, event)
        else:
            self._mark(place)

    def _shot(self, place: int, event: Event) -> None:
        assert event.team_id is not None
        self._feed_view(event)
        chance = self._give_ball(event.team_id, place, event)
        open_ = self.open
        assert open_ is not None
        self._mark(place)
        made = bool(event.is_made)
        self._close_chance(chance, place, event.elapsed_seconds, MADE_FG if made else MISSED_FG)
        if event.action_type == events.HEAVE:
            # A heave the feed keeps apart is the team's: a missed three with no shooter and no zone.
            chance.shot_value = 3
        else:
            chance.player_id = event.player_id
            chance.zone = events.shot_zone(event)
            chance.shot_value = event.shot_value
        chance.is_made = made
        chance.is_heave = is_heave(event)
        chance.points = event.points
        if made:
            chance.assist_player_id = event.assist_player_id
        else:
            chance.block_player_id = event.block_player_id
        trip = self.and_one.get(place) if made else None
        if trip is not None:
            foul = self.actions[trip.foul] if trip.foul is not None else None
            chance.is_shooting_foul = foul is None or foul.sub_type == SHOOTING
            if foul is not None and chance.is_shooting_foul:
                chance.foul_player_id = foul.player_id
            open_.waiting_for, open_.trip = _FREE_THROWS, trip
        elif made:
            self._pass_ball(event, MADE_SHOT)
        else:
            open_.waiting_for = _REBOUND

    def _take_back(self, event: Event) -> None:
        """Give the ball back to the team that just shot, for a turnover it made on that play.

        A lane violation or a goaltending call on a made shot or a free throw is logged after the score,
        when the ball has already been passed to the other team.
        """
        open_ = self.open
        assert open_ is not None
        if open_.offense is None or open_.offense == event.team_id or open_.chances or not self.finished:
            return
        before, possession = self.finished[-1]
        if before.offense != event.team_id or before.period != event.period:
            return
        apart = abs(possession.end_seconds - event.elapsed_seconds)
        scored = possession.end_type in (MADE_FG, FREE_THROWS) and apart == 0
        # A shot clock violation or an offensive foul after a miss: the scorer gives the rebound to the
        # defending team and still charges the turnover.
        missed = (
            possession.end_type == MISSED_FG
            and possession.chances[-1].rebound_type == TEAM_DEFENSIVE
            and apart <= SAME_PLAY_SECONDS
        )
        if not scored and not missed:
            return
        self.finished.pop()
        for place in open_.places:
            self.owner[place] = before
        before.places += open_.places
        before.waiting_for, before.trip, before.chance = _PLAY, None, None
        self.open = before

    def _turnover(self, place: int, event: Event) -> None:
        assert event.team_id is not None
        open_ = self.open
        assert open_ is not None
        if (
            event.sub_type != LANE_VIOLATION
            and open_.trip is not None
            and open_.waiting_for == _FREE_THROWS
            and open_.offense == event.team_id
            and open_.trip.shots[-1] > place
        ):
            # A turnover logged before free throws the team still has to shoot, as for a foul of its
            # own after its basket counted. It ends the possession once they are shot.
            open_.held.append(place)
            return
        self._take_back(event)
        self._feed_view(event)
        chance = self._give_ball(event.team_id, place, event)
        self._mark(place)
        self._close_chance(chance, place, event.elapsed_seconds, TURNOVER)
        chance.player_id = event.player_id
        chance.steal_player_id = event.steal_player_id
        chance.turnover_type = LIVE if event.steal_player_id is not None else DEAD
        if event.sub_type == LANE_VIOLATION and self._shoots_on(place, event):
            # A lane violation on a free throw that isn't the last costs that free throw only.
            self._new_chance(event.elapsed_seconds, DEAD_BALL)
        else:
            self._pass_ball(event, LIVE_TURNOVER if chance.turnover_type == LIVE else DEAD_BALL)

    def _shoots_on(self, place: int, event: Event) -> bool:
        """Whether the team's next play after a turnover is a free throw in the same stoppage."""
        for later in range(place + 1, len(self.actions)):
            other = self.actions[later]
            if other.period != event.period or other.clock_seconds != event.clock_seconds:
                return False
            if other.action_type == events.FREE_THROW and not self.trip_of_shot[later].is_technical:
                return other.team_id == event.team_id
            if other.action_type in (events.SHOT, events.HEAVE, events.TURNOVER):
                return False
        return False

    def _free_throw(self, place: int, event: Event) -> None:
        assert event.team_id is not None
        trip = self.trip_of_shot[place]
        if trip.is_technical:
            self.built.technical_points[event.team_id] += event.points
            return
        open_ = self.open
        assert open_ is not None
        if open_.trip is not trip or open_.offense != event.team_id:
            # The first free throw of a trip that ends the chance in play, at its foul.
            foul = self.actions[trip.foul] if trip.foul is not None else None
            # Only a foul that gives free throws and the ball, or a foul in a fight for a loose ball,
            # can take the ball from the offense with no turnover.
            takes = trip.keeps_ball or (foul is not None and foul.sub_type == LOOSE_BALL)
            chance = self._give_ball(event.team_id, place, event, trip.foul if takes else None)
            open_ = self.open
            assert open_ is not None
            at = trip.foul if trip.foul is not None else place
            self._close_chance(chance, at, self.actions[at].elapsed_seconds, FREE_THROWS)
            chance.player_id = (foul.foul_drawn_player_id if foul is not None else None) or event.player_id
            if foul is not None and foul.sub_type == SHOOTING:
                chance.is_shooting_foul = True
                chance.foul_player_id = foul.player_id
                chance.shot_value = trip.number if trip.number in (2, 3) else None
                chance.zone = events.ZONE_LABELS.get(foul.area or "")
                chance.other_foul_actions = [
                    number for number in chance.other_foul_actions if number != foul.action_number
                ]
            open_.waiting_for, open_.trip = _FREE_THROWS, trip
        self._mark(place)
        chance = open_.chances[-1]
        chance.fta += 1
        chance.ftm += bool(event.is_made)
        chance.points += event.points
        if self.floor.stretch_of[place] != chance.stretch:
            chance.is_sub_during_fts = True
        if place != trip.shots[-1] or not trip.is_complete:
            # More to come, or a trip the feed never finished: what follows says who has the ball.
            return
        open_.trip = None
        if open_.held:
            held, open_.held = open_.held, []
            for at in held:
                self._turnover(at, self.actions[at])
            return
        after = self.and_one.get(place)
        if after is not None:
            # A foul after the made free throw gives more of them, on the same chance.
            open_.waiting_for, open_.trip = _FREE_THROWS, after
        elif trip.keeps_ball:
            self._new_chance(event.elapsed_seconds, DEAD_BALL)
        elif event.is_made:
            self._pass_ball(event, MADE_SHOT)
        else:
            open_.waiting_for = _REBOUND

    def _rebound(self, place: int, event: Event) -> None:
        assert event.team_id is not None
        open_ = self.open
        assert open_ is not None
        dead = event.has(events.DEAD_BALL)
        source = self.place_of.get(event.extra.get("shot_action_number", -1))
        if source is not None and self.actions[source].action_type == events.FREE_THROW:
            trip = self.trip_of_shot[source]
            if trip.is_technical or trip.keeps_ball or source != trip.shots[-1] or not trip.is_complete:
                # The rebound of a free throw that leaves the ball dead.
                self._mark(place)
                return
        if open_.waiting_for != _REBOUND or open_.offense is None:
            # The rebound of a missed first free throw, or one that follows no miss.
            self._mark(place)
            if not dead:
                self.built.stray_rebounds += 1
            return
        chance = open_.chances[-1]
        offensive = event.team_id == open_.offense
        self._mark(place)
        if not dead:
            # A dead-ball rebound is dropped: the box score doesn't count it.
            if event.player_id is not None:
                chance.rebound_type = events.OFFENSIVE if offensive else events.DEFENSIVE
            else:
                chance.rebound_type = TEAM_OFFENSIVE if offensive else TEAM_DEFENSIVE
            chance.rebound_player_id = event.player_id
            if (event.sub_type == events.OFFENSIVE) != offensive:
                self.built.rebound_kind_disagreements += 1
        if offensive:
            self._new_chance(event.elapsed_seconds, DEAD_BALL if dead else OFFENSIVE_REBOUND)
        else:
            live = event.player_id is not None and not dead
            self._pass_ball(event, DEFENSIVE_REBOUND if live else DEAD_BALL)

    def _foul(self, place: int, event: Event) -> None:
        open_ = self.open
        assert open_ is not None
        self._mark(place)
        kind = event.sub_type
        if kind in events.OFFENSIVE_FOULS and event.team_id == open_.offense and open_.chance is not None:
            open_.own_foul = place
        if kind not in TEAM_FOULS:
            return
        if kind == SHOOTING and place in self.trip_of_foul:
            # The shooting foul of the chance it ends.
            return
        chance = open_.chance if open_.chance is not None else (open_.chances[-1] if open_.chances else None)
        if chance is None:
            return
        if open_.chance is None and open_.offense is not None and event.team_id != open_.offense:
            # A foul by the defense after the chance ended, as on a made shot or in a fight for a
            # rebound.
            chance.other_foul_actions.append(event.action_number)
        elif open_.chance is not None:
            chance.seen_fouls.append((event.action_number, event.team_id))

    def _jump_ball(self, place: int, event: Event) -> None:
        open_ = self.open
        assert open_ is not None
        self._mark(place)
        team_id = event.team_id
        if team_id not in self.other:
            return
        if open_.offense is None:
            # The tip that starts a period. After any other jump ball, the next action says who has
            # the ball.
            if event.extra.get("descriptor") == START_OF_PERIOD:
                open_.offense = team_id
        elif open_.chance is not None and open_.waiting_for == _PLAY:
            # The defense comes away with the ball. The scorer often charges a turnover for it, in the
            # action that follows, so the possession ends here only if the defense is the next to act.
            open_.jump = place if team_id != open_.offense else None

    def _end_period(self, period: int) -> None:
        open_ = self.open
        if open_ is None:
            return
        end = float(events.period_start_seconds(period) + events.period_seconds(period))
        if open_.jump is not None and open_.chance is not None:
            self._lose_tip()
            open_ = self.open
            assert open_ is not None
        chance = open_.chance
        if chance is not None and open_.offense is not None and chance.start_seconds < end:
            # The period ran out on a chance in play.
            self._close_chance(chance, None, end, PERIOD_END)
        self._finish(end)


def build(log: EventLog, floor: Floor, home_team_id: int, away_team_id: int) -> Built:
    """The possessions and chances of one game, from its actions and the ten players on each."""
    return _Walk(log, floor, home_team_id, away_team_id).run()
