# The players' anchor

Decided 2026-12-14, after [the stage 2 gate](2026-12-13-the-stage-2-gate.md) didn't pass on a tenth
of 2024-25. Liam chose to anchor each player's simulated averages to stage 1's line, as the
reconciliation anchors each team's, and to hold stage 2's averages to "no worse than stage 1" in
place of the design's "beats stage 1".

Since changed by [the stage 2 audit](2026-12-14-the-stage-2-audit.md): the pilots play random
numbers of their own, a fourth pilot moves the reconciliation's levers again after the anchor's
last round, stage 1's lines are reshaped for the kind of game, and the gate's margin is shown
rather than assumed.

The code is `swish.simulator.anchor`, the run in `swish.simulator.run`, the layer `anchor` in
`swish.simulator.record`, the settings `anchor_minutes_weight`, `anchor_points_weight`,
`anchor_pseudo_count`, `usage_night_spread` and `rebounding_night_spread` in
`config/simulator.toml`, the night's draws in `swish.simulator.stage2`, and the gate's bar in
`swish.backtest.gate`.

## Why

On the gate's 124 games and on 123 others, each player's stage 2 average missed what he did by
about as much as stage 1's line, a little more on most statistics, and the two misses moved
together (a correlation of 0.95 to 0.985). Half of each beat stage 1 alone on minutes (4.439
against 4.487, better in every resample) and points (4.497 against 4.524, 98%), and on nothing
else. By how much stage 1 says a player does a minute, stage 2 pulls the players toward the
middle:

| Stage 1's quarter of the players, by the rate a minute | Real | Stage 1 | Stage 2 |
| --- | --- | --- | --- |
| Assists, the top quarter | 5.05 | 4.87 | 4.54 |
| Assists, the bottom quarter | 1.11 | 1.07 | 1.18 |
| Blocks, the top quarter | 0.87 | 0.92 | 0.79 |
| Blocks, the bottom quarter | 0.17 | 0.14 | 0.24 |
| Threes, the top quarter | 2.25 | 2.28 | 2.18 |
| Threes, the bottom quarter | 0.31 | 0.28 | 0.38 |

Stage 1's per-minute rates were tuned on three seasons, with their priors; the chance-level rates
stage 2 draws from have starting values for every k. What stage 2 adds is not a better average: it
is who is on the floor and for how long, how a player's statistics move together (the
double-double), the game as it goes, and the margins and totals.

## What was chosen

- **A pilot of its own, before the reconciliation's.** The run's first block is played short
  (`reconcile_sims` games) with nothing moved, and says what each player does in a game he enters.
  His minutes in tonight's templates and his draws are then moved, the same in every game of the
  run, and the reconciliation's pilot plays with them moved, so each team still lands on its
  target.
- **A game, not a minute.** A player's line is what he does in a game he enters, as stage 1's is
  his line if he plays. The first version held what he does a minute to stage 1's rate and left
  his minutes as stage 2's, and on the gate's games that made steals and turnovers worse than
  before (below): stage 2's minutes times stage 1's rates was worse than stage 1 on assists, steals
  and turnovers in all but 1 or 2 percent of the resamples.
- **Minutes on a blend**, half the pilot's and half stage 1's (`anchor_minutes_weight`), as the two
  halved beat either alone (4.439 against 4.487 for stage 1, better in every resample). They move
  by what he plays in tonight's templates, before the night's minutes are drawn; the team's minutes
  are the game's.
- **Points by usage, as a share of the team's**, held to a blend too: half the pilot's, half stage
  1's (`anchor_points_weight`). The team's points are the reconciliation's.
- **Rebounds, assists and steals as a share of the team's**, by the rebounding shares, the assist
  rate and the steals, each a share among the players on the floor. A team's rebounds and assists
  are the loop's. Its steals are held too, as the sum of its players' lines, by the share of the
  other team's turnovers that are stolen, which leaves that team's turnovers as they were.
- **Threes, turnovers and blocks outright**, by the weight of the threes among a player's attempts,
  his turnovers for each chance he ends and his blocks for each miss, beyond what his minutes and
  his usage move.
