"""Tonight's minutes for the kind of game and what the season has at stake. Step 2.1e of the minutes
and rotation model.

The design is in the Minutes and rotation tab, under "Part 5: game events": in playoff and play-in
games fewer players are used and the top of the rotation plays more (B11, G7), and a team whose
seeding is settled or that is out of contention rests its regulars (G6). What was chosen here is in
docs/decisions/2026-12-13-the-kind-of-game.md.

Stage 1's minutes are each player's recent nights, mostly of the regular season, and say neither.
So the minutes a team's templates are fitted to are stage 1's, each raised to a **power** and
scaled back to the team's expected total: above 1 the minutes move toward the players who play
most, and below 1 away from them.

- **The postseason.** In a team's first playoff or play-in game the power is ``tight_power`` (B11).
  Each of its postseason games puts more of the postseason into its players' recent nights, so
  what the power adds halves with every ``tight_half_life`` of them.
- **Nothing to play for.** In a regular season game of a team that is out of contention, whose seed
  is settled, or that is ``ease_behind`` wins or more behind the tenth seed for each game left
  (G6), the power is ``ease_power``.

Elsewhere it is 1 and the minutes are stage 1's. A context without the features gives 1 too.
"""

from collections.abc import Mapping

from swish.features import Context

__all__ = ["power_of", "reshaped"]

_PLAYOFFS, _PLAY_IN = "playoffs", "play_in"


def _game(context: Context, feature: str) -> dict[str, float]:
    return {
        value.name: value.number
        for value in context.of(feature)
        if value.team_id is None and value.player_id is None and value.number is not None
    }


def _team(context: Context, feature: str, team_id: int) -> dict[str, float]:
    return {
        value.name: value.number
        for value in context.of(feature)
        if value.team_id == team_id and value.player_id is None and value.number is not None
    }


def power_of(context: Context, team_id: int) -> float:
    """What a team's minutes are raised to tonight, from the kind of game (G7) and rotation depth
    (B11), or the season's phase (G6). 1 where neither applies or the context hasn't them."""
    kind = _game(context, "G7")
    depth = _game(context, "B11")
    if kind.get(_PLAYOFFS) or kind.get(_PLAY_IN):
        tight, half_life = depth.get("tight_power"), depth.get("tight_half_life")
        if tight is None or not half_life:
            return 1.0
        games = _team(context, "G7", team_id).get("postseason_games", 0.0)
        return 1.0 + (tight - 1.0) * 0.5 ** (games / half_life)
    phase = _game(context, "G6")
    ease, behind_from = phase.get("ease_power"), phase.get("ease_behind")
    if ease is None or behind_from is None:
        return 1.0
    team = _team(context, "G6", team_id)
    if team.get("out") or team.get("settled") or team.get("behind", 0.0) >= behind_from:
        return ease
    return 1.0


def reshaped(minutes: Mapping[int, float], chances: Mapping[int, float], power: float) -> dict[int, float]:
    """Each player's minutes if he plays, raised to ``power`` and scaled so that the team's expected
    minutes, each player's minutes times his chance of entering, are what they were. A player with
    none keeps none."""
    if power == 1.0:
        return dict(minutes)
    raised = {player_id: one**power if one > 0 else 0.0 for player_id, one in minutes.items()}
    before = sum(one * chances.get(player_id, 1.0) for player_id, one in minutes.items())
    after = sum(one * chances.get(player_id, 1.0) for player_id, one in raised.items())
    if before <= 0 or after <= 0:
        return dict(minutes)
    return {player_id: one * before / after for player_id, one in raised.items()}
