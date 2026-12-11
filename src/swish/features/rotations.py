"""B13 of the catalog at stage 2: each team's past rotations, and who comes on for whom.

The design is in the Minutes and rotation tab, under "Part 4: when". Stage 2 builds a game's
rotation from one the team has played, a template, edited for tonight's roster and minutes. What
was chosen here is in docs/decisions/2026-12-11-rotation-templates.md.

**A rotation** is who a team had on the floor through the regulation of one game, on the clock the
simulator moves by: ``STEPS`` half-minute steps. A substitution is moved to the half minute, as the
simulator's own replay of a game moves it: a step's five is the five on the floor at its middle.
It is kept as each player's spells, the step he came on at and the step he went off at.

**The library** is the table ``Rotations``: for each of tonight's two teams, the rotations of its
games of this season and last that were known at the cutoff, the preseason's left out, oldest
first, each with who was available that night and how far apart the game ended. It is read fresh
for each game, not as of the latest Monday: a team's last game is the rotation most like
tonight's. A game with a step that hasn't five players, as where its play-by-play is short, is
left out. Only the newest ``LIBRARY_GAMES`` of a team are kept.

**Substitution pairs (B13)** are counted from the same rotations: for each player who left the
floor, how often each teammate came on at the same step. Where two leave and two come on, the
play-by-play doesn't say who came on for whom, and each of the two is counted as half. A game
counts by its age in the team's games, by the entry's half-life, and each offseason since as
``offseason_games`` more. The counts are in the table, by team, the player leaving and the player
coming on, with how often the player left. The prior, how alike two players' positions are, is the
model's to add: it has tonight's position scores.

The numbers the rotation model (``swish.models.rotation``) is tuned by are in this feature's entry
and handed on as values, as the weights of a five's effects are.
"""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date

from swish.features import fits, queries
from swish.features.arithmetic import REGULATION_SECONDS, games_ago, recency_weights
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.offense import OFFSEASON_GAMES
from swish.features.tables import Given, Table

# The clock the simulator moves by: half-minute steps, and how many regulation has.
STEP_SECONDS = 30
STEPS = REGULATION_SECONDS // STEP_SECONDS
ON_THE_FLOOR = 5
# The library holds this season's games and last season's, and of them a team's newest this many.
SEASONS = 2
LIBRARY_GAMES = 82

# The numbers the rotation model is tuned by, which this feature hands on as values: the half-life
# a template's weight falls by, in the team's games, what a template's weight is multiplied by for
# each of its starters who doesn't start tonight and for each of its top reserves who isn't in
# uniform, how much of a player's night-to-night spread a template's minutes are drawn with, and
# how many substitutions the position prior counts for when a replacement is chosen.
TEMPLATE_HALF_LIFE = "template_half_life"
STARTER_OUT = "starter_out"
RESERVE_OUT = "reserve_out"
SPREAD_SCALE = "spread_scale"
PAIR_K = "pair_k"
MODEL_NUMBERS = (TEMPLATE_HALF_LIFE, STARTER_OUT, RESERVE_OUT, SPREAD_SCALE, PAIR_K)

# A spell: the player, the step he came on at, and the step he went off at, which is one past the
# last he played.
Spell = tuple[int, int, int]


@dataclass(frozen=True)
class Rotation:
    """One team's regulation of one game it played: each player's spells in the order of the step
    they began at and then the player, who was available that night, and how far apart the game
    ended."""

    game_id: str
    game_date: date
    season: int
    margin: int
    spells: tuple[Spell, ...]
    available: tuple[int, ...]

    def fives(self) -> list[list[int]]:
        """Who was on the floor at each step, in the order of the players' IDs."""
        on: list[list[int]] = [[] for _ in range(STEPS)]
        for player_id, start, stop in self.spells:
            for step in range(start, stop):
                on[step].append(player_id)
        return [sorted(five) for five in on]

    @property
    def starters(self) -> tuple[int, ...]:
        """The five on the floor at the tip."""
        return tuple(sorted(player_id for player_id, start, _ in self.spells if start == 0))

    def steps_of(self) -> dict[int, int]:
        """How many steps each player who entered was on the floor for."""
        played: defaultdict[int, int] = defaultdict(int)
        for player_id, start, stop in self.spells:
            played[player_id] += stop - start
        return dict(played)


@dataclass(frozen=True)
class Rotations(Table):
    """The library of tonight's two teams, by team: each one's rotations, oldest first. And the
    substitution pairs (B13): by team, the player leaving the floor and the player coming on, how
    often the second came on as the first left, each game counted by its age, with how often each
    player left under ``left``."""

    by_team: dict[int, tuple[Rotation, ...]]
    came_on: dict[int, dict[int, dict[int, float]]]
    left: dict[int, dict[int, float]]


def spells_of(fives: Sequence[Sequence[int]]) -> tuple[Spell, ...]:
    """Each player's spells from who was on the floor at each step."""
    began: dict[int, int] = {}
    spells: list[Spell] = []
    before: set[int] = set()
    for step, five in enumerate((*fives, ())):
        now = set(five)
        for player_id in before - now:
            spells.append((player_id, began.pop(player_id), step))
        for player_id in now - before:
            began[player_id] = step
        before = now
    return tuple(sorted(spells, key=lambda spell: (spell[1], spell[0])))


