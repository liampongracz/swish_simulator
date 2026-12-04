"""The state of a game at any point of its play-by-play.

One place works out the score, each team's fouls toward the penalty and each player's personal fouls,
so that the possession builder, the feature builder and the tests ask the same function and none of
them keeps a count of its own. A player's time on the floor comes from his spells.

The penalty, by the NBA's rule: a team's fifth foul in a quarter gives free throws, its fourth in an
overtime, and its second in the last two minutes of any period. Offensive fouls, double fouls and
technical fouls don't count toward it. Measured against the feed's own penalty tag, the rule disagrees
on about four fouls a season.

Nothing here opens a file or the database.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from swish.parsers.sources import events
from swish.parsers.sources.events import Event, EventLog
from swish.parsers.sources.rotation import Rotation

# A team is in the penalty once it has this many fouls in a quarter, or in an overtime, or this many
# in the last two minutes of a period.
QUARTER_FOULS = 4
OVERTIME_FOULS = 3
LATE_SECONDS = 120.0
LATE_FOULS = 1

DOUBLE_PERSONAL = "double_personal"
# The fouls that count toward the penalty.
TEAM_FOULS = events.PERSONAL_FOULS - events.OFFENSIVE_FOULS - {DOUBLE_PERSONAL}


@dataclass(frozen=True)
class State:
    """A game at one moment of a period."""

    period: int
    # Left in the period.
    clock_seconds: float
    # Each team's points.
    scores: dict[int, int]
    # Each team's fouls toward the penalty in the period, and those of them in its last two minutes.
    team_fouls: dict[int, int]
    late_team_fouls: dict[int, int]
    # Each player's personal fouls in the game.
    player_fouls: dict[int, int]

    def margin(self, team_id: int) -> int:
        """How far ahead the team is. Negative when it is behind."""
        return 2 * self.scores.get(team_id, 0) - sum(self.scores.values())

    def in_penalty(self, team_id: int) -> bool:
        """Whether the team's next foul gives free throws."""
        limit = QUARTER_FOULS if self.period <= events.QUARTERS else OVERTIME_FOULS
        if self.team_fouls.get(team_id, 0) >= limit:
            return True
        return self.clock_seconds <= LATE_SECONDS and self.late_team_fouls.get(team_id, 0) >= LATE_FOULS


class Running:
    """The state kept while a game's actions are walked in order."""

    def __init__(self, team_ids: Iterable[int]) -> None:
        self.scores = dict.fromkeys(team_ids, 0)
        self.period = 0
        self.team_fouls: dict[int, int] = {}
        self.late_team_fouls: dict[int, int] = {}
        self.player_fouls: dict[int, int] = {}

    def start_period(self, period: int) -> None:
        """Team fouls start again in every period. Scores and personal fouls carry on."""
        self.period = period
        self.team_fouls = {}
        self.late_team_fouls = {}

    def add(self, event: Event) -> None:
        if event.period != self.period:
            self.start_period(event.period)
        team_id = event.team_id
        if event.points and team_id in self.scores:
            self.scores[team_id] += event.points
        if event.action_type != events.FOUL or team_id is None:
            return
        if event.sub_type in events.PERSONAL_FOULS and event.player_id is not None:
            self.player_fouls[event.player_id] = self.player_fouls.get(event.player_id, 0) + 1
        if event.sub_type in TEAM_FOULS:
            self.team_fouls[team_id] = self.team_fouls.get(team_id, 0) + 1
            if event.clock_seconds <= LATE_SECONDS:
                self.late_team_fouls[team_id] = self.late_team_fouls.get(team_id, 0) + 1

    def state(self, clock_seconds: float) -> State:
        """The state now, with that much left in the period."""
        return State(
            period=self.period,
            clock_seconds=clock_seconds,
            scores=dict(self.scores),
            team_fouls=dict(self.team_fouls),
            late_team_fouls=dict(self.late_team_fouls),
            player_fouls=dict(self.player_fouls),
        )


def states(log: EventLog, home_team_id: int, away_team_id: int) -> list[State]:
    """The state just before each action of the log, in the log's order.

    The first action of a period sees no team fouls. An action's own points and its own foul are in
    the state of the action after it.
    """
    running = Running((home_team_id, away_team_id))
    found = []
    for event in log.events:
        if event.period != running.period:
            running.start_period(event.period)
        found.append(running.state(event.clock_seconds))
        running.add(event)
    return found


def seconds_played(spells: Rotation, player_id: int, elapsed_seconds: float) -> float:
    """The player's time on the floor in the game up to a moment, in seconds."""
    return sum(
        min(spell.out_seconds, elapsed_seconds) - spell.in_seconds
        for spell in spells.spells
        if spell.player_id == player_id and spell.in_seconds < elapsed_seconds
    )


def seconds_since_entering(spells: Rotation, player_id: int, elapsed_seconds: float) -> float | None:
    """How long the player has been on the floor without a rest. None when he isn't on it.

    A player who stays on from one period to the next has one spell in the rotation, so the break
    between periods is no rest.
    """
    for spell in spells.spells:
        if spell.player_id == player_id and spell.in_seconds <= elapsed_seconds < spell.out_seconds:
            return elapsed_seconds - spell.in_seconds
    return None
