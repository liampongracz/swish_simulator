# The stage 2 audit

Decided 2026-12-14, after an outside audit of stage 2 at 50adaeb against the design and the code.
Liam chose to fix every bug it found, to add the margin and total ranges and CRPS to the gate, to
fix the two teams' points moving together too much, and to sign off on three seasons. The rest of
what it found is recorded under "Follow-ups" at the end. With everything here in, the three
development seasons pass every verdict the gate scores ("The sign-off, with everything in").

It changes [the stage 2 gate](2026-12-13-the-stage-2-gate.md), [the players'
anchor](2026-12-14-the-players-anchor.md) and [the team's night and the game's
pace](2026-12-13-the-teams-night-and-the-games-pace.md).

## The gate

The code is `swish.backtest.gate` and `swish.backtest.simulator`.

- **No worse is shown, not assumed** (Liam's choice). An average (minutes, the seven statistics, the margin and the
  total) passes only where the worst end of the middle 90 percent of the resampled differences,
  stage 2's miss less stage 1's, is within 1 percent of stage 1's miss (`no_worse`). The audit
  found the old test the wrong way round: it failed only where stage 2 was worse by more than the
  margin in 95 percent of the resamples, so a small, noisy sample passed more easily than a large
  one. On the last sign-off, rebounds and threes passed with their worst resamples 0.031 and 0.010
  worse against 0.019 and 0.009 allowed. The margins and totals are held to the same bar, the
  1 percent margin included, where they had no margin and the old test.
- **CRPS beside each miss.** From stage 2 on, the design's primary score for minutes, player
  statistics, margins and totals is CRPS ("Scores by target"). Each is scored for both stages from
  their simulated games (the mean distance from what happened, less half the mean distance between
  two simulated games), with the same bar. Stage 1 is simulated for it game by game in the walk,
  with as many games as stage 2.
- **The margin's and the total's ranges** are held to the same 3 points as the players'. The
  design's sign-off names them, and the gate had left them out.
- **Passed, failed or incomplete.** Prop log loss against the closing line is still not scored, as
  neither the pricer's props nor the closing lines are built. A gate with a verdict not scored was
  counted as passed; it is now incomplete, and only a gate with every verdict scored and passed
  passes.
- **Who is scored.** A player who played is scored where he entered at least a tenth of the
  simulated games, and never fewer than 10 (`LEAST_SHARE`, `LEAST_GAMES`). The floor was 20 games,
  which let in more players the more games were played.
- **The double-double reference** learns from every regular-season game before the day, the
  season's games not walked too, once each day before its games are scored. It learned only from
  the games walked, a tenth of them on `--every 10`, and a player at a time, so a later player's
  league rate knew the same day's games. It is pulled toward the league's rate of the season
  before, or the season's so far where there is none.
- **The ablations** say in their headers that the players' anchor and the reconciliation stay on
  and are fitted again in each column, which takes up part of what a layer switched off moves.

## The bugs

- **Stage 1's line wasn't reshaped for the kind of game.** The anchor read stage 1's minutes as the
  regular season has them, and pulled each player back to them in the playoffs, the play-in and
  late in the season, undoing step 2.1e. `anchor.lines_of` now reshapes them with the team's power
  (`depth.reshaped`, `power_of`) as tonight's minutes are, and moves each count with his minutes.
- **The pilots played the run's own random numbers.** Every pilot drew its games from the run's
  first block, so a run of as many games as a pilot was fitted on its own games, and the pilots on
  each other's. They now play a stream of their own (`seeds.PILOT`), none of the run's.
- **The anchor's last round moved the run off the reconciliation's target.** It moves each player's
  threes, turnovers and rebounding after the reconciliation is set. A fourth pilot now plays after
  it, on the third's random numbers, and says how far it moved the team's scoring and pace; the
  run's own figures are taken to have moved as far, the target is blended from them again and the
  levers are moved to it (`_topped_up` in `swish.simulator.run`). A run plays four pilots of
  `reconcile_sims` games (1,000), and the season check four of `--pilot`.
