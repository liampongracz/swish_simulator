# The stage 2 audit

Decided 2026-12-14, after an outside audit of stage 2 at 50adaeb against the design and the code.
Liam chose to fix every bug it found, to add the margin and total ranges and CRPS to the gate, to
fix the two teams' points moving together too much, and to sign off on three seasons. The rest of
what it found is recorded under "Follow-ups" at the end.

It changes [the stage 2 gate](2026-12-13-the-stage-2-gate.md), [the players'
anchor](2026-12-14-the-players-anchor.md) and [the team's night and the game's
pace](2026-12-13-the-teams-night-and-the-games-pace.md).

## The gate

The code is `swish.backtest.gate` and `swish.backtest.simulator`.

- **No worse is shown, not assumed.** An average (minutes, the seven statistics, the margin and the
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
margin past the gate's 3 points and barely moved the total. **Both spreads stay 0**, as the design
keeps a layer only where it improves coverage. On 2024-25 the totals are what is narrow: the real
totals missed the simulated average by 17.9 where the simulated games spread 15.6, and a team's
possessions missed by 4.9% where they spread 4.1%, which asks for a game's pace of 0.027, shared by
both teams, that would widen the totals and not the margins. 2023-24 asked for none (4.1% and
4.1%). The three seasons below say which holds.

## Running in parallel

`swish backtest simulator --workers N` cuts the dates into N stretches of about as many games, walks
each in a process of its own and joins what they found before anything is printed
(`stretches_of`, `joined`). Each stretch plays every `--every`-th game of its own. Four workers on
four cores walk 206 games played 1,000 times in 20 minutes.

## The sign-off

Every third regular-season game of 2022-23, 2023-24 and 2024-25, each played 10,000 times from what
was known at the afternoon run, with pilots of 1,000, as the design's sign-off asks:

    swish backtest simulator --from 2022-10-18 --to 2025-04-13 --every 3 --sims 10000 --pilot 1000 \
        --no-events --workers 4 --run afternoon

The results are added here when it has run.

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
- **Pace by start type for each team** (E1), in stage 3.
- **The anchor** stays a stand-in for tuning stage 2's own rates and their priors (the audit's
  first choice): the chance-level rates still have starting values for every k.
