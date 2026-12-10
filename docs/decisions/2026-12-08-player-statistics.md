# Player statistics: the box score line

Decided 2026-12-08, for the first part of baseline step 1.5 (step 1.5a). The code is
`swish.features.box_rates` (C12), `swish.models.lines` and `swish.backtest.stats`, and the command is
`swish backtest stats`.

**On 2024-25 it passes on five of the seven statistics and misses on threes and blocks,** with
the starting values. Two tune runs over 2022-23 to 2024-25 then set `prior_k` to 30, from 500,
which is better on all seven, and gave each statistic a k of its own: 125 minutes for points,
rebounds, assists, threes and blocks, 250 for turnovers and 500 for steals. What the season and the
tunes showed is under "On 2024-25" and "The two pulls, tuned" below. **With them, six of the seven
pass,** which is under "On 2024-25, tuned". Blocks are 0.002 short of the season average and are
left for step 1.5b's priors, as are the new players, who still miss on four statistics. **With the
priors of step 1.5b six of the seven still pass and blocks tie the season average,** which is under
"On 2024-25, with the priors" and is where step 1.5 stands.

## What the design asks for

- C12, "Per-minute box rates": "Points, rebounds, assists, threes, steals, blocks and turnovers per
  minute", "used only by the baseline, which multiplies them by projected minutes and draws each
  count around the product", with a half-life of 20 games and the previous season as the prior.
- Step 1.5, "Player statistics": C12 with P1, P2, P4 and P5, to give "average points, rebounds,
  assists and other box score lines, and the spread of each count around its average", checked by
  "player statistic error against box scores, with rookies and returning players reported
  separately, and coverage of the 50 and 80 percent ranges".

## The step in three parts

1. **1.5a, here:** the averages. C12 and a player's line as his minutes times each rate, scored
   against the season average and the last five games.
2. **1.5b:** the prior for a player with little or no history: his age (P1), size (P2), role (P4)
   and draft slot (P5) in place of the league's rate. All four are built: see
   [the draft slot](2026-12-09-the-draft-slot.md), [size](2026-12-09-size.md),
   [age and experience](2026-12-09-age-and-experience.md) and
   [the role cluster](2026-12-09-the-role-cluster.md).
3. **1.5c:** the spread of each count around its average, and how often the 50 and 80 percent
   ranges hold what a player did. It is built: see [the range of a line](2026-12-08-the-range-of-a-line.md).

The averages come first because the other two are measured against them: a prior is kept only if it
lowers the error of the new players' lines, and a range is only as good as its middle.

## A rate (C12)

For each statistic a player has one number, his count for each minute he plays. It is worked out in
three layers, each pulled toward the one before it, as "Layered priors" in the design lays out:

1. **The league's rate:** every player's count over every player's minutes in this season's games
   and last season's, as of the latest Monday.
2. **His rate last season:** his count over his minutes in last season's games, every game alike,
   pulled toward the league's by `prior_k` minutes.
3. **His rate this season:** his count over his minutes in this season's games, the newest counting
   most (half-life 20 games), pulled toward step 2's by the statistic's own k, in minutes.

What was chosen where the design left it open:

- **A pull is counted in minutes.** A rate is a count over minutes, so k is the number of minutes
  of the prior that are added to his own. With k at 250 a player is halfway from the prior to his
  own rate after 250 minutes, which is seven or eight games for a starter.
- **A k for each statistic.** It began as one k for all seven, with the thought that blocks and
  steals are rarer than points and would want a larger pull. The tunes below showed that one
  doesn't serve, so each statistic has its own: `points_k`, `rebounds_k` and so on, among the
  entry's tuned numbers. The entry has no k of its own any more, and `swish backtest tune C12 --k`
  is refused.
- **Starting values:** k 250 and `prior_k` 500. Last season's rate was pulled harder because it
  is the prior for the whole of this season, and a player's role changes between seasons. The
  tunes below said otherwise, and `prior_k` is now 30.
- **The league's rate is one number for every player.** A center and a guard are pulled toward the
  same rebounds for each minute. That is wrong for a player with no history, and step 1.5b's prior
  is there to fix it. For a player with a season behind him it matters little, as the pull is
  small against a thousand minutes.
- **A game counts only if its box score has all seven counts.** Turnovers, steals and blocks are
  missing from some old box scores. A line that lacks one is left out of every rate, so that each
  rate of a player is over the same games.
