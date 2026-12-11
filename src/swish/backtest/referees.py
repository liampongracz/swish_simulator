"""Scoring the referee crew: step 2.6a of the possession model for the referees, on games held out.

The design is in the Features tab, under "G. Game context": G5 is each official's fouls relative
to what the teams would draw, combined for the crew. Each game's context is built from what was
known at the run's cutoff, and the game's own tries, chances and fouls are then read and set
against it twice: with what the players' rates and the defending team (E5) give, and with what
the crew adds to that. The first is the reference the crews' numbers have to beat. What was
chosen is in docs/decisions/2026-12-11-the-referee-crew.md.

The two scores are those of ``swish.backtest.team_fouls``, whose walk this is with another thing
added:

- ``SHOOTING``: whether each try drew a shooting foul. One row for each try, by log loss.
- ``OTHER``: how many fouls not on a shot each team drew in the game. One row for each team in
  each game, by the loss of a count.

A game whose crew wasn't known at the cutoff is counted with those that had no number to start
from, and isn't scored.
"""

from collections.abc import Sequence
from datetime import date

import duckdb

from swish.backtest import team_fouls
from swish.backtest.draws import registry_of
from swish.backtest.team_fouls import Added, Adds, TeamFouled, walk_team_fouls_each
from swish.backtest.walk import REGULAR_SEASON
from swish.common import FeaturesSettings
from swish.features import Context, Registry
from swish.models import referees
from swish.models.team_fouls import more_other_fouls, more_shooting_fouls
from swish.models.team_fouls import team_fouls as teams_of

SHOOTING, OTHER = "crew shooting fouls", "crew fouls not on a shot"
SCORED = (SHOOTING, OTHER)
FEATURES = (*team_fouls.FEATURES, "G5")
# How far the crew was expected to move things from what the players and the teams give, in the
# bands what was expected is shown by: the chance that a try draws a shooting foul, and the fouls
# not on a shot a team draws in a game.
SHOOTING_BANDS = (-0.01, -0.003, 0.003, 0.01)
OTHER_BANDS = (-0.5, -0.15, 0.15, 0.5)


def referees_registry(features: FeaturesSettings, keep: Sequence[str] = FEATURES) -> Registry:
    """The registry with only the rates of a chance, the fouls, the team's tendency and the crew
    built."""
    return registry_of(features, keep)


def with_the_crew(context: Context) -> Adds | None:
    """What a game's context adds for each defending team: the team's own tendency and the crew's
    value, against the team's own alone. None where the context has no number of E5, or no value
    for the crew."""
    teams, crew = teams_of(context), referees.crew(context)
    if teams is None or crew is None:
        return None
    shooting, other = referees.more_shooting_fouls(crew), referees.more_other_fouls(crew)

    def adds(defense_team_id: int) -> Added:
        of_the_team = more_shooting_fouls(teams, defense_team_id), more_other_fouls(teams, defense_team_id)
        return Added(of_the_team[0] + shooting, of_the_team[1] + other, *of_the_team)

    return adds


def walk_referees_each(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registries: Sequence[Registry],
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> list[TeamFouled]:
    """Score the referee crew on the finished games from ``first`` to ``last``, once under each
    registry, as ``swish.backtest.team_fouls.walk_team_fouls_each`` scores the team's tendency:
    ``players`` is with the crew in, and ``league`` the players and the defending team alone.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``.
    """
    return walk_team_fouls_each(
        db, first, last, run, registries,
        season_types=season_types, holdout=holdout,
        adds=with_the_crew, names=SCORED, bands=(SHOOTING_BANDS, OTHER_BANDS),
    )  # fmt: skip


def walk_referees(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> TeamFouled:
    """Score the referee crew under one registry."""
    [scored] = walk_referees_each(
        db, first, last, run, [registry], season_types=season_types, holdout=holdout
    )
    return scored
