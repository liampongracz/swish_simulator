# The penalty

Decided 2026-12-15, while building step 3.2: what the league has to say about the penalty (H3),
and how the reader exposes the possession builder's own mark of it. The code is in
`swish.features.penalty`, with its statement in `swish.features.queries`.

**Nothing here has been run on real seasons yet.** H3 is a candidate and its k is a starting value.

## What is built

| Feature | What it gives | For |
| --- | --- | --- |
| H3 The penalty | `penalty_free_throws`, `in_penalty_relative` and `out_of_penalty_relative`, and the table `Penalty`: for each standing toward the penalty, the chances, the defense's fouls not on a shot in them, their rate, that rate over the league's, how often such a foul sent the offense to the line, and the free throws a trip gave | Fouls not on a shot, and the free throws they give, in the simulator's periods |

## The rule is the simulator's, the rates are the league's

Whether a defense is in the penalty is a rule, not a rate: the fifth team foul of a quarter, the
fourth of an overtime, or the second of a period's last two minutes where fewer came before them,
gives the other team free throws for every foul that isn't on a shot. The simulator keeps each
simulated period's team fouls and applies it. So the feature doesn't give a team's standing in
tonight's game, which nobody knows before the tip; it gives what the league does at each standing.

- **A chance's standing is counted from the fouls on file, by the same rule the possession builder
  applies** (`swish.parsers.game_state`: four fouls to give in a quarter, three in overtime, one at
  most in the last two minutes until a foul there). The features may not import the parsers, so
  the rule's numbers and the kinds of foul that count toward it are written again in
  `swish.features.queries`, and a test holds the two copies equal.
- **The possession builder's own mark, `is_defense_in_bonus`, is now in `known_chances`**, with the
  chance's period and the actions of its fouls not on a shot. H3 doesn't place a chance by it,
  since the count says how many fouls the defense has to give, which the mark can't; the table's
  `flag_agrees` says how often the two agree on a possession's first chance, as a check that the
  count is right. In dev, about 57,000 of a season's 263,000 possessions begin with the defense in
  the penalty.
- **A foul at the second a chance began counts before it**, unless the chance lists it as its own.
- **The standing has three parts**: whether the period is an overtime, whether two minutes or fewer
  are left, and the fouls to give, 0 being in the penalty. A cell's rate of fouls is pulled toward
  the rate of every cell in the penalty, or of every cell out of it, by k chances (500). Garbage
  time and heaves are left out, as C6 leaves them out.
- **What moves the draws is a ratio.** C6's and D7's rates of fouls not on a shot are counted over
  every chance, in and out of the penalty alike. `relative` is a cell's rate over the league's over
  every chance, so the simulator can multiply a player's rate by it where the defense stands.

## Foul trouble isn't here

The step's H4, foul trouble, is E6's since version 2: the caution of a player holding each number
of fouls. It isn't counted again here.

## A first look on dev

As of Monday 16 November 2026, over this season and last: 83,220 chances in the penalty and 252,214
out of it. Fouls not on a shot came at 0.070 a chance in it and 0.073 out of it, and in it nearly
every one (99.6%) sent the offense to the line, for 2.0 free throws. The count and the possession
builder's mark agreed on 99.99% of first chances.

## What to run

Once the simulator keeps team fouls: the free throws per game from fouls not on a shot, and the
fouls in the last two minutes of close games, against real ones, with and without the relative
rates. Before then, log loss on whether a chance has a foul not on a shot, by standing, against
the league's one rate.