- **The preseason is left out,** as it is from the minutes.
- **A player's team doesn't matter.** His games for a team he has since left count like the rest.
- **Rebounds are offensive and defensive together,** as the box score line and the props count
  them.
- **Last season is the season before, and no further back.** A player who missed the whole of last
  season is pulled straight toward the league's rate.

A player with no game at all has the league's rate, with a sample of k. Before the league has played
a game in either season there is no rate, and the value is missing.

## A line (`swish.models.lines`)

A player's line is his minutes if he plays, from `player_minutes`, times each rate. Like his
minutes it is for a game he plays in, and his chance of entering is carried beside it. A statistic
the context has no rate for is left out of his line.

Nothing else moves the line yet. Three things that will:

- **Who else plays.** A player's shots and assists go up when a high-usage teammate sits. The
  baseline gives him the absent player's minutes and no more of the ball. Usage is a stage 2
  feature (C1), and the possession model is where it belongs.
- **The opponent and the pace.** A fast game has more of everything. The baseline's own pace could
  scale the line, and that is worth a step of its own if the error shows it.
- **His minutes' part.** A player's rate is taken as the same however many minutes he plays.

## How it is scored

`swish backtest stats --from … --to …` walks the dates like the other backtests. For each of the
seven statistics it prints the mean absolute error and the bias of three projections, for every
rostered player who then played:

- his season average,
- the average of his last five games,
- the baseline's line,

and the baseline against each of the two on the players all three projected, with the share of
resamples of the dates it is better in.

The same is then printed for two groups the design asks for by name:

- **Returning players:** those in their first five games back from an absence of three games or
  more, the marker the minutes already use.
- **New players:** those with no game of an earlier season in the database. Most are rookies, with
  a few who came from abroad. They are marked from the box scores because no feature reads a
  player's draft year yet.

**The rule for keeping it:** the baseline's error is below the season average's and the last five
games' on each statistic in 95 percent of resamples. The references project a count without
knowing tonight's minutes, so the baseline should win most where minutes move: for the returning
players and in games a regular misses.

`swish backtest tune C12 --by points --set points_k=… --set prior_k=…` lists the error of every
statistic under each setting, the best on the one named first. A statistic's error moves only with
its own k and with `prior_k`, so several can be tried in one run by giving each the same number of
values and reading each column against its own.

## On a made-up league

Two weeks of the made-up league the other steps were tried on (107 games, 2,375 lines). Mean
absolute error, and the share of resamples of the dates in which the baseline was the better:

| Statistic | Season average | Last five games | Baseline | Better than the season average | Better than the last five |
| --- | --- | --- | --- | --- | --- |
| Points | 3.201 | 3.369 | 2.866 | 100.0% | 100.0% |
| Rebounds | 1.708 | 1.799 | 1.589 | 100.0% | 100.0% |
| Assists | 1.244 | 1.307 | 1.232 | 89.5% | 100.0% |
| Threes | 0.805 | 0.839 | 0.788 | 100.0% | 100.0% |
| Steals | 0.644 | 0.687 | 0.642 | 89.8% | 100.0% |
| Blocks | 0.509 | 0.545 | 0.509 | 46.5% | 100.0% |
| Turnovers | 0.902 | 0.960 | 0.873 | 100.0% | 100.0% |

The baseline beat the last five games on every statistic, and the season average on all but
assists, steals and blocks, where it was level or a little ahead. Two weeks of a made-up league say
little more than that the sums are right: real seasons decide.

## On 2024-25

`swish backtest stats --from 2024-10-22 --to 2025-04-13` in dev on 2026-12-08, at the afternoon
cutoff, with feature set `fs_cbf67bfb6e90`: 1,230 games on 163 dates. The baseline projected 26,145
lines of players who played and had none for 157. Mean absolute error, the baseline's bias, and the
share of resamples of the dates in which the baseline was the better:

| Statistic | Season average | Last five games | Baseline | Baseline's bias | Better than the season average | Better than the last five |
| --- | --- | --- | --- | --- | --- | --- |
| Points | 4.683 | 4.823 | 4.561 | +0.264 | 100.0% | 100.0% |
| Rebounds | 1.948 | 2.015 | 1.890 | +0.048 | 100.0% | 100.0% |
| Assists | 1.351 | 1.398 | 1.333 | +0.057 | 100.0% | 100.0% |
| Threes | 0.893 | 0.932 | 0.904 | +0.006 | 0.0% | 100.0% |
| Steals | 0.721 | 0.749 | 0.707 | -0.013 | 100.0% | 100.0% |
| Blocks | 0.516 | 0.522 | 0.524 | +0.020 | 0.0% | 10.4% |
| Turnovers | 0.901 | 0.929 | 0.878 | +0.014 | 100.0% | 100.0% |

