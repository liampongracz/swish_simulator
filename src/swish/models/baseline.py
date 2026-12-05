"""The baseline: stage 1's model, which every later stage must beat.

So far it projects a game's two scores from the team anchors: each team's offense and defense (I1),
its pace (I2) and home court (G4). It plays no game. The design is in the Models tab, under "The
three stages", and what was chosen here is in docs/decisions/2026-12-05-the-team-anchors.md.

**How a game's scores are projected:**

1. The game's pace is the home team's pace plus the visitor's, less the league's: each team moves
   the game from the league's average by its own effect.
2. Its possessions are that pace over the game's expected length, overtime included, since margins
   and totals are settled with overtime.
3. A team's points per 100 possessions are its offense plus the opponent's defense, less the
   league's average, and the home team gets half the home edge while the visitor loses half.
4. Each team's points are its possessions times that rate.

Player minutes and box score lines come with steps 1.2 to 1.5, and the draws around these averages
with the simulator's stage 1.
"""

from dataclasses import dataclass

from swish.features import Context

REGULATION_MINUTES = 48


@dataclass(frozen=True)
class TeamScores:
    """The points each team is expected to score, overtime included, and the possessions each is
    expected to have."""

    home: float
    away: float
    possessions: float

    @property
    def margin(self) -> float:
        """The home team's points less the visitor's."""
        return self.home - self.away

    @property
    def total(self) -> float:
        """Both teams' points."""
        return self.home + self.away


def team_scores(context: Context) -> TeamScores | None:
    """The scores the team anchors in a game's context give, or None if the context lacks one of
    them, as it does before the database has any finished game."""
    game = context.game
    league = context.number("I1", "league_per_100")
    league_pace = context.number("I2", "league_pace_per_48")
    minutes = context.number("I2", "game_minutes")
    edge = context.number("G4", "home_per_100")
    home, away = (
        (
            context.number("I1", "offense_per_100", team_id=team),
            context.number("I1", "defense_per_100", team_id=team),
            context.number("I2", "pace_per_48", team_id=team),
        )
        for team in (game.home_team_id, game.away_team_id)
    )
    asked = (league, league_pace, minutes, edge, *home, *away)
    numbers = [number for number in asked if number is not None]
    if len(numbers) < len(asked):
        return None
    league, league_pace, minutes, edge, *sides = numbers
    home_offense, home_defense, home_pace, away_offense, away_defense, away_pace = sides
    possessions = (home_pace + away_pace - league_pace) * minutes / REGULATION_MINUTES
    home_rate = home_offense + away_defense - league + edge / 2
    away_rate = away_offense + home_defense - league - edge / 2
    return TeamScores(possessions * home_rate / 100, possessions * away_rate / 100, possessions)