- **Minutes caps.** A player stopped at his cap only once past it, so a cap that isn't a whole
  number of 30-second steps was overrun by up to a step; he now stops where the next step would
  pass it. The run checks hold every player to his cap. A game short of a stand-in switched off the
  check on plays after a foul-out for both teams; it is now kept for each team.
- **Missed last free throws** were rebounded with the players' shares before their rebounding on
  the night; they now take it, as a missed field goal does.
- **A player's minute budget** could add up to more than the game when a player's share rounded to
  no steps and was given one. Each player who plays is now given a step and the rest are shared by
  largest remainder, taken back from whoever was rounded up most.
- **An early exit's margin** (B14, version 2) was read as 0, a close game, where no stint of the
  team started as the player's last one ended. It is now the margin his own last stint ended at.
- **The team's ratio in the anchor** summed a pseudo-count over every place on the roster, empty
  ones and players who never entered too, so it moved with the roster's length. It is summed over
  the players who entered.
- **The holdout.** The season check refused the 2025-26 season only if a game it chose was in it;
  it now refuses any date range that reaches it. `swish simulate league` refuses the season without
  `--holdout`.
- **The team-games file** is written through the paths' guard (`paths.writable`) as every other
  file is, so a dev run can't write under `data/live`.
- **The "No nights" ablation** was played only if the team's night or the game's pace was drawn;
  it is now played if any of the four nights is, and with the config the run uses.
- **Tests that asserted less than they said:** the gate's tests now check that stage 2's chance of a
  double-double beats the reference, that an average 1.5 percent worse with noise fails, and that
  one half a percent worse fails too where too few days can't show it within the margin; the
  reconciliation's that a run lands within its pilot's noise of the target and is flagged exactly
  when it should be; the anchor's every statistic it holds, out of the pilots' sample.

Not changed: the audit asked that the schedule a run sees be filtered by when it was known
(`schedule_known_at`). In the database every game's `schedule_known_at` is the time it was loaded,
in 2026, so the filter would hide every game from every backtest. It waits for a schedule with real
times, under "Follow-ups".

## The two teams' points

The simulated points of the two teams in a game moved together by +0.36 to +0.43, where the real
misses moved together by +0.25: the totals came out too wide and the margins too narrow (45% and
75% inside the middle 50 and 80 on a tenth of 2024-25).

**Not the game state.** On 30 games of 2024-25 played 1,000 times, with each layer switched off in
turn, the link was +0.36 with everything in and +0.17 without the game state (H1), and the margin's
spread went from 13.8 to 16.9, against 13.7 real. The game state ties the margin as it should, and
the total's spread didn't move (20.2 and 20.1, against 18.0 real). Garbage time, benching, the
closing five, the nights and the reconciliation each moved neither.

**Every chance took the same time.** The loop drew each chance's length from one histogram, the
league's, whatever had happened before it. Real chances are 15.9 seconds after a make, 13.8 after a
dead ball, 9.4 after a defensive rebound, 6.8 after a live-ball turnover and 3.5 after an offensive
rebound (2024-25). So in a real game a team that scores more gives its opponent more long chances
and so fewer of them, and a team's pace and its points for each 100 possessions miss in opposite
directions (a correlation of -0.16 on a tenth of 2024-25). The simulated games had neither: a
team's possessions moved with the game's, never against its own scoring, and both teams' points
rose and fell with the pace together.

**Lengths by how each chance started.** The league's rates now hold a histogram of lengths for each
of the six ways a chance starts (`lengths_by_start`, counted by
`queries.CHANCE_LENGTHS_BY_START`), and the loop draws each chance's length from its own. The
design's E1 has pace by start type from stage 3, for each team; this brings the league's part of it
forward, and each team's stays in stage 3. The reconciliation's chance-length scale multiplies all
six alike.

On the 30 games the link fell to +0.12, with the game state in, and the total's spread to 15.6.

## The team's night and the game's pace, again

Sized as before (step 2.6b) on every sixth game of 2023-24 (206 games, 412 team-games), each played
1,000 times with pilots of 1,000:

- The two teams' points now move together as in the real games: +0.18 simulated, +0.18 real.
- A team's points missed the simulated average by 10.99 a game, and the simulated games spread them
  10.21, which asks for a team's night of 4.08 points for each 100 possessions. A team's
  possessions missed by 4.1% and spread 4.1%: no game's pace.
- With neither drawn, the margin held 47.6% and 77.7% inside its middle 50 and 80, and the total
  50.0% and 77.2%. Both are within the gate's 3 points, and both a little narrow, which is what a
  team's night widens.

Checked on every tenth game of 2024-25 (124 games), each played 1,000 times, with and without a
team's night of 4.08:

| | Without | With 4.08 |
| --- | --- | --- |
| Margin inside the middle 50 and 80 | 50.8%, 79.8% | 52.4%, 83.1% |
| Total inside the middle 50 and 80 | 40.3%, 75.8% | 41.9%, 75.8% |
| The two teams' simulated points move together (real +0.18) | +0.12 | +0.11 |
| A team's simulated points spread (real misses 11.7) | 10.4 | 10.9 |

The night widens the margin as much as the total, and the margin was already right, so it took the
margin past the gate's 3 points and barely moved the total. **The team's night stays 0**, as the
design keeps a layer only where it improves coverage. On 2024-25 the totals are what is narrow: the
real totals missed the simulated average by 17.9 where the simulated games spread 15.6, and a
team's possessions missed by 4.9% where they spread 4.1%, which asks for a game's pace of 0.027,
shared by both teams, that would widen the totals and not the margins. 2023-24 asked for none (4.1%
and 4.1%). The sign-off below found the totals narrow over the three seasons, which led to the
game's night.

## Running in parallel

`swish backtest simulator --workers N` cuts the dates into N stretches of about as many games, walks
each in a process of its own and joins what they found before anything is printed
(`stretches_of`, `joined`). Each stretch plays every `--every`-th game of its own. Four workers on
four cores walk 206 games played 1,000 times in 20 minutes.

## The first sign-off

Every third regular-season game of 2022-23, 2023-24 and 2024-25, each played 10,000 times from what
was known at the afternoon run, with pilots of 1,000, as the design's sign-off asks:

    swish backtest simulator --from 2022-10-18 --to 2025-04-13 --every 3 --sims 10000 --pilot 1000 \
        --no-events --workers 4 --run afternoon

1,231 games on 476 dates and 25,999 players who played, in 153 minutes on four workers. **The gate
doesn't pass**: every average passes, and so do the margins, but the totals' ranges and CRPS fail and
the minutes' range is a little wide. Prop log loss against the closing line isn't scored.

| Absolute miss | Stage 2 | Stage 1 | Difference (middle 90%) | Allowed |
| --- | --- | --- | --- | --- |
| Minutes | 4.753 | 4.739 | +0.014 (-0.003 to +0.030) | +0.047 |
| Points | 4.500 | 4.512 | -0.013 (-0.023 to -0.004) | +0.045 |
| Rebounds | 1.864 | 1.859 | +0.005 (+0.002 to +0.009) | +0.019 |
| Assists | 1.290 | 1.299 | -0.008 (-0.011 to -0.005) | +0.013 |
| Threes | 0.864 | 0.863 | +0.001 (+0.001 to +0.002) | +0.009 |
| Steals | 0.691 | 0.690 | +0.000 (-0.000 to +0.001) | +0.007 |
| Blocks | 0.517 | 0.516 | +0.001 (+0.000 to +0.001) | +0.005 |
| Turnovers | 0.878 | 0.876 | +0.002 (+0.001 to +0.002) | +0.009 |
| Margin | 10.75 | 10.76 | -0.00 (-0.09 to +0.08) | +0.11 |
| Total | 14.79 | 14.77 | +0.01 (-0.07 to +0.10) | +0.15 |

