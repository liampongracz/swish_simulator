"""B13 and B9 of the catalog at stage 2: each team's past rotations and who comes on for whom, and
when a team empties its bench.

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

A rotation of the library says the step its team emptied its bench at, where it did, as B9 marks
it below, and no substitution from that step on is counted in the pairs.

**Blowout benching (B9)** is when a team empties its bench: the design's "Emptying the bench", under
"Part 5: game events". What was chosen is in docs/decisions/2026-12-11-emptying-the-bench.md.

- A team's **regulars** in a game are the five who played in it with the most minutes a game over
  the team's last ``BASELINE_GAMES`` games, each over those he played in.
- It **empties its bench** at the step from which none of them is on the floor again, where that is
  in the second half with the team ``LEAST_MARGIN`` points or more ahead or behind.
- A step **at risk** is one of the second half, up to the step the bench was emptied at, with the
  margin that large. The table ``BenchEmptied`` has the share of the steps at risk at which the
  bench was emptied, for a team leading and for one trailing, by the margin and by the minutes
  left. It is the league's, fitted each Monday on the games of this season and last. A cell is
  pulled toward its margin's share over every time by k steps, and that toward the side's own.

The margin at a step is the one on the scoreboard as the last possession before it began.
"""

from collections import defaultdict, deque
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date

from swish.features import fits, queries
from swish.features.arithmetic import REGULATION_SECONDS, games_ago, recency_weights
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.offense import OFFSEASON_GAMES
from swish.features.tables import Given, Table

# The clock the simulator moves by: half-minute steps, and how many regulation has.
STEP_SECONDS = 30
STEPS = REGULATION_SECONDS // STEP_SECONDS
ON_THE_FLOOR = 5
# The last five minutes of regulation, which a close game is closed in (B8).
CLOSING_STEPS = 10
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
    ended. ``emptied`` is the step the team emptied its bench at, as B9 marks it, where it did:
    from there on the game was decided and the rotation isn't the team's usual one.
    ``late_margin`` is the team's own margin with ``CLOSING_STEPS`` steps left, as the stint on the
    floor then began: B8 calls a finish close by it."""

    game_id: str
    game_date: date
    season: int
    margin: int
    spells: tuple[Spell, ...]
    available: tuple[int, ...]
    emptied: int | None = None
    late_margin: int | None = None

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


def library_of(asked: Asked) -> dict[int, tuple[Rotation, ...]]:
    """The rotations of tonight's two teams, by team and oldest first. They are read once for a
    game, whichever feature asks first."""
    return asked.known.once(("the rotations of", asked.game.game_id), lambda: _library(asked))


def _library(asked: Asked) -> dict[int, tuple[Rotation, ...]]:
    game = asked.game
    teams = (game.home_team_id, game.away_team_id)
    seasons = (game.season - SEASONS + 1, game.season)
    available: defaultdict[tuple[str, int], list[int]] = defaultdict(list)
    for game_id, team_id, player_id in asked.known.rows(queries.ROTATION_AVAILABLE, [*seasons, *teams]):
        available[game_id, team_id].append(int(player_id))
    stints: defaultdict[tuple[str, int], list[tuple[float, float, Sequence[int]]]] = defaultdict(list)
    margins: defaultdict[tuple[str, int], list[tuple[float, int]]] = defaultdict(list)
    facts: dict[str, tuple[int, date, int]] = {}
    for (
        game_id, season, day, home, away, margin, start, end, home_five, away_five, home_margin,
    ) in asked.known.rows(queries.ROTATION_STINTS, [*seasons, *teams, REGULATION_SECONDS]):  # fmt: skip
        facts[game_id] = (int(season), day, int(margin or 0))
        for team_id, five, sign in ((home, home_five, 1), (away, away_five, -1)):
            if team_id in teams:
                stints[game_id, int(team_id)].append((float(start), float(end), five))
                margins[game_id, int(team_id)].append((float(start), sign * int(home_margin or 0)))
    found: defaultdict[int, list[Rotation]] = defaultdict(list)
    regulars = Regulars()
    # The statement gives the games in the order they were played, and a dictionary keeps it.
    for (game_id, team_id), played in stints.items():
        fives = on_the_grid(played)
        if fives is None:
            continue
        season, day, margin = facts[game_id]
        emptied = decided_at(fives, margins[game_id, team_id], regulars.of(team_id, fives))
        late = margin_as(margins[game_id, team_id], STEPS - CLOSING_STEPS)
        regulars.add(team_id, fives)
        found[team_id].append(
            Rotation(
                game_id,
                day,
                season,
                margin,
                spells_of(fives),
                tuple(sorted(available[game_id, team_id])),
                emptied,
                late,
            )
        )
    return {team_id: tuple(found[team_id][-LIBRARY_GAMES:]) for team_id in sorted(teams)}


def margin_as(margins: Sequence[tuple[float, int]], step: int) -> int:
    """A team's margin as the stint on the floor at a step began, from when each of the game's
    stints started, in seconds from the tip, and the team's own margin then."""
    middle = step * STEP_SECONDS + STEP_SECONDS / 2
    return next((margin for start, margin in sorted(margins, reverse=True) if start <= middle), 0)


