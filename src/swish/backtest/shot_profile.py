"""Scoring the shot profile a defense allows: step 2.3b of the possession model for the shot zone,
on games held out.

The design is in the Features tab, under "E. Team tendencies": E4 is the opponents' threes and
shots at the rim against a defense beyond what its players explain. Each game's context is built
from what was known at the run's cutoff, and the game's own field goal attempts are then read and
set against it twice: with the shooter's own mix moved by the five defenders' effects (D5, D1)
alone, and with what the defending team adds to them. The first is the reference the teams'
numbers have to beat. What was chosen is in docs/decisions/2026-12-12-the-shot-profile-allowed.md.

- ``THREES``: whether each attempt was a three. One row for each attempt, by log loss.
- ``RIM``: whether each two was at the rim. One row for each two, by log loss.

An attempt with other than five listed on defense is left out, with heaves and garbage time, as
the features leave them out. The rates of a chance, the five on defense without D2, and E4 are
all that is built. The walk's result is the one the team's foul tendency
gives, with its own two names and bands.
"""

from collections import defaultdict
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb

from swish.backtest import queries
from swish.backtest.draws import RATE_FEATURES, registry_of
from swish.backtest.errors import BacktestError
from swish.backtest.team_fouls import TeamFouled
from swish.backtest.tendencies import _loss, band_of
from swish.backtest.walk import HOLDOUT_SEASON, REGULAR_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Context, Registry, context_from
from swish.features.known import Known
from swish.features.offense import RIM, garbage_time_rule
from swish.models import against
from swish.models.draws import ZONES, Offense, offense, value_of
from swish.models.shot_profile import more_at_rim, more_threes, shot_profile

THREES, RIM_OF_TWOS = "threes allowed", "twos at the rim allowed"
SCORED = (THREES, RIM_OF_TWOS)
# The five on defense are read whole, so its steals and fouls (D4, D7) are built with the effects
# on where an attempt comes from (D1, D5).
FEATURES = (*RATE_FEATURES, "D1", "D4", "D5", "D7", "E4")
STAGE = 2
# How far the defending team was expected to move the share of attempts that are threes, and the
# share of twos at the rim, from what the players give, in the bands what was expected is shown by.
BANDS = (-0.02, -0.005, 0.005, 0.02)
_READ_AT = time(12)


def shot_profile_registry(features: FeaturesSettings, keep: Sequence[str] = FEATURES) -> Registry:
    """The registry with only the rates of a chance, the five on defense and the shot profile
    allowed built."""
    return registry_of(features, keep)


@dataclass(frozen=True)
class Added:
    """What is added to the log odds that an attempt against one defense is a three and that a
    two against it is at the rim: under what is scored, and under the reference it is scored
    against, which adds nothing unless it says so."""

    threes: float
    rim: float
    threes_before: float = 0.0
    rim_before: float = 0.0


# What is added against each defending team in one game, by the team.
Adds = Callable[[int], Added]


def of_the_teams(context: Context) -> Adds | None:
    """What a game's context adds for each defending team: the team's own shot profile, against the
    players alone. None where the context has no number of E4."""
    teams = shot_profile(context)
    if teams is None:
        return None
    return lambda defense_team_id: Added(
        more_threes(teams, defense_team_id), more_at_rim(teams, defense_team_id)
    )


def _threes_and_rim(mix: Sequence[float]) -> tuple[float, float]:
    """The share of attempts that are threes and the share of twos at the rim, from a mix of
    attempts in the order of ``ZONES``."""
    threes = sum(share for zone, share in zip(ZONES, mix, strict=True) if value_of(zone) == 3)
    twos = 1.0 - threes
    return threes, mix[ZONES.index(RIM)] / twos if twos > 0 else 0.0


