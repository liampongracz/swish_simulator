# The stage 3 gate

Decided 2026-12-22, building the first half of part 4.5 of step 4 (the simulator's step S6) from the plan
written for it. The design's rule is that stage 3 "beats stage 2 on totals and on fourth-quarter scoring
in close games, with no stage 2 score getting worse".

**Not run on real seasons yet.** What follows is how it is scored, and under "The runs" what is run and what
each run settles, set down before the first of them. Their numbers go here.

The code is `swish.backtest.stage3_gate`, `swish.backtest.fourth_quarter` and
`swish.backtest.simulator`, and the tests are in `tests/backtest/test_stage3_gate.py`. One of them, a
slow one, plays the whole command over five made-up games, from the walk to the file it writes.

## What is played

- **`swish backtest simulator --stage 3`** plays each game at stage 3 and again at stage 2, from one
  context, one seed and one count of games. Both sets are scored on the same players, so what is left
  between them is what stage 3 does.
- **Stage 2 is played with its own settings.** Part 4.5 fits the reconciliation's weights and the nights
  again for stage 3. Stage 2 is held to those it was signed off with (`STAGE_2_SETTINGS`), whatever
  `config/simulator.toml` comes to hold, as it is what stage 3 would take the place of.
- **A stage 2 feature the backward pass drops is dropped from both**, as both read one context. Stage 2 is
  then a little other than what runs live, by what the backward pass found not to matter.

## What the gate holds

- **Better on the total's CRPS**, in 95% of the resamples of the dates. The design's primary score of a
  total from stage 2 on is CRPS. The absolute miss of the average is held to no worse, and not to
  better: the reconciliation lands both stages' averages near one target, so there is next to nothing
  between them to win.
- **Better on the fourth quarter of close games**, by CRPS and by the absolute miss, each in 95% of the
  resamples. A game is close when the teams are 8 points apart or less after the third quarter, and the
  score is of the points both score in the fourth, overtime left out.
- **Each stage's simulated games are held to the same condition.** A close fourth quarter has more fouls
  and more stoppages than another, so a simulated range over every margin is a range of something else.
  Each stage is scored on those of its simulated games that were 8 apart or less after three quarters. A
  game with fewer than 10 of them at either stage is counted and left out.
- **No worse on everything stage 2 was held to**, by its own bar (within 1% of stage 2's in 95% of the
  resamples): minutes, the seven statistics and the margin by the absolute miss and by CRPS, and the
  props' log loss at the closing line.
- **The ten ranges** within 3 points of 50% and 80%, as at stage 2.

## What is shown beside it

- **The fourth quarters of games stage 1 had within 6 points before the tip**, on every simulated game.
  The gate's own set is picked by something that happens in the game, and by each simulator's own games.
  This one is picked before the tip and conditions on nothing, so a gain that shows only in the first
  is one to look at twice.
- **The fourth quarters of every game**: the average against the real one, for how high or low they run,
  and the share inside the middle 50 and 80 percent.
- The double-doubles, the closing line and the market weight test, as at stage 2.

## The backward pass

- **At stage 3 the switches are stage 2's, stage 3's layers and six features of a chance**: crashing the
  glass (E3), the usage load, spacing and creation (F1 to F3), lineup pace (F8) and the referees (G5). The
  six were kept on 2024-25 alone, and stage 2's own backward pass left them out because nothing could
  switch them.
- **Stage 2 doesn't offer them.** Its sign-off is over, and a run of it with every switch would take half
  as long again.
- **Each switch is also scored on the fourth quarters**, of close games and of every game, as that is
  where the penalty, the late game and the end of a period should show.
- **Who guards whom (D8) is among the switches**, as it is the one candidate of part 4.4 that passed. The
  size mismatch and familiarity are layers by name, and the loop has nothing of them.

## The role prior

- **It has no switch in the backward pass**, as it is in the rates themselves: what a player with little
  behind him starts from, the players of his roles or the league. Turning it off means building every
  rate again.
- **It is scored on past chances over the three seasons** by `swish backtest role-priors`, which has been
  there since the switch was built and was run on 2024-25 alone. It now says in how many of the seasons
  each draw was better too. The plan had this as an option on `swish backtest draws`; the command that
  does the same thing was kept in place of a second one.

## The runs

All on 2022-23 to 2024-25, every third game, at the afternoon run. The season held back is in none of them.

**1. The calibration.** Everything stage 3 draws is in, with the weights and the nights still stage 2's.

    swish backtest simulator --stage 3 --from 2022-10-18 --to 2025-04-13 --every 3 --sims 2000 \
        --pilot 1000 --workers 4 --run afternoon --no-events
    swish backtest role-priors --from 2022-10-18 --to 2025-04-13 --run afternoon
    swish features leaks --stage 3

The first prints what these games ask for, and the settings are set to it:

- `rate_weight` and `pace_weight` to the weights asked, to the nearest 0.05, as stage 2's 0.72 was set to 0.70.
- `game_pace_spread` to the nearest 0.001 and `game_night_spread` to the nearest 0.05. The team's night stays at
  0, which widened the margins past the gate at stage 2, unless the margin's own ranges come out too narrow.
- `reconcile_points_per_log_odds` and `reconcile_possessions_per_log_odds` are measured as stage 2's were: six
  games of 2025-01-15 played 1,500 times each with no reconciliation and no anchor, and again on the same
  random numbers with every make's log odds moved by 0.2. Points are set to the nearest 0.01 and
  possessions to the nearest 0.5.

The role prior stays on in a rate unless a draw it moves is worse with it in 95% of the resamples and in two
seasons of three.

Two things part 4.3 left are measured again on the calibration's settings, on the 100 games of 2024-25 it
used, 500 times each: the free throws a team has in each quarter from fouls not on a shot (0.59 expected in
the first where there were 0.44), and the possessions of the fourth in games 16 or more apart after the third
(48.73 where there were 49.67), with the garbage time of those games switched off beside them to see whether
its pace is what is short.

**2. The backward pass**, on the settings the calibration gave.

    swish backtest simulator --stage 3 --from 2022-10-18 --to 2025-04-13 --every 3 --sims 2000 \
        --pilot 1000 --workers 4 --run afternoon --switch held_subs,flow,second_chances,end_of_period,\
        penalty,late_game,matchups,shot_profile,crashing,usage_load,spacing,creation,lineup_pace,referees

Each was kept on past chances, which tell more of a draw than a game's score does, so one that doesn't show
here stays. One is dropped where some score of the gate or of the fourth quarters is better without it in 95%
of the resamples and in two seasons of three, and none is better with it by as much. One that costs and
helps at once is decided by what it was built for, and is told here. E4's cost on the margin, better without
it in 89% of the resamples at stage 2, is the one to look at first.

**3. The sign-off**, on the settings and the features that are left: the calibration's command at 10,000 games.
The gate is read from this run alone. If it fails, what fails is told, and nothing is set again to pass it
without saying so here.