| CRPS | Stage 2 | Stage 1 | Difference (middle 90%) | Allowed |
| --- | --- | --- | --- | --- |
| Minutes | 3.387 | 3.404 | -0.017 (-0.027 to -0.008) | +0.034 |
| Points | 3.137 | 3.156 | -0.019 (-0.025 to -0.014) | +0.032 |
| Rebounds | 1.294 | 1.292 | +0.002 (-0.000 to +0.004) | +0.013 |
| Assists | 0.879 | 0.884 | -0.005 (-0.006 to -0.003) | +0.009 |
| Threes | 0.569 | 0.569 | +0.000 (+0.000 to +0.001) | +0.006 |
| Steals | 0.431 | 0.431 | +0.000 (-0.000 to +0.001) | +0.004 |
| Blocks | 0.303 | 0.302 | +0.000 (+0.000 to +0.001) | +0.003 |
| Turnovers | 0.574 | 0.573 | +0.001 (+0.001 to +0.001) | +0.006 |
| Margin | 7.66 | 7.66 | +0.00 (-0.05 to +0.05) | +0.08 |
| Total | 10.65 | 10.58 | +0.07 (+0.02 to +0.13) | +0.11, **fails** |

| Inside the middle 50 and 80 percent | | Verdict |
| --- | --- | --- |
| Minutes | 53.7%, 82.0% | fails, 0.7 points wide at the middle 50 |
| Points | 50.8%, 81.2% | passes |
| Rebounds | 52.3%, 81.9% | passes |
| Assists | 49.6%, 79.0% | passes |
| Threes | 49.9%, 79.5% | passes |
| Steals | 49.0%, 79.2% | passes |
| Blocks | 49.5%, 79.2% | passes |
| Turnovers | 51.2%, 81.0% | passes |
| Margin | 51.1%, 80.1% | passes |
| Total | 44.4%, 72.5% | fails, narrow at both |

- **Every average is shown no worse**, by the stricter test, on both scores. Stage 2 beats stage 1
  on points and assists by both, and on minutes by CRPS.
- **Double-doubles:** a log loss of 0.1914 against 0.2139 for the reference, better in every
  resample. **Triple-doubles:** 0.0180 against 0.0208, better in every resample.
- **The margins are calibrated, and the totals are narrow.** The real totals missed the simulated
  average by 19.0, where the simulated games spread 15.7. At the afternoon cutoff the two teams'
  real misses moved together by +0.31 over the three seasons, and the simulated points by +0.14:
  drawing each chance's length by how it started took the link from too strong to too weak. Before
  it, on a tenth of 2024-25, the totals were wide (47% and 84%) and the margins narrow (45% and
  75%); now the margins are right and the totals narrow. A team's possessions missed
  by 4.8% and spread 4.1%, which asks for a game's pace of 0.024.
- **The minutes' range is a little wide:** 8.7% of the real minutes fell below the middle 80 and
  9.3% above it.
- **The reconciliation** asks for a weight of 0.79 on the scoring rates (0.70 to 0.88) and 0.92 on
  the pace (0.77 to 1.07), against the 0.7 and 0.8 it holds.
- **Rotation realism** is as before: a spell's length spreads 6.06 minutes against 4.19, and 0.293
  players foul out a team-game against 0.100.

What would bring the totals in, from each team-game's simulated mean, variance and link (a normal
approximation, which gives 45.5% and 72.7% for the totals and 52.3% and 81.0% for the margins as
run):

| Added | Total inside the middle 50 and 80 | Margin | Link |
| --- | --- | --- | --- |
| Nothing | 45.5%, 72.7% | 52.3%, 81.0% | +0.14 |
| The game's pace at 0.024, as the possessions ask | 47.7%, 75.5% | 52.3%, 81.0% | +0.20 |
| A shift of 4 points for each 100 possessions shared by both teams | 49.6%, 77.4% | 52.3%, 81.0% | +0.25 |
| The same of 5.3 | 52.7%, 79.9% | 52.3%, 81.0% | +0.32 |
| A team's night of 5.4, each team its own | 49.3%, 77.2% | 58.6%, 85.8% | +0.11 |

A shift shared by the two teams, beyond the pace, widens the totals and leaves the margins alone.
The seasons ask for 6.7, 3.9 and 4.9 of it, from how much more their real misses moved together
than the simulated points did.

## The game's night

What the sign-off left (the totals narrow, the margins right, the two teams' simulated points moving
together less than the real misses) is what a draw shared by both teams of a game does, and the
design's game's pace does only part of it. Liam chose a shift shared by both teams with the pace,
over the pace alone, going back to one chance length (totals wide and margins narrow again) or
leaving the totals for stage 3.