def decided_at(
    fives: Sequence[Sequence[int]], margins: Sequence[tuple[float, int]], regulars: Sequence[int]
) -> int | None:
    """The step a team emptied its bench at in one game, as B9 marks it: the step from which none
    of its regulars is on the floor again, where that is in the second half and the team was
    ``LEAST_MARGIN`` points or more ahead or behind as the stint on the floor then began.
    ``margins`` are when each of the game's stints started, in seconds from the tip, and the
    team's own margin then. None where it didn't."""
    step = emptied_at(fives, regulars)
    if step is None or step < FIRST_STEP:
        return None
    return step if abs(margin_as(margins, step)) >= LEAST_MARGIN else None


def pairs_of(
    rotations: Sequence[Rotation], weights: Sequence[float]
) -> tuple[dict[int, dict[int, float]], dict[int, float]]:
    """How often each teammate came on as each player left, by the player leaving and the one
    coming on, and how often each player left, from a team's rotations with a weight for each.
    Where several come on at a step, each player leaving counts them in equal parts. Nothing is
    counted from the step a team emptied its bench at: who comes on for whom then isn't who does
    in a game still to be won."""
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
            if rotation.emptied is not None and step >= rotation.emptied:
                continue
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
    library = library_of(asked)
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


# B9. A team's regulars are counted over its last this many games.
BASELINE_GAMES = 10
REGULARS = 5
# A bench is emptied only in the second half, and only this many points or more apart.
FIRST_STEP = STEPS // 2
LEAST_MARGIN = 15
# The bands a step at risk is counted in: by the margin, each from its edge up to the next, and by
# the minutes left in regulation.
MARGIN_BANDS = (15, 20, 25, 30)
MINUTES_LEFT_BANDS = (0.0, 2.0, 4.0, 6.0, 9.0, 12.0, 18.0)
LEADING, TRAILING = "leading", "trailing"
SIDES = (LEADING, TRAILING)
# The number the model is handed with the table: the regulars come back where the margin falls
# under it.
MARGIN_CLOSES = "margin_closes"


@dataclass(frozen=True)
class BenchEmptied(Table):
    """When the league's teams have emptied their benches. ``chances`` is by the side, ``LEADING``
    or ``TRAILING``, then the band of the margin and then the band of the minutes left: the
    chance that a team that hasn't emptied its bench does at a half-minute step. ``steps`` is how
    many steps at risk each was counted from, and ``overall`` each side's share over all of them.
    """

    least_margin: int
    first_step: int
    margins: tuple[int, ...]
    minutes_left: tuple[float, ...]
    chances: dict[str, tuple[tuple[float, ...], ...]]
    steps: dict[str, tuple[tuple[int, ...], ...]]
    overall: dict[str, float]


def band_of(number: float, edges: Sequence[float]) -> int:
    """The band a number is in: the last whose edge it has reached, and the first below them all."""
    return max(sum(1 for edge in edges if number >= edge) - 1, 0)