def score_shots(
    scored: TeamFouled,
    day: date,
    rates: Offense,
    defended: against.Defense,
    added: Added,
    defenders: Sequence[int],
    player_id: int,
    in_transition: bool,
    attempts: int,
    threes: int,
    at_rim: int,
) -> None:
    """Score one player's attempts against one five: ``threes`` of ``attempts`` were threes and
    ``at_rim`` of the twos were at the rim."""
    alone = _threes_and_rim(
        against.zones(
            rates,
            defended,
            player_id,
            defenders,
            in_transition=in_transition,
            more_threes=added.threes_before,
            more_at_rim=added.rim_before,
        )
    )
    moved = _threes_and_rim(
        against.zones(
            rates,
            defended,
            player_id,
            defenders,
            in_transition=in_transition,
            more_threes=added.threes,
            more_at_rim=added.rim,
        )
    )
    twos = attempts - threes
    for name, bands, mine, usual, happened, rows in (
        (scored.names[0], scored.bands[0], moved[0], alone[0], threes, attempts),
        (scored.names[1], scored.bands[1], moved[1], alone[1], at_rim, twos),
    ):
        if not rows:
            continue
        scored.draws[name].add_losses(day, _loss(mine, happened, rows), _loss(usual, happened, rows), rows)
        scored.by[name][band_of(mine - usual, bands)].add(mine * rows, usual * rows, happened, rows)


def walk_shot_profile_each(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registries: Sequence[Registry],
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> list[TeamFouled]:
    """Score the shot profile a defense allows on the finished games from ``first`` to ``last``,
    date by date, each game from its context at the run's cutoff, once under each registry.

    ``db`` is a connection from ``swish.db.read_copy``. Each registry is one from
    ``shot_profile_registry``, or any that builds the features scored. The registries share one
    reader. A date's attempts are read only once its contexts are built, through the feature
    builder's reader opened the day after.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``.
    """
    by_date: defaultdict[date, defaultdict[datetime, list[str]]] = defaultdict(lambda: defaultdict(list))
    for game_date, game_id, tip_at, season in db.execute(
        queries.GAMES_TO_WALK, [first, last, list(season_types)]
    ).fetchall():
        if season == HOLDOUT_SEASON and not holdout:
            raise BacktestError(
                f"{first} to {last} reaches into {season}-{(season + 1) % 100:02d}, the season held back. "
                "It is scored once, when a stage is finished, and never to tune or to choose."
            )
        if tip_at is not None:
            by_date[game_date][cutoff_of(run, game_date, tip_at)].append(game_id)

    every = [TeamFouled(run, SCORED, (BANDS, BANDS)) for _ in registries]
    fits: dict[Hashable, Any] = {}
    for game_date in sorted(by_date):
        contexts: list[dict[str, Context]] = [{} for _ in registries]
        for cutoff, game_ids in sorted(by_date[game_date].items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    for under, registry in zip(contexts, registries, strict=True):
                        under[game_id] = context_from(known, registry, game_id, stage=STAGE)
        # Only now is the date's truth read.
        games = sorted(game_id for game_ids in by_date[game_date].values() for game_id in game_ids)
        after = datetime.combine(game_date + timedelta(days=1), _READ_AT, tzinfo=EASTERN)
        with Known(db, after) as known:
            shots = known.rows(queries.SHOTS_PLAYED, [games, *garbage_time_rule()])
        seen = {game_id for game_id, *_ in shots}
        for scored, under in zip(every, contexts, strict=True):
            read = {game_id: of_the_teams(context) for game_id, context in under.items()}
            unread = {game_id for game_id, added in read.items() if added is None}
            for game_id, defense_team_id, defenders, player_id, in_transition, count, threes, at_rim in shots:
                context, added = under[game_id], read[game_id]
                rates, defended = offense(context), against.defense(context)
                if added is None or rates is None or defended is None:
                    unread.add(game_id)
                    continue
                score_shots(
                    scored, game_date, rates, defended, added(int(defense_team_id)),
                    [int(player) for player in defenders], int(player_id), bool(in_transition), int(count),
                    int(threes), int(at_rim),
                )  # fmt: skip
            scored.games += len(games)
            scored.dates += 1
            scored.without_numbers += len(unread)
            scored.without_chances += len(set(games) - seen)
    return every


def walk_shot_profile(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> TeamFouled:
    """Score the shot profile a defense allows under one registry, as ``walk_shot_profile_each``
    does under each of several."""
    [scored] = walk_shot_profile_each(
        db, first, last, run, [registry], season_types=season_types, holdout=holdout
    )
    return scored
