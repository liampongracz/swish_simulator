"""The box score test: what a game's actions, possessions and chances must add up to.

A game's event tables load only when every check here passes, along with the checks the earlier steps
ran: five players a side, each player's time on the floor, each player's counts, and possessions that
alternate. Counts must be equal. The one tolerance is on the feed's own view of who has the ball.

A line of the corrections file can accept one named difference: a team's rebounds or turnovers that
differ by the numbers the line gives, or a break in alternation at the action it names. A check whose
every difference is accepted passes, and says what was accepted.

Each check gives its name, whether it passed and, where it didn't, the numbers that differ: the box
score's first, then the parser's.

Nothing here opens a file or the database.
"""

from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from swish.parsers import corrections, possessions
from swish.parsers.checks import Check
from swish.parsers.corrections import NO_LINES, Hand, Numbers, Subject
from swish.parsers.possessions import Built
from swish.parsers.sources import events
from swish.parsers.sources.events import EventLog
from swish.parsers.sources.stats_events import StatsLog

# How many shots and turnovers a game the feed may give to the team the builder doesn't have with the
# ball. A starting value: over six seasons no game has more than two.
FEED_VIEW_LIMIT = 5
# How many differences a check spells out.
SPELLED_OUT = 5


@dataclass(frozen=True)
class TeamLine:
    """What the box score and the summary say of one team beyond its players' lines."""

    team_id: int
    points: int
    # Points in each period, where a summary gives them.
    period_points: tuple[int, ...] | None
    # Rebounds and turnovers charged to the team and to no player, where a summary gives them.
    team_rebounds: int | None
    team_turnovers: int | None


def _by_team(name: str, differ: dict[str, list[int]], hand: Hand) -> Check:
    """A check of one number a team, less the differences a line of the corrections file accepts."""
    found: dict[Subject, Numbers] = {(int(team),): (box, actions) for team, (box, actions) in differ.items()}
    waived = {str(team) for (team,) in hand.waive(name, found)}
    left = {team: numbers for team, numbers in differ.items() if team not in waived}
    accepted = {team: numbers for team, numbers in differ.items() if team in waived}
    return Check(name, not left, left or ({"waived": accepted} if accepted else None))


def team_points(log: EventLog, lines: list[TeamLine]) -> Check:
    """Each team's points from the actions, for the game and by period."""
    scored: dict[int, dict[int, int]] = {}
    for event in log.events:
        if event.points and event.team_id is not None:
            by_period = scored.setdefault(event.team_id, {})
            by_period[event.period] = by_period.get(event.period, 0) + event.points
    differ: dict[str, Any] = {}
    for line in lines:
        mine = scored.get(line.team_id, {})
        if sum(mine.values()) != line.points:
            differ[str(line.team_id)] = {"game": [line.points, sum(mine.values())]}
        elif line.period_points is not None:
            counted = [mine.get(period, 0) for period in range(1, len(line.period_points) + 1)]
            if counted != list(line.period_points):
                differ[str(line.team_id)] = {"by_period": [list(line.period_points), counted]}
    return Check("team_points", not differ, differ or None)


def team_rebounds(log: EventLog, lines: list[TeamLine], hand: Hand = NO_LINES) -> Check:
    """Rebounds charged to a team and to no player.

    The summary counts the dead-ball ones too, the rebound the feed logs after a missed first free
    throw, so they are counted here, though no chance has them.
    """
    counted: dict[int, int] = {}
    for event in log.events:
        if event.action_type == events.REBOUND and event.player_id is None and event.team_id is not None:
            counted[event.team_id] = counted.get(event.team_id, 0) + 1
    differ = {
        str(line.team_id): [line.team_rebounds, counted.get(line.team_id, 0)]
        for line in lines
        if line.team_rebounds is not None and line.team_rebounds != counted.get(line.team_id, 0)
    }
    return _by_team(corrections.TEAM_REBOUNDS, differ, hand)


def team_turnovers(log: EventLog, lines: list[TeamLine], hand: Hand = NO_LINES) -> Check:
    """Turnovers charged to a team and to no player."""
    counted = log.tally().team_turnovers
    differ = {
        str(line.team_id): [line.team_turnovers, counted.get(line.team_id, 0)]
        for line in lines
        if line.team_turnovers is not None and line.team_turnovers != counted.get(line.team_id, 0)
    }
    return _by_team(corrections.TEAM_TURNOVERS, differ, hand)


