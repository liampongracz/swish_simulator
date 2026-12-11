# The defenders' effects

Decided 2026-12-11, while building step 2.4b: what the five on defense do to where a shot comes
from and to whether a shot at the rim goes in. Rim deterrence (D1), rim accuracy allowed (D2) and
three-point deterrence (D5). These are the choices the design left open. The code is in
`swish.features.defenders`, `swish.features.fits`, `swish.models.against` and
`swish.backtest.draws`. It builds on
[steals and fouls committed](2026-12-11-steals-and-fouls-committed.md), which is step 2.4a, and on
[player offense rates](2026-12-11-player-offense-rates.md).

**Nothing here has been run on real seasons yet.** Every k and weight is a starting value. What to
run is at the end.

## What is built

| Feature | What it gives each rostered player, in log odds against an average defender | Read by the draw |
| --- | --- | --- |
| D5 Three-point deterrence | `three_point_deterrence`: his effect on whether an opponent's attempt is a three | The shot's zone |
| D1 Rim deterrence | `rim_deterrence`: his effect on whether an opponent's two is at the rim | The shot's zone |
| D2 Rim accuracy allowed | `rim_accuracy_allowed`: his effect on whether a shot at the rim that drew no foul goes in | The make |

All three enter at stage 2, and each gives the game its `lineup_weight`. Below 0 is the good
defender on each: fewer threes, fewer shots at the rim, more misses there.

## One regression with players of both sides

No source says who guarded a shot, so the design reads a defender's effect from who was on the
floor, "with players from both sides as inputs". Each feature is one regression across the
league, refitted each Monday:

> the log odds of what an attempt was = an effect for the half court or for transition
> + the shooter's effect + the effects of the five defenders

- **The shooter is in it so that he is taken out.** A defender who shares the floor with the
  other side's starters faces players who get to the rim. With the shooter in the regression that
  is the shooter's doing. His effect is thrown away afterwards: the model has his own rates
  already. It is pulled toward nothing by 10 attempts, which is next to nothing.
- **Transition has an effect of its own.** A fast break ends at the rim whoever is back, and a
  defender on the floor for more of them, behind teammates who turn the ball over, isn't charged
  with it.
- **Each defender's effect is pulled toward nothing by k attempts.** Nothing is an average
  defender, since the five always add up to five. A penalty of k x p x (1 - p) pulls about as hard
  as k attempts at the league's chance p, which is the same scale `fits.logistic` uses.
- **It is fitted in log odds**, which is the unit the model adds it in. `fits.logistic_wide` is
  the same fit as `fits.logistic`, laid out for many rows with few terms each: two seasons are
  some 440,000 attempts by and against 1,200 players, which don't fit in memory as a matrix of
  every row by every player. A test holds the two to the same numbers. One fit takes about 2.5 seconds
  on made-up shots of that size.

The four teammates of the shooter aren't in it. Spacing and creation are step 2.5's, as features
of the five on offense.

## The three fit the draw as it is made

The model draws a three or a two first, then for a two the rim or not. So:

- **D5 is whether an attempt is a three**, over every field goal attempt.
- **D1 is whether a two is at the rim**, over the two-point attempts. The catalog has the rim's
  share of every attempt. With D5 fitted first, the share of twos is the part that is left, and
  the two effects can then be applied one after the other without one undoing the other. A
  defender who turns shots at the rim into threes shows in D5.
- **D2 is whether a shot at the rim goes in**, over the attempts there that drew no foul, which
  is what accuracy (C3) counts. A blocked shot is a miss, so a shot blocker's blocks are in it.

Accuracy allowed on threes and on twos away from the rim isn't modelled, as the design says: for
a defender it is mostly noise.

## What is counted

This season's attempts and last season's, as the catalog's "two seasons" has it. An attempt of
last season counts for `last_season_weight` of one of this season, 0.5 to start. There is no
half-life inside a season: a defender's effect needs every shot it can get, and the weight is the
one number that says how much he may have changed.

Heaves and garbage time are left out, with the preseason, and the playoffs are counted with the
regular season. A chance with other than five defenders listed is left out.

