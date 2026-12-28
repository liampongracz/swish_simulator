# Stage 3 on the season held back

Started 2026-12-28, building part 4.6 of step 4, the last: the pricer's blend weights set again for stage 3, the
pricer replayed on the development seasons with them, every setting frozen, and then the season held back,
2025-26, played once. What each run has to show is set down here before the run.

The code is `swish backtest edges --stage 3` (`swish.backtest.edges`, `cli`) and `RunsSettings.stage`, which
can now be 3. The gate is [the stage 3 gate](2026-12-22-the-stage-3-gate.md)'s, and the edge confirmation test
is [closing line value](2026-12-20-closing-line-value.md)'s.

## The blend, set again

The weights are the market weight test's in [stage 3's sign-off](2026-12-22-the-stage-3-gate.md), at 6e8b6ba:
all 2,460 games of 2023-24 and 2024-25, which are the seasons with closing lines, at the afternoon run, 10,000
simulated games each. The model's weight is shown with its middle 90% over resamples of the dates, and the
blend is the weight on the model with the lowest log loss.

| Market | Lines | Model | Market | Market w | Model w | Middle 90% | Blend | Stage 2's | Set |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| h2h | 2,460 | 0.5993 | 0.5804 | 0.95 | 0.03 | -0.20 to +0.27 | 0.06 | | |
| spreads | 2,427 | 0.7082 | 0.6933 | 0.63 | 0.02 | -0.16 to +0.21 | 0.03 | | |
| totals | 2,406 | 0.7091 | 0.6931 | 0.97 | 0.02 | -0.14 to +0.19 | 0.02 | | |
| player_assists | 30,458 | 0.6955 | 0.6835 | 0.82 | 0.18 | +0.13 to +0.22 | 0.18 | 0.18 | 0.18 |
| player_blocks | 22,910 | 0.6264 | 0.6194 | 0.84 | 0.21 | +0.15 to +0.28 | 0.24 | 0.21 | 0.24 |
| player_blocks_steals | 17,035 | 0.6829 | 0.6750 | 0.81 | 0.24 | +0.17 to +0.30 | 0.24 | 0.23 | 0.24 |
| player_double_double | 8,697 | 0.5472 | 0.5373 | 0.96 | 0.18 | +0.08 to +0.28 | 0.24 | 0.20 | 0.24 |
| player_points | 34,178 | 0.7051 | 0.6916 | 1.17 | 0.13 | +0.09 to +0.18 | 0.13 | 0.16 | 0.13 |
| player_points_assists | 30,299 | 0.7106 | 0.6920 | 1.31 | 0.10 | +0.06 to +0.14 | 0.10 | 0.14 | 0.10 |
| player_points_rebounds | 32,261 | 0.7092 | 0.6922 | 1.28 | 0.12 | +0.09 to +0.16 | 0.12 | 0.14 | 0.12 |
| player_points_rebounds_assists | 32,517 | 0.7146 | 0.6920 | 1.31 | 0.08 | +0.05 to +0.12 | 0.08 | 0.10 | 0.08 |
| player_rebounds | 34,144 | 0.6964 | 0.6865 | 1.00 | 0.21 | +0.17 to +0.24 | 0.21 | 0.19 | 0.21 |
| player_rebounds_assists | 30,142 | 0.7065 | 0.6906 | 0.89 | 0.16 | +0.12 to +0.21 | 0.16 | 0.16 | 0.16 |
| player_steals | 24,361 | 0.6744 | 0.6705 | 0.72 | 0.34 | +0.29 to +0.40 | 0.34 | 0.30 | 0.34 |
| player_threes | 30,789 | 0.6804 | 0.6713 | 1.05 | 0.12 | +0.06 to +0.19 | 0.14 | 0.15 | 0.14 |
| player_triple_double | 426 | 0.5393 | 0.5272 | 0.39 | 0.44 | +0.01 to +0.82 | 0.24 | | |
| player_turnovers | 19,471 | 0.6841 | 0.6767 | 0.80 | 0.25 | +0.17 to +0.32 | 0.25 | 0.18 | 0.25 |

- **The same thirteen prop markets have a weight as at stage 2.** Points and its sums lean a little less on the
  model than before, and rebounds, steals, blocks, turnovers and double-doubles a little more.
- **The triple-double is left out, and by the rule it would be in.** The rule gives a weight to a market whose
  middle 90% is above zero, and its low end is +0.01. That is on 426 lines, a twentieth of the next smallest
  market's, and with seventeen markets tested, one clearing the bar by luck would be no surprise. Leaving it out
  is the careful side: it can't be flagged. This was decided on the table above, before any replay.
