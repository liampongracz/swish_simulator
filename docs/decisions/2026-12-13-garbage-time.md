# Garbage time

Decided 2026-12-13, for the Possession model tab ("Garbage time: left out of the fits, and simulated
with one league adjustment for those stretches") and the Simulator tab ("Garbage time: once both
benches are emptied, the league adjustment for those stretches applies to every draw").

The code is `swish.features.game_state` (H1, which now measures it, raised to version 2),
`swish.models.game_state` (`garbage_time`), the loop in `swish.simulator.loop`, the layer
`garbage_time` in `swish.simulator.record`, and `swish backtest game-state`.

## Why

Every rate of a player leaves garbage time out, by the design's rule (a possession that starts 20
or more apart with under 8 minutes left), because effort and rotations change. So once both teams
have emptied their benches in a simulated game, the players on the floor are drawn at rates
measured in competitive play, and nothing says how real garbage time differs. The design names one
league adjustment for those stretches. Its fits leave garbage time out, and the game state (H1) is
fitted on stints with garbage time left out too.

## What real garbage time looks like

A team empties its bench where blowout benching (B9) marks it: from the step none of its regulars
is on the floor again, in the second half, with the margin 15 or more either way. A stint is in
garbage time where it is on the floor at the middle of the step the second of the two benches was
emptied at, or later. On the development seasons:

| Season | Games | Both benches emptied | Garbage possessions | Of all | Points per 100 there | Everywhere | Seconds a possession, there and everywhere |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 2022-23 | 1,319 | 154 (11.7%) | 2,477 | 0.94% | 100.4 | 113.7 | 13.91, 14.47 |
| 2023-24 | 1,318 | 238 (18.1%) | 4,018 | 1.54% | 100.2 | 114.0 | 13.89, 14.58 |
| 2024-25 | 1,320 | 208 (15.8%) | 3,596 | 1.37% | 100.5 | 113.4 | 13.70, 14.51 |

About one game in six has it, for close to four minutes. The ten players on the floor are worse
than average, by 6.1 to 7.3 points for each 100 possessions on player impact (I3), but that is less
than half of the 13-point drop. A first probe took each garbage stint's points beyond its ten
players and beyond what H1's regression gives for its margin, clock and floor:

- **Once both benches are emptied**, 3.3 to 8.7 points for each 100 possessions fewer, by season.
- **With only one bench emptied**, 2.3 to 4.6 fewer.
- **In garbage time by the 20-point rule with both benches not yet emptied**, nothing: +0.1 to +0.9.
- **Leading or trailing** doesn't split it the same way twice (-14.7 and -2.7, -3.7 and -8.0, -4.2
  and -2.3), so it is one number for both teams.
- **The play:** more turnovers (0.133 to 0.148 a chance, against 0.120 to 0.125), more threes (3
  points more of the attempts), fewer makes (44.3 to 45.3% against 46.7 to 47.5%), more free throws
  and about as many offensive rebounds.
- **The pace**: a chance takes 0.96 of the league's. Lineup pace (F8), which counts garbage time,
  gives the fives on the floor then only 0.02 to 0.06 seconds less of a first chance, against the
  0.5 seconds of a chance they are short.

## What the design left open, and what was chosen

- **Where it is measured: in H1.** It is a game state, and H1 already takes the ten players off with
  I3's impacts and has the regression it is measured beyond. Two values are added, raising H1 to
  version 2: `garbage_time_points`, the possession-weighted points for each 100 possessions left over
  in garbage time beyond the ten players and the regression, and `garbage_time_pace`, garbage time's
  seconds for each possession over those of every stint of regulation, both over this season and
  last. Each has the hundreds of possessions behind it as its sample, and both are given only with
  1,000 possessions behind them (`GARBAGE_LEAST`).
- **Beyond the game state, not instead of it.** The loop applies H1's margin term in garbage time
  too, so what garbage time adds is what is left after it.
