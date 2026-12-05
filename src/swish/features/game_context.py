"""Group G of the catalog: game context. Conditions that hold for the whole game.

Built so far: G1. G2 and G3 come with step 1.6, and G4 with the team anchors of step 1.1.
"""

from collections.abc import Iterator

from swish.features import queries
from swish.features.context import Value
from swish.features.define import Asked, feature


@feature("G1")
def rest(asked: Asked) -> Iterator[Value]:
    """Rest: for each team, the days since its last game, whether this is the second night of a
    back-to-back or the third game in four nights, and its games in the seven days before."""
    for team_id, rest_days, is_back_to_back, last_3_days, last_7_days in asked.known.rows(
        queries.REST, [asked.game.game_id]
    ):
        # A team's first game of a season has no game before it, so these two are missing.
        yield asked.value("rest_days", rest_days, team_id=team_id)
        yield asked.value(
            "is_back_to_back", None if is_back_to_back is None else float(is_back_to_back), team_id=team_id
        )
        yield asked.value("is_three_in_four", float(last_3_days >= 2), team_id=team_id)
        yield asked.value("games_last_7_days", last_7_days, team_id=team_id)