def alternation(built: Built, hand: Hand = NO_LINES) -> Check:
    """Possessions alternate between the two teams within a period.

    A break is an action of a team the builder doesn't have with the ball. The builder ends the open
    possession there, as unlogged, so the possessions still alternate, and the game is held unless a
    line of the corrections file accepts the break at that action.
    """
    twice = sum(
        one.period == next_.period and one.offense_team_id == next_.offense_team_id
        for one, next_ in pairwise(built.possessions)
    )
    breaks = hand.waive_actions(corrections.ALTERNATION, built.breaks)
    waived = [number for number in built.breaks if number not in breaks]
    if not breaks and not twice:
        return Check("alternation", True, {"waived": waived} if waived else None)
    return Check(
        "alternation",
        False,
        {"breaks_at_actions": breaks[:SPELLED_OUT], "breaks": len(breaks), "same_team_twice": twice},
    )


def possession_points(built: Built, lines: list[TeamLine]) -> Check:
    """Possession points plus technical free throws are the team's score."""
    scored: dict[int, int] = {}
    for possession in built.possessions:
        scored[possession.offense_team_id] = scored.get(possession.offense_team_id, 0) + possession.points
    differ = {}
    for line in lines:
        technical = built.technical_points.get(line.team_id, 0)
        if scored.get(line.team_id, 0) + technical != line.points:
            differ[str(line.team_id)] = [line.points, scored.get(line.team_id, 0), technical]
    return Check("possession_points", not differ, differ or None)


def chance_coverage(log: EventLog, built: Built) -> Check:
    """Every shot, turnover and trip to the line is in exactly one chance."""
    chances = [chance for possession in built.possessions for chance in possession.chances]
    actions = log.events
    shots = [place for place, event in enumerate(actions) if event.action_type in (events.SHOT, events.HEAVE)]
    turnovers = [place for place, event in enumerate(actions) if event.action_type == events.TURNOVER]
    # A trip that follows the team's own score is part of the chance that scored.
    trips = [trip for trip in built.trips if not trip.is_technical]
    free_throws = sum(len(trip.shots) for trip in trips)
    found = {
        "shots": (shots, sorted(c.end_place for c in chances if c.is_shot and c.end_place is not None)),
        "turnovers": (
            turnovers,
            sorted(
                c.end_place for c in chances if c.end_type == possessions.TURNOVER and c.end_place is not None
            ),
        ),
    }
    differ: dict[str, list[int]] = {
        name: [len(logged), len(in_chances)]
        for name, (logged, in_chances) in found.items()
        if logged != in_chances
    }
    own = sum(trip.shot is None for trip in trips)
    ended = sum(chance.end_type == possessions.FREE_THROWS for chance in chances)
    if own != ended:
        differ["trips"] = [own, ended]
    awarded = sum(chance.fta for chance in chances)
    if free_throws != awarded:
        differ["free_throws"] = [free_throws, awarded]
    return Check("chance_coverage", not differ, differ or None)


def feed_view(built: Built) -> Check:
    """The feed names the team with the ball on each shot and turnover as the builder has it."""
    count = built.feed_disagreements
    return Check("feed_view", count <= FEED_VIEW_LIMIT, count or None)


def scoring_plays(log: EventLog, stats: StatsLog) -> Check:
    """Every scoring play is in the second play-by-play, for the same team, player and points."""

    def scored(actions: Any) -> dict[int, tuple[int | None, int | None, int]]:
        return {
            action.action_number: (action.team_id, action.player_id, action.points)
            for action in actions
            if action.points
        }

    mine, theirs = scored(log.events), scored(stats.events)
    differ = sorted(number for number in set(mine) | set(theirs) if mine.get(number) != theirs.get(number))
    return Check("scoring_plays", not differ, differ[:SPELLED_OUT] or None)


def notes(built: Built) -> list[Check]:
    """What the builder counted on the way that holds nothing: where the feed's own tags and rows
    don't fit the rules."""
    found = []
    if built.penalty_disagreements:
        found.append(Check("penalty_tags", False, built.penalty_disagreements))
    rebounds = {
        "misses_with_no_rebound": built.no_rebound,
        "rebounds_after_no_miss": built.stray_rebounds,
        "kind_differs": built.rebound_kind_disagreements,
    }
    if any(rebounds.values()):
        found.append(Check("rebound_rows", False, {name: count for name, count in rebounds.items() if count}))
    if built.trips_without_foul:
        found.append(Check("free_throw_fouls", False, built.trips_without_foul))
    return found


def run(log: EventLog, built: Built, lines: list[TeamLine], hand: Hand = NO_LINES) -> list[Check]:
    """The checks of the test that the earlier steps haven't run. A game passes when all are ok.
    ``hand`` is the game's lines of the corrections file."""
    return [
        team_points(log, lines),
        team_rebounds(log, lines, hand),
        team_turnovers(log, lines, hand),
        possession_points(built, lines),
        chance_coverage(log, built),
        feed_view(built),
    ]
