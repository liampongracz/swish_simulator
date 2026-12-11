"""What each team comes into the game with, and how far it moves the team's rating tonight.

The design is in the Features tab, under "G. Game context", and the build order's step 1.6. What was
chosen here is in docs/decisions/2026-12-08-rest-travel-and-altitude.md.

The feature builder gives each team's conditions tonight (G1 rest, G2 travel, G3 altitude) and, in
each feature's table ``ConditionEffects``, what one of each condition the registry uses adds to the
points a team scores and to the points it allows for each 100 possessions, and how much of it is
usual for a team at home and for a team away. A team's shift is the sum over its conditions of the
effect times how far tonight is from usual. A team's rating and the home edge already hold the usual
amount: so the second night of a back-to-back counts for a little less than the whole effect, and a
rested night for a little the other way.
"""

from swish.features import Context
from swish.features.game_context import CONDITIONS, ConditionEffects
from swish.models.roster import Shift

DECIMALS = 6


def condition_shifts(context: Context) -> dict[int, Shift]:
    """Each team's shift tonight for its rest, travel and altitude, by team. A condition the context
    has no effect for moves nothing, and where it has none at all no team is given."""
    game = context.game
    found: dict[int, tuple[float, float]] = {}
    for feature_id, conditions in CONDITIONS.items():
        effects = context.table(feature_id, ConditionEffects)
        if effects is None:
            continue
        tonight = {(value.team_id, value.name): value.number for value in context.of(feature_id)}
        for state in conditions:
            effect = effects.by_condition.get(state)
            if effect is None:
                continue
            for team_id in (game.home_team_id, game.away_team_id):
                at_home = team_id == game.home_team_id and not game.is_neutral_site
                # A team with no game before this one has none of a condition, as in the fit.
                more = (tonight.get((team_id, state)) or 0.0) - effect.usual(at_home=at_home)
                offense, defense = found.get(team_id, (0.0, 0.0))
                found[team_id] = (offense + effect.scored * more, defense + effect.allowed * more)
    return {
        team_id: Shift(round(offense, DECIMALS), round(defense, DECIMALS))
        for team_id, (offense, defense) in sorted(found.items())
    }
