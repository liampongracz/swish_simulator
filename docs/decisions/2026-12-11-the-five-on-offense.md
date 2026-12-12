# The five on offense

Decided 2026-12-11, for the first part of step 2.5 of the possession model. The design is in the
Possession model tab, under "How an adjustment is fitted" and "Lineup effects", and the catalog
has the features under "F. Lineup interactions". A player's rates were earned beside the
teammates he usually plays with, and step 2.5 says what happens to them beside others. This note
covers the first two features, the usage load (F1) and spacing (F2): how each is built, what the
design left open, and what is still to come.

The features are in `swish.features.lineups`, the model is `swish.models.lineups` with the draws
of `swish.models.laid_out`, and the scoring is `swish backtest lineups`, in
`swish.backtest.lineups`.

It was built ahead of step 2.3b for the same reason the player's night was: the team effects of
2.3b (E3 to E5) are what is left after the players' own rates and are small by design, while a
star sitting changes the four players left on the floor in every game.

**Nothing here has been run on real seasons yet.** The ks and the weights are starting values, and
each slope is kept only if the backtest says it helps. What to run is at the end.

## What is built

**Two numbers of a five.**

- The usage load is the sum of the five's usage strengths (C1). A five of average players sums to
  1. A low sum means every player on the floor ends more chances than he is used to.
- The spacing around a player is the made threes for each field goal attempt of his four
  teammates, added up. That is the catalog's "three-point attempt rate times three-point
  accuracy" for each teammate.

**Each enters as its distance from the player's usual**, as the design has every adjustment
enter: "tonight's value minus the value the player's rate was earned at". The usual load is C1's
`usual_sum`, and the usual spacing is F2's `usual_spacing`. A player in his usual lineup gets no
adjustment, and one with no usual, as a player who hasn't played this season, gets none either.

**Five things are moved**, each by one slope for each feature, on the log odds:

| What | Among | The draw it moves |
| --- | --- | --- |
| a three | his field goal attempts in the half court | the shot's zone |
| at the rim | his twos in the half court | the shot's zone |
| a make | his shots at the rim that drew no foul | make or miss |
| a make | his shots from elsewhere that drew no foul | make or miss |
| a turnover | the chances he ended | the turnover |

Spacing has no slope for the turnover: the design gives it none.

**How a slope is fitted.** Across the league, once a week, on this season and last. Each row is
what one player did beside one four teammates in one season. The log odds of each of the five
things are those of his own rate over that season, plus the slope times the feature's distance
from his usual in that season. Only the slope is fitted, by `fits.slope`, and it is pulled toward
nothing by k tries.

**The draws (`swish.models.lineups` and `swish.models.laid_out`).** `lineups_of` lays the numbers
out by place, and `shifts` gives what is added to each of the five log odds for many chances at
once. The draws `turnover`, `zones`, `tries` and `makes` of `swish.models.laid_out` take it as
their last argument. The defenders move the player's own chance first, as in step 2.4, and the
teammates' shift is added to the same log odds.

**The scoring (`swish backtest lineups`).** The five things on held-out chances, each from the
player's own rate with the defenders in, and then with the load, with spacing and with both. The
same once more for the fives that had ended fewer than 50 chances together, which is the design's
test for this step: "lineups with fewer than 50 earlier possessions together". Chances are
counted where the design says possessions, as every rate here is counted on chances. Beside each is what was expected and what happened by how far the five was
from the player's usual.

## What the design left open, and what was chosen

- **His own rate and his usual are of one season.** A slope is read only from how a player did
  beside different teammates within a season. Who he is, and how he changed between seasons, are
  not in it. The design has the player's rate "entered as a fixed starting point", and this is
  that, with the rate his own of the same season.
- **No recency weights, and no fitted weight on the player's own rate.** The design names both.
  Two seasons with every chance alike is the plainest fit that can say whether a slope is there,
  and a slope is a property of the league that moves slowly. Both are for a later pass if the
  slopes are kept.
- **Spacing is fitted on top of the load.** A five of starters has more of both, so two slopes
  fitted together would share one effect between them. The load's are fitted first and spacing's
  with the load's part already in.
- **The usual is of the chances he ended** in the fit, since those are the chances his rates
  were earned on. C1's `usual_sum`, which the model reads, is of the chances he was on the floor
  for, with C1's own weights. The two are close, and the model's pair is consistent with itself:
  tonight's sum and the usual sum are of the same strengths.
- **The strengths behind the fit are a season's**, every game alike, as the player's night has
  them. Tonight's load is from C1's strengths, which lean on the newest games.
- **A teammate with little behind him** has an average player's strength and, for spacing, the
  league's made threes for each attempt, toward which every player's is pulled by 50 attempts.
- **Zones are moved in the half court only.** The slopes are fitted on half-court attempts, and a
  chance in transition keeps its mix. Makes are moved wherever the shot came from.
- **One slope for a make from anywhere but the rim.** Paint, midrange and the two threes share
  it. Each has too few shots beside unusual teammates for one of its own.
- **Both kinds of turnover move together** and keep their shares. The steal's share is the
  defenders' to move.
- **Who ends the chance isn't moved.** The strengths already share the chances out among the
  five, which is what F1 is for in step 2.2a.
- **A weight for each feature**, `lineup_weight`, as the defenders' features have: how much of
  the slopes the model uses. It starts at 1 and is for the backtest to tune. At 0 the feature is
  off.
- **k is 5,000 tries** for both, a starting value. With two seasons behind a slope it keeps
  nearly all of what the fit says.

## What to expect

The slopes should be small. The load's slope for a turnover and for a make should come out
negative if a player asked to do more than usual does it worse, and spacing's for the rim and for
a make there positive if shooters open the lane. If a slope comes out with the wrong sign or the
score with it in is no better, it is switched off by its weight, and the note records that.

## Still to come

- The rest of step 2.5: creation (F3), rim protection (F4), rebounding size (F5) and ball
  handling (C11).
- The design's two candidates for units: a heavily shrunk effect for the fives with 500 or more
  possessions together, and familiarity (F7).
- The slopes' weights and ks, tuned on 2024-25.
- Nothing has been run on a real season.

## To run

```
uv run swish db copy
uv run swish backtest lineups --from 2024-10-22 --to 2025-04-13
```