- **A second round, after the reconciliation.** The reconciliation, which plays after the first
  round, moves the makes and the length of every chance, and with them the misses, the blocks, the
  threes and the turnovers. A third pilot, played with everything in, says where each player is
  then, and his numbers are moved the rest of the way to the same aim (his minutes aren't moved
  again). With the reconciliation's, a run plays three pilots of `reconcile_sims` games (1,000)
  before its own; the season check plays them at `--pilot` games (200).
- **How far:** each ratio is what stage 1 gives him over the games he entered in the pilot against
  what the pilot gave once his minutes are moved, with 3 added to both sides
  (`anchor_pseudo_count`), so a player with little in the pilot is barely moved. A share's ratio is
  raised to 1.25, as about a fifth of a share among five is the player's own. Each number is held
  between a quarter and 4.
- **A player's night.** Anchored, a player's points and rebounds were too narrow: his real points
  were inside the middle half of his simulated games 46.8 percent of the time and his rebounds
  46.5, on 62 other games of 2024-25, outside the 3 points the gate allows. Each player's usage
  strength and his rebounding shares are now drawn for each simulated game, each as a multiplier
  whose log has a spread of 0.25 (`usage_night_spread`, `rebounding_night_spread`) and whose
  average is 1. They move who among the five has the points and the rebounds, not the team's. At
  0.2 and 0.25 on those games, points were 48.3 and 78.1 (the middle 50 and 80) and rebounds 50.1
  and 79.7; assists, threes and the totals barely moved. Both are drawn from streams of their own,
  and switch off with the team's night (`nights`).
- **A run can switch it off** as the layer `anchor`, and the season check plays each game again
  without it ("No anchor"). The run's record has how many players were held, how far their minutes
  were moved and how far each draw was.
- **The bar.** The gate holds the averages to no worse than stage 1, within a margin of 1 percent of
  stage 1's miss (`NO_WORSE_MARGIN`, below): an average fails only where it is worse by more than
  that in 95 percent of the resamples. How often it is better is shown beside it.

## What it did

On the gate's games, `swish backtest simulator --every 10 --no-events` over 2024-25 in its three
stretches (124 games, about 2,650 players who played). Each figure is the absolute miss of a
player's line, pooled over the stretches; "better in" is each stretch's share of resamples where
stage 2's is the smaller. Before the anchor, from [the gate](2026-12-13-the-stage-2-gate.md), every
average failed "beats".

| Stage 2 against stage 1 | First version, 100 games | Second, 100 | Third, 100 | Third, 1,000 | Better in, third at 1,000 |
| --- | --- | --- | --- | --- | --- |
| Minutes | 4.641 / 4.624 | 4.604 / 4.631 | 4.625 / 4.633 | 4.592 / 4.623 | 65.0%, 58.4%, 82.4% |
| Points | 4.479 / 4.488 | 4.498 / 4.498 | 4.495 / 4.499 | 4.478 / 4.486 | 74.8%, 66.2%, 30.1% |
| Rebounds | 1.899 / 1.897 | 1.919 / 1.901 | 1.910 / 1.902 | 1.905 / 1.896 | 13.9%, 54.1%, 8.0% |
| Assists | 1.319 / 1.314 | 1.321 / 1.315 | 1.324 / 1.316 | 1.309 / 1.313 | 74.6%, 41.9%, 75.2% |
| Threes | 0.869 / 0.859 | 0.874 / 0.862 | 0.874 / 0.862 | 0.864 / 0.859 | 31.2%, 7.0%, 0.4% |
| Steals | 0.716 / 0.700 | 0.717 / 0.702 | 0.710 / 0.701 | 0.703 / 0.699 | 21.1%, 34.5%, 0.4% |
| Blocks | 0.517 / 0.509 | 0.518 / 0.510 | 0.514 / 0.510 | 0.512 / 0.508 | 3.5%, 0.8%, 2.5% |
| Turnovers | 0.891 / 0.879 | 0.890 / 0.882 | 0.883 / 0.882 | 0.882 / 0.879 | 5.5%, 28.8%, 15.8% |