**Five of the seven pass the rule.** Points, rebounds, assists, steals and turnovers are below both
references in every resample. Threes are worse than the season average by 0.011 (0.007 to 0.015)
and blocks by 0.009 (0.006 to 0.011), and blocks are level with the last five games.

**Returning players** (2,683 lines in a first five games back): the same five pass, by more than
they do overall, as expected where minutes move. Points are better than the season average by 0.155
and than the last five by 0.366. Threes and blocks are level with the season average (better in
39.6% and 41.5% of resamples).

**New players** (3,315 lines of players with no game of an earlier season):

| Statistic | Season average | Last five games | Baseline | Baseline's bias | Better than the season average | Better than the last five |
| --- | --- | --- | --- | --- | --- | --- |
| Points | 3.959 | 3.913 | 3.901 | +0.750 | 83.4% | 62.0% |
| Rebounds | 1.840 | 1.866 | 1.787 | -0.033 | 99.6% | 100.0% |
| Assists | 1.092 | 1.094 | 1.139 | +0.164 | 0.0% | 0.0% |
| Threes | 0.716 | 0.741 | 0.771 | +0.070 | 0.0% | 0.1% |
| Steals | 0.593 | 0.612 | 0.597 | +0.000 | 17.9% | 99.9% |
| Blocks | 0.433 | 0.443 | 0.469 | -0.004 | 0.0% | 0.0% |
| Turnovers | 0.772 | 0.797 | 0.769 | +0.026 | 68.4% | 100.0% |

Only rebounds pass. Assists, threes and blocks are worse than both references, and the points run
0.75 high.

**What it is taken to mean.** This is a reading of the numbers, not something checked yet:

- The three misses look like one cause, the pull toward the league's rate. It is one rate for every
  player, counted over every player's minutes. A center with no threes last season is pulled a
  sixth to a quarter of the way toward the league's threes at `prior_k` 500, and a guard toward the
  league's blocks, where his season average gives him none. Threes and blocks are the two
  statistics in which players differ most from that one rate.
- A new player has no rate of his own at first, so he is given the rate of the league's average
  minute, which is a regular's. That is too many points and assists for most rookies. It is what
  step 1.5b's priors are for.
- The baseline runs high on six of the seven, by 2.5% on points. Where a count is rare, the mean
  absolute error is lower for a projection below a player's average than for his average, so some
  of the gap on blocks is the bias and not the order of the players.

## The two pulls, tuned

Two runs of `swish backtest tune C12 --from 2022-10-18 --to 2025-04-13` in dev on 2026-12-08:
3,690 games on 487 dates, 78,161 lines. Mean absolute error under each setting.

The first tried `prior_k` alone, with k at 250:

| `prior_k` | Points | Rebounds | Assists | Threes | Steals | Blocks | Turnovers |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 60 | 4.522 | 1.872 | 1.309 | 0.869 | 0.685 | 0.519 | 0.872 |
| 125 | 4.526 | 1.872 | 1.310 | 0.871 | 0.685 | 0.520 | 0.873 |
| 250 | 4.534 | 1.874 | 1.313 | 0.875 | 0.685 | 0.521 | 0.873 |
| 500, the starting value | 4.545 | 1.877 | 1.317 | 0.881 | 0.685 | 0.523 | 0.874 |

Each step down was better on every statistic, and 60 was better than 500 on all seven in every
resample. The second went lower and tried k with it:

| k | `prior_k` | Points | Rebounds | Assists | Threes | Steals | Blocks | Turnovers |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 125 | 15 | 4.505 | 1.869 | 1.303 | 0.864 | 0.687 | 0.517 | 0.873 |
| 125 | 30 | 4.506 | 1.869 | 1.304 | 0.865 | 0.687 | 0.517 | 0.873 |
| 125 | 60 | 4.508 | 1.869 | 1.304 | 0.866 | 0.687 | 0.518 | 0.874 |
| 250 | 15 | 4.518 | 1.872 | 1.308 | 0.866 | 0.685 | 0.518 | 0.872 |
| 250 | 30 | 4.519 | 1.872 | 1.309 | 0.867 | 0.685 | 0.518 | 0.872 |
| 250 | 60 | 4.522 | 1.872 | 1.309 | 0.869 | 0.685 | 0.519 | 0.872 |
| 500 | 15 | 4.543 | 1.882 | 1.318 | 0.870 | 0.684 | 0.520 | 0.873 |
| 500 | 30 | 4.544 | 1.881 | 1.319 | 0.871 | 0.684 | 0.521 | 0.873 |
| 500 | 60 | 4.548 | 1.881 | 1.319 | 0.873 | 0.684 | 0.521 | 0.873 |
| 250 | 500, the starting values | 4.545 | 1.877 | 1.317 | 0.881 | 0.685 | 0.523 | 0.874 |