def on_the_grid(stints: Sequence[tuple[float, float, Sequence[int]]]) -> list[list[int]] | None:
    """Who a team had on the floor at each step of regulation, from its stints: each one's start
    and end in seconds from the tip, and its five. A step's five is the one on the floor at its
    middle. None where a step has no stint or its stint hasn't five players."""
    fives: list[list[int]] = []
    place = 0
    ordered = sorted(stints, key=lambda stint: stint[0])
    for step in range(STEPS):
        middle = step * STEP_SECONDS + STEP_SECONDS / 2
        while place < len(ordered) and ordered[place][1] <= middle:
            place += 1
        if place == len(ordered) or ordered[place][0] > middle:
            return None
        five = sorted(set(ordered[place][2]))
        if len(five) != ON_THE_FLOOR:
            return None
        fives.append(five)
    return fives


def _library(asked: Asked) -> dict[int, tuple[Rotation, ...]]:
    game = asked.game
    teams = (game.home_team_id, game.away_team_id)
    seasons = (game.season - SEASONS + 1, game.season)
    available: defaultdict[tuple[str, int], list[int]] = defaultdict(list)
    for game_id, team_id, player_id in asked.known.rows(queries.ROTATION_AVAILABLE, [*seasons, *teams]):
        available[game_id, team_id].append(int(player_id))
    stints: defaultdict[tuple[str, int], list[tuple[float, float, Sequence[int]]]] = defaultdict(list)
    facts: dict[str, tuple[int, date, int]] = {}
    for game_id, season, day, home, away, margin, start, end, home_five, away_five in asked.known.rows(
        queries.ROTATION_STINTS, [*seasons, *teams, REGULATION_SECONDS]
    ):
        facts[game_id] = (int(season), day, int(margin or 0))
        for team_id, five in ((home, home_five), (away, away_five)):
            if team_id in teams:
                stints[game_id, int(team_id)].append((float(start), float(end), five))
    found: defaultdict[int, list[Rotation]] = defaultdict(list)
    # The statement gives the games in the order they were played, and a dictionary keeps it.
    for (game_id, team_id), played in stints.items():
        fives = on_the_grid(played)
        if fives is None:
            continue
        season, day, margin = facts[game_id]
        found[team_id].append(
            Rotation(
                game_id, day, season, margin, spells_of(fives), tuple(sorted(available[game_id, team_id]))
            )
        )
    return {team_id: tuple(found[team_id][-LIBRARY_GAMES:]) for team_id in sorted(teams)}


def pairs_of(
    rotations: Sequence[Rotation], weights: Sequence[float]
) -> tuple[dict[int, dict[int, float]], dict[int, float]]:
    """How often each teammate came on as each player left, by the player leaving and the one
    coming on, and how often each player left, from a team's rotations with a weight for each.
    Where several come on at a step, each player leaving counts them in equal parts."""
    came_on: defaultdict[int, defaultdict[int, float]] = defaultdict(lambda: defaultdict(float))
    left: defaultdict[int, float] = defaultdict(float)
    for rotation, weight in zip(rotations, weights, strict=True):
        off: defaultdict[int, list[int]] = defaultdict(list)
        on: defaultdict[int, list[int]] = defaultdict(list)
        for player_id, start, stop in rotation.spells:
            if start > 0:
                on[start].append(player_id)
            if stop < STEPS:
                off[stop].append(player_id)
        for step, leaving in off.items():
            for player_id in leaving:
                left[player_id] += weight
                for other in on[step]:
                    came_on[player_id][other] += weight / len(on[step])
    return (
        {
            player_id: {other: round(count, fits.DECIMALS) for other, count in sorted(others.items())}
            for player_id, others in sorted(came_on.items())
        },
        {player_id: round(count, fits.DECIMALS) for player_id, count in sorted(left.items())},
    )


@feature("B13", tuned=(OFFSEASON_GAMES, *MODEL_NUMBERS))
def substitution_pairs(asked: Asked) -> Iterator[Value | Given]:
    """Substitution pairs (B13), with the rotations they are counted from.

    Gives the table ``Rotations``: each of tonight's two teams' rotations of this season and last,
    on the half-minute grid, and how often each teammate has come on as each player left the
    floor, a game counted by its age in the team's games. No table is given where neither team
    has a game with its play-by-play loaded. With it are the numbers the rotation model is tuned
    by, each under its own name, as the registry has them.
    """
    for name in MODEL_NUMBERS:
        yield asked.value(name, asked.tuned(name))
    library = _library(asked)
    if not any(library.values()):
        return
    came_on, left = {}, {}
    for team_id, rotations in library.items():
        ages = games_ago(
            [rotation.season for rotation in rotations], asked.game.season, asked.tuned(OFFSEASON_GAMES)
        )
        weights = recency_weights(ages, asked.settings.half_life_games)
        came_on[team_id], left[team_id] = pairs_of(rotations, weights)
    yield asked.table(Rotations(library, came_on, left))