def margins_on_the_grid(possessions: Sequence[tuple[float, int]]) -> list[int]:
    """The home team's margin at each step of regulation, from when each possession began and the
    margin then: the margin as the last possession to begin by the step's start began."""
    margins = []
    place, margin = 0, 0
    ordered = sorted(possessions)
    for step in range(STEPS):
        while place < len(ordered) and ordered[place][0] <= step * STEP_SECONDS:
            margin = ordered[place][1]
            place += 1
        margins.append(margin)
    return margins


def emptied_at(fives: Sequence[Sequence[int]], regulars: Sequence[int]) -> int | None:
    """The step from which none of a team's regulars is on the floor again. None if one of them
    is on the floor at the last step."""
    kept = set(regulars)
    last = max((step for step, five in enumerate(fives) if kept & set(five)), default=-1)
    return last + 1 if last + 1 < len(fives) else None


def at_risk(
    fives: Sequence[Sequence[int]], margins: Sequence[int], regulars: Sequence[int]
) -> list[tuple[int, int, bool]]:
    """A team's steps at risk in one game: the step, the team's margin at it, and whether the
    bench was emptied at it. ``margins`` are the team's own, above 0 where it leads."""
    emptied = emptied_at(fives, regulars)
    found = []
    for step in range(FIRST_STEP, STEPS):
        if emptied is not None and step > emptied:
            break
        if abs(margins[step]) >= LEAST_MARGIN:
            found.append((step, margins[step], step == emptied))
    return found


def cell_of(step: int, margin: int) -> tuple[str, int, int]:
    """The side, the band of the margin and the band of the minutes left a step at risk is
    counted in."""
    return (
        LEADING if margin > 0 else TRAILING,
        band_of(abs(margin), MARGIN_BANDS),
        band_of((STEPS - step) * STEP_SECONDS / 60, MINUTES_LEFT_BANDS),
    )


class Regulars:
    """Each team's regulars as its games go by: the five who play in a game with the most minutes
    a game over the team's last ``BASELINE_GAMES``."""

    def __init__(self) -> None:
        self._games: defaultdict[int, deque[dict[int, int]]] = defaultdict(
            lambda: deque(maxlen=BASELINE_GAMES)
        )

    def of(self, team_id: int, fives: Sequence[Sequence[int]]) -> tuple[int, ...]:
        """The team's regulars in one game, from the games added before it. With none added they
        are the five who started."""
        order = self.ranked(team_id, fives)
        return tuple(sorted(order[:REGULARS])) if order else tuple(sorted(fives[0]))

    def ranked(self, team_id: int, fives: Sequence[Sequence[int]]) -> list[int]:
        """The players who played in one game, the one with the most minutes a game over the
        games added before it first. Empty with none added."""
        played: defaultdict[int, list[int]] = defaultdict(list)
        for game in self._games[team_id]:
            for player_id, steps in game.items():
                played[player_id].append(steps)
        if not played:
            return []
        active = sorted({player_id for five in fives for player_id in five})
        usual = {player_id: sum(played[player_id]) / len(played[player_id]) for player_id in played}
        return sorted(active, key=lambda player_id: (-usual.get(player_id, 0.0), player_id))

    def add(self, team_id: int, fives: Sequence[Sequence[int]]) -> None:
        steps: defaultdict[int, int] = defaultdict(int)
        for five in fives:
            for player_id in five:
                steps[player_id] += 1
        self._games[team_id].append(dict(steps))


def emptied_table(counted: dict[tuple[str, int, int], tuple[int, int]], k: float) -> BenchEmptied:
    """The table from what was counted in each cell: how many steps were at risk and at how many
    of them the bench was emptied."""
    chances: dict[str, tuple[tuple[float, ...], ...]] = {}
    steps: dict[str, tuple[tuple[int, ...], ...]] = {}
    overall: dict[str, float] = {}
    times = range(len(MINUTES_LEFT_BANDS))
    for side in SIDES:
        cells = {cell: count for cell, count in counted.items() if cell[0] == side}
        at_all = sum(rows for rows, _ in cells.values())
        emptied = sum(done for _, done in cells.values())
        share = emptied / at_all if at_all else 0.0
        overall[side] = round(share, fits.DECIMALS)
        by_margin, sample = [], []
        for margin in range(len(MARGIN_BANDS)):
            rows = [counted.get((side, margin, time), (0, 0)) for time in times]
            row_steps, row_emptied = sum(one for one, _ in rows), sum(done for _, done in rows)
            pooled = (row_emptied + k * share) / (row_steps + k) if row_steps + k > 0 else 0.0
            by_margin.append(
                tuple(
                    round((done + k * pooled) / (at + k), fits.DECIMALS) if at + k > 0 else 0.0
                    for at, done in rows
                )
            )
            sample.append(tuple(at for at, _ in rows))
        chances[side], steps[side] = tuple(by_margin), tuple(sample)
    return BenchEmptied(LEAST_MARGIN, FIRST_STEP, MARGIN_BANDS, MINUTES_LEFT_BANDS, chances, steps, overall)