- **No game line has a weight.** The plan would add totals if the low end were above zero, and it is -0.14.
- **The sign-off's table stands in for the plan's own run**, which was the same test on the same games at 500
  simulated games. Fewer games only add noise, which pulls a weight toward zero.
- **Stage 2's weights came from the pre-tip run and 500 simulated games** (P6), so what moved isn't all stage
  3's doing.

## A replay at stage 2

`config/simulator.toml` and now `[blend]` hold stage 3's numbers, so a replay at stage 2 from here would have
played stage 2 on them. `swish backtest edges --stage 2` plays stage 2 with the settings it was signed off
with, as the gate does. Its blend weights are still the file's, so the replay the flag's rule was locked on is
repeated by checking out its own commit and not from here.

A live run at stage 2 had no such guard when this was written: deployed from here, the live copy would have played
stage 2 with stage 3's settings and flagged on stage 3's weights. Since
[the way back to stage 2](2026-12-28-the-way-back-to-stage-2.md) every stage 2 run has its own of both, a replay
too.

## The runs

As they are set down before the first of them.

**1. The development seasons.** The flag's rule is as it was locked on 2026-12-21, with stage 3's weights: the
blend 3 points above the break-even of the best price, the model at most 30 points from the market, and every
hold.

    swish backtest edges --stage 3 --from 2023-10-24 --to 2025-04-13 --sims 2000 --workers 4

It passes when the flagged props, as one group, have a closing line value above zero in at least 95% of the
resamples of dates. The weights were fitted on these seasons, so it is a check that nothing broke more than it
is evidence. No threshold and no weight is set again on what it shows. Stage 2's replay of the same games,
`edges_20261220T103501`, is read beside it, and stage 3 isn't held to beating it.

**2. The freeze.** `config/features.toml`, `config/simulator.toml` and `config/pricer.toml` are committed, and
nothing in them changes until both runs below are read.

**3. The season held back**, once, after the development replay passes. Liam gave the word on 2026-12-27.

    swish backtest simulator --stage 3 --from 2025-10-21 --to 2026-04-12 --sims 10000 --pilot 1000 \
        --workers 4 --run afternoon --no-events --holdout
    swish backtest edges --stage 3 --from 2025-10-21 --to 2026-04-12 --sims 2000 --workers 4 --holdout

The first run's printout isn't read before the second has started.

The plan has the first at 500 simulated games. It is run at 10,000 as the sign-off was and as the design says
of the season held back: with 500 each stage's draws add noise of their own to a difference of 0.016.

## The development seasons

Run at 0c13b4c: `edges_20261227T211652`, all 2,460 games of 2023-24 and 2024-25 at the three cutoffs, 2,000
simulated games each. No run failed its checks. **It passes:** the flagged props have a closing line value of
+1.25% (+1.16 to +1.34), above zero in 100% of the resamples.

Stage 2's replay of the same games is beside it. It was made the day before the flag's rule was locked, so
today's rule is applied to its own blend here, as in the closing line value note.

| Flagged props | Bets | CLV | ROI | Stage 2's bets | CLV | ROI |
| --- | --- | --- | --- | --- | --- | --- |
| Both seasons | 32,595 | +1.25% | +3.49% | 31,768 | +1.52% | +4.39% |
| 2023-24 | 14,852 | +0.78% | +4.34% | 14,511 | +1.11% | +5.18% |
| 2024-25 | 17,743 | +1.66% | +2.77% | 17,257 | +1.87% | +3.73% |
| Morning | 6,200 | +0.94% | +2.74% | 5,911 | +1.19% | +4.70% |
| Afternoon | 9,032 | +0.74% | +3.55% | 8,741 | +0.92% | +3.59% |
| Pre-tip | 17,363 | +1.62% | +3.73% | 17,116 | +1.92% | +4.70% |

The closing line value is above zero in 100% of the resamples in every row, for both.

- **It is lower than stage 2's, by 0.26 points (0.22 to 0.31), and that is the weights' doing.** With stage 2's
  weights on both, stage 3 has +1.55% and stage 2 +1.52%. With stage 3's on both, +1.25% and +1.24%.
