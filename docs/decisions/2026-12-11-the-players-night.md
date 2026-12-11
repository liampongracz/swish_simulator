# The player's night

Decided 2026-12-11, for the first part of step 2.6b of the possession model. The design is in the
Possession model tab, under "Ranges": a projection's range comes from five layers, and the third
is the player's night, "a swing in the player's usage and accuracy for the whole game (C13)",
sized by "the variation between the player's past games beyond what chance explains, shrunk
toward the league". The catalog has C13 as a candidate that "widens or narrows the range of the
player's simulated games without moving the average". This note says how it is built, what the
design left open, and what is still to come.

The feature is C13 in `swish.features.swings`, the model is `swish.models.swings`, and the
scoring is `swish backtest swings`, in `swish.backtest.swings`.

It was built ahead of step 2.3b because the simulator's ranges need it, and the team effects of
2.3b (E3 to E5) are what is left after the players' own rates, which is small by design.

**Nothing here has been run on real seasons yet.** The two ks are starting values. What to run is
at the end.

## What is built

**The swing (C13).** For every player on either roster, `usage_swing` and `accuracy_swing`, with
the league's of each. A swing is a standard deviation from one game to the next: of the log of
his strength at ending chances (C1), and of the log odds that his attempt goes in. A swing of 0
is chance alone.

**How it is measured.** Each night is set against the player's own average of its season:

- Usage: the chances he ended, against what his strength of that season expected beside the fives
  he was on the floor with.
- Accuracy: the shots he made, of his attempts that drew no foul, against his accuracy of that
  season from each zone.

Chance alone puts a night's squared miss at its binomial spread, v, and a swing of s adds about s
squared times v squared. So the swing's square is the squared misses beyond chance, summed over
the nights, over the sum of v squared. The league's is that over every player's nights of this
season and last, as of the latest Monday, and a player's own is pulled toward it.

**The draw (`swish.models.swings`).** `swings_of` lays the swings out by place. For each simulated
game the simulator draws two standard normal numbers for each player, `nights` turns them into
what his strength is multiplied by and what is added to the log odds of his makes, and
`on_the_night` gives the laid-out rates of that one night.

**The scoring (`swish backtest swings`).** The chances a player ended, given the fives he was on
the floor with, and the shots he made, given his attempts, each against four widths: chance
alone, with the uncertainty of his rate, with the league's swing, and with his own. For each: the
squared miss over the one expected, which is 1 for the right width, and how often the middle 50
and 80 percent of the range held the count. Then the log loss with the league's swing against
none, and with his own against the league's.

**The second layer, the uncertainty of a rate, for the same two rates.** The design has each
player's true rates "drawn once for each simulated game" from "the estimate's effective sample
size, so thin samples give wide ranges". `unsure_of` reads how unsure a strength (C1) and an
accuracy from each zone (C3) are from the sample beside the value: a rate counted from n events
is unsure in its log by one over the root of n, and a chance p counted from n tries in its log
odds by one over the root of n times p times (1 - p). `true_rates` turns standard normal numbers
into a multiplier of the strength and a shift for each zone, and `on_the_night` applies them as it
applies a night's. No rate is taken to be more unsure than 1, and a rate with no sample is taken
as sure. The backtest's second width is this layer.

## What the design left open, and what was chosen

- **The units are the model's.** The possession model shares chances out by strength and moves a
  make by its log odds, so a swing in those units is applied as it is. A player with more of the
  ball one night leaves less for the other four, which the draw of who ends a chance does itself.
- **One accuracy swing for every zone.** A night has too few attempts from one zone to say more.
- **Against his own average of each season.** The design has it that swings "around a steady
  average" belong in the range and not in the half-life. A player who changes within a season
  has that change counted as swing.
- **Usage is set against the fives he was with.** A night beside four low-usage players is a busy
  one, and the simulator already plays it so. The strengths are fitted for each season with every
  game alike, as last season's layer of C1 is, pulled toward an average player's by one chance:
  it is the season's average that a night is set against, where C1's strength leans on the newest
  games.
- **A night is part of its own average.** That pulls it in, so chance is expected to give less
  than the binomial spread by the night's share of its season, and the night counts for less by
  the same share. A night that is its whole season says nothing.
- **A large k, and a larger one for accuracy.** The design asks for "a large k". One player's
  nights say little about his spread, and a night's makes are few. Usage's is 100 games and
  accuracy's 500, both starting values, in nights of an average player.
- **The average doesn't move.** The strength's multiplier averages 1. A shift of the log odds
  moves the average accuracy by under a thousandth at the swings expected.
- **What isn't taken out.** The opponents' defense, the place and how often a player ran are in a
  night's accuracy, and the simulator draws some of them again through the defenders' effects.
  That makes the swing a little wide. The coverage in the backtest says by how much.
- **Only usage and accuracy.** As the catalog has it. Free throws, turnovers, rebounds and assists
  aren't swung.

**A check on made-up nights.** The method was tried on nights drawn with a known swing of the log
odds: 400 players, 70 nights each, about nine attempts a night. With no swing it gave 0 to 0.03,
with 0.1 it gave 0.09, with 0.2 about 0.19 and with 0.3 about 0.28. It reads a hair low, because
a chance isn't a straight line in its log odds.

## Still to come

- The second layer for the rates other than usage and accuracy: turnovers, fouls drawn, the shot
  mix and the shares beside the shooter.
- The team's night and the game's pace, the fourth and fifth layers. Each is sized from what
  simulated games leave unexplained, so they wait for the simulator's loop.
- The coverage of whole lines, margins and totals, which the design holds the ranges to.
- Nothing has been run on a real season.

## To run

```
uv run swish db copy
uv run swish backtest swings --from 2024-10-22 --to 2025-04-13
```
