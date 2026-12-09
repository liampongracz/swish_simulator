# The role cluster: the prior of the rest of a line

Decided 2026-12-09, for the fourth and last part of baseline step 1.5b. The code is
`swish.features.player_profile` (P4), `swish.features.box_rates` (C12) and `swish.backtest.stats`,
and the command is `swish backtest stats`.

**It is built and not yet judged on a real season.** It stays if it lowers the error of the new
players' lines in 95 percent of resamples and makes no statistic worse overall. `role_prior` in
C12's entry switches it on and off.

## What the design asks for

- P4, "Role cluster": "Group of similar players, clustered from position scores, size and rates
  before the cutoff", the "first prior layer for rookies and players with few minutes".
- "Layered priors": the first layer is "the league rate for the player's role cluster and size".

## Why

On 2024-25 the new players' threes are the furthest of their statistics from the season average,
0.038 worse in every resample, and their assists are worse too. A new player is started from the
league's rate, so a new center is given a guard's share of the league's threes and assists. The
draft slot says how much less a rookie does than the league, and size speaks for rebounds, steals
and blocks. Neither says that a guard shoots threes and a center doesn't.

## The clusters are the three positions

The design asks for groups of similar players clustered from position scores, size and rates. The
position scores (P3) are already that: each player's size is read from four of his rates, his
rebounds and blocks against his assists and the share of his shots that are threes, and the league
is cut into guards, wings and bigs with soft edges. So the roles are those three, and a player
belongs to each by his score for it.

A clustering fitted afresh, such as k-means on every rate, was not built. It would have to be
refitted each Monday with nothing to keep a cluster the same from week to week, a new player would
still have to be placed in one with almost nothing known of him, and three groups along the one
line that separates players most is what the baseline can use. It is under "What is left out".

## What P4 gives

For each player on either roster:

- `guard_share`, `wing_share` and `big_share`, which add to 1. The sample is the minutes his
  position scores were counted over.
- `points_times_league`, and the same for the other six statistics: what the players of his roles
  do for each minute, as a multiple of what the league does.

**How far a player belongs to each role:**

- Where he has played this season or last, by his position scores.
- Where he hasn't, by his listed position in `ref.players`, each letter an equal part: "G" is a
  guard, "F" a wing, "C" a big, and "F-C" half a wing and half a big.
- With few minutes, by some of each: his scores count by the minutes behind them and his listed
  position by 300, the minutes the position scores themselves pull a player's rates toward the
  league's by. A position score from 40 minutes is mostly the league's middle, and the listing
  knows more.
- With neither, he has no role and no value.

**A role's rate** is what the league's players did for each minute over this season and last, as of
the latest Monday, each counted by his score for the role, as a multiple of the league's rate over
the same lines. A player's multiple is the three roles', each counted by his share.

## How C12 uses it

The league's rate of a statistic is multiplied by the player's role multiple before anything is
pulled toward it, for each statistic his size gave nothing for. With both priors on that is
points, assists, threes and turnovers, and rebounds, steals and blocks start from his size. For a
player whose height and weight aren't on file, the role speaks for all seven. A rookie's draft
slot is multiplied in as well.

Size is taken before role for its three because a role is read from a player's rebounds and
blocks, which a new player doesn't have, and his height is on file the day he is drafted.

## How it is judged

`swish backtest stats` builds the lines up a prior at a time: the league prior, the draft slot,
size, age, and then role, which is the baseline. Role is judged on the baseline against the age
step, for the players with no game of an earlier season, on points, assists, threes and
turnovers.

## On real seasons

To be added here from `swish backtest stats --from 2024-10-22 --to 2025-04-13`.

## What is left out for now

- **Clusters fitted afresh,** from every rate and size together, and more than three of them.
- **Size within a role.** A tall guard is given a guard's threes and his own size's rebounds, each
  as if the other didn't matter.
- **A role for minutes.** The minutes features have their own use of position scores.
