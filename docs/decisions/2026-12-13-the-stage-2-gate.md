# The stage 2 gate

Decided 2026-12-13, for the Backtest and scoring tab's "Stage sign-off" and the roadmap's last step
of stage 2 ("enable double-double and triple-double pricing in pricer").

The code is `swish.backtest.gate`, `swish.pricer.milestones`, and `swish backtest simulator`, which
now ends with the gate.

Since changed by [the stage 2 audit](2026-12-14-the-stage-2-audit.md): the gate shows "no worse"
within 1 percent rather than failing only what is shown worse, scores CRPS beside each miss, holds
the margin's and the total's ranges, is incomplete while a verdict isn't scored, scores players who
entered a tenth of the simulated games, and its double-double reference learns from every game
before the day.

## What the design asks

Stage 2 "beats stage 1 on mean absolute error for minutes and player statistics. The 50 and 80
percent ranges cover within 3 percentage points of their stated rates. Margin and total scores, and
prop log loss against the closing line, are no worse than stage 1."

## What the design left open, and what was chosen

- **Where it runs: at the end of the season check.** `swish backtest simulator` already plays each
  game at stage 2 with everything drawn and holds each player's real line, so it collects the gate's
  rows as it walks and prints the verdicts last. Nothing else plays stage 2 against what happened.
- **Stage 1's line against stage 2's average.** Stage 1 gives a player's minutes and counts if he
  plays (`swish.models.player_lines`), built from the same context. Stage 2's figure is his average
  over the simulated games he entered, since a prop is settled only if he plays. Each is scored by
  its absolute miss of what he did, for minutes and the seven statistics stage 1 projects (points,
  rebounds, assists, threes, steals, blocks and turnovers), over the players who played.
- **"Beats" is the bar every feature is held to:** better in 95 percent of the resamples of the
  dates (`BEATS`). Since replaced for the averages by "no worse", below.
- **The ranges** are stage 2's: the share of what happened inside the middle 50 and 80 percent of a
  player's simulated games, which the season check already counts (with a uniform share of ties),
  within 3 points of 50% and 80% (`COVERAGE_TOLERANCE`). Stage 1's ranges aren't held to it.
- **"No worse" on margins and totals:** the simulated average against stage 1's projection of the
  margin and of the total, by the absolute miss. It fails only where stage 2 is worse in 95 percent
  of the resamples, the same bar the other way.
- **Prop log loss against the closing line isn't scored.** It needs the pricer's props and the
  market's closing lines, and neither is built. The gate says so and doesn't count it as a pass or a
  fail. It is the first thing to add once the pricer prices props.

## Double-doubles and triple-doubles

- **Counted from the simulated box scores** (`swish.pricer.milestones`). A player has a
  double-double where two of his points, rebounds, assists, steals and blocks are 10 or more, a
  triple-double where three are. The chance is over the simulated games he entered, with how many
  he entered, since a prop on either is settled only if he plays. Stage 1 draws each statistic by
  itself and can't say how they move together, which is why the roadmap waits for stage 2.
- **Scored in the gate, not held to it.** The design sets no bar for them. Each is scored by log
  loss against a reference that knows only how often each player has reached one: his rate over the
  season's games walked before, pulled toward the league's by 10 games (`PRIOR_GAMES`), and by how
  often it happened in bands of stage 2's chance (`BANDS`).

## The first verdict: stage 2 doesn't pass

`swish backtest simulator --every 10 --no-events` over 2024-25, in three stretches of dates (22
October to 21 December, 22 December to 20 February, 21 February to 13 April: 124 games and 2,647
players who played), each game played 100 times with everything on, early exits too. The misses
are pooled over the three, weighted by their players; "better in" is each stretch's share of
resamples.

| | Stage 2 | Stage 1 | Better in, by stretch | Verdict |
| --- | --- | --- | --- | --- |
| Minutes | 4.646 | 4.630 | 33.0%, 26.5%, 59.0% | fail |
| Points | 4.503 | 4.492 | 83.9%, 60.8%, 4.0% | fail |
| Rebounds | 1.913 | 1.898 | 7.0%, 9.3%, 49.6% | fail |
| Assists | 1.322 | 1.315 | 18.2%, 38.5%, 43.1% | fail |
| Threes | 0.878 | 0.860 | 49.1%, 0.0%, 0.0% | fail |
| Steals | 0.703 | 0.701 | 44.3%, 66.2%, 2.2% | fail |
| Blocks | 0.522 | 0.509 | 28.2%, 0.0%, 0.1% | fail |
| Turnovers | 0.885 | 0.880 | 60.7%, 71.8%, 0.9% | fail |