def league_games(asked: Asked) -> Iterator[tuple[int, list[list[int]], list[int] | None]]:
    """Each team's regulation of the league's games a fit reads, those of this season and last
    played before the latest Monday, in the order they were played: the team, its five at each
    step, and its own margin as each step began, None where the game has no possession loaded. A
    game with a step that hasn't five players is left out."""
    season = asked.game.season
    parameters = [season - SEASONS + 1, season, refit_day(asked.cutoff), REGULATION_SECONDS]
    scores: defaultdict[str, list[tuple[float, int]]] = defaultdict(list)
    for game_id, start, margin in asked.known.rows(queries.BENCH_MARGINS, parameters):
        scores[game_id].append((float(start), int(margin)))
    stints: dict[
        str,
        tuple[int, int, list[tuple[float, float, Sequence[int]]], list[tuple[float, float, Sequence[int]]]],
    ] = {}
    for game_id, home, away, start, end, home_five, away_five in asked.known.rows(
        queries.BENCH_STINTS, parameters
    ):
        game = stints.setdefault(game_id, (int(home), int(away), [], []))
        game[2].append((float(start), float(end), home_five))
        game[3].append((float(start), float(end), away_five))
    # The statement gives the games in the order they were played, and a dictionary keeps it.
    for game_id, (home, away, home_stints, away_stints) in stints.items():
        margins = margins_on_the_grid(scores.get(game_id, []))
        for team_id, played, sign in ((home, home_stints, 1), (away, away_stints, -1)):
            fives = on_the_grid(played)
            if fives is not None:
                yield team_id, fives, [sign * margin for margin in margins] if game_id in scores else None


def _count_emptied(asked: Asked) -> dict[tuple[str, int, int], tuple[int, int]]:
    """The league's steps at risk in the games a fit reads, and at how many the bench was emptied,
    by the cell."""
    regulars = Regulars()
    counted: defaultdict[tuple[str, int, int], list[int]] = defaultdict(lambda: [0, 0])
    for team_id, fives, margins in league_games(asked):
        if margins is not None:
            for step, margin, emptied in at_risk(fives, margins, regulars.of(team_id, fives)):
                cell = counted[cell_of(step, margin)]
                cell[0] += 1
                cell[1] += emptied
        regulars.add(team_id, fives)
    return {cell: (rows, emptied) for cell, (rows, emptied) in sorted(counted.items())}


@feature("B9", tuned=(MARGIN_CLOSES,))
def blowout_benching(asked: Asked) -> Iterator[Value | Given]:
    """Blowout benching (B9): when a team empties its bench.

    Gives the table ``BenchEmptied``, the league's as of the latest Monday: the chance that a team
    ``LEAST_MARGIN`` points or more ahead or behind in the second half, with a regular still on
    the floor, takes the last of them off at a half-minute step, by the margin and the minutes
    left, for a team leading and for one trailing. No table is given before the league has a step
    at risk. With it is ``margin_closes``, as the registry has it: the regulars come back where
    the margin falls under it.
    """
    yield asked.value(MARGIN_CLOSES, asked.tuned(MARGIN_CLOSES))
    k = fits.penalty_of(asked)
    counted = asked.known.weekly(("bench emptied", asked.game.season), lambda: _count_emptied(asked))
    if counted:
        yield asked.table(emptied_table(counted, k))