The starting k are 2,000 two-point attempts for D1, 2,000 attempts at the rim for D2 and 3,000
attempts for D5. A regular defends about 2,500 twos, 1,200 shots at the rim and 4,000 attempts
in a season, so each starts by believing a season of a regular about half way, and D2 less. These
are guesses at how much defenders differ, and the backtest is what sets them.

**The catalog's priors wait.** Rim attempts defended and accuracy allowed from tracking, contested
threes from the hustle box score, and height: each would pull a defender toward what his own
numbers say and not toward average. They are the first thing to add if the effects come out weak,
and the design names the paid data as the step after that.

## How the five move a draw

The defenders' effects add up, as the design has it for D4 and D5. `swish.models.against` adds
the five's sum, times the feature's `lineup_weight`, to the log odds of the shooter's own chance:

- **The zone.** First that his attempt is a three (D5), then that a two is at the rim (D1). The
  two kinds of three keep their shares of his threes, and the paint and midrange theirs of his
  twos away from the rim. `tries` is the same for a try, with the fouled misses put back from the
  fouls these five commit.
- **The make.** A shot at the rim that draws no foul: his own accuracy there, moved by D2. A 65
  percent finisher against a five worth -0.25 makes 59 percent, the design's example.

**The design's "tonight's value minus the usual" is left at tonight's value.** A player's rate was
earned against the defenders he faced, so the form subtracts their average. The design measured
that for shot blocking at 1 percent of the variation, as every player faces about the same
opponents, so the usual is taken as an average five, which is 0.

**The strongest rim protector doesn't count for more yet.** The design's diminishing returns for
the rim (F4) is step 2.5. Here the five add up.

**The weight starts at 1** and is tuned by the draw's own score. It is the design's coefficient on
the feature. Under 1 says the effects are noisier than their penalty allows for, and the fix then
belongs in k.

## How it is scored

`swish backtest draws` scores two more draws with the five in, against the player's own rates
alone, after the turnover and the shooting foul of step 2.4a:

- **Shot zone against the five**: log loss on the zone of each field goal attempt.
- **Make at the rim against the five**: log loss on each shot at the rim that drew no foul.

Three tables show what was expected alone and with the five against what happened: the share of
attempts that were threes, the share of twos at the rim and the share made at the rim, each by
what the five do to its log odds: lowered by 0.06 or more, by 0.02 to 0.06, within 0.02, raised
by 0.02 to 0.06, and by 0.06 or more. If the effects are real, "happened" falls from the top row
to the bottom as "with five" does, where "alone" stays flat.

The design's test for step 2.4 is held-out log loss on the opponent's shot mix, rim accuracy,
turnovers and fouls. Each of the four is kept where it is better with the five in 95 percent of
resamples of the game dates. The gains will be small beside step 2.2's: the shooter says most of
where a shot comes from.

## What to run

```
uv run swish db copy
uv run swish features leaks --at "2025-01-15 17:00" --stage 2
uv run swish backtest draws --from 2024-10-22 --to 2025-04-13
```

The three fits are made once a week and should add a few minutes to a season of the draws. To tune, each by the draw that
reads it:

```
uv run swish backtest tune D1 --from 2024-10-22 --to 2025-04-13 --draw zone-against --k 500,2000,8000
uv run swish backtest tune D5 --from 2024-10-22 --to 2025-04-13 --draw zone-against --k 750,3000,12000
uv run swish backtest tune D2 --from 2024-10-22 --to 2025-04-13 --draw make-against --k 500,2000,8000
uv run swish backtest tune D1 --from 2024-10-22 --to 2025-04-13 --draw zone-against --set lineup_weight=0,0.5,1,1.5
```

A setting of the weight costs no new fit: the week's fit is shared by every weight.

## What waits

- The tracking, hustle and height priors.
- Diminishing returns at the rim (F4), with step 2.5.
- The team's scheme beyond its players (E4), fitted on top of these, with step 2.3b.
- Defensive assignments (D8), a stage 3 candidate: applying a defender's effect to the player he
  guards and not to the whole five.