(Stage 1's figure moves a little from run to run, as the players compared are those who played and
entered stage 2's games.)

- **The first version** held a player's rate a minute and left his minutes as stage 2's. Points,
  rebounds and blocks came nearer stage 1; steals and turnovers got worse than before the anchor.
- **The second** held his line a game, his minutes blended. Minutes and points were no worse in
  every stretch, but threes, steals and blocks were still worse. Played again on 60 other games with
  the anchor on and off, it halved each player's distance from stage 1's line on most statistics
  but barely moved his steals, as a team's steals were the loop's, and the reconciliation, playing
  after it, pushed his blocks, threes and turnovers back up (by 0.01 to 0.02 a game).
- **The third** adds the second round and the team's steals. On the same 60 games each player's
  steals, blocks, threes and turnovers then sat on stage 1's line within what 400 simulated games
  can tell apart: the mean absolute gaps were about 0.045, 0.031, 0.051 and 0.052, from 0.080 to
  0.105, 0.040 to 0.043, 0.062 to 0.067 and 0.057 to 0.064, and the noise of 400 games alone is
  about 0.036, 0.028, 0.044 and 0.046, for counts at players' usual means.
- **The number of simulated games matters to a mean held against a fixed line.** A player's
  average over 100 simulated games misses his own mean, and the miss adds to the absolute miss: by
  about 0.003 to 0.004 a game for threes, steals and blocks at 100 games, and nearly nothing at
  1,000 (a draw of Poisson counts at players' means). The gate's games were played 100 times each;
  the live run plays 10,000.
- **What is left** at 1,000: every average within 1 percent of stage 1's, better on minutes, points
  and assists, and worse on blocks by 0.004 a game, in 95 percent of the resamples of every stretch.
  Threes and steals fail in one stretch.

| Inside the middle 50 and 80 percent, pooled | Before the anchor | Third, 100 | Third, 1,000 |
| --- | --- | --- | --- |
| Minutes | 52.2%, 79.1% | 52.4%, 79.3% | 53.3%, 79.7% |
| Points | 46.6%, 77.5% | 48.9%, 79.2% | 49.6%, 80.4% |
| Rebounds | 46.4%, 77.7% | 49.0%, 79.8% | 49.0%, 80.2% |
| Assists | 47.7%, 77.9% | 47.6%, 78.1% | 48.8%, 78.5% |
| Threes | 50.5%, 79.4% | 50.1%, 79.1% | 50.3%, 79.6% |
| Steals | 50.3%, 78.0% | 48.9%, 79.1% | 48.0%, 78.2% |
| Blocks | 50.1%, 79.7% | 49.5%, 78.2% | 50.1%, 79.8% |
| Turnovers | 49.7%, 79.5% | 49.2%, 79.9% | 49.2%, 80.3% |

Pooled, every range holds within 3 points; one stretch's steals (46.7%, 76.8%) doesn't. The margins
and totals stay no worse (11.71 against 11.61 and 14.54 against 14.59 at 1,000), and the
double-doubles keep their gain: a log loss of 0.178 against 0.268 for the player's own rate before,
better in every resample of every stretch.

**At the live run's 10,000 games** the pooled figures are those at 1,000, so what's left isn't the
noise of too few games: minutes 4.587 against 4.623, points 4.469 against 4.486, rebounds 1.903
against 1.896, assists 1.309 against 1.312, threes 0.864 against 0.859, steals 0.702 against 0.699,
blocks 0.512 against 0.508 and turnovers 0.881 against 0.878. Blocks fail in two stretches (better
in 8.8%, 0.2% and 0.4% of resamples), threes and steals in the last (0.1% and 2.4%), and in one
stretch each a range misses by under 1.5 points (the assists' middle 80 at 76.9%, the minutes'
middle 50 at 56.4%); pooled, every range holds. The margins (11.64 against 11.61) and totals
(14.53 against 14.59) are no worse, and the double-doubles' log loss is 0.178 against 0.268.

**A lighter guard was tried and dropped.** With a count of 0.5 in place of 3, on the same games at
1,000, steals failed in every stretch (better in 0.1%, 1.2% and 0.1%): a player the pilot barely
saw is moved by the noise of a few games. The season check's pilots are 200 games, a fifth of a
live run's, so a live run's anchor lands nearer than these games show.

**Where that leaves the gate.** Stage 2's averages are within 1 percent of stage 1's on every
statistic, better on minutes, points and assists, and worse on blocks by 0.004 a game, which a bar
of "no worse" with no margin still counts: with about 2,650 players the resamples catch a
difference of well under 1 percent, so it asks that stage 2 land on stage 1 exactly. The bench
players the pilot barely sees, whose lines the guard holds near stage 2's own, are the likeliest
source.

## The margin

Decided 2026-12-14. Liam chose to hold the averages to no worse within a margin of 1 percent of
stage 1's miss, over tightening the anchor further or accepting the miss on blocks with the bar as
written. An average fails only where stage 2's miss is the larger by more than 1 percent of stage
1's in 95 percent of the resamples: the low end of the middle 90 percent of the resampled
differences is above the margin (`NO_WORSE_MARGIN` in `swish.backtest.gate`). A margin is the usual
way to make "no worse" something a test can pass, and 0.004 blocks a game is too little to move a
price. The margins and totals keep the bar with no margin, which they pass.

## The sign-off

`swish backtest simulator --from 2024-10-22 --to 2025-04-13 --every 10 --no-events --sims 10000`,
one run over the season (123 games on 118 dates, 2,598 players who played, 48.5 minutes): **the
gate passes.**

| Absolute miss | Stage 2 | Stage 1 | Difference (middle 90%) | Better in | Allowed |
| --- | --- | --- | --- | --- | --- |
| Minutes | 4.756 | 4.857 | -0.102 (-0.163 to -0.045) | 99.8% | +0.049 |
| Points | 4.578 | 4.602 | -0.024 (-0.060 to +0.012) | 87.2% | +0.046 |
| Rebounds | 1.953 | 1.936 | +0.017 (+0.003 to +0.031) | 2.1% | +0.019 |
| Assists | 1.319 | 1.325 | -0.006 (-0.015 to +0.004) | 84.0% | +0.013 |
| Threes | 0.884 | 0.877 | +0.007 (+0.003 to +0.010) | 0.1% | +0.009 |
| Steals | 0.709 | 0.706 | +0.003 (+0.000 to +0.006) | 3.2% | +0.007 |
| Blocks | 0.518 | 0.516 | +0.002 (+0.000 to +0.004) | 3.4% | +0.005 |
| Turnovers | 0.860 | 0.857 | +0.003 (-0.001 to +0.006) | 9.6% | +0.009 |

- **Every range holds**, the narrowest the assists' middle 80 at 77.4%: minutes 50.2% and 80.0%,
  points 48.9% and 79.4%, rebounds 48.6% and 78.7%, assists 48.0% and 77.4%, threes 50.5% and
  78.9%, steals 49.5% and 78.6%, blocks 50.3% and 78.7%, turnovers 50.5% and 81.1%.
- **The margins and totals are no worse:** 10.70 against 10.49 (worse in 85.4%) and 14.97 against
  15.10 (21.8%).
- **Minutes beat stage 1** outright, better in 99.8% of the resamples, from the blend.
- **Rebounds and threes are the nearest the margin:** their worst resamples are 0.031 and 0.010
  worse, against 0.019 and 0.009 allowed, and their lows 0.003 against the same.
- **Double-doubles:** a log loss of 0.189 against 0.261 for the player's own rate before, better in
  every resample. **Triple-doubles:** 0.032 against 0.044, better in every resample.
- Prop log loss against the closing line is still not scored, as the pricer and the closing lines
  aren't built.

## To run

    swish backtest simulator --from 2024-10-22 --to 2025-04-13 --every 10 --no-events --sims 10000
