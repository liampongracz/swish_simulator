# The fouls that aren't on a shot

Decided 2026-12-11, for step 2.6a of the possession model. The design is in the Possession model
tab, under "The draws": the tenth draw is the "non-shooting fouls during the chance, who commits
them and who draws them", which starts from the fouls drawn and committed (C6, D7) and is adjusted
by the team's tendency (E5), the referees (G5) and, at stage 3, the penalty (H3). "Personal fouls
are drawn in both stages and assigned to defenders", so "foul trouble can arise and trigger the
game events in the Minutes and rotation tab". This note says how the draw is built, what the
design left open, and what is still to come.

The features are C6 in `swish.features.other_fouls` and the other half of D7 in
`swish.features.shares`, the model is `swish.models.other_fouls`, and the scoring is `swish
backtest other-fouls`, in `swish.backtest.other_fouls`.

It was built ahead of steps 2.3b and 2.5 because foul trouble (step 2.1c) counts every personal
foul, and until now only the shooting fouls were drawn, which leaves out every reach, hold and
loose-ball foul.

## What is built

**The view of fouls says more (`known_fouls`).** Beside who was charged it now gives who drew the
foul and which official called it, where the feed says, and the team with the ball and the two
fives on the floor, from the possession and the stint the action was in. It reads no new table.

**What such a foul is.** A personal foul of the team without the ball that the feed doesn't call
a shooting foul: a reach, a hold, a loose-ball foul by the defense, a take foul, a flagrant. An
offensive foul is the offense's own and is already in the turnovers, and a double foul gives
nobody anything.

**Fouls drawn (C6) and committed (D7).** For each player on either roster, C6 is the fouls not on
a shot that he drew over the chances his team had while he was on the floor, and the other half of
D7 the ones he was charged with over the chances the opponents had. Each is this season's, the
newest game counting most (half-life 30), pulled toward last season's by 1,500 chances, which is
pulled toward the league's for one player of five by 1,500. A chance is any but a heave or one in
garbage time, whoever ended it or nobody. With C6 are the league's numbers, as of the latest
Monday: such fouls for each chance, the share of chances that ended at the line with no shooting
foul, and the share that ended with the offense's own foul.

**The draw (`swish.models.other_fouls`).** `other_fouls_of` lays the rates out by place, and each
function takes arrays of places with a row for each chance, as `swish.models.laid_out` does.

- `foul_chance`: the league's fouls for each chance, its odds multiplied by what the five on
  offense draw against five average players, raised to C6's `lineup_weight`, and by what the five
  on defense commit, raised to D7's `other_lineup_weight`.
- `charged` and `drawer`: which of the five on each side, each player's own rate over the five's
  sum.
- `to_the_line`: given a foul, the chance that it ends the chance at the line with two free
  throws for the player who drew it. It is one number: the league's chances that ended at the
  line with no shooting foul over its fouls not on a shot.
- `own_foul`: the league's chance that a chance ends with the offense's own foul and no turnover
  charged. The simulator charges one of the five on offense, each as likely as another.

A chance that has a foul and doesn't end at the line goes on as it would have.

**The scoring (`swish backtest other-fouls`).** The fouls each team drew in a game against the
chance of one summed over its chances with the fives that were on the floor, the players' own
rates against the league's rate for every chance, by absolute error. Then which of the five
defenders was charged with each foul and which of the five on offense drew it, by log loss
against one chance in five. The chances that ended at the line with no shooting foul are shown
beside what the league's share gives.

**The offensive fouls among a player's turnovers (D7, version 3).** The turnover draw says only
whether the ball was stolen, so a charge wasn't told apart from a pass out of bounds, and it is a
personal foul that foul trouble has to count. D7 now gives `offensive_foul_share`: of a player's
turnovers that nobody stole, the share that were his own offensive foul (the feed's offensive
foul, charge, or offensive foul off the ball), this season's and last's pulled toward the league's
share by `offensive_k` turnovers (30 to start), with `league_offensive_foul_share`. In
`swish.models.other_fouls`, `offensive_foul(given, player)` is that share for the player who lost
the ball, so a simulated dead-ball turnover is a personal foul on him with that chance. It is
counted from the events, so that with the offense's own fouls of `own_foul` no foul is counted
twice.

**The fouls by kind.** `swish backtest other-fouls` ends with every personal foul of the games it
walked by its kind: shooting fouls, fouls not on a shot, offensive fouls, double fouls, and the
rest, which are the offense's own that aren't offensive fouls or are in no possession. The kinds
the possession model draws should come to the box scores' personal fouls, and this line says how
many are outside them.

## What the design left open, and what was chosen

- **For each chance, and every chance.** The catalog has C6 "per possession on the floor" and D7
  "per defensive possession". The possession model moves by chances, so the rate is for each
  chance, and for every chance: one that ends at the line in the penalty is ended by nobody, and
  is exactly where these fouls are.
- **One foul to a chance.** The league's rate is fouls over chances, and the draw is whether a
  chance has one. A chance with two is rare, and counts as two in the rate, so the fouls drawn in
  a game come out right and a chance with two is played as two chances with one.
- **Both fives move the chance.** As with the shooting foul, where the defenders' rates move the
  shooter's own. Here neither side is one player, so each five's rates are summed and set against
  five of the league's. The two weights are 1 until the backtest says otherwise.
- **The penalty is an average at stage 2.** The design has the game state "averaged" at stage 2:
  "the average rate of penalty free throws". So a foul ends the chance at the line with one
  chance for every foul, whatever the team fouls of the period. Stage 3 replaces it with the count
  (H3). Two free throws are given: a take foul's one and the ball, and a flagrant's two and the
  ball, are rare.
- **Who drew it is as the feed names him.** Some such fouls name nobody, or a player who wasn't
  on the floor. Those are in the chance of a foul and in nobody's rate, and the league's rate for
  one of five is counted the same way, so a five of average players comes to the league's. The
  backtest prints how many there are.
- **The offense's own foul is the league's.** A loose-ball foul by the team with the ball ends
  few chances. It is drawn at the league's rate and charged to any of the five, since nothing a
  player does with the ball says who.
- **Two seasons, last season's as the prior.** As D7's first half. The catalog gives each a
  half-life of 30 games.
- **No view of its own.** The fouls come from the view foul trouble reads, with columns added,
  and the denominators from the chances.

## Still to come

- The team's own tendency (E5) and the referees (G5). The view now has the official who called
  each foul, which is what G5 needs.
- The penalty (H3) at stage 3, and a defender's own foul count (H4) as a candidate.
- The draw isn't in `swish.models.laid_out`'s `LaidOut`: it has its own arrays, read the same way.
- Nothing has been run on a real season. The ks and the two weights are starting values.

## To run

```
uv run swish db copy
uv run swish backtest other-fouls --from 2024-10-22 --to 2025-04-13
```
