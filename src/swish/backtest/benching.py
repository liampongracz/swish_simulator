"""Step 2.1b scored: when a team empties its bench, and what that does to the fourth quarter.

The design is in the Minutes and rotation tab, under "Order of building". Step 2.1b is scored by
fourth-quarter minutes by margin, and by when the bench empties. What was chosen here is in
docs/decisions/2026-12-11-emptying-the-bench.md.

For each team of each finished game the context is built at the run's cutoff, and the game is then
followed along **the margin it was played to**: the simulator will draw its own margin, and this
scores what the model does given one. The players in uniform are those who were available in the
box score, as in the rotations' backtest, and a team's regulars are the five of them with the most
minutes by stage 1.

**When the bench empties.** Every step of the second half at which a team with a regular still to
come was ``LEAST_MARGIN`` points or more ahead or behind is a row: the chance the table (B9) gave
to its taking the last of them off at that step, against whether it did. The reference is one
chance for every row, the league's share over all of its steps at risk as the same table has it.
Beside the loss is how often a bench was expected to be emptied and how often it was, by the side
and the margin, and by the minutes left.

**The fourth quarter.** Each player's chance of being on the floor at each step of the fourth
quarter is scored twice by log loss, as the rotations' backtest scores it: from the templates
alone, and from the templates with the bench emptied along the game's margin. With the chance
that the bench is emptied by a step, a player has the bench five's place in it, and with the rest
his place in the templates. Last are the regulars' minutes in the fourth quarter, by how far
apart the teams were as it began: what they played, and what each version gave them.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

import duckdb
import numpy as np

from swish.backtest.draws import Draw, Expected
from swish.backtest.rotation import TeamGame, _losses, walked
from swish.backtest.walk import REGULAR_SEASON
from swish.features import Registry
from swish.features.rotations import (
    MARGIN_BANDS,
    MINUTES_LEFT_BANDS,
    SIDES,
    STEPS,
    BenchEmptied,
    at_risk,
    cell_of,
)
from swish.models.benching import (
    Benching,
    bench_of,
    benching_of,
    chance_of_emptying,
    emptied_along,
    regulars_of,
)
from swish.models.errors import RotationError
from swish.models.rotation import STEPS_A_MINUTE, on_the_floor, templates_for, tonight

FOURTH = slice(3 * STEPS // 4, STEPS)
# The groups a team's fourth quarter is counted in: how far apart the teams were as it began.
APART = (0, 10, 15, 20, 25)
EVERY = "every team-game"


def apart_of(margin: int) -> str:
    """The group a fourth quarter is counted in, in words, from the margin as it began."""
    low = max(edge for edge in APART if edge <= abs(margin))
    place = APART.index(low)
    return f"{low} or more apart" if place == len(APART) - 1 else f"{low} to {APART[place + 1] - 1} apart"


APARTS = tuple(apart_of(edge) for edge in APART)


def margin_of(side: str, band: int) -> str:
    """A side and a band of the margin, in words."""
    low = MARGIN_BANDS[band]
    last = band == len(MARGIN_BANDS) - 1
    return f"{side} by {low} or more" if last else f"{side} by {low} to {MARGIN_BANDS[band + 1] - 1}"


def left_of(band: int) -> str:
    """A band of the minutes left, in words."""
    low = MINUTES_LEFT_BANDS[band]
    if band == len(MINUTES_LEFT_BANDS) - 1:
        return f"{low:g} minutes or more left"
    return f"{low:g} to {MINUTES_LEFT_BANDS[band + 1]:g} minutes left"


@dataclass
class MinutesPlayed:
    """Some players' minutes in a stretch of a game over some rows, as the five regulars' in the
    fourth quarter over some team-games: what they played, what the templates alone gave them and
    what the templates gave them with a game event played, and how far each of the two was from
    what they played."""

    rows: int = 0
    played: float = 0.0
    templates: float = 0.0
    benched: float = 0.0
    templates_apart: float = 0.0
    benched_apart: float = 0.0

    def add(self, played: float, templates: float, benched: float) -> None:
        self.rows += 1
        self.played += played
        self.templates += templates
        self.benched += benched
        self.templates_apart += abs(templates - played)
        self.benched_apart += abs(benched - played)


@dataclass
class Benched:
    """What a walk of the benches gives.

    ``when`` has the table's chance of emptying the bench at each step at risk as a ``Draw``'s
    players and the one league chance as its league. ``by_margin`` and ``by_time`` have how often
    it was expected and how often it happened, by the side and the margin and by the minutes left.
    ``fourth`` has the fourth quarter's loss with the bench emptied as a ``Draw``'s players and
    the templates alone as its league, for every team-game and by how far apart the teams were as
    the quarter began, and ``regulars`` the regulars' minutes in it the same way.

    ``teams`` counts the team-games scored and ``emptied`` the benches that were emptied in them.
    ``without_stints`` counts the team-games with no whole rotation loaded or no possession,
    ``without_table`` those whose context had no table of B9, and ``without_library`` those the
    templates couldn't be made for, which are left out of the fourth quarter's scores only.
    """

    run: str
    when: Draw = field(default_factory=Draw)
    by_margin: defaultdict[str, Expected] = field(default_factory=lambda: defaultdict(Expected))
    by_time: defaultdict[str, Expected] = field(default_factory=lambda: defaultdict(Expected))
    fourth: dict[str, Draw] = field(default_factory=lambda: {group: Draw() for group in (EVERY, *APARTS)})
    regulars: dict[str, MinutesPlayed] = field(
        default_factory=lambda: {group: MinutesPlayed() for group in (EVERY, *APARTS)}
    )
    games: int = 0
    dates: int = 0
    teams: int = 0
    emptied: int = 0
    without_stints: int = 0
    without_table: int = 0
    without_library: int = 0


def league_chance(table: BenchEmptied) -> float:
    """One chance for every step at risk: the league's share of them at which a bench was
    emptied, whichever side and whatever the margin and the time."""
    steps = {side: sum(map(sum, table.steps[side])) for side in SIDES}
    at_all = sum(steps.values())
    return sum(table.overall[side] * steps[side] for side in SIDES) / at_all if at_all else 0.0


def score_when(
    benched: Benched,
    day: date,
    benching: Benching,
    reference: float,
    played: Sequence[Sequence[int]],
    margins: Sequence[int],
    regulars: Sequence[int],
) -> None:
    """Score the chance of emptying the bench at each of one team's steps at risk."""
    for step, margin, emptied in at_risk(played, margins, regulars):
        chance = chance_of_emptying(benching, margin, step)
        benched.when.add(day, chance if emptied else 1.0 - chance, reference if emptied else 1.0 - reference)
        side, margin_band, time_band = cell_of(step, margin)
        benched.by_margin[margin_of(side, margin_band)].add(chance, reference, emptied)
        benched.by_time[left_of(time_band)].add(chance, reference, emptied)
        benched.emptied += emptied


