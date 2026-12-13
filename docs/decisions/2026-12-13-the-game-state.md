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

## On 2024-25: kept

`swish backtest game-state` over the whole of 2024-25, 1,230 games and 66,742 rows: with the game
state 142.74 against 142.97 for the players alone, -0.228 (-0.301 to -0.156 in 90% of resamples),
better in 100% of them. The slopes as of the last date, in points for each 100 possessions for each
point of margin: -0.193 in the first half, -0.171 in the third quarter, -0.248 in the fourth to its
last four minutes, and -0.829 in those four minutes. Through three quarters that is close to the
0.3 the arithmetic above asked for, and late it is far more.

What was expected and what happened beyond the players, in points for each 100 possessions:

| Margin of the team with the ball | Players | State | Happened | Players, 4th | State, 4th | Happened, 4th |
| --- | --- | --- | --- | --- | --- | --- |
| 11 or more behind | 113.74 | 116.51 | 118.05 | 113.70 | 119.33 | 121.52 |
| 4 to 10 behind | 113.83 | 115.04 | 115.53 | 113.88 | 116.53 | 117.91 |
| within 3 | 113.89 | 113.89 | 113.09 | 113.90 | 113.91 | 112.66 |
| 4 to 10 ahead | 113.96 | 112.75 | 112.64 | 113.91 | 111.26 | 112.00 |
| 11 or more ahead | 114.05 | 111.28 | 112.74 | 114.09 | 108.42 | 110.50 |

The straight line gets the direction and most of the size. What it misses is that the team behind
gains more than the team ahead loses: 11 or more behind in the fourth quarter scores 8.9 more than a
close game, and 11 or more ahead 2.2 less, where the line has them 5.4 either way. For the margin
only the difference counts, which the line has about right. For the total it would add a little in
lopsided fourth quarters, and the totals are already calibrated, so a slope for each side waits
until a check asks for it.

`swish backtest simulator --every 10`, 123 games played 100 times each (the fourth run of
[stage 2 in the loop](2026-12-13-stage-2-in-the-loop.md)):

| | All in | No state |
| --- | --- | --- |
| margin: real from the simulated average | 14.7 | 14.5 |
| margin: simulated spread, a game | 13.3 | 16.8 |
| margin: inside the middle 50 | 44.7% | 54.5% |
| margin: inside the middle 80 | 74.8% | 86.2% |
| total: real from the simulated average | 18.9 | 19.3 |
| total: simulated spread, a game | 19.9 | 19.8 |
| total: inside the middle 50 | 47.2% | 46.3% |
| total: inside the middle 80 | 82.9% | 84.6% |
| decided by 20 or more, simulated (22.8% real) | 16.7% | 28.1% |
| minutes apart from stage 1, either way | 1.33 | 1.40 |
| minutes, stage 1 under 5 | 3.06 | 3.45 |

- **The margin's ranges went from too wide to a little narrow.** Without the game state a game's
  margin spread 16.8 points where the real ones missed by 14.5. With it, 13.3 against 14.7. Most of
  what is left is the simulated average's own miss: it is 11.61 points from what happened on
  average, where stage 1's projection is 10.49, and it has no home edge (-0.5 against stage 1's
  +1.1). Those are the reconciliation's (S5) to fix. With stage 1's misses, about 13 points a game,
  a spread of 13.3 would be calibrated, so the weight stays at 1.
- **The totals didn't move**, and are calibrated: 47.2% and 82.9%, a spread of 19.9 against misses
  of 18.9.
- **Fewer blowouts now than real ones**, 16.7% against 22.8%. A real blowout is more often a
  mismatch than a long run of possessions, and the simulated averages spread too little from game
  to game: the margin's spread over all the simulated games is 14.3 against 16.3 real, so the
  simulated averages vary by about 5 points from game to game, where real margins of 16.3 around
  misses of about 13 leave closer to 10 for the matchups. That is the reconciliation's too.
- **The minutes came closer to stage 1's,** 1.33 apart in place of 1.40, with the deepest players'
  over-count cut from +0.87 to +0.47 minutes, as fewer benches are emptied (21.6% of team-games).

H1 is kept on 2024-25, at weight 1.

## To run

On the MacBook, from `~/projects/NBA_SIM/swish_sim`:

```
uv run swish db copy
uv run swish backtest game-state --from 2024-10-22 --to 2025-04-13
uv run swish backtest simulator --from 2024-10-22 --to 2025-04-13 --every 10
```
