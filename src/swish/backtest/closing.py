"""Step 2.1d scored: who a team has on the floor at the end of a close game.

The design is in the Minutes and rotation tab, under "Order of building". Step 2.1d is scored by
the share of late, close-game time played by the predicted closing five. What was chosen here is
in docs/decisions/2026-12-11-the-closing-five.md.

For each team of each finished game the context is built at the run's cutoff, and the game is then
followed along **the margin it was played with**, as the bench's backtest follows it. The players
in uniform are those who were available in the box score.

**Late, close-game time** is a team's steps from the one the model would have it start closing at
to the end of regulation: the first step inside the last five minutes with the team within
``close_margin`` points, by the margin as the step began. A team that never was has none, and
isn't scored. Overtime isn't scored: a rotation on the grid is regulation's.

**The share played** is, of the player-steps of that time, how many were played by a five's own
players. It is given for five fives: the templates' at each step, each template by its weight;
the fives the team has closed with (``swish.models.closing`` with ``from_history`` on), each by its
weight; the likeliest of them alone; the five with the largest closing shares, which the model
closes with where ``from_history`` is off; and the five in uniform with the most minutes by stage
1, which is the least a closing five should beat.

**Log loss** is on whether each player in uniform was on the floor at each of those steps: the
chance the model gives him (``closing_on``), with its closing five held for a share ``hold`` of
the finishes and the templates playing on in the rest, against the chance the templates alone give
him. Beside it is the same for each five of the share played, held for each share of ``HOLDS``,
which is what the model's two numbers are chosen by.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

import duckdb
import numpy as np

from swish.backtest.draws import Draw
from swish.backtest.rotation import TeamGame, _losses, walked
from swish.backtest.walk import REGULAR_SEASON
from swish.features import Registry
from swish.features.closing import FROM_HISTORY, ClosingFives
from swish.features.rotations import STEPS
from swish.models.benching import regulars_of
from swish.models.closing import Closing, closing_chances, closing_for, closing_on
from swish.models.errors import RotationError
from swish.models.rotation import Templates, on_the_floor, templates_for, tonight

TEMPLATES_ALONE = "the templates alone"
HISTORY = "the fives it has closed with"
LIKELIEST = "the five it has closed with most"
SHARES = "the five with the largest shares"
MOST_MINUTES = "the five with the most minutes"
VERSIONS = (TEMPLATES_ALONE, HISTORY, LIKELIEST, SHARES, MOST_MINUTES)
# The fives a closing five can be, and the shares of the close finishes each is held for in the
# log loss beside the model's.
FIVES = (HISTORY, LIKELIEST, SHARES, MOST_MINUTES)
HOLDS = (0.25, 0.5, 0.75, 1.0)


@dataclass
class Closed:
    """What a walk of the close finishes gives.

    ``steps`` counts the player-steps of late, close-game time, and ``played`` how many of them
    each of ``VERSIONS`` had the right player on the floor for. ``on`` has the log loss on who
    was on the floor then, with the model's chances as a ``Draw``'s players and the templates alone
    as its league. ``held`` has the sum of the same losses for each of ``FIVES`` held for each of
    ``HOLDS``, over ``cells`` player-steps, and ``model`` names the five the model closes with.

    ``teams`` counts the team-games scored, ``not_close`` those that were never close in the last
    five minutes, ``without_stints`` those with no whole rotation or no possession loaded, and
    ``without_library`` those the templates couldn't be made for. ``without_fives`` counts the
    teams scored that had no close finish of their own to take a closing five from.
    """

    run: str
    on: Draw = field(default_factory=Draw)
    played: dict[str, float] = field(default_factory=lambda: dict.fromkeys(VERSIONS, 0.0))
    held: dict[tuple[str, float], float] = field(
        default_factory=lambda: {(five, hold): 0.0 for five in FIVES for hold in HOLDS}
    )
    model: str = SHARES
    hold: float = 1.0
    cells: int = 0
    steps: int = 0
    games: int = 0
    dates: int = 0
    teams: int = 0
    not_close: int = 0
    without_stints: int = 0
    without_library: int = 0
    without_fives: int = 0


def close_from(closing: Closing, margins: Sequence[int]) -> int | None:
    """The step a team starts closing at in a game played with these margins, its own as each
    step began. None where it never does."""
    return next(
        (
            step
            for step in range(closing.first_step, len(margins))
            if abs(margins[step]) <= closing.close_margin
        ),
        None,
    )


def chances_of(history: Closing, shares: Closing, most_minutes: Sequence[int]) -> dict[str, np.ndarray]:
    """The chance each of ``FIVES`` gives each player, by place, of being one of the closing five:
    the team's own fives by their weights and the likeliest of them, from ``history``; the five
    with the largest shares, from ``shares``; and the five at the places ``most_minutes``."""

    def one(places: Sequence[int]) -> np.ndarray:
        chance = np.zeros(len(history.player_ids))
        chance[list(places)] = 1.0
        return chance

    return {
        HISTORY: closing_chances(history),
        LIKELIEST: one(history.fives[0]),
        SHARES: closing_chances(shares),
        MOST_MINUTES: one(most_minutes),
    }


def shares_played(
    templates: Templates, chances: dict[str, np.ndarray], on: np.ndarray, start: int
) -> dict[str, float]:
    """How many of the player-steps from a step to the end of regulation each version's five had
    the right player on the floor for. ``on`` is who was, by place and step, and ``chances`` each
    five's, as ``chances_of`` gives them."""
    late = on[:, start:]
    alone = on_the_floor(templates)[:, start:]
    return {
        TEMPLATES_ALONE: float((alone * late).sum()),
        **{five: float((chance[:, None] * late).sum()) for five, chance in chances.items()},
    }