- **The profit doesn't say the old weights are better.** Stage 3 made +3.49% with its own weights and about
  +3.2% with stage 2's. Beside stage 2 it is lower with either, by 0.5 points with stage 3's weights, which
  could be noise, and by 1.2 (0.4 to 2.1) with stage 2's.
- **Steals and turnovers are flagged against the close.** Steals have 3,898 flags at -0.60%, for stage 2's 2,830
  at -0.10%, and turnovers 730 at -0.61%, for 203 at +2.59%. Both had their weights raised, and both made money,
  +6.1% and +7.2%. The more the model knows that the close doesn't, the less the close can say of its bets, and
  steals have the most weight of any market. But the live test is read by the close too, so these two are the
  ones to watch.
- **The rule was locked on stage 2's replay of these games**, which gives stage 2 a head start here.

Nothing is set again on this, as was set down before the run. Stage 3 wasn't held to beating stage 2, and to go
back on the weights now would be choosing them on the same games a second time.

The settings are frozen as they are in this commit: `config/features.toml`, `config/simulator.toml` and
`config/pricer.toml`.

## What one season can show

The development sign-off read three seasons as one. Each of them alone, stage 3 less stage 2, with the middle
90% over resamples of the season's dates and the share of them stage 3 is better in:

| Season | The total's CRPS | Close fourth quarters, CRPS | Close fourth quarters, miss |
| --- | --- | --- | --- |
| 2022-23 | -0.019 (-0.042 to +0.005), 90.4% | -0.171 (-0.253 to -0.087), 99.9% | -0.243 (-0.368 to -0.118), 99.8% |
| 2023-24 | -0.014 (-0.044 to +0.014), 79.9% | -0.132 (-0.210 to -0.053), 99.8% | -0.124 (-0.240 to -0.002), 95.2% |
| 2024-25 | -0.015 (-0.042 to +0.012), 82.7% | -0.128 (-0.194 to -0.064), 99.9% | -0.133 (-0.236 to -0.029), 98.5% |

- **None of the three passes the gate by itself.** The total's CRPS falls short of 95% in each, and 2022-23 also
  has 55.4% of its margins in the middle half and 83.8% in the middle 80, for 53% and 83% at most.
- **A season as good as these would pass the total's line about one time in four**, by drawing seasons of dates
  at random from the three: 26% for the total's CRPS, 77% for the fourth quarters' miss and 92% for their CRPS.
- **So the gate as written would most likely fail a stage 3 that is every bit as good as it was here**, and what
  2025-26 is held to has to be settled before it is opened.

## What 2025-26 is held to

Chosen by Liam on 2026-12-27, before the season was opened and before the development replay was in, over
holding it to the gate as written and over leaving it closed for now. It is opened once, after the development
replay passes.

- **Better in 95% of the resamples:** close fourth quarters' CRPS, which is what stage 3 was built for and what
  one season can show.
- **No worse, as the gate has it,** by more than 1% in 95% of the resamples: the total's CRPS and the close
  fourth quarters' miss, along with the twenty lines the gate already holds that way.
- **The players' ranges** within 3 points, as in the gate. **The margin's and the total's** may be outside that
  by two standard errors of a season's 1,230 games: 44.2% to 55.8% in the middle half, and 74.8% to 85.2% in
  the middle 80. The margin's middle half was 52.7% on development, so a season of the same model would be over
  53% nearly as often as not.
- **The edge test as at stage 2:** the flagged props, as one group, with a closing line value above zero in at
  least 95% of the resamples of dates.

A stage 3 as good as on development would pass this about nine times in ten. Whatever the season shows is
recorded here, nothing is set again on it, and a line that fails is Liam's to decide on before stage 3 goes
live.

## The season held back

Opened once, at 9e5c421, on 2026-12-28.

**Stage 3 passes everything it was held to**, in both runs.

**The gate.** All 1,230 games, 10,000 simulated games each at each stage, and every run check passed.

| Held to | Stage 3 | Stage 2 | Difference, with the middle 90% | Better in | |
| --- | --- | --- | --- | --- | --- |
| Close fourth quarters, CRPS (546 games), better | 5.044 | 5.283 | -0.239 (-0.317 to -0.161) | 100.0% | holds |
| Close fourth quarters, miss, no worse | 7.138 | 7.509 | -0.371 (-0.477 to -0.261) | 100.0% | holds |
| The total's CRPS, no worse | 10.56 | 10.58 | -0.02 (-0.05 to +0.01), 0.106 allowed | 86.2% | holds |
| The gate's twenty lines held to no worse | | | | | all hold |
| The players' ranges, within 3 points | | | 2.0 and 1.9 at the furthest | | hold |
| The margin's ranges | 51.9%, 78.6% | | 44.2 to 55.8%, 74.8 to 85.2% | | hold |
| The total's ranges | 50.8%, 80.2% | | the same | | hold |

