"""E9 of the catalog at stage 2: coach tenure, and what the rotation model does with the previous
coach's games.

Step 2.1e of the minutes and rotation model. The design is in the Features tab, row E9, and in the
Minutes and rotation tab, under "Part 5: game events": after a coaching change, games under the
previous coach are discounted, and their rotations leave the template library. What was chosen here
is in docs/decisions/2026-12-13-the-kind-of-game.md: on the first 20 games of every coaching change
of 2021-22 to 2024-25, any discount of the previous coach's rotations made the templates worse, so
the feature is dropped.

For each team it gives the coach in charge on the game's date, from the hand-kept list of who
coached each team when (``ref.coach_spells``), the day his spell began, and the team's games under
him before tonight. With them is the discount, ``previous_coach``, that the templates' weights
(``swish.models.rotation``) give each rotation of the team's played before that day.
"""

from collections.abc import Iterator

from swish.features import queries
from swish.features.context import Value
from swish.features.define import Asked, feature

# The tuned number: what a template's weight is multiplied by when it was played before tonight's
# coach took over. 1 is no discount. It is above 0, so a new coach's first game still has
# templates.
PREVIOUS_COACH = "previous_coach"


@feature("E9", tuned=(PREVIOUS_COACH,))
def coach_tenure(asked: Asked) -> Iterator[Value]:
    """Coach tenure, for each team: ``coach``, the coach in charge on the game's date, ``since``, the
    day his spell began, each as text, and ``games``, the team's games other than the preseason's
    from that day to before tonight whose results were known. Each is missing for a team with no
    coach on file that day. With them is ``previous_coach``, about the game."""
    game = asked.game
    yield asked.value(PREVIOUS_COACH, asked.tuned(PREVIOUS_COACH))
    rows = asked.known.rows(queries.COACH_TENURE, [game.game_date, game.home_team_id, game.away_team_id])
    # The spells come in the order they began, so a team's last is the one in charge.
    found = {int(team_id): (str(coach), from_date, int(games)) for team_id, coach, from_date, games in rows}
    for team_id in (game.home_team_id, game.away_team_id):
        if team_id not in found:
            for name in ("coach", "since", "games"):
                yield asked.value(name, team_id=team_id)
            continue
        coach, since, games = found[team_id]
        yield asked.value("coach", text=coach, team_id=team_id)
        yield asked.value("since", text=since.isoformat(), team_id=team_id)
        yield asked.value("games", games, team_id=team_id)
