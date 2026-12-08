# Player statistics: the box score line

Decided 2026-12-08, for the first part of baseline step 1.5 (step 1.5a). The code is
`swish.features.box_rates` (C12), `swish.models.lines` and `swish.backtest.stats`, and the command is
`swish backtest stats`.

**Nothing here is judged on real data yet.** The two k values are starting values. What
`swish backtest stats` shows on a real season in dev is to be added at the end of this note.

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

## What is left out for now

- The priors of step 1.5b and the spread of step 1.5c, as above.
- A k for each statistic, until a tune run shows that one doesn't serve.
- The line's dependence on teammates, opponent and pace.
