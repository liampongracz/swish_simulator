# Player statistics: the box score line

Decided 2026-12-08, for the first part of baseline step 1.5 (step 1.5a). The code is
`swish.features.box_rates` (C12), `swish.models.lines` and `swish.backtest.stats`, and the command is
`swish backtest stats`.

**On 2024-25 it passes on five of the seven statistics and misses on threes and blocks,** so the
step is not settled. The two k values are still starting values. What the season showed, and what
is being tried next, is under "On 2024-25" below.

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
   and draft slot (P5) in place of the league's rate. It needs a view over the players' own details,
   which no feature has read yet.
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
   most (half-life 20 games), pulled toward step 2's by k minutes.

What was chosen where the design left it open:

- **A pull is counted in minutes.** A rate is a count over minutes, so k is the number of minutes
  of the prior that are added to his own. With k at 250 a player is halfway from the prior to his
  own rate after 250 minutes, which is seven or eight games for a starter.
- **One k for every statistic, for now.** Blocks and steals are rarer than points and will want a
  larger pull. `swish backtest tune C12 --by <statistic>` lists the error of all seven under each
  setting, so the first run on real seasons shows whether one k can serve. If it can't, each
  statistic gets its own.
- **Starting values:** k 250 and `prior_k` 500. Last season's rate is pulled harder because it is
  the prior for the whole of this season, and a player's role changes between seasons.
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

`swish backtest tune C12 --by points --k … --set prior_k=…` lists the error of every statistic
under each setting, the best on the one named first.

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

**What is tried next:** `swish backtest tune C12 --from 2022-10-18 --to 2025-04-13 --by threes
--set prior_k=60,125,250,500`, which lists all seven statistics under a lighter pull toward the
league. C12 stays on with its starting values until that is in: its lines are the only ones the
baseline has, and they are the better on five statistics.

## What is left out for now

- The priors of step 1.5b and the spread of step 1.5c, as above.
- A k for each statistic, until a tune run shows that one doesn't serve.
- The line's dependence on teammates, opponent and pace.
