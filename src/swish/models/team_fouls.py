"""How much more often a defense fouls than its five defenders' own rates give, from the team's own
tendency: step 2.3b of the possession model, for the fouls.

The design is in the Features tab, under "E. Team tendencies": the team foul tendency (E5) is a
team's defensive fouls beyond the players' own rates, and it moves the shooting foul and the fouls
that aren't on a shot. The choices it left open are in
docs/decisions/2026-12-11-the-team-foul-tendency.md.

- ``more_shooting_fouls``: what a team's defense adds to the log odds that a try against it draws
  a shooting foul, on top of what the shooter's own rate and the five defenders' give.
- ``more_other_fouls``: the same for the chance that a chance against it has a foul that isn't on
  a shot.

Each is the team's number against the league's, times the feature's weight, so an average team
adds nothing. ``team_fouls`` reads a context's numbers once. A team the context says nothing of
adds nothing, and ``of_the_league`` puts every team there: the players' rates alone, which is the
reference the teams' own numbers are scored against. The draws take what these give as their last
argument: ``fouled`` and ``tries`` in ``swish.models.laid_out``, ``fouled`` and ``fouled_on`` in
``swish.models.against``, and ``foul_chance`` in ``swish.models.other_fouls``.
"""

from dataclasses import dataclass, replace

from swish.features import Context

__all__ = ["TeamFouls", "more_other_fouls", "more_shooting_fouls", "of_the_league", "team_fouls"]

# No team is taken to move the log odds of a foul by more than this.
_MOST = 1.0


@dataclass(frozen=True)
class TeamFouls:
    """What a context says of the game's two teams: how much of a team's effect is used, what the
    defenders' rates leave over across the league for each kind of foul, None where the league
    has had none, and each team's own, by the team. Each but the weight is in log odds."""

    weight: float
    league_shooting: float | None
    league_other: float | None
    shooting: dict[int, float]
    other: dict[int, float]


def _read(context: Context) -> TeamFouls | None:
    weight = context.number("E5", "weight")
    league_shooting = context.number("E5", "league_shooting_fouls_beyond")
    league_other = context.number("E5", "league_other_fouls_beyond")
    if weight is None or (league_shooting is None and league_other is None):
        return None
    held: dict[str, dict[int, float]] = {"shooting_fouls_beyond": {}, "other_fouls_beyond": {}}
    for value in context.of("E5"):
        if value.team_id is not None and value.number is not None and value.name in held:
            held[value.name][value.team_id] = value.number
    return TeamFouls(
        weight, league_shooting, league_other, held["shooting_fouls_beyond"], held["other_fouls_beyond"]
    )


def team_fouls(context: Context) -> TeamFouls | None:
    """What a game's context has of its teams' fouls beyond their defenders, read once for the
    context. None where the context has no league number: one built for stage 1 or without E5, or
    for a game before the league has had a foul."""
    return context.once("the team foul tendency", lambda: _read(context))


def of_the_league(given: TeamFouls) -> TeamFouls:
    """The same with every team at the league's: an average team, whichever it is."""
    return replace(given, shooting={}, other={})


def _more(weight: float, league: float | None, teams: dict[int, float], team_id: int) -> float:
    if league is None:
        return 0.0
    return min(max(weight * (teams.get(team_id, league) - league), -_MOST), _MOST)


def more_shooting_fouls(given: TeamFouls, defense_team_id: int) -> float:
    """What one team's defense adds to the log odds that a try against it draws a shooting foul,
    on top of what the shooter's rate and the five defenders' rates give."""
    return _more(given.weight, given.league_shooting, given.shooting, defense_team_id)


def more_other_fouls(given: TeamFouls, defense_team_id: int) -> float:
    """What one team's defense adds to the log odds that a chance against it has a foul that isn't
    on a shot, on top of what the two fives' rates give."""
    return _more(given.weight, given.league_other, given.other, defense_team_id)