def score_team(benched: Benched, one: TeamGame, benching: Benching, reference: float) -> None:
    """Score one team's game: when its bench was emptied, and its fourth quarter."""
    assert one.played is not None and one.margins is not None
    player_ids = sorted({*one.in_uniform, *(player_id for five in one.played for player_id in five)})
    # The five on the floor are among them, so there are five in uniform.
    night = tonight(one.context, one.team_id, dict.fromkeys(player_ids, True))
    regulars = regulars_of(night)
    score_when(benched, one.day, benching, reference, one.played, one.margins, regulars)
    benched.teams += 1
    try:
        templates = templates_for(one.context, one.team_id, player_ids, [True] * len(player_ids))
    except RotationError:
        benched.without_library += 1
        return
    place_of = {player_id: place for place, player_id in enumerate(player_ids)}
    on = np.zeros((len(player_ids), STEPS), dtype=bool)
    for step, five in enumerate(one.played):
        on[[place_of[player_id] for player_id in five], step] = True
    alone = on_the_floor(templates)
    bench = np.zeros(len(player_ids))
    bench[[place_of[player_id] for player_id in bench_of(night)]] = 1.0
    emptied = emptied_along(benching, one.margins)
    with_bench = (1.0 - emptied) * alone + emptied * bench[:, None]
    lost = float(_losses(with_bench, on)[:, FOURTH].sum())
    reference_lost = float(_losses(alone, on)[:, FOURTH].sum())
    rows = int(on[:, FOURTH].size)
    places = [place_of[player_id] for player_id in regulars]
    minutes = [float(chance[places][:, FOURTH].sum()) / STEPS_A_MINUTE for chance in (on, alone, with_bench)]
    for group in (EVERY, apart_of(one.margins[FOURTH.start])):
        benched.fourth[group].add_losses(one.day, lost, reference_lost, rows)
        benched.regulars[group].add(*minutes)


def walk_benches(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Benched:
    """Score when each team of the finished games from ``first`` to ``last`` emptied its bench,
    and its fourth quarter, date by date, each from its game's context at the run's cutoff.

    ``db`` is a connection from ``swish.db.read_copy``, and the registry one from
    ``rotation_registry`` with B9 beside the rotations.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``.
    """
    benched = Benched(run)
    for team_games in walked(db, first, last, run, registry, season_types=season_types, holdout=holdout):
        for one in team_games:
            table = one.context.table("B9", BenchEmptied)
            benching = benching_of(one.context)
            if one.played is None or one.margins is None:
                benched.without_stints += 1
            elif table is None or benching is None:
                benched.without_table += 1
            else:
                score_team(benched, one, benching, league_chance(table))
        benched.games += len(team_games) // 2
        benched.dates += 1
    return benched
