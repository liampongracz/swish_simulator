"""The baseline: stage 1's model, which every later stage must beat.

So far it projects a game's two scores from the team anchors: each team's offense and defense (I1),
its pace (I2) and home court (G4), and each player's minutes from his recent minutes (B1), his role
(B2) and his chance of playing (A2). It plays no game. The design is in the Models tab, under "The
three stages" and "Part 3: how long". What was chosen here is in
docs/decisions/2026-12-05-the-team-anchors.md and docs/decisions/2026-12-06-minutes.md.

**How a game's scores are projected:**

1. The game's pace is the home team's pace plus the visitor's, less the league's: each team moves
   the game from the league's average by its own effect.
2. Its possessions are that pace over the game's expected length, overtime included, since margins
   and totals are settled with overtime.
3. A team's points per 100 possessions are its offense plus the opponent's defense, less the
   league's average, and the home team gets half the home edge while the visitor loses half.
4. Each team's points are its possessions times that rate.

**How a team's minutes are projected:**

1. A player starts from his recent minutes in the games he entered.
2. His ceiling is the higher of his own high end and the high end of his role, a starter's or a
   reserve's, and never below his recent minutes or above the length of the game.
3. His chance of entering is his chance of playing times the share of the games he was available
   for that he entered.
4. Every player's minutes are multiplied by one number, each held to his ceiling, so that the
   minutes expected of the team, each player's counted by his chance of entering, come to five
   players for the game's expected length.
5. A player's minutes are for a game he plays in. So that number is worked out for him with his own
   chance of entering set to 1: a star who is questionable isn't given more minutes for the chance
   that he sits.

Box score lines come with steps 1.4 and 1.5, and the draws around these averages with the
simulator's stage 1.
"""

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from swish.features import Context

REGULATION_MINUTES = 48
PLAYERS_ON_THE_FLOOR = 5
DECIMALS = 6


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


@dataclass(frozen=True)
class PlayerMinutes:
    """The minutes one player is expected to play if he plays, with what they were made of: his
    recent minutes, his ceiling, and his chance of entering the game."""

    team_id: int
    player_id: int
    minutes: float
    recent: float
    ceiling: float
    chance: float


def scale_to(
    recent: Sequence[float], ceilings: Sequence[float], chances: Sequence[float], total: float
) -> float | None:
    """The number to multiply every player's recent minutes by, each then held to his ceiling, for
    the minutes expected of the team to come to ``total``. A player's minutes count by his chance of
    entering. None where every player at his ceiling still falls short of it.
    """
    order = sorted(range(len(recent)), key=lambda place: ceilings[place] / recent[place])
    held = 0.0
    free = math.fsum(chance * minutes for chance, minutes in zip(chances, recent, strict=True))
    for place in order:
        # Up to this number nobody from here on is at his ceiling, and the expected minutes rise in
        # a straight line.
        edge = ceilings[place] / recent[place]
        if held + free * edge >= total:
            return (total - held) / free if free > 0 else edge
        held += chances[place] * ceilings[place]
        free -= chances[place] * recent[place]
    return None


def player_minutes(context: Context) -> list[PlayerMinutes]:
    """The minutes of each player on the two rosters who has recent minutes to start from, in the
    order of team and player. A player with no chance of playing in the context is taken as sure to
    be available, and one with no share of games entered as sure to enter.
    """
    length = context.number("I2", "game_minutes") or REGULATION_MINUTES
    # Each feature's numbers by name and player, read once: a context holds hundreds of values.
    recent, role, playing = (
        {(value.name, value.player_id): value.number for value in context.of(feature)}
        for feature in ("B1", "B2", "A2")
    )
    by_team: defaultdict[int, list[tuple[int, float, float, float]]] = defaultdict(list)
    for value in context.of("B1"):
        if value.name != "minutes" or value.number is None or value.number <= 0:
            continue
        team_id, player_id = value.team_id, value.player_id
        assert team_id is not None and player_id is not None
        started = role.get(("started_last", player_id))
        of_role = role.get(("starter_high_minutes" if started else "reserve_high_minutes", None))
        highs = (recent.get(("high_minutes", player_id)), of_role, value.number)
        ceiling = min(max(high for high in highs if high is not None), length)
        available, enters = playing.get(("chance", player_id)), recent.get(("entered_share", player_id))
        chance = (1.0 if available is None else available) * (1.0 if enters is None else enters)
        by_team[team_id].append((player_id, min(value.number, ceiling), ceiling, chance))
    found = []
    for team_id, unordered in sorted(by_team.items()):
        players = sorted(unordered)
        starts = [minutes for _, minutes, _, _ in players]
        ceilings = [ceiling for _, _, ceiling, _ in players]
        chances = [chance for _, _, _, chance in players]
        for place, (player_id, minutes, ceiling, chance) in enumerate(players):
            # His minutes are for a game he plays in, so he is counted as sure to enter it.
            with_him = [*chances[:place], 1.0, *chances[place + 1 :]]
            by = scale_to(starts, ceilings, with_him, PLAYERS_ON_THE_FLOOR * length)
            scaled = ceiling if by is None else min(by * minutes, ceiling)
            found.append(PlayerMinutes(team_id, player_id, round(scaled, DECIMALS), minutes, ceiling, chance))
    return found
