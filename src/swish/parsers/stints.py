"""Stints: the stretches of a game with the same ten players, and what each one counts.

The stretches come from who is on the floor. A new one starts at every change of players and at the
start of every period. A stint counts the possessions that ended in it and their points, so free
throws count for the stint on the floor at the foul, and a technical foul's free throw counts for none.

A stretch with no game time is dropped. One that a possession still ended in is a problem, and holds
the game.

Nothing here opens a file or the database.
"""

from dataclasses import dataclass

from swish.parsers.on_floor import Floor
from swish.parsers.possessions import Built
from swish.parsers.sources.events import EventLog


@dataclass(frozen=True)
class Stint:
    """One stint, as a row of core.stints."""

    # Its order in the game, from 1.
    seq: int
    period: int
    start_seconds: float
    end_seconds: float
    # Each team's five, in order of player ID.
    home: tuple[int, ...]
    away: tuple[int, ...]
    home_possessions: int
    away_possessions: int
    home_points: int
    away_points: int
    # The home team's margin as the stint starts.
    start_margin: int


@dataclass(frozen=True)
class Stints:
    """The stints of one game."""

    stints: tuple[Stint, ...]
    # For each stretch of the floor, the place of its stint in ``stints``. None for a dropped stretch.
    stint_of: tuple[int | None, ...]
    # Stretches with no game time that a possession ended in, in words.
    problems: tuple[str, ...]


def lineup_key(players: tuple[int, ...]) -> str:
    """A five as one string, the same in every game: the player IDs in order, joined by dashes."""
    return "-".join(str(player_id) for player_id in sorted(players))


def build(log: EventLog, floor: Floor, built: Built, home_team_id: int) -> Stints:
    """The stints of one game, from its stretches on the floor and its possessions."""
    possessions = [[0, 0] for _ in floor.stretches]
    points = [[0, 0] for _ in floor.stretches]
    for possession in built.possessions:
        side = 0 if possession.offense_team_id == home_team_id else 1
        possessions[possession.stretch][side] += 1
        points[possession.stretch][side] += possession.points

    # The home margin as each stretch starts: the score after the last action before it.
    margins = [0] * len(floor.stretches)
    margin, reached = 0, 0
    for event, at in zip(log.events, floor.stretch_of, strict=True):
        while reached < at:
            reached += 1
            margins[reached] = margin
        margin = event.home_score - event.away_score
    for later in range(reached + 1, len(floor.stretches)):
        margins[later] = margin

    stints: list[Stint] = []
    stint_of: list[int | None] = []
    problems = []
    for place, stretch in enumerate(floor.stretches):
        if stretch.seconds <= 0:
            stint_of.append(None)
            if sum(possessions[place]):
                problems.append(
                    f"the stretch at {stretch.start_seconds:,.1f} seconds has no time and "
                    f"{sum(possessions[place])} possessions"
                )
            continue
        stint_of.append(len(stints))
        stints.append(
            Stint(
                seq=len(stints) + 1,
                period=stretch.period,
                start_seconds=stretch.start_seconds,
                end_seconds=stretch.end_seconds,
                home=stretch.home,
                away=stretch.away,
                home_possessions=possessions[place][0],
                away_possessions=possessions[place][1],
                home_points=points[place][0],
                away_points=points[place][1],
                start_margin=margins[place],
            )
        )
    return Stints(tuple(stints), tuple(stint_of), tuple(problems))
