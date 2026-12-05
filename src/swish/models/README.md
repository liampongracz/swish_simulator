# swish.models

The baseline, minutes and possession models: fitting and loading.

- Design: [Minutes and rotation](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.qrbpcd5qkbee) and [Possession model](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.dx47u1vh3uho)
- May import from: common, db and features.
- Reads nothing from the market schema, and no view or macro built on it. The models never see betting lines, and `tests/test_market_wall.py` holds that.

**Status:** the first part of the baseline, built as step 1.1 of the feature builder's steps. It
gives a game's two scores from the team anchors in the game's context. Nothing is fitted here yet:
the anchors are fitted in `swish.features`. The choices made are in
[the team anchors](../../../docs/decisions/2026-12-05-the-team-anchors.md).

```python
from swish.features import build_context
from swish.models import team_scores

scores = team_scores(build_context(db, runtime.paths, registry, "0022500615", cutoff))
scores.margin, scores.total  # the home team's margin and both teams' points, overtime included
```

## The modules

| Module | What it holds |
| --- | --- |
| `baseline.py` | `team_scores`: a game's pace, possessions and each team's points from team offense and defense (I1), pace (I2) and home court (G4). It gives nothing when the context lacks one of them. |