- **When it applies: both benches emptied**, as the design says, and the loop's own marker: a team's
  bench is emptied by B9's chance and stays emptied until the margin falls under `margin_closes`. One
  bench emptied leaves some (2 to 5 points), and the design doesn't name it.
- **What it moves: every make and every chance's length.** "Applies to every draw" with "one league
  adjustment": the points go into the log odds of every attempt going in, over the same conversion
  H1 uses (`points_per_log_odds`), and the pace multiplies the length of every chance. The turnovers
  and the threes aren't drawn apart: the points carry them.
- **Not sized by H1's weight.** It has its own layer, `garbage_time`, which a run can switch off, and
  the season check plays each game again without it ("No garbage").
- **The reconciliation is on top.** A run's pilot plays garbage time too, so the reconciliation
  (S5) moves each team's makes back toward its anchors: garbage time moves the points within a
  game, from the end of the bench to the rest, more than the total.

## The values

| Built for | Points for each 100 possessions | Pace | Behind it, possessions |
| --- | --- | --- | --- |
| 2022-11-09 | -4.56 | 0.946 | 2,785 |
| 2023-06-12 (2022-23's finals) | -5.30 | 0.953 | 4,930 |
| 2023-11-14 | -4.86 | 0.961 | 2,923 |
| 2024-06-17 (2023-24's finals) | -6.05 | 0.956 | 6,305 |
| 2024-11-12 | -6.60 | 0.948 | 4,525 |
| 2025-06-22 (2024-25's finals) | -6.74 | 0.948 | 7,484 |

So about -0.10 to -0.13 in the log odds of every attempt, at 0.51 points for each 1 of them.

## How it is scored

`swish backtest game-state` scores it on the games walked: each game's stints from where both
benches were emptied, the regulars counted over the games walked before, each team's points for
each 100 possessions set against the ten players with the game state, alone and with garbage
time's points, by the squared miss counted by possessions, with the dates resampled. Garbage time's
seconds for each possession, over every stint's of the same games, are set beside the feature's
pace. It is kept if it is better in 95 percent of the resamples.

## Kept

Over 2022-23 to 2024-25, 3,690 games of which 521 had both benches emptied, 1,570 rows: the game
state alone 138.42, with garbage time 136.97, -1.450 (-2.884 to -0.034 in 90% of resamples of the
dates), better in 95.2% of them. These games played garbage time at 0.956 of the seconds of a
possession, where the feature said 0.950. On 2024-25 alone, 186 games and 562 rows, it was -0.848,
better in 67.2% of resamples: one season has too little garbage time to say much on its own.

## In the simulated games

Every 15th game of 2024-25 (82 games) was played 300 times with garbage time on and again with it
off ("No garbage"), with the reconciliation on, as a run has it:

| | Both benches emptied | Of the possessions | Points per 100 there | Everywhere | Seconds a possession there |
| --- | --- | --- | --- | --- | --- |
| Off | 13.4% of games | 1.04% | 108.3 | 112.8 | 14.32 |
| On | 13.8% of games | 1.08% | 103.4 | 112.9 | 13.81 |
| Real, 2024-25 | 15.8% of games | 1.37% | 100.5 | 113.4 | 13.70 |

- **It moves garbage time most of the way to the real one:** 4.9 of the 7.8 points for each 100
  possessions, and the seconds of a possession from 14.32 to 13.81 against 13.70 real. The rest is
  the reconciliation, which raises each team's makes a little everywhere to keep its points on its
  anchor, and the turnovers, which the points carry only through the makes.
- **The totals don't move:** the simulated total is +0.15 points higher with it on (0.15 is noise:
  the game-by-game differences have a spread of 1.47), since the reconciliation keeps the teams on
  their anchors. Garbage time moves points within a game, from the end of the bench to the rest.
- **The simulated games empty both benches a little less often** than the real ones (13.8% against
  15.8%), which is B9's and the margins', not garbage time's.

## To run

    swish backtest game-state --from 2022-10-18 --to 2025-04-13
    swish backtest simulator --from 2024-10-22 --to 2025-04-13 --every 10