**`prior_k` is set to 30.** The reading of the first season held: the pull toward the league's one
rate was too heavy. Below 60 it hardly matters, a thousandth or two of a point between 15 and 60,
so the middle of the three is taken and not the lowest, which had no neighbour below it. At k 250
that is better than the starting values by 0.026 on points, 0.014 on threes, 0.008 on assists and
0.005 on rebounds and blocks, and no worse on steals or turnovers.

**One k doesn't serve, so each statistic has its own.** At 125 the points are better by another
0.013, assists by 0.005 and threes by 0.002, but steals are worse than the starting values by
0.002, and they are best at 500. The rare counts want a heavier pull than points do, as this note
expected. A statistic's rate depends on no other statistic's k, so each column of the table is
that statistic's error under its own k, and the best of each is taken at `prior_k` 30:

| Statistic | Its k | Error at it | Error at 250 |
| --- | --- | --- | --- |
| Points | 125 | 4.506 | 4.519 |
| Rebounds | 125 | 1.869 | 1.872 |
| Assists | 125 | 1.304 | 1.309 |
| Threes | 125 | 0.865 | 0.867 |
| Steals | 500 | 0.684 | 0.685 |
| Blocks | 125 | 0.517 | 0.518 |
| Turnovers | 250 | 0.872 | 0.872 |

The gain on points was still growing at 125, the lowest k tried, so the five at 125 may want less.
`swish backtest tune C12 --from 2022-10-18 --to 2025-04-13 --by points --set points_k=30,60,125`
says for points, and the same for the others.

**What this leaves of the two misses.** Over the three seasons threes are better by 0.014, against
a gap to the season average of 0.011 on 2024-25, and blocks by 0.005 against a gap of 0.009. Threes
should be about level and blocks still short.

## On 2024-25, tuned

`swish backtest stats --from 2024-10-22 --to 2025-04-13` in dev on 2026-12-08, with feature set
`fs_4a8aca2447cc`, which has `prior_k` at 30 and each statistic's own k: the same 1,230 games and
26,145 lines.

| Statistic | Season average | Last five games | Baseline | Baseline's bias | Better than the season average | Better than the last five |
| --- | --- | --- | --- | --- | --- | --- |
| Points | 4.683 | 4.823 | 4.525 | +0.143 | 100.0% | 100.0% |
| Rebounds | 1.948 | 2.015 | 1.884 | +0.065 | 100.0% | 100.0% |
| Assists | 1.351 | 1.398 | 1.320 | +0.029 | 100.0% | 100.0% |
| Threes | 0.893 | 0.932 | 0.887 | +0.001 | 99.1% | 100.0% |
| Steals | 0.721 | 0.749 | 0.706 | -0.024 | 100.0% | 100.0% |
| Blocks | 0.516 | 0.522 | 0.518 | +0.021 | 11.3% | 98.3% |
| Turnovers | 0.901 | 0.929 | 0.875 | +0.006 | 100.0% | 100.0% |

**Six of the seven pass.** Threes went from 0.011 worse than the season average to 0.005 better,
and points from 4.561 to 4.525. Blocks are better than the last five games now and 0.002 worse than
the season average (-0.001 to +0.004), which is inside what the resamples can tell apart. They are
not tuned further here: the size prior of step 1.5b (P2) is for blocks, and they are judged again
with it.

**Returning players** (2,643 lines): six pass by more than they do overall. Blocks are level with
both references.

**New players** (3,215 lines):