def score_team(closed: Closed, one: TeamGame) -> None:
    """Score one team's game, where it had a close finish."""
    assert one.played is not None and one.margins is not None
    player_ids = sorted({*one.in_uniform, *(player_id for five in one.played for player_id in five)})
    everyone = [True] * len(player_ids)
    # The five on the floor are among them, so there are five in uniform.
    closing = closing_for(one.context, one.team_id, player_ids, everyone)
    closed.model, closed.hold = (HISTORY if closing_is_history(one) else SHARES), closing.hold
    start = close_from(closing, one.margins)
    if start is None:
        closed.not_close += 1
        return
    try:
        templates = templates_for(one.context, one.team_id, player_ids, everyone)
    except RotationError:
        closed.without_library += 1
        return
    place_of = {player_id: place for place, player_id in enumerate(player_ids)}
    on = np.zeros((len(player_ids), STEPS), dtype=bool)
    for step, five in enumerate(one.played):
        on[[place_of[player_id] for player_id in five], step] = True
    night = tonight(one.context, one.team_id, dict.fromkeys(player_ids, True))
    most = [place_of[player_id] for player_id in regulars_of(night)]
    history = closing_for(one.context, one.team_id, player_ids, everyone, from_history=True)
    shares = closing_for(one.context, one.team_id, player_ids, everyone, from_history=False)
    chances = chances_of(history, shares, most)
    for version, played in shares_played(templates, chances, on, start).items():
        closed.played[version] += played
    late = on[:, start:]
    alone = on_the_floor(templates)[:, start:]
    closed.on.add_losses(
        one.day,
        float(_losses(closing_on(closing, alone), late).sum()),
        float(_losses(alone, late).sum()),
        int(late.size),
    )
    for version, chance in chances.items():
        for hold in HOLDS:
            mixed = hold * chance[:, None] + (1.0 - hold) * alone
            closed.held[version, hold] += float(_losses(mixed, late).sum())
    closed.cells += int(late.size)
    closed.steps += int(late.sum())
    closed.teams += 1
    table = one.context.table("B8", ClosingFives)
    closed.without_fives += table is None or not table.fives.get(one.team_id)


def closing_is_history(one: TeamGame) -> bool:
    """Whether the model closes the team's game with the fives it has closed with, as its context
    says, and not with the five with the largest shares."""
    return bool(one.context.number("B8", FROM_HISTORY))


def walk_closings(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Closed:
    """Score who each team of the finished games from ``first`` to ``last`` closed its close
    finishes with, date by date, each from its game's context at the run's cutoff.

    ``db`` is a connection from ``swish.db.read_copy``, and the registry one from
    ``rotation_registry`` with B8 beside the rotations.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``.
    """
    closed = Closed(run)
    for team_games in walked(db, first, last, run, registry, season_types=season_types, holdout=holdout):
        for one in team_games:
            if one.played is None or one.margins is None:
                closed.without_stints += 1
            else:
                score_team(closed, one)
        closed.games += len(team_games) // 2
        closed.dates += 1
    return closed
