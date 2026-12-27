# The stage 3 gate

Decided 2026-12-22, building the first half of part 4.5 of step 4 (the simulator's step S6) from the plan
written for it. The design's rule is that stage 3 "beats stage 2 on totals and on fourth-quarter scoring
in close games, with no stage 2 score getting worse".

**Stage 3 passes the gate**, on every game of 2022-23 to 2024-25 at 10,000 simulated games each ("The
sign-off"). The season held back is still closed. What follows is how it is scored, and under "The runs" what
is run and what each run settles, set down before the first of them.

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

As they were set down before the first of them. All on 2022-23 to 2024-25, every third game but for the
sign-off, at the afternoon run. The season held back is in none of them.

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

**3. The sign-off**, on the settings and the features that are left: the calibration's command at 10,000 games,
and on every game of the three seasons in place of every third. That was settled on 2026-12-24, after the
calibration's scores and before the backward pass's: the gate stays as it is above, and three times the games
give a real gain a fair chance to show.
The gate is read from this run alone. If it fails, what fails is told, and nothing is set again to pass it
without saying so here. Where close fourth quarters pass by CRPS and nothing is worse, but the total's CRPS or
the close fourth quarters' miss falls short of 95%, what to do is Liam's to decide before the season held back
is opened. That was settled on 2026-12-27, before the run ended.

## What the calibration gave

Run at 36a63c0 on 1,231 games, 2,000 simulated games each.

| Setting | Stage 2's | Asked for, with the middle 90% of the resamples | Set to |
| --- | --- | --- | --- |
| `rate_weight` | 0.70 | 0.79 (0.70 to 0.88) | 0.80 |
| `pace_weight` | 0.80 | 0.79 (0.64 to 0.95) | 0.80 |
| `game_pace_spread` | 0.022 | 0.022 | 0.022 |
| `game_night_spread` | 4.85 | 5.24 | 5.25 |
| `team_night_spread` | 0 | 1.86 | 0, as the margin's ranges hold 52.5% and 80.3% |
| `reconcile_points_per_log_odds` | 0.44 | 0.442 (0.409 to 0.480) | 0.44 |
| `reconcile_possessions_per_log_odds` | 5.0 | -6.21 (-7.43 to -4.45) | -6.0 |

- **The possessions' answer had the wrong sign.** More makes mean fewer possessions, as a miss is what an
  offensive rebound and a short second chance come from, and stage 2 measured again gives -7.03. The number
  had been 5.0 since the reconciliation was built. It did little harm: it only says how large the first step
  of the blend is, and the rounds after it correct what is left. Stage 2 keeps the 5.0 it was signed off with
  here.
- **The role prior stays on.** All 11 draws it moves are better with it, in 99.4% to 100% of the resamples,
  and in three seasons of three but for who steals the ball, which has two.
- **None of the 88,064 values of a stage 3 context changed** in the leak check.

This run is not the sign-off, and stage 3 played it with stage 2's weights. What the gate says of it is told
all the same, as it is what the next runs are read against:

| Held to better | Stage 3 | Stage 2 | Better in |
| --- | --- | --- | --- |
| The total's CRPS | 10.59 | 10.59 | 41.4% of the resamples |
| Close fourth quarters, CRPS (569 games) | 5.052 | 5.136 | 93.6% |
| Close fourth quarters, the average's miss | 7.154 | 7.139 | 42.8% |

Nothing is worse than stage 2 by the gate's bar, and all ten ranges hold. Close fourth quarters had 54.8
points on average, and the simulated ones have 54.5 at stage 3 and 56.6 at stage 2. The miss can hardly see
that: moving every one of stage 2's averages by those two points is better in only 55% of the resamples.

## The first quarter's fouls

The two things left from part 4.3 were measured again on this run's settings.

**Free throws from fouls not on a shot**, a team, by quarter:

| | First | Second | Third | Fourth and overtime |
| --- | --- | --- | --- | --- |
| The seasons | 0.43 | 0.74 | 0.84 | 1.51 |
| The 100 games | 0.49 | 0.66 | 0.77 | 1.09 |
| Simulated | 0.82 | 0.80 | 0.79 | 1.29 |

**It is the clock.** Real teams commit 0.55 shooting fouls in a game's first four minutes and 0.80 in the
second quarter's, and the simulator has 0.86 in both. A team reaches the penalty too early, and the fouls
after it give free throws. The standing toward the penalty can't say so, as every quarter begins with no
fouls, and the players' own rates have only the part that comes from starters fouling less.

So version 3 of H3 has the fouls go by the clock. For each four minutes of each quarter, and for overtime
as one, the league's shooting fouls on tries and fouls not on a shot are set against what the five on defense
would commit at their own rates (E5's count), the second times its standing's rate as well. What is left over is
added to the log odds of the foul, in the loop and in the scoring. The last two minutes of a period keep
their own rates for a foul not on a shot. It is part of the `penalty` layer and draws nothing new.

`swish backtest penalty` scores each of the two by itself, against the draw without it. It is kept where a
draw is better with it in 95% of the resamples and in two seasons of three. On 3,690 games of 2022-23 to
2024-25, by log loss:

| | Without | With | Difference, with the middle 90% | Better in | Seasons |
| --- | --- | --- | --- | --- | --- |
| A shooting foul on a try | 0.29259 | 0.29183 | -0.00076 (-0.00083 to -0.00070) | 100% | 3 of 3 |
| A foul not on a shot, against the standing alone | 0.23376 | 0.23295 | -0.00081 (-0.00087 to -0.00074) | 100% | 3 of 3 |

**Both are kept.** In a game's first four minutes 7.2% of the tries drew a shooting foul, where 10.2% were
expected without the clock and 7.5% are with it. Of the chances, 3.7% had a foul not on a shot, for 6.6% and
4.4%. On the 100 games again, played 500 times each at the settings above, the free throws from fouls not
on a shot are

| | First | Second | Third | Fourth and overtime |
| --- | --- | --- | --- | --- |
| The seasons | 0.43 | 0.74 | 0.84 | 1.51 |
| Simulated before | 0.82 | 0.80 | 0.79 | 1.29 |
| Simulated with it | 0.53 | 0.79 | 0.89 | 1.51 |

A team has 9.75 shooting fouls in regulation, where the season had 9.72, and 18.64 fouls of every kind in a
game, for 18.60.

**What is left:** a foul not on a shot is expected in 6.8% of the chances where 6.3% had one. It was so before
the clock was in, in every stretch but the last four minutes of the fourth and overtime, where the fouls on
purpose are. That is about half a foul a team in a game by this count, and the simulated games' fouls come out
right all the same, so nothing is moved for it.

**The fourth quarter of a blowout is not about garbage time.** Games 16 or more apart after the third had
48.75 possessions in the fourth where there were 49.67, and 48.42 with the garbage time's pace switched off.
Where neither bench was emptied they had 49.46, and 48.37 simulated. So the pace of garbage time isn't what is
short, and what is hasn't been found. The other margins are right: 47.90 for 47.86 within 8, and 48.06 for
48.05 from 9 to 15.

## What the backward pass gave

Run at cdf1fab, with the settings above and the fouls by the clock, on the calibration's 1,231 games, 2,000
simulated games each.

**The settings hold.** The games ask for a rate weight of 0.77 (0.68 to 0.85), a pace weight of 0.85 (0.70 to
1.00), a pace of 0.022 and a game's night of 5.43. What was set is well inside each range, so nothing is set
again: following each run's last digit would be following its noise.

**Thirteen of the fourteen stay.** Nine cost nothing by the rule. E4, the one to look at first, no longer
costs the margin anything (+0.004 on the miss, better with it in 41% of the resamples). Four cost and help at
once, and each is kept for what it was built for:

| Switch | Better with it | Better without it |
| --- | --- | --- |
| `flow` | minutes CRPS, 98.1% | assists miss by 0.0012, 98.4% |
| `end_of_period` | close fourth quarters' miss by 0.053, 99.2%; threes, 99.6% | the total's CRPS by 0.025, 97.4% |
| `penalty` | every fourth quarter's miss, 95.8%; minutes miss, 99.7% | rebounds miss by 0.0018, 98.9%; assists miss by 0.0013, 99.1% |
| `spacing` | threes, 99.6% | the total's CRPS by 0.022, 95.5% |

`flow` was built for how long a chance takes and what its start does to it, which past chances score far better
than a player's assists do, and the cost is a thousandth of them.

**The usage load (F1) fails the rule as it was written, and is tried once more before it is dropped.** The
total's CRPS is better without it by 0.029, in 98.3% of the resamples and in three seasons of three, and
nothing is better with it by as much. There are three reasons to think that is chance:

- **The total's CRPS is better without 12 of the 14**, by 0.014 on average. Each switch is set against the same
  one run with everything in, so what that run drew badly is in all of them.
- **What a total's score moves by from run to run is mostly the pilot's noise.** The reconciliation reads where
  a run lands from 1,000 games, whose average total is off by about 0.6 points either way, and the 2,000 games
  scored add 0.4. Two runs of one and the same model over 1,231 games, with that noise and no random numbers in
  common, come out 0.018 apart (worked out on made-up totals). The resamples have 0.013 for a switch, whose
  runs have some in common.
- **There are 14 switches and more than 20 scores of each.** At 95% about one in twenty is better without a
  switch by chance.

So it is played again on games that were in neither run, which have none of that noise in common: every third
game counted from 2022-10-19, a night later, with three processes in place of four. Each process counts its
own stretch of the dates from its first game, so with four of them only the first stretch would have moved
and 920 of the games would have been the same. With three, none of the 1,230 is among the first 1,231, 410 of
them from each season.

    swish backtest simulator --stage 3 --from 2022-10-19 --to 2025-04-13 --every 3 --sims 2000 \
        --pilot 1000 --workers 3 --run afternoon --switch usage_load

This was set down before that run: F1 is dropped if the total's CRPS is again better without it in 95% of the
resamples and in two seasons of three, and stays if not. More simulated games of the first 1,231 wouldn't have
answered it, as the pilot's noise would have stayed.

What the gate said, which isn't read from this run: the total's CRPS 10.60 for 10.59 (better in 26.2%), close
fourth quarters by CRPS 5.045 for 5.136 (97.1%) and by the average's miss 7.122 for 7.139 (59.6%). Nothing was
worse by its bar and the ten ranges held. Close fourth quarters average 54.8 points, as the real ones do.

**The usage load stays.** On the 1,230 other games, run at 6e8b6ba, the total's CRPS is better without it in
37.5% of the resamples and in one season of three, where dropping it took 95% and two. It is lower with it by
0.004. There the margin is better with it, by 0.020 in CRPS (98%), and so are close fourth quarters, by 0.025
(99%), both in every season, and nothing is better without it in 95%. The two runs together, 2,461 games,
still lean the other way on the total, by 0.012 (92.4%), and that has the first run in it, which is what
raised the question.

**For the next backward pass:** the switches should share less of one run's luck. The pilots are what to make
larger (`--pilot`), as more simulated games leave their noise in, or every switch should be given the pilots
of the run with everything in. A cost that shows for most of the switches at once is that run's.

**The weights fall on either side.** These games ask for 0.93 on the rates (0.85 to 1.02) and 0.69 on the pace
(0.52 to 0.87), and the first 1,231 for 0.77 and 0.85. What is set is between them, so it stays. The nights
are 0.018 for the pace and 5.17 for the game, and none for a team's.

## The sign-off

Run at 6e8b6ba, whose code is this part's as merged, on all 3,690 games, 10,000 simulated games each. Every run's
checks passed. **Stage 3 passes all 33 lines.**

| Held to better, in 95% | Stage 3 | Stage 2 | Difference, with the middle 90% | Better in |
| --- | --- | --- | --- | --- |
| The total's CRPS | 10.323 | 10.339 | -0.016 (-0.032 to -0.001) | 96.2% |
| Close fourth quarters, CRPS (1,713 games) | 4.901 | 5.046 | -0.145 (-0.190 to -0.102) | 100% |
| Close fourth quarters, the average's miss | 6.907 | 7.078 | -0.172 (-0.241 to -0.104) | 100% |

All three are better in every season. The other twenty are held to no worse, and these are their differences,
below nothing being better:

| | Miss | Better in | CRPS | Better in | Allowed, miss and CRPS |
| --- | --- | --- | --- | --- | --- |
| Minutes | -0.014 | 100% | -0.006 | 100% | 0.047, 0.034 |
| Points | -0.003 | 98.2% | -0.001 | 89.3% | 0.045, 0.031 |
| Rebounds | -0.001 | 100% | -0.000 | 92.2% | 0.019, 0.013 |
| Assists | -0.001 | 97.8% | -0.001 | 100% | 0.013, 0.009 |
| Threes | +0.0004 | 1.7% | +0.000 | 37.2% | 0.009, 0.006 |
| Steals | +0.0005 | 1.1% | -0.000 | 71.6% | 0.007, 0.004 |
| Blocks | -0.000 | 96.2% | -0.000 | 56.0% | 0.005, 0.003 |
| Turnovers | +0.000 | 50.3% | -0.000 | 89.1% | 0.009, 0.006 |
| Margin | -0.04 | 100% | -0.03 | 100% | 0.11, 0.08 |
| Total | -0.03 | 98.0% | above | | 0.15 |
| Props, log loss | -0.0002 | 93.0% | | | 0.0068 |

And the ten ranges, each within 3 points of 50% and 80%:

| | Middle 50 | Middle 80 |
| --- | --- | --- |
| Minutes | 51.5% | 80.6% |
| Points | 50.7% | 80.9% |
| Rebounds | 51.9% | 81.5% |
| Assists | 49.1% | 79.0% |
| Threes | 49.7% | 79.3% |
| Steals | 49.6% | 79.4% |
| Blocks | 49.7% | 79.0% |
| Turnovers | 51.6% | 81.5% |
| Margin | 52.7% | 81.1% |
| Total | 51.5% | 81.2% |

- **Close fourth quarters are the clear gain.** They average 54.8 points at stage 3, 56.6 at stage 2 and 54.7
  as played. The games stage 1 had within 6 points say the same, by 0.097 of CRPS, and so does every game, by
  0.099, so the gain isn't from how the gate's set is picked.
- **The gain on totals is small**, 0.016 in 10.3. Both stages are pulled toward one target, so more wasn't
  expected.
- **Threes and steals miss by a very little more than at stage 2**, in every season, a twentieth of what is
  allowed.
- **The margin's middle half is the range nearest its limit**, 52.7% for 53%. It was over it by itself on the
  1,230 games of the usage load's replay.
- **The fourth quarters' own ranges are a little narrow**, 47.1% and 76.4% in close games, for stage 2's 45.8%
  and 73.1%. The gate shows them and doesn't hold them.
- **It isn't a clean test.** The settings and the features were chosen on these three seasons. The season held
  back is the clean one, and it is played once, in part 4.6.

These games ask for a rate weight of 0.81 (0.76 to 0.86), a pace weight of 0.71 (0.62 to 0.80), a pace of
0.018, a game's night of 5.01 and none for a team's. The pace weight is at the edge of what they ask for. It
isn't set again, as what passed the gate is what goes on to the season held back.

Beside the gate, a team has 19.38 fouls for 18.98 as played, and 0.283 players foul out for 0.100, which was
so at stage 2. Totals average 227.5 for 228.5, the home margin 1.7 for 2.1, and 18.4% of the games are decided
by 20 or more for 18.6%.

Two checks were run again on the same commit, with the fouls by the clock in. None of the 88,376 values of a
stage 3 context changed in the leak check. And 10,000 simulated games of one real game, with their pilots,
take 29 seconds on one core at stage 3 and 24 at stage 2, for 60 at most.
