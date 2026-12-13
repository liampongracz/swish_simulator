# The step-by-step model waits

Decided 2026-12-12, at the end of stage 2's features. The design's rotation timeline has two parts:
templates, a coach's own past rotations edited for tonight's roster (B13), and a step-by-step
substitution model for a team with fewer than five templates that fit, read from each player's
stint lengths and rest (B6) and from the score and fouls (B7). The templates are built and kept.
The step-by-step model is not built, and this is why.

## What the design asks

Under "Coverage first" in the Minutes and rotation tab, the design says the coverage count "sets
how much work the step-by-step model deserves. If coverage is around 90 percent, it can stay
simple."

## What 2024-25 showed

- **Coverage is above 90 percent.** [Template coverage](2026-12-11-template-coverage.md) found 93.9
  percent of team-games with five or more rotations of the coach's that fit, and 97.6 percent once
  a team has played 40 games under its coach.
- **Where fewer than five fit, the templates still win.** `swish backtest rotation` scores those
  team-games on their own. On the third run on 2024-25 they were about 3.6 percent of the
  player-steps, and the edited templates scored 0.4440 there against 0.4875 and 0.5265 for the
  two references, every step alike and the rotations as played. The few rotations a team has are
  still better than either, so a model built for those games has little to win.
- **What is left is a new coach's first games.** A team with no rotation at all under its coach
  has no template, and `swish.models.rotation.templates_for` raises a RotationError for it. Ten
  team-games of 2024-25 had no earlier game under the coach.

## What is done instead

- **B6 and B7 are not built**, and have no entry in the registry. The design's catalog keeps them.
- **The simulator needs a rule for a team with no rotation**, for the few games after a coaching
  change. The simplest is to fall back to the team's rotations under its last coach, which the
  library leaves out today, and failing that every step alike, which `swish backtest rotation`
  already builds as a reference. That belongs with wiring the rotation into the simulator.

## When to come back to it

If the simulated games' realism checks in step 2.7 show rotations that are wrong where few
templates fit, or a season's coverage falls well under 90 percent, the step-by-step model is the
next thing to build. Until then the work goes where 2024-25 says the rotation is weakest: the
starting five in the second and fourth quarters, and the bench emptied too early in a close
finish.
