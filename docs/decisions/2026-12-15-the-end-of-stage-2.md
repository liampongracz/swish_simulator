# The end of stage 2

Decided 2026-12-15, after [the stage 2 audit](2026-12-14-the-stage-2-audit.md) and its sign-off. Liam
chose to look at the game's night by how close to the tip a run is in a pull request of its own, and
to run the design's backward pass of stage 2 before stage 3 starts. The audit's follow-up review
asked for both, and for each feature chosen on 2024-25 alone to be checked on the other two
development seasons.

## The game's night by run

The audit's follow-up found that at the pre-tip run the two teams' real misses moved together less
(+0.18 on every sixth game of 2023-24, against +0.31 at the afternoon run over the three seasons),
asked for a game's night of 2.1 there, and that the 4.85 sized at the afternoon run made the pre-tip
totals wide (55.8% and 85.4% inside the middle 50 and 80). Those were other games and another
season than the afternoon's figure. To tell the run from the season, the sign-off's own games, every
third regular-season game of 2022-23 to 2024-25, were played again at the pre-tip run, 2,000 times
each with pilots of 1,000:

    swish backtest simulator --from 2022-10-18 --to 2025-04-13 --every 3 --sims 2000 --pilot 1000 \
        --no-events --workers 4 --run pre_tip

On the same 1,231 games, what each run asks for, with the pace at 0.022 and the game's night at
4.85 drawn in both:

| Season | Real misses move together, afternoon | Pre-tip | Game's night asked, afternoon | Pre-tip | Game's pace asked, afternoon | Pre-tip |
| --- | --- | --- | --- | --- | --- | --- |
| 2022-23 | +0.404 | +0.403 | 6.81 | 6.82 | 0.024 | 0.024 |
| 2023-24 | +0.236 | +0.242 | 3.98 | 4.08 | 0.017 | 0.018 |
| 2024-25 | +0.285 | +0.286 | 5.07 | 5.09 | 0.026 | 0.026 |
| All three | +0.312 | +0.314 | 5.41 | 5.45 | 0.023 | 0.023 |

**The run makes no difference; the season does.** What the two teams share in a game is no better
known 15 minutes before the tip than at the afternoon run: a team's points miss their simulated
average by 11.71 at the pre-tip run and 11.72 at the afternoon. The low pre-tip figure came from
2023-24, the season that asks least at either run, and from a sample half the size. So the game's
pace and the game's night keep one size for every run, and nothing is built to tell the runs apart.

At the pre-tip run, with 4.85, the gate passes everything it scores, as at the afternoon run:

| Inside the middle 50 and 80 | Afternoon (sign-off) | Pre-tip |
| --- | --- | --- |
| Total | 50.2%, 78.6% | 50.7%, 78.8% |
| Margin | 50.9%, 80.3% | 50.8%, 80.4% |
| Minutes | 51.0%, 80.1% | 50.6%, 79.2% |

Every average is no worse than stage 1's there too, and stage 2's minutes miss by 4.623 against
stage 1's 4.661, better in every resample, as the pre-tip run knows more of who plays. Both runs ask
for a game's night of about 5.4 with 4.85 drawn, the first pass's shortfall the audit's note
recorded; the totals' middle 80 at 78.6% and 78.8% is inside the gate, so 4.85 stays.

The morning run wasn't played. A run there knows less of who plays, but what the two teams share
didn't move between the afternoon and the tip, so it is taken to be the same.

## Each feature on three seasons

The design keeps a feature whose gain "has the right sign in at least two of the three development
seasons". B8, E4 and H1 were kept on 2024-25 alone. Their own backtests, at the pre-tip run as on
2024-25, on 2022-23 and 2023-24:

| Feature | Score | 2022-23 | 2023-24 | 2024-25 |
| --- | --- | --- | --- | --- |
| H1, the game state | a stint's points for each 100 possessions, squared miss | -0.368, 100% | -0.185, 99.9% | -0.228, 100% |
| B8, the closing role | who is on the floor late in a close game, log loss against the templates | -0.0466, 100% | -0.0503, 100% | -0.0309, best of the 16 cells |
| E4, threes allowed | whether an attempt is a three, log loss | -0.0001, 100% | -0.0001, 100% | -0.0000, 88.7% |
| E4, twos at the rim allowed | whether a two is at the rim, log loss | -0.0002, 99.5% | -0.0001, 91.5% | -0.0002, 99.8% |

Each is the difference with the feature, below 0 better, and the share of resamples of the dates
it won.

- **H1** has the right sign and passes in every season. Its slopes are steady: -0.206, -0.215 and
  -0.193 points for each 100 possessions for each point of margin in the first half, and -0.697,
  -0.849 and -0.829 in the last four minutes.
- **B8's grid** was picked on the season it was scored on. On both other seasons the cell it picked,
  the fives the team has closed with held for half the finishes, is again the best of the sixteen
  (0.3965 and 0.3843), and it beats the templates in every resample.
- **E4** has the right sign on both parts in every season, and passes 95% on each part in two of the
  three. Kept.
- **B14**, early exits, has no backtest of its own: it was kept on the minutes' ranges in the season
  check, and the backward pass below is its three-season check.

To run them again:

    swish backtest game-state --from 2022-10-18 --to 2023-04-09
    swish backtest closing --from 2022-10-18 --to 2023-04-09
    swish backtest shot-profile --from 2022-10-18 --to 2023-04-09

and the same for 2023-24, `--from 2023-10-24 --to 2024-04-14`.

## The backward pass

The design: "at the end of a stage, each kept feature is turned off once in the finished model. Any
that no longer helps is dropped, since a later feature can make an earlier one redundant." The
audit's follow-up named the four kept on 2024-25 alone: the closing role (B8), early exits (B14),
the shot profile a defense allows (E4) and the game state (H1).

