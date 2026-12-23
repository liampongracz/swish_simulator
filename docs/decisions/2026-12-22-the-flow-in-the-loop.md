# The flow of a possession in the loop

Decided 2026-12-22, building part 4.2 of the post-pricer roadmap (the simulator's step S6). It puts
step 3.1's three features into the stage 3 loop and gives them a backtest: how a possession began and
the shot clock (H6), second chances (E8) and the end of a period (H7). What the features give is in
[the flow of a possession](2026-12-15-the-flow-of-a-possession.md).

The draws are in `swish.models.flow`, what the loop reads of a game in `swish.simulator.stage3`, the
draws themselves in `swish.simulator.loop`, and the scoring in `swish.backtest.flow`. Each of the three
is a layer a run can switch off: `flow`, `second_chances` and `end_of_period`.

## How a possession began, and how long it takes

- **Whether a chance won in play is in transition is drawn first, from its own start's share.** Stage 2
  has one share for a defensive rebound and a steal together. The length is then drawn from the league's
  lengths for that start, from those of 8 seconds or less if it runs and from the longer ones if not.
  The two therefore always agree, and so does the band of the shot clock the length ends in.
- **A chance in transition keeps the league's length.** The rest are stretched or shortened past the 8
  seconds by whatever makes the start's average come to the two teams' own seconds for it. A team that
  runs more often without being any quicker on average therefore takes longer when it doesn't run.
- **That stretch is held between 0.25 and 1.75**, and a team's seconds for a start within half of the
  league's, as stage 2 holds its pace.
- **Any other start's length is multiplied by the teams' seconds over the league's**, as in stage 2.
- **Transition and the bands are read in the league's own seconds.** Stage 2 multiplies every length by
  one number to fill a quarter, 1.09 on 2024-25, as the time a miss is in the air belongs to no chance.
  That now comes after the start's length, its transition and its band are settled. The first version
  read them off the longer length, which put chances of 19 seconds among the late ones.
- **Lineup pace (F8) is added only to the first chance of a possession**, which is what it was fitted on.
- **A chance kept after a trip to the line has the dead ball's seconds and shifts.** H6 counts none of
  them, as they are 0.15% of chances.

## What the start and the shot clock do

- **The shifts go on top of everything stage 2 adds**, in log odds: on who ends the chance (the team's
  own turnovers, by start and band), the turnover, the zone, the make and the assist.
- **What transition does is not added to the zone**, because the player's shot mix (C2) is already
  split by transition. His turnovers, makes and assists aren't split, so a chance in transition is moved
  one way and the others the opposite way, by as much as leaves the average chance where it was. Adding
  the whole of it to the chances that run would have counted transition twice, once in his rate. The
  share of chances in transition is H6's, by the start.
- **The league's shift for a second chance is H6's**, and E8 adds only what the two teams do, so the
  shift is in once.
- **What the two teams add to a make after an offensive rebound isn't used.** It scored no better than the
  shooter's own rate at any k (below). E8's `make_weight` is 0, and the zone keeps what they add to it.

## The end of a period

- **A chance that begins with less than 24 seconds left ends as the league's do by the seconds left**: at
  the horn with nothing, in a heave at the horn, or in play. Stage 2 draws a length as usual and cuts it
  at the horn.
- **One in play takes a share of the seconds left**, drawn from how the league's are spread. H7 now has,
  for each band, the share of chances that took each twentieth of the seconds left and the share that
  nothing began after, which raises it to version 2. The backtest counts how often a real one took more
  than 0.8 of the seconds left against how often this gives it.
- **What a chance takes there runs to the start of the next one.** The feed has a second or two between a
  miss and its rebound, or a basket and the ball coming in, that belongs to no chance. Away from the horn
  the one scale on the lengths fills that time. The chance itself, whose transition and band of the clock
  are read, is the shorter by that same scale.
- **H7 replaces the share of periods that end with a chance unfinished.** Stage 2 draws whether the last
  chance counted as a possession. At stage 3 it is known: a chance that began before the horn is one, and
  nothing begins at the horn.
- **A heave is a three from above the break** with the league's chance of going in, no foul, no block and
  no rebound. Under the rule of 2025-26 a missed one is charged to nobody.

## Nothing counted twice

Six sums had to change for the league to stay where it was.

- **The chances in a quarter.** Stage 2 multiplies every length by one number, so that chances laid end
  to end come to the league's count in 12 minutes. With H7 on the last ones end by its table, so
  `scale_with` works the number out again with the last 24 seconds ending as H7 has them.
- **The lengths of the last chances.** Those are shorter than the rest, and the league's lengths had them
  in. With H7 drawing them too, they were in twice, and too many chances ended early in the clock. The
  league's rates now also have the lengths of the chances that began with 24 seconds or more left, and
  the loop draws from those before the last shot clock (`early_lengths`). A file of rates kept before
  this is counted again the first time it is read.
- **The time a chance leaves the next one.** The first version drew the share of the seconds left from a
  power of a uniform number with the league's average, and began the next chance as the last one ended. A
  real team shoots with little left or none, so that draw left the next chance 2 to 6 seconds too often,
  which is when heaves are thrown. On a made-up league with ends of periods like the real one's it threw
  0.23 heaves a period where the league it was counted from had 0.15. With the league's own spread, up to
  the start of the next chance, it throws 0.15, and the horn cuts 0.72 a period in both.
- **The heaves in the league's shooting.** The league's rates count a heave as a three from above the
  break. A replay of the league that also throws H7's heaves has them twice, which took about 0.9 of a
  point from each team on the made-up league. `simulate league --stage 3` counts the rates without them.
  A game played from its players' own rates never had the problem, as those leave heaves out.
- **Transition by zone in a replay of the league.** A player's zone is drawn from his mix in transition
  or in the half court, so more of the attempts at the rim are in transition than of the rest, and what
  transition does to a make is evened out zone by zone. A replay draws every zone from the league's one
  mix, where each has the same share in transition, and is evened out by that.
- **The players' own rates behind the shifts.** A start's shift is what is left beyond the players' own
  rates, and those, pulled toward the league's, came to fewer assists than there were. The shifts made up
  for it, and the loop had 0.4 of an assist a team-game too many. The rates now come to what the league
  did, which raises H6 to version 2 ([the flow of a possession](2026-12-15-the-flow-of-a-possession.md)).

The season check found the bands and the last four of these. On 300 games of 2024-25 the first version
scored 1.00 point per 100 possessions fewer than the league, where the check allows 0.5, with the bands
and transition put right 0.55 fewer, and with the ends of periods put right 0.16 fewer. Assists were
still 0.41 a team-game too many there, over the 0.3 the check allows, which the players' own rates put
right. A made-up league whose lengths are whole seconds and have to be stretched shows the first, and the
tests now play one: the league they had needed no stretching, which hid it. For the rest a test plays a
season with its ends of periods known, counts its rates and H7's table from it as from a real one, and
replays it, and the horns, the heaves and the chances have to come back.

## How it is scored

    swish backtest flow --from 2022-10-18 --to 2025-04-13

Each game's context is built from what was known at the run's cutoff, and every chance it really had is
scored twice, as stage 2 draws it and with the part in. Stage 2 here is all of stage 2: the five on the
floor, the defenders and the teams' own tendencies.

- **How long a chance takes** is scored by each team's average seconds for each start over a game, in
  absolute error, and **transition** by log loss.
- **The shifts** are scored by the log loss of the five draws they move, together, for every chance.
- **Second chances** are scored on top of H6, on the zone and the make after an offensive rebound, each
  by itself, and then as the loop draws them, the makes with `make_weight` of what the teams add.
- **The end of a period** is scored on whether the horn ended the chance.
- **A part is kept** where it is better in 95% of 2,000 resamples of the dates and in two seasons of the
  three. Of the values of k that can't be told apart, the larger is taken: each is also set against the
  registry's own.

## What it scored on 2022-23 to 2024-25

Every one of the 3,690 games, with the draws as they are now (64d9ab0). Lower is better.

| Part | Stage 2 | With it | Better in | Seasons |
|---|---|---|---|---|
| Seconds a chance takes, by its start (H6, start_k 3) | 1.00435 | 0.98266 | 100% | 3 of 3 |
| In transition or not (H6, start_k 3) | 0.68422 | 0.66624 | 100% | 3 of 3 |
| The start and the shot clock (H6, shift_k 100) | 2.29996 | 2.25786 | 100% | 3 of 3 |
| Second chances, the zone alone (E8, k 1,000) | 1.79852 | 1.79781 | 100% | 3 of 3 |
| Ended by the horn (H7) | 1.15858 | 0.41860 | 100% | 3 of 3 |

- **H6 and H7 are kept.** A larger start_k helped transition a little and made the lengths worse. A shift_k
  of 50 was better than 100 by 0.00003, which is too little to act on.
- **E8 is kept for the zone, with k 1,000.** It was better than 500 in 95.6% of resamples and than 2,000 in
  98.8%, and 200 wasn't enough better than stage 2 to be kept. No k made the makes better in 95% of them.
- **Putting the players' own rates right cost the assists a little on the real chances**, 0.50967 against
  0.50907, where stage 2 has 0.54254. It gave the makes back most of what the shifts had taken: a shot with
  no foul was expected to go in 45.3% of the time and now is 45.6%, where stage 2 has 45.7% and it did
  45.9%. It is kept, as the league's average chance has to stay where it was.
- **The seconds left are used as the league uses them.** In the first three quarters a chance was expected
  to take 0.8 of them or more 61.3% of the time and did 60.7%, and in the fourth and overtime 18.3% for
  both. Heaves were 6.8% expected and 6.9% real.
- **Where it is still off.** After a steal, a shot 8 seconds or more into the chance is a three 42% of the
  time. Stage 2 has 40% and the shifts 32%, as the start has one shift whether or not the chance is in
  transition, and most after a steal are. The whole of the shifts still gains by far more than that
  loses. One shift for each of the two would be H6's to add.

**The season check passes.** Over 300 games of 2024-25, 100 replays each (0b97da6), all twelve lines match
and all six run checks pass. The three that were out or closest to it:

| | Real | Stage 3 | Apart | Limit |
|---|---|---|---|---|
| Points for each 100 possessions | 113.81 | 114.06 | +0.26 | 0.5 |
| Assists a team, for each 48 minutes | 26.41 | 26.57 | +0.16 | 0.3 |
| Steals a team, for each 48 minutes | 8.16 | 8.23 | +0.069 | 0.1 |

**10,000 plays of a real game** took 26.7 and 25.9 seconds at stage 3 and 23.0 and 23.3 at stage 2, on one
core of a MacBook. The plan allows 55 with the penalty and the late game in too.