- **The game's night** (`game_night_spread` in `config/simulator.toml`, in points for each 100
  possessions): one standard normal number for each simulated game, from the block's `nights`
  stream after the team's nights and the pace, so those are what they were without it, times the
  spread over 100 and over the reconciliation's 0.44 points a possession for each 1 of log odds,
  added to the log odds of every make of both teams. It stands for what the two teams share beyond
  the pace: the officials, the building and the night. The layer `nights` switches it off with the
  others.
- **The sizing** (`nights_asked`): how much more the two teams' real misses of their points move
  together than their simulated points do (the mean product of the two misses against the mean of
  the simulated covariance), plus what the run drew, as a square root. The pace is in the simulated
  covariance, so the game's night is sized from what the pace leaves. `swish backtest simulator`
  prints it after the team's night and the pace.
- **Sized** on every third game of 2022-23 and 2023-24 from the sign-off's team-games (821 games):
  the possessions missed by 4.69% and spread 4.14%, a game's pace of 0.022; the two teams' real
  misses moved together by 46.0 points squared and the simulated points by 16.2, of which the pace
  would add 6.3, which leaves a game's night of 4.85 points for each 100 possessions.
- **Checked** on every third game of 2024-25 (411 games, each played 2,000 times at the afternoon
  run), with and without the two:

| | Without | With the pace at 0.022 and the game's night at 4.85 |
| --- | --- | --- |
| Total inside the middle 50 and 80 | 43.8%, 72.0% | **49.9%, 80.3%** |
| Margin inside the middle 50 and 80 | 54.7%, 82.0% | 56.0%, 81.8% |
| The two teams' simulated points move together (real +0.31) | +0.12 | +0.27 |
| A total's simulated spread (real misses 17.8) | 15.6 | 18.3 |
| Total, absolute miss against stage 1's | +0.08 | +0.02 |
| Total, CRPS against stage 1's | +0.11 | +0.02 |

The totals come in, and the margins barely move; their middle 50 was already wide on these games
(the real margins missed by 12.8 where the simulated spread 13.8). 2024-25 itself asked for a game's
night of 5.0 and a pace of 0.014. Both are kept, as the coverage of the totals improves and the
margins' hardly changes.

## The follow-up review

A second review of this work (at f621f5d) asked for these before it merges:

- **The cap check on a short-handed team.** A capped player is kept on where nobody is free to
  come on, as one who has fouled out, and the run check now allows him past his cap there, team by
  team, as it allows play after a foul-out.
- **`--workers`.** The stretches are joined in date order whichever finished first, so the
  team-games file and the first game skipped for each reason are the same from run to run; dates
  reaching into the season held back are refused before any stretch is walked; and the tests hand
  a walk through pickling, as the processes do.
- **Step S2 with lengths by start type:** `swish simulate league --season 2024-25 --games 300`
  still passes, pace 99.55 against 99.48 real and scoring 114.13 against 113.81. The chance-length
  scale is still fitted on the pooled lengths, and it holds.
- **The game's night is sized a little short on a first pass:** with lengths by start type a
  shift in the makes moves the pace against it, so 4.85 adds a little less than 4.85 points for
  each 100 possessions, and 2024-25 asked for 5.0 with it drawn. A second pass would converge; the
  last sign-off below says what the three seasons ask for with it in.
- **Four pilots** of 1,000 games before each run's own: 40% more work on a live run of 10,000, five
  times the work on a season check's 1,000. Another reason to tune stage 2's own rates and retire
  the anchor.