- **Turning one off.** B8, B14 and H1 are switches a run already had (`closing`, `early_exits`,
  `game_state`). E4 gets one, `shot_profile`: the defense then moves no attempt's zone beyond what
  its five on the floor give, which is E4's prior.
- **Scoring it in the finished model.** The season check already played each game again with each
  switch flipped, for the minutes, the rotations and the margins. It now also keeps, for each switch,
  the gate's scores with everything in against the same games with the switch flipped, paired by
  date: the absolute miss of each player's average and the CRPS of his range, for minutes and the
  seven statistics, and the same for the margin and the total. It prints the difference, the middle
  90% of resamples of the dates, the share of them everything in won and the seasons in which it was
  lower, and the ranges with each. `--switch` picks the switches played.
- **The run**, at the afternoon run as the sign-off, 2,000 times each with pilots of 1,000:

      swish backtest simulator --from 2022-10-18 --to 2025-04-13 --every 3 --sims 2000 --pilot 1000 \
          --workers 4 --run afternoon --switch closing,early_exits,game_state,shot_profile

It took five and a half hours on four cores, in 24 pieces. With everything in, the gate passes
everything it scores, as at the sign-off (minutes 51.0% and 80.1% inside the middle 50 and 80,
margins 50.4% and 80.3%, totals 50.8% and 78.8%).

Each feature turned off, on the scores it helps and on those that went the other way. Each is the
difference, everything in less the feature off, below 0 the feature helps; the share of resamples of
the dates everything in won; and the seasons, of three, in which everything in was lower:

| Turned off | Where it helps | Where it costs |
| --- | --- | --- |
| H1, the game state | margin CRPS -0.123, 100%, 3 of 3; minutes miss -0.0163, 100%, 3 of 3; points CRPS -0.0015, 87%, 3 of 3 | rebounds miss +0.0020, 1%, 0 of 3; minutes CRPS +0.0011, 20%, 2 of 3 |
| B8, the closing role | minutes miss -0.0080 and CRPS -0.0064, 100%, 3 of 3; points miss -0.0049, 99%, and CRPS -0.0026, 98%, 3 of 3; threes miss -0.0007, 95%, 3 of 3 | at most rebounds miss +0.0008, 18%, 0 of 3 |
| B14, early exits | minutes CRPS -0.0025, 97%, 3 of 3; minutes ranges 51.0% and 80.1% against 49.1% and 77.8%; threes miss -0.0008, 98%, 3 of 3 | minutes miss +0.0144, 0%, 0 of 3 |
| E4, the shot profile | threes miss -0.0009, 99%, and CRPS -0.0004, 93%, 3 of 3; blocks CRPS -0.0003, 96%, 2 of 3 | margin miss +0.021, 11%, and CRPS +0.012, 12%, 0 of 3; points miss +0.0013, 27%, 0 of 3 |

**All four stay.** Each helps on what it was built for, in all three seasons, in the finished model.

- **H1** is the margins' feature: with it the margin's CRPS is 0.12 points lower in every season and
  every resample. Its cost on rebounds is two thousandths of a rebound on a miss of 1.865.
- **B8** helps minutes and points on both scores in every season, and costs nothing that passes 82%.
- **B14** is for the minutes' ranges. Without it they hold 49.1% and 77.8% against 51.0% and 80.1%,
  and the CRPS, which scores the whole range, is lower with it in every season. The absolute miss
  is higher with it in every season, as it should be: that score rewards the middle of a player's
  minutes, and the short nights early exits put in his range pull his simulated average below it.
- **E4** helps the threes, what it moves, on both scores in every season. Its costs on the margin and
  on points are on the wrong side in every season but small, a fiftieth of a point on a margin missed
  by 10.77, and inside the middle 90% of resamples. They are a follow-up below.

The tables come from the command above, run at commit 7b777be, whose simulator is the one this
note ships with.

## Long season checks in pieces

The machine these checks run on restarted twice in a day, once at nine tenths of a 95-minute run.
With `--workers`, `swish backtest simulator` now cuts each stretch into pieces of about 50 games
played (`pieces_of`), walks them side by side and keeps each under the backtests folder as it is
done, filed by the command's settings, dates, commit and working copy of the database. The same
command run again at the same commit, on the same copy, reads the kept pieces back and walks only
the rest. A checkout with changes its commit doesn't have keeps no piece and reads none back, since
a piece walked then couldn't be told from the commit's own. Liam's review of the pull request
found that a rerun after an edit not yet committed, or after `swish db copy`, read back the pieces
walked before it. A piece starts only where a whole number of strides of `--every` went before it
in its stretch, so the games played are those the stretches play, and a run in pieces is the run
it was in stretches.

## Follow-ups

- **The holdout and prop log loss**, as the audit's note has them: the 2025-26 season is scored once,
  when the pricer can score props against the closing lines, so that it is spent on the whole of
  the gate.
- **The morning run's game's night**, if a morning sign-off ever asks for other ranges than the
  afternoon's.
- **E4 and the margin.** E4 left the margin's miss 0.021 higher and points' 0.0013 higher, on the
  wrong side in all three seasons though inside the resamples. The backward pass at the end of
  stage 3 turns it off again; if the margin's cost has grown past the resamples by then, it goes.
- **The features kept on 2024-25 alone before these.** Those [Stage 2 on 2024-25](2026-12-12-stage-2-on-2024-25.md)
  kept, among them E3, F1, F2, F3, F8, G5 and the role prior, were each scored in their own
  backtest on one season and have had no backward pass. The season check has no switch for most of
  them yet. Stage 3's backward pass adds those switches and turns each off on the three seasons,
  beside stage 3's own features.
- **The rest of the audit's follow-ups** stay where its note lists them.
