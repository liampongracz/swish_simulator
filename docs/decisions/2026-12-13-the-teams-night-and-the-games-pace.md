# The team's night and the game's pace

Decided 2026-12-13, for the rest of step 2.6b of the possession model, the ranges. It follows
[the player's night](2026-12-11-the-players-night.md), the first part, and
[the reconciliation](2026-12-13-the-reconciliation.md), whose averages the ranges are around.

Since changed by [the stage 2 audit](2026-12-14-the-stage-2-audit.md): each chance's length is drawn
by how it started, the team's night is sized again and stays 0, and the game's pace and a game's
night shared by both teams are drawn to bring the totals in.

The code is `swish.simulator.stage2` (`nights_of`), the loop's `lengths` and `_of_the_players`, and
`nights_asked` in `swish.backtest.simulator`.

## What the design asks

The Possession model tab's ranges have five layers, "each fitted to explain what the layers above
it leave over": chance, rate uncertainty, the player's night (C13), the team's night, "a shift
shared by all of a team's players in a game", sized from "the spread of team scoring around its
prediction that the layers above don't explain", and the game's pace, "a shift in chance length
shared by both teams", sized from "the spread of possessions per game around its prediction". "The
team's night and player's night layers are kept only if coverage improves." And "the two teams'
scores in a game rise and fall together, because they share the pace and the referees. Simulated
games must reproduce that link as well as the spread of each score, or totals come out too narrow
and margins too wide."

## What is built

- **The draws.** For each simulated game, from the block's `nights` stream (kept for it since S4):
  one standard normal number for each team, times `team_night_spread` (points for each 100
  possessions) over 100 and over the reconciliation's 0.44 points a possession for each 1 of log
  odds, added to the log odds of every make of that team's; and one for the game, times
  `game_pace_spread`, whose exponent multiplies every chance's length for both teams. Both are in
  `config/simulator.toml` and draw nothing at 0. The layer `nights` switches both off.
- **The reconciliation sees them.** The pilot is played with the nights, so a run still lands on its
  target whatever they add on average.
- **The sizing.** `swish backtest simulator` writes, for each team of each game, its real points and
  possessions beside the simulated mean and variance of each, of its points for each 100
  possessions, and the simulated correlation of the two teams' points. From those it prints each
  layer's size: the root mean square of what happened less the simulated average, less the
  simulated games' own variance, plus the spread the run already drew, as a square root. It also
  prints how the two teams' misses move together, real and simulated.

The rate uncertainty layer, each player's true rates drawn once a game from how unsure his estimate
is, isn't drawn: what is below says the games are wide enough already, and it would widen both the
margin and the total. `swish.models.swings` has its draws (`true_rates`) for when it is wanted. The
player's night (C13) was dropped on 2024-25.

## Sized on 2023-24

Every third game of 2023-24 played 200 times, reconciled with the weights of
[the reconciliation](2026-12-13-the-reconciliation.md):

- A team's points missed the reconciled average by 11.1 a game (root mean square), and the
  simulated games already spread them 12.0. Nothing is left for a team's night: its size is 0.
- The two teams' misses moved together by +0.25, and their simulated points by +0.43.

And on 2024-25:

- Every game played 200 times, reconciled the same way: a team's points missed by 11.4, and the
  simulated games spread them 12.1. The misses moved together by +0.25, the simulated points by
  +0.38. The margin of the simulated games spread 13.5 where the reconciled average margin missed
  by 13.9, and the total 20.1 where the total missed by 18.0.
- The season check on a tenth (124 games, 248 team-games, as in
  [the reconciliation](2026-12-13-the-reconciliation.md)), sized on points: a team's points missed
  by 11.5 and spread 12.1, so a team's night of 0; possessions missed by 5.0% and spread 5.0%, so a
  game's pace of 0. The margin held 45% and 75% in its middle 50 and 80 percent, and the total 47%
  and 84%.

**Points, not ratings.** The season check first sized the team's night on a team's points for each
100 possessions. On the three stretches of the tenth that asked for 5.66, 0 and 1.62, where their
points asked for 3.03, 0 and 0. In the real games a team's rating and its possessions miss in
opposite directions (a correlation of -0.21, -0.21 and -0.11 between the two misses on the three),
as a possession more or fewer moves the rating the other way, and in the simulated games they
hardly do; so the rating alone looks too narrow while the points it makes are wide enough. The
design names "the spread of team scoring", and it is the points that the margin and the total are
made of, so the check now sizes the night on them.

## Why both stay 0

Neither layer can improve coverage when the simulated games are as wide as the real misses or wider,
so both spreads stay 0, which draws neither, and the season check plays no games with them switched.
What the ranges get wrong is the link between the two teams' points, which is stronger in the
simulated games than in the real ones. A team's points spread about right, so the simulated margins
come out narrow and the totals wide, which the design warns of the other way round. A team's night
drawn for each team would widen both. What is shared by the two teams in the simulated game beyond
the pace and the officials is the next thing to look at: the game state (H1) moves the trailing
team's makes up and the leading team's down, which ties the scores together, and is a first
suspect.

## To run

On the MacBook, from `~/projects/NBA_SIM/swish_sim`:

```
uv run swish db copy
uv run swish backtest simulator --from 2024-10-22 --to 2025-04-13 --every 10
```

The sizes are printed after the coverage of the ranges, and the team-games are written under
`backtests/simulator/`.