| Statistic | Season average | Last five games | Baseline | Baseline's bias | Better than the season average | Better than the last five |
| --- | --- | --- | --- | --- | --- | --- |
| Points | 3.959 | 3.913 | 3.833 | +0.497 | 98.8% | 95.5% |
| Rebounds | 1.840 | 1.866 | 1.755 | -0.029 | 100.0% | 100.0% |
| Assists | 1.092 | 1.094 | 1.102 | +0.105 | 23.9% | 25.7% |
| Threes | 0.716 | 0.741 | 0.754 | +0.048 | 0.0% | 7.0% |
| Steals | 0.593 | 0.612 | 0.598 | +0.006 | 11.0% | 99.2% |
| Blocks | 0.433 | 0.443 | 0.458 | +0.003 | 0.0% | 0.0% |
| Turnovers | 0.772 | 0.797 | 0.769 | +0.026 | 68.4% | 100.0% |

Points pass now, and rebounds still do. Assists, threes, steals and blocks are still worse than the
season average, and the points still run high, by 0.497 where it was 0.750. The lighter pull
helped and didn't cure it, as a new player is still started from the rate of the league's average
minute. The first of step 1.5b's priors, [the draft slot](2026-12-09-the-draft-slot.md), is for
that.

## On 2024-25, with the priors

`swish backtest stats --from 2024-10-22 --to 2025-04-13` in dev on 2026-12-09, with feature set
`fs_123dd1ab9d69`: the draft slot, size and the role cluster as priors and age switched off, as
step 1.5b settled them. Each has its own note: [the draft slot](2026-12-09-the-draft-slot.md),
[size](2026-12-09-size.md), [age and experience](2026-12-09-age-and-experience.md) and
[the role cluster](2026-12-09-the-role-cluster.md). The same 1,230 games and 26,145 lines.

| Statistic | Season average | Last five games | Baseline | Baseline's bias | Better than the season average | Better than the last five |
| --- | --- | --- | --- | --- | --- | --- |
| Points | 4.683 | 4.823 | 4.512 | +0.084 | 100.0% | 100.0% |
| Rebounds | 1.948 | 2.015 | 1.876 | +0.052 | 100.0% | 100.0% |
| Assists | 1.351 | 1.398 | 1.316 | +0.014 | 100.0% | 100.0% |
| Threes | 0.893 | 0.932 | 0.884 | -0.005 | 100.0% | 100.0% |
| Steals | 0.721 | 0.749 | 0.705 | -0.025 | 100.0% | 100.0% |
| Blocks | 0.516 | 0.522 | 0.515 | +0.022 | 62.5% | 100.0% |
| Turnovers | 0.901 | 0.929 | 0.874 | +0.004 | 100.0% | 100.0% |

**Six of the seven pass, and blocks tie.** Blocks are 0.001 better than the season average (-0.003
to +0.002), where they were 0.002 worse, and that is still inside what the resamples can tell
apart. The other six are each a little better than they were tuned, points by 0.013, and the
points' bias is 0.084 high, from 0.143.

**Returning players** (2,643 lines): all seven are better than the season average in 99 percent of
resamples or more. Blocks are better than the last five games in 72.9 percent, and the other six in
every one.

**New players** (3,215 lines):

| Statistic | Season average | Last five games | Baseline | Baseline's bias | Better than the season average | Better than the last five |
| --- | --- | --- | --- | --- | --- | --- |
| Points | 3.959 | 3.913 | 3.725 | +0.014 | 100.0% | 100.0% |
| Rebounds | 1.840 | 1.866 | 1.703 | -0.101 | 100.0% | 100.0% |
| Assists | 1.092 | 1.094 | 1.068 | -0.013 | 98.1% | 99.2% |
| Threes | 0.716 | 0.741 | 0.731 | -0.005 | 0.7% | 90.1% |
| Steals | 0.593 | 0.612 | 0.596 | -0.005 | 24.1% | 99.9% |
| Blocks | 0.433 | 0.443 | 0.444 | +0.013 | 0.1% | 39.8% |
| Turnovers | 0.772 | 0.797 | 0.763 | +0.010 | 91.7% | 100.0% |

Points, rebounds and assists pass, where points and rebounds did. The points no longer run high:
their bias is 0.014, from 0.497. Threes and blocks are closer to the season average than they were,
by 0.023 and 0.014, and are still worse than it, by 0.016 and 0.010. A new player's season average
is of few games, and for the two rarest counts it is still the better guess than the league's
players like him.

## What is left out for now

- Blocks, which tie the season average and don't beat it, and the new players' threes and blocks.
- A k below 125 for the five statistics that were best at the lowest value tried.
- The line's dependence on teammates, opponent and pace.