- **The minutes' range** was a little wide on every season, with both tails short of 10%: the
  simulated minutes spread too much. Each template's minutes are drawn with a player's whole
  night-to-night spread (B1, through B13's `spread_scale` of 1, a starting value), and the real
  spread already holds the fouls, the blowouts, the close finishes and the exits that the loop then
  plays on top of it. On every sixth game of 2023-24 at the pre-tip run, 54.2% and 82.0% of the
  real minutes fell inside the middle 50 and 80 at 1, and 48.1% and 77.7% at 0.8, with the
  minutes' miss and CRPS both better at 0.8. **`spread_scale` is now 0.9**, between the two.
- **The game's night is sized at the afternoon run**, the design's run for judging the model. At the
  pre-tip run the real misses of the two teams move together less: on every sixth game of 2023-24
  by +0.18, against +0.31 at the afternoon over the three seasons, and that run asked for a game's
  night of 2.1 with 4.85 drawn. With 4.85 its totals came out wide there (55.8% and 85.4% inside
  the middle 50 and 80), where they held 50.0% and 77.2% without it. Sizing the game's night by how
  close to the tip a run is would fix it; the simulator doesn't know which run it plays yet. Liam
  chose to do that in a pull request of its own, after this one. That found the difference was the
  season and the sample, not the run: [the end of stage 2](2026-12-15-the-end-of-stage-2.md).

## The sign-off, with everything in

The same three seasons, games and command as the first sign-off, at 926e8a1: lengths by start type,
the game's pace at 0.022 and the game's night at 4.85, `spread_scale` at 0.9 and the follow-up
review's fixes. 1,231 games in 162 minutes on four workers, and every run check passed. **The gate
passes everything it scores**, and is incomplete only because prop log loss against the closing
line isn't scored.

| Absolute miss | Stage 2 | Stage 1 | Difference (middle 90%) | Allowed |
| --- | --- | --- | --- | --- |
| Minutes | 4.746 | 4.739 | +0.007 (-0.010 to +0.023) | +0.047 |
| Points | 4.498 | 4.512 | -0.014 (-0.024 to -0.006) | +0.045 |
| Rebounds | 1.864 | 1.859 | +0.005 (+0.002 to +0.009) | +0.019 |
| Assists | 1.291 | 1.299 | -0.008 (-0.011 to -0.005) | +0.013 |
| Threes | 0.863 | 0.863 | +0.000 (-0.000 to +0.001) | +0.009 |
| Steals | 0.691 | 0.690 | +0.000 (-0.000 to +0.001) | +0.007 |
| Blocks | 0.517 | 0.516 | +0.001 (+0.000 to +0.001) | +0.005 |
| Turnovers | 0.877 | 0.876 | +0.001 (+0.001 to +0.002) | +0.009 |
| Margin | 10.77 | 10.76 | +0.01 (-0.08 to +0.09) | +0.11 |
| Total | 14.80 | 14.77 | +0.03 (-0.06 to +0.11) | +0.15 |

| CRPS | Stage 2 | Stage 1 | Difference (middle 90%) | Allowed |
| --- | --- | --- | --- | --- |
| Minutes | 3.378 | 3.404 | -0.026 (-0.036 to -0.016) | +0.034 |
| Points | 3.136 | 3.156 | -0.020 (-0.026 to -0.015) | +0.032 |
| Rebounds | 1.294 | 1.292 | +0.002 (-0.000 to +0.004) | +0.013 |
| Assists | 0.879 | 0.884 | -0.004 (-0.006 to -0.003) | +0.009 |
| Threes | 0.569 | 0.569 | +0.000 (-0.000 to +0.000) | +0.006 |
| Steals | 0.431 | 0.431 | +0.000 (-0.000 to +0.001) | +0.004 |
| Blocks | 0.303 | 0.302 | +0.000 (+0.000 to +0.000) | +0.003 |
| Turnovers | 0.573 | 0.573 | +0.000 (+0.000 to +0.001) | +0.006 |
| Margin | 7.66 | 7.66 | +0.00 (-0.05 to +0.05) | +0.08 |
| Total | 10.58 | 10.58 | +0.00 (-0.05 to +0.06) | +0.11 |

| Inside the middle 50 and 80 percent | Before | Now | Verdict |
| --- | --- | --- | --- |
| Minutes | 53.7%, 82.0% | 51.0%, 80.1% | passes |
| Points | 50.8%, 81.2% | 50.5%, 80.8% | passes |
| Rebounds | 52.3%, 81.9% | 52.2%, 81.9% | passes |
| Assists | 49.6%, 79.0% | 49.6%, 79.0% | passes |
| Threes | 49.9%, 79.5% | 49.5%, 79.4% | passes |
| Steals | 49.0%, 79.2% | 49.1%, 79.0% | passes |
| Blocks | 49.5%, 79.2% | 49.3%, 79.2% | passes |
| Turnovers | 51.2%, 81.0% | 51.2%, 80.8% | passes |
| Margin | 51.1%, 80.1% | 50.9%, 80.3% | passes |
| Total | 44.4%, 72.5% | 50.2%, 78.6% | passes |

- **The totals come in:** the real totals missed the simulated average by 19.0 and the simulated
  games spread 18.3 (15.7 before). The two teams' simulated points move together by +0.29, against
  +0.31 real (+0.14 before). The total's CRPS is level with stage 1's, where it was 0.07 worse.
- **The margins hold:** missed by 13.7 and spread 13.6.
- **The minutes' range is in:** 9.8% of the real minutes fell below the middle 80 and 10.1% above
  it (8.7% and 9.3% before), and the minutes' CRPS is better than stage 1's in every resample.
- **Double-doubles:** 0.1916 against 0.2139 for the reference, better in every resample.
  **Triple-doubles:** 0.0180 against 0.0208, better in every resample.
- **The league (S2) over these games:** 99.48 possessions a team for each 48 minutes against 99.36
  real, and 113.89 points for each 100 possessions against 114.33.
- **What the seasons ask for now:** a game's pace of 0.023 (0.022 drawn) and a game's night of 5.41
  (4.85 drawn), as the first pass under-sizes it. The totals' middle 80 at 78.6% is the same
  shortfall. Both are left as they are; the pull request that sizes the game's night by how close to
  the tip a run is will size it again.
- **The reconciliation** asks for 0.79 on the scoring rates (0.71 to 0.87) and 0.92 on the pace
  (0.77 to 1.07), against the 0.7 and 0.8 it holds, as before.
- **Rotation realism** is as before: a spell's length spreads 6.00 minutes against 4.19, and 0.290
  players foul out a team-game against 0.100.

## Follow-ups

- **Prop log loss against the closing line**, once the pricer prices props and the closing lines
  are loaded. Until then the gate is incomplete at best.
- **The 2025-26 holdout**, once, after the sign-off and anything it leads to.
- **Splitting the error:** the `actual_roster` and `actual_minutes` modes, which the Backtest and
  scoring tab asks for beside `actual_rotation`, still raise.
- **S5's player check:** each player's simulated net value added against his I3 impact.
- **The simulator's own tests from the design:** reference runs with stored digests, a round trip
  (a season simulated from known parameters, fitted again, the parameters recovered), and saved
  context files.
- **Each feature on three seasons:** most of steps 2.1b to 2.6a were kept or dropped on 2024-25
  alone, and B8's grid was picked on the season it was scored on. The design's rule (the right sign
  in two of the three development seasons) and its backward pass at the end of the stage (each
  kept feature dropped in turn) haven't been run.
- **Each coach's own foul-trouble caution and blowout benching** (E6, B9), deferred to step 2.1e
  and not built there. They stay the league's.
- **Rotation realism (S3):** a spell's length still spreads about 6 minutes where the real ones
  spread about 4, and players foul out about three times as often as they do, as foul-trouble
  benching waits for a fifth foul. Taking foul trouble out of the templates, as garbage time was,
  would let it start at the second.
- **The schedule as it was known:** `schedule_known_at` holds load times. G6's games left could see
  a December Cup game or a postponement before it was scheduled.
- **The game's night by how close to the tip a run is**: checked in [the end of stage
  2](2026-12-15-the-end-of-stage-2.md). On the same games the pre-tip run asks for what the afternoon
  run does, so one size stays.
- **Pace by start type for each team** (E1), in stage 3.
- **The reconciliation's weights:** the three seasons ask for 0.79 on the scoring rates and 0.92
  on the pace, against the 0.7 and 0.8 fitted on 2023-24.
- **The anchor** stays a stand-in for tuning stage 2's own rates and their priors (the audit's
  first choice): the chance-level rates still have starting values for every k.