- **The gate as written doesn't pass on it.** The printout says so: it asks for the total's CRPS to be better in
  95% of the resamples, and it is in 86.2%. The gain is the size it was on development, 0.02, and one season was
  known to be too short to show it. Every other line of the thirty-three passes as written, the margin's and the
  total's ranges among them, so the wider band they were given wasn't needed.
- **The fourth quarters gain more than on development**, 0.239 of CRPS for 0.145. They average 55.4 points in
  close games at stage 3 and 57.2 at stage 2, for 54.5 as played.
- **The margin is better too**, its miss by 0.07 and its CRPS by 0.04, both in over 99% of the resamples.
- **Threes and steals miss by a very little more than at stage 2**, 0.001 each, as on development, for 0.009 and
  0.007 allowed.
- **The run also prints what this season would ask for, and none of it is used.** On the rates it is 0.85 for
  the 0.80 set, and on the pace 0.64 (0.47 to 0.80) for 0.80. Of the blends, assists, double-doubles, points
  and points-assists come out about as set, rebounds at 0.09 for 0.21, points-rebounds and
  points-rebounds-assists at 0.05 and 0.03 for 0.12 and 0.08, blocks at 0.00 for 0.24 on 1,296 lines, and
  threes and steals at 0.27 and 0.42 for 0.14 and 0.34. Blocks-steals and turnovers have too few solid closes
  to say. One season's weights are rough, and this one joins development when 2026-27 is complete.

**The edges.** `edges_20261228T090017`: the three cutoffs, 2,000 simulated games each, and no run failed its
checks. **The flagged props have a closing line value of +1.81% (+1.72 to +1.90), above zero in 100% of the
resamples.** Stage 2's one run on the same games, `edges_20261220T233756`, is beside it.

| Flagged props | Bets | CLV | ROI | Stage 2's bets | CLV | ROI |
| --- | --- | --- | --- | --- | --- | --- |
| 2025-26 | 12,130 | +1.81% | +2.52% | 12,295 | +1.86% | +1.59% |
| Morning | 2,677 | +1.60% | +0.71% | 2,708 | +1.65% | +0.91% |
| Afternoon | 3,464 | +1.48% | +2.00% | 3,566 | +1.54% | +1.02% |
| Pre-tip | 5,989 | +2.08% | +3.64% | 6,021 | +2.12% | +2.23% |
| Steals | 401 | +1.93% | +2.74% | 350 | +2.26% | -6.94% |

- **It is level with stage 2.** Its closing line value is lower by 0.05 points (-0.11 to +0.01) and its profit
  higher by 0.94 (-0.31 to +2.14), and neither is clear of noise. So stage 3 isn't a better bettor of props
  than stage 2 on this. What it is better at is fourth quarters and margins.
- **Every cutoff passes by itself**, above zero in 100% of the resamples. The profit is above zero in 98.2%
  overall, and by cutoff only the pre-tip's is clear of zero.
- **Steals beat the close here**, by 1.93% where they lost to it by 0.60% on development.
- **Turnovers weren't tested.** The season has 330 priced sides of them and a hold kept every one, so the
  development seasons' -0.61% on 730 flags is all there is to go on.
- **Two flags in three are the same bet at both stages**, 8,498 of them.

**The look is spent.** Nothing is tuned on it. Parts 1 and 2 of the edge confirmation test are done for stage 3,
and part 3, 200 live flagged bets, begins the day after it goes live.

## The switch to live

Not in this part. It waits for stage 2's own 14 days live, which end no sooner than 2027-01-05, and its 200
flagged bets. Then one commit changes three things together: `[runs] stage` in `config/jobs.toml` to 3, the
morning chain's `features update` to `--stage 3`, and `live_test_from` in `config/pricer.toml` to the day after
the deploy.

**The way back isn't the earlier tag.** The plan has a bad switch undone by deploying the commit live is pinned
to. That can't be done once 0026 is applied: [a rollback can't cross a migration](../deploying.md), and the
pinned commit is from before it. So the way back is a commit on main that puts stage 2 back, written and tested
before the switch and not after a bad morning: [the way back to stage 2](2026-12-28-the-way-back-to-stage-2.md).
