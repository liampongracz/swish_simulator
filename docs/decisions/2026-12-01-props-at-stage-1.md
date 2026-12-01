# Props at stage 1

Recommended 2026-12-01, in the design inspection before the models and the pricer are built. Whether to
spend the days is Liam's call, and he makes it by accepting the design suggestions. It applies to the
stage 1 baseline, the simulator's stage 1 output, the pricer and the stage gates. Nothing is built for it
yet.

## The problem

Stage 1 plays no game. It projects each player's minutes and multiplies them by per-minute rates, so it
has averages with ranges and no simulated box scores. The design therefore priced no prop until the
stint simulator's step S4, months into the build. Two things followed:

- **No baseline.** Every later stage must beat stage 1, and for props stage 1 had no score to beat.
- **Nothing exercised.** Prop names, the settle rules, the three-book rule and prop closing line value
  would first run when the simulator did, with live prop odds arriving every day in the meantime.

## The recommendation

1. **Stage 1 draws each player's line.** For each drawn roster, a player's minutes are drawn from the
   spread of past minutes misses, the range stage 1 already reports. Each statistic is then drawn as a
   count around the per-minute rate times those minutes. The spread of each count is one fitted curve for
   each statistic.
2. **The lines are in the same array form as later stages**, so the pricer prices a prop by counting, with
   the code it will use on simulated games.
3. **What stage 1 prices:** over and under lines, alternates and milestones on single statistics and on
   their sums. **What it doesn't:** double-doubles, triple-doubles, and the first-quarter and first-basket
   markets.
4. **Each player is drawn alone.** The lines don't add up to the team's drawn score, and teammates move
   together only through who is active.
5. **A stage 1 run flags no prop.** Its gaps to the market are stored and scored, never offered as bets.
6. **Gates.** Stage 1 must show that its 50 and 80 percent ranges for player statistics cover within 3
   points of their stated rates, and its prop log loss against the closing line is recorded. Stage 2's
   prop log loss must be no worse.
7. **Build order.** Pricer step P7, props, runs on stage 1 output and no longer waits for the simulator.

## The evidence

A stand-in for the stage 1 projection, built from the box scores in the archive: per-minute rates
weighted by recency with a half-life of 20 games, times minutes weighted with a half-life of 8. It knows
nothing of injuries. The curves were fitted on 2022-23 and 2023-24 and tested on 2024-25 and 2025-26,
about 56,000 player-games each.

**Ranges hold, and so do prices at the line.** "Over" is the share of results above the projection,
which is where a book would put its line.

| Statistic | 50 percent range held | 80 percent range held | Over: said | Over: happened | Over, said with no minutes draw |
| :-- | --: | --: | --: | --: | --: |
| Points | 50.4 | 79.7 | 43.0 | 44.1 | 41.4 |
| Rebounds | 50.8 | 80.6 | 44.1 | 43.5 | 43.4 |
| Assists | 50.9 | 80.9 | 42.8 | 42.0 | 42.4 |
| Threes | 50.6 | 80.9 | 37.8 | 37.8 | 37.9 |
| Steals | 49.6 | 79.4 | 40.1 | 41.4 | 40.3 |
| Blocks | 50.6 | 80.5 | 29.6 | 29.0 | 29.6 |
| Turnovers | 50.6 | 80.5 | 42.2 | 42.7 | 42.6 |
| Points, rebounds and assists | 51.4 | 81.0 | 45.3 | 45.7 | 43.4 |

- **A plain count is not enough for points.** A Poisson count's 50 percent range held 27 percent of
  points results. A count with a fitted spread got the ranges right and the line wrong, 41 said against
  44. Drawing minutes first fixes it, because minutes miss low more often than high.
- **Far lines.** For the upper half of players, a line at one and a half times the projection was beaten
  14.4 percent of the time for points where the draws said 14.0, and a line at six tenths of it 79.9
  percent where they said 80.0.
- **Sums.** With points, rebounds and assists drawn separately from one minutes draw, their sum went over
  45.7 percent of the time where the draws said 45.1. The three pairs were within 0.7 points.
- **Double-doubles don't come out right.** For players given a 25 to 50 percent chance, the draws said
  36 percent and 42 happened, so stage 1 leaves them out.

**Against real prop odds.** The last prop snapshot before the books' start for the 31 games of November
22 to 29, 2026 that the archive holds both for.

- 2,253 lines on eight statistics were posted. 418 of them, 19 percent, had fewer than three books at
  the most common line, which the pricer's rule holds back. 16 were for players who didn't play.
- Two players' names didn't match their box score names: "Herb Jones" and "Ron Holland". Both are short
  forms, which the review list in `ref.id_map` is for.
- On the 1,811 lines that could be scored, log loss was 0.687 for the market, 0.705 for the stand-in and
  0.693 for a coin. The stand-in disagreed with the market by more than 10 points on 30 percent of
  lines. The books' median margin was 6.9 percent.

That last result is why a stage 1 run flags no prop. A projection that ignores injuries is surer of
itself than the market and worse than it, so its gaps are errors to be measured. The real stage 1 reads
the injury report and should do better than the stand-in. One week is too little to say by how much.

## What it costs

No new data. The draw of player lines, one fitted curve for each statistic, and the tests. Pricer step
P7 has to be built in any case and moves earlier.

## What it replaces in the design

- Pricer tab, player props: stage 1 prices props on single statistics and sums, and flags none.
- Simulator tab: stage 1's output holds drawn player lines, and what they can't price.
- Features tab, step 1.5 and feature C12: the spread of each count, and coverage as a score.
- Backtest and scoring tab, gates: range coverage at stage 1, and prop log loss at stages 1 and 2.
- Build steps S1 and P7.
