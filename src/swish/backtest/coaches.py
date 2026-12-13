"""Step 2.1e's coach tenure (E9) scored: a new coach's first games, with the previous coach's
rotations discounted in the template library.

The design has the games under the previous coach discounted after a coaching change, and their
rotations leave the template library, with the discount tuned in backtests. Each coaching change
whose new coach took over in a stretch of dates is walked: the team's first regular season games
under him, each from its game's context at the run's cutoff with stage 1's features, the
rotations (B13) and coach tenure (E9). For each game the templates are made with no discount and
with each discount asked for, for the players who were in uniform, and each player in uniform is
given his chance of being on the floor at each half-minute step, as the rotation backtest
(``swish.backtest.rotation``) scores them. Each discount is then set against none by log loss,
for the new coach's first game, his second to fifth, and the rest.

What was chosen here is in docs/decisions/2026-12-13-the-kind-of-game.md.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.draws import Draw, only
from swish.backtest.errors import BacktestError
from swish.backtest.walk import HOLDOUT_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Context, Registry, context_from, read_registry
from swish.features.arithmetic import REGULATION_SECONDS
from swish.features.coaches import PREVIOUS_COACH
from swish.features.known import Known
from swish.features.rotations import STEPS, on_the_grid
from swish.models.errors import RotationError
from swish.models.rotation import on_the_floor, templates_for

__all__ = ["STRETCHES", "Coached", "coach_registry", "overall", "walk_coaches"]

STAGE = 2
# The new coach's games the scores are given for: by how many of the team's games under him came
# before, the first in each stretch and the last.
STRETCHES = (("his first game", 0, 0), ("his second to fifth", 1, 4), ("the rest", 5, 10_000))
# Every chance of being on the floor is held this far from none and from certain, as the rotation
# backtest holds them.
_FLOOR = 0.02
# A game's truth is read through the feature builder's reader, opened at this time the day after.
_READ_AT = time(12)


def coach_registry(features: FeaturesSettings) -> Registry:
    """The registry with stage 1's features, the rotations (B13) and coach tenure (E9) built, the
    last even where the registry has dropped it, and nothing else of stage 2."""
    kept = [
        feature_id
        for feature_id, entry in features.features.items()
        if entry.stage == 1 and entry.status != "dropped"
    ]
    return read_registry(only(features, [*kept, "B13", "E9"]))


@dataclass
class Coached:
    """What a walk of the coaching changes gives. ``losses`` has, for each discount and stretch,
    the templates with it as a ``Draw``'s players and with none as its league. ``changes`` counts
    the coaching changes walked, ``teams`` the team-games scored, ``without_stints`` those whose
    game has no whole rotation loaded and ``without_library`` those the templates couldn't be made
    for."""

    discounts: tuple[float, ...]
    losses: dict[float, dict[str, Draw]] = field(default_factory=dict)
    changes: int = 0
    teams: int = 0
    without_stints: int = 0
    without_library: int = 0


def _discounted(context: Context, discount: float) -> Context:
    """The context with coach tenure's discount set to another number."""
    values = tuple(
        replace(value, number=discount)
        if value.feature == "E9" and value.name == PREVIOUS_COACH and value.team_id is None
        else value
        for value in context.values
    )
    return replace(context, values=values)


def _played(
    db: duckdb.DuckDBPyConnection, day: date, game_id: str, team_id: int
) -> tuple[list[int], list[list[int]] | None]:
    """Who was in uniform for a team in a game, and the five it had on the floor at each step, None
    where the game has no whole rotation loaded."""
    after = datetime.combine(day + timedelta(days=1), _READ_AT, tzinfo=EASTERN)
    with Known(db, after) as known:
        stints = known.rows(queries.ROTATIONS_PLAYED, [[game_id], REGULATION_SECONDS])
    available = [
        int(player_id)
        for _, team, player_id, was_available in db.execute(queries.WHO_WAS_AVAILABLE, [[game_id]]).fetchall()
        if team == team_id and was_available
    ]
    mine = [
        (float(start), float(end), home_five if home == team_id else away_five)
        for _, home, _, start, end, home_five, away_five in stints
    ]
    return available, on_the_grid(mine)


def _loss(context: Context, team_id: int, player_ids: Sequence[int], on: np.ndarray) -> float | None:
    """The templates' log loss on who was on the floor, added up over the players and steps."""
    try:
        templates = templates_for(context, team_id, player_ids, [True] * len(player_ids))
    except RotationError:
        return None
    chance = np.clip(on_the_floor(templates), _FLOOR, 1.0 - _FLOOR)
    return float(-np.log(np.where(on, chance, 1.0 - chance)).sum())


def walk_coaches(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    games: int,
    discounts: Sequence[float],
    holdout: bool = False,
) -> Coached:
    """Score the templates of each coaching change's first ``games`` regular season games, for the
    changes whose new coach took over from ``first`` to ``last``, under each discount against none.

    ``db`` is a connection from ``swish.db.read_copy``, and the registry one from
    ``coach_registry``.

    Raises BacktestError if a discount isn't above 0 and at most 1, and if the games reach into the
    holdout season without ``holdout``.
    """
    if any(not 0.0 < discount <= 1.0 for discount in discounts):
        raise BacktestError("A discount of the previous coach's rotations is above 0 and at most 1.")
    coached = Coached(
        tuple(discounts),
        {discount: {name: Draw() for name, _, _ in STRETCHES} for discount in discounts},
    )
    for team_id, _, since in db.execute(queries.COACHING_CHANGES, [first, last]).fetchall():
        rows = db.execute(queries.FIRST_GAMES_FROM, [team_id, since, last, games]).fetchall()
        coached.changes += 1
        for number, (game_date, game_id, tip_at, season) in enumerate(rows):
            if season == HOLDOUT_SEASON and not holdout:
                raise BacktestError(
                    f"{first} to {last} reaches into {season}-{(season + 1) % 100:02d}, the season held "
                    "back. It is scored once, when a stage is finished, and never to tune or to choose."
                )
            with Known(db, cutoff_of(run, game_date, tip_at)) as known:
                context = context_from(known, registry, game_id, stage=STAGE)
            in_uniform, played = _played(db, game_date, game_id, int(team_id))
            if played is None:
                coached.without_stints += 1
                continue
            player_ids = sorted({*in_uniform, *(player_id for five in played for player_id in five)})
            place_of = {player_id: place for place, player_id in enumerate(player_ids)}
            on = np.zeros((len(player_ids), STEPS), dtype=bool)
            for step, five in enumerate(played):
                on[[place_of[player_id] for player_id in five], step] = True
            none = _loss(_discounted(context, 1.0), int(team_id), player_ids, on)
            if none is None:
                coached.without_library += 1
                continue
            name = next(name for name, low, high in STRETCHES if low <= number <= high)
            for discount in discounts:
                lost = _loss(_discounted(context, discount), int(team_id), player_ids, on)
                assert lost is not None
                coached.losses[discount][name].add_losses(game_date, lost, none, int(on.size))
            coached.teams += 1
    return coached


def overall(coached: Coached, discount: float) -> Draw:
    """One discount's scores over every stretch together."""
    whole = Draw()
    for draw in coached.losses[discount].values():
        for day, rows in draw.rows.items():
            whole.add_losses(day, draw.players[day], draw.league[day], rows)
    return whole
