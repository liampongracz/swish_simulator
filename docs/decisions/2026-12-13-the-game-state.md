# The game state

Decided 2026-12-13, for H1 and H2 of the Features tab ("H. Game state"): H1 is the margin,
"trailing teams speed up and shoot more threes late; leading teams slow down; big margins bring on
reserves", and H2 the time left. The Possession model tab has a chance's draws take "game state
(score margin, time remaining, period)". Both enter at stage 2.

The code is `swish.features.game_state` (the feature, H1, with H2 in it), `swish.models.game_state`
(what a margin adds to a make), the loop in `swish.simulator.loop`, and `swish backtest game-state`
with the margin table of `swish backtest simulator`.

## Why now

The third run of the simulator on a tenth of 2024-25 ([stage 2 in the
loop](2026-12-13-stage-2-in-the-loop.md)) found its margins too wide: a game's simulated margin
spreads about 17 points around its average, where real games spread about 13 around stage 1's
projection, and twice as many simulated games end 20 or more apart. Benches are emptied about twice
as often as they should be for the same reason. At the league's rates with a fixed rotation the
loop spreads a margin 17.1 points, so the width is the possessions' own: each is drawn by itself,
and nothing pulls a lead back. Liam chose to fit how play moves with the margin and the time left
and apply it in every chance, ahead of the team's night and the reconciliation.

How much it would take: if each team scores s points a possession less for each point it leads by,
a lead shrinks by 2s of itself every pair of possessions. Over a game's 100 pairs, s of 0.003, or
0.3 points for each 100 possessions for each point of margin, brings a spread of 17 to about 13.
That is the size the fit is set against. If the games hold less, the rest of the width is elsewhere,
and the simulator's margin table says how much is left.

## What the feature measures

Each stint of this season and last, garbage time left out, gives two rows: each team's points for
each 100 possessions in it. From each is taken what its five on offense and the other five on
defense give, as player impact (I3) has them. What is left is one regression, a stint counted by
its possessions:

    left over = constant + home edge x (a half either way) + slope[band] x margin

where the margin is the one the team with the ball had as the stint started, held to 20 points
either way, and the band is the stint's place on the clock. The feature gives each band's slope, in
points for each 100 possessions for each point of margin, with the hundreds of possessions behind
it as its sample, and the constant, the home edge, the cap, the weight and the conversion below.

## What the design left open, and what was chosen

- **Beyond the ten players.** The design's H1 counts "big margins bring on reserves". The reserves
  are the rotation's: the templates are real rotations, and a bench emptied in a blowout is B9's.
  Measured on points alone, a lead's slope would hold the reserves too, and the loop would count
  them twice, as it did foul trouble. So the players on the floor are taken off first, by I3's
  impacts, fitted again here with I3's own k, half-life and tuned numbers (its entry's numbers are
  kept the same as I3's). What is left is how the same players score with a lead and without.
- **The stint's margin as it started.** Fives are known for each stint, not each possession, and
  a stint's starting margin is set before any of its own points, so a stint's points can't lean on
  the margin they make.
- **Four bands of the clock (H2):** the first half, the third quarter, the fourth to its last four
  minutes, and those four minutes, with overtime in the last. The design says "late"; a slope for
  each lets the games say how late. A band with under 100 possessions behind it has no slope and
  moves nothing.
- **A cap of 20 points.** Garbage time is left out of the fit, so leads past 20 are seen only early
  in games, and a straight line is not run out past where it was fitted.
- **Two seasons, every stint alike.** It is one league-wide number for each band, and every
  stint of the two seasons counts by its possessions alone, with no recency weight, so it moves
  slowly from week to week.
- **What it leans.** A team that leads is more often a team having a good night, which lifts its
  points and pulls a slope toward 0. The impacts are fitted without the margin, and take a little
  of it in too, which also pulls toward 0. So a measured slope is, if anything, smaller than the
  true one.
- **It moves the makes.** The possession model adds to the log odds that every attempt of the team
  with the ball goes in, fouled or not: the band's slope, times the margin held to the cap, times
  the weight, over what moving every attempt's log odds by 1 adds to a possession. That conversion
  is the feature's `points_per_log_odds`: the league's twos and threes for each possession, each by
  its value times p(1 - p) at the league's accuracy for it, about 0.5. The loop reads the margin as
  the chance ends and the half minute it is in. The make is the one lever that moves points without
  moving the number of possessions, so the average total stays where it was, and it is what a
  player's night already moves.
- **Pace and the three-point rate are not moved yet.** "Trailing teams speed up and shoot more
  threes late" changes totals more than margins, and the margin is what is wrong. They are the next
  part of H1 if the margin table says so.
- **Garbage time** plays the same slopes, at the cap. The design's league adjustment for those
  stretches is still to come.
- **The weight** is 1 to start, as measured, and the feature is a candidate until it is scored.

## How it is scored

- `swish backtest game-state` builds each game's context from what was known at the run's cutoff,
  reads the game's stints after it, and scores each team's points for each 100 possessions in each
  stint against the ten players' impacts alone and with the game state, by the squared miss
  counted by possessions. It prints the slopes as of the last date and a table of what was expected
  and what happened beyond the players, by the margin, before the fourth quarter and in it. It also
  runs in `swish backtest stage-2`.
- `swish backtest simulator` plays each game again with the game state switched off ("No state"
  beside "All in"), and a new table sets each game's real margin and total against the simulated
  ones under every switch: how far what happened fell from the simulated average, each game's own
  simulated spread, the share inside the middle 50 and 80 percent of the simulated games, and the
  games decided by 20 or more. A calibrated game holds 50% and 80%, and its spread is near its
  misses.

The game state is kept if the first passes in 95 percent of resamples of the dates and the second
moves the margin's spread toward its misses and its ranges toward 50% and 80%. A run can switch it
off as the layer `game_state`.

## To run

On the MacBook, from `~/projects/NBA_SIM/swish_sim`:

```
uv run swish db copy
uv run swish backtest game-state --from 2024-10-22 --to 2025-04-13
uv run swish backtest simulator --from 2024-10-22 --to 2025-04-13 --every 10
```