| Inside the middle 50 and 80 percent | Pooled | Verdict |
| --- | --- | --- |
| Minutes | 52.2%, 79.1% | pass |
| Points | 46.6%, 77.5% | fail, 3.4 points narrow at the middle 50 |
| Rebounds | 46.4%, 77.7% | fail, 3.6 points narrow at the middle 50 |
| Assists | 47.7%, 77.9% | pass |
| Threes | 50.5%, 79.4% | pass |
| Steals | 50.3%, 78.0% | pass |
| Blocks | 50.1%, 79.7% | pass |
| Turnovers | 49.7%, 79.5% | pass |

Of the minutes, 10.1% fell below the middle 80 and 10.8% above it.

| By the absolute miss | Stage 2 | Stage 1 | Worse in, by stretch | Verdict |
| --- | --- | --- | --- | --- |
| Margin | 11.91 | 11.61 | 87.8%, 44.1%, 86.5% | pass, no worse |
| Total | 14.77 | 14.59 | 57.0%, 74.8%, 73.5% | pass, no worse |

- **Stage 2 ties stage 1 on the averages, and doesn't beat it.** Its minutes are stage 1's by
  construction, as every template is fitted to stage 1's minutes, and its rates are the chance-level
  features, whose ks are starting values, where stage 1's per-minute rates and priors were tuned on
  three seasons. Threes and blocks are stage 2's worst, worse in every resample in two stretches.
- **Points and rebounds are a little narrow** at the middle 50; the rest of the ranges hold.
- **The margins and totals are no worse.**
- **Double-doubles are the gain.** Over the 2,655 player-games, stage 2's chance has a log loss of
  0.188 against 0.268 for the player's own rate before, better in every resample in each stretch,
  and lands on how often it happened: 4.3% expected against 5.4% in the 2 to 10 percent band, 15.3%
  against 16.1% from 10 to 25, 35.5% against 37.3% from 25 to 50 and 59.5% against 64.5% from 50 to
  75. Triple-doubles are too few to say much: 0.039 against 0.043, better in 70.0%, 86.7% and 63.1%
  of resamples.

## Since: the players' anchor, and "no worse" on the averages

Liam chose, on 2026-12-14, to anchor each player's simulated line to stage 1's and to hold the
averages to no worse than stage 1 in place of "beats", and then, with the anchor built, to allow a
margin of 1 percent of stage 1's miss (`NO_WORSE_MARGIN`): a statistic fails only where stage 2's
absolute miss is the larger by more than that in 95 percent of the resamples, and how often it is
the smaller is shown beside it. What the anchor is, and what it did on these games, is in
[the players' anchor](2026-12-14-the-players-anchor.md). The ranges, the margins and totals, and
the double-doubles are held and scored as above.

On the same 124 games played 10,000 times each, as the live run plays them, the gate still doesn't
pass, narrowly. Every average is within 1 percent of stage 1's, and minutes, points and assists
are the better. Blocks are worse by 0.004 a game in 95 percent of the resamples of two stretches,
threes and steals in one, and two ranges miss by under 1.5 points in one stretch each. Pooled,
every range holds within 3 points, the margins and totals are no worse, and the double-doubles keep
their gain (0.178 against 0.268). With the margin, every average passes in every stretch.

**The sign-off.** One run over the season at 10,000 games (123 games, 2,598 players who played)
passes: every average no worse within the margin, minutes better in 99.8% of the resamples, every
range within 3 points (the narrowest the assists' middle 80 at 77.4%), the margins and totals no
worse, and the double-doubles' log loss 0.189 against 0.261. The figures are in
[the players' anchor](2026-12-14-the-players-anchor.md).

## To run

    swish backtest simulator --from 2024-10-22 --to 2025-04-13 --every 10 --no-events --sims 10000

The run's 100 simulated games a game by default add their own noise to each player's average,
which the absolute miss counts against stage 2. More cost little: a stretch of about 41 games
took 11 to 12.5 minutes at 1,000, against 10 to 11.5 at 100 and about 21 at 10,000, and the whole
season's tenth 48.5 minutes at 10,000. The pilots, the
reconciliation's and the anchor's two, are `--pilot` games each (200), a fifth of a live run's.
