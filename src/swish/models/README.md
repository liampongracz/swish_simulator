# swish.models

The baseline, minutes and possession models: fitting and loading.

- Design: [Minutes and rotation](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.qrbpcd5qkbee) and [Possession model](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.dx47u1vh3uho)
- May import from: common, db and features.
- Reads nothing from the market schema, and no view or macro built on it. The models never see betting lines, and `tests/test_market_wall.py` holds that.

**Status:** the first parts of the baseline, built as steps 1.1 and 1.3a to 1.3d of the feature
builder's steps. It gives a game's two scores from the team anchors in the game's context, and each
player's minutes from his full-strength minutes, the shifts for teammates who may sit, his role, his
chance of playing and the share of his minutes he plays tonight for a return, a listing or a heavy
night, scaled to the team's total and held to the team's usual minutes by position.
Nothing is fitted here yet: the anchors and the chance of playing are fitted in `swish.features`.
The choices made are in [the team anchors](../../../docs/decisions/2026-12-05-the-team-anchors.md)
and [minutes](../../../docs/decisions/2026-12-06-minutes.md).

```python
from swish.features import build_context
from swish.models import player_minutes, team_scores

context = build_context(db, runtime.paths, registry, "0022500615", cutoff)
scores = team_scores(context)
scores.margin, scores.total  # the home team's margin and both teams' points, overtime included

for player in player_minutes(context):
    player.minutes  # the minutes he is expected to play if he plays
```

## The modules

| Module | What it holds |
| --- | --- |
| `baseline.py` | `team_scores`: a game's pace, possessions and each team's points from team offense and defense (I1), pace (I2) and home court (G4). It gives nothing when the context lacks one of them. `player_minutes`: each rostered player's minutes if he plays, from his full-strength minutes (B3), the shifts for the regular teammates who may sit (B4), his role (B2) and his chance of playing (A2), scaled by `scale_to` to the team's total under each player's ceiling. Where the context has the team's usual minutes by position (B5, dropped from the registry for now), the minutes at guard, wing and big are held to their usual range by the players' position scores (P3). With `full_strength` off it starts from his recent minutes (B1) instead, with no shift and no pool. |
