# Player offense rates

Decided 2026-12-11, while building step 2.2a: who ends a chance, whether it is a turnover, where the
shot is from and whether it goes in, each from the player's own rate. These are the choices the
design left open. The code is in `swish.features.offense`, `swish.models.draws` and
`swish.backtest.draws`.

**On 2024-25 the players' rates beat the league's on all four draws**, each in every resample, so
the four features are kept. Every k and half-life is still a starting value. The numbers, and what
they say to tune, are at the end.

## What is built

| Feature | What it gives each rostered player | Read by the draw |
| --- | --- | --- |
| C1 Usage | `strength`, and `usual_sum`, the usage load it was earned under | Who ends the chance |
| C8 Turnovers | `live_turnover_rate` and `dead_turnover_rate`, for each chance he ends | Turnover |
| C2 Shot mix | `<zone>_share` and `<zone>_share_in_transition`, for the five zones | Shot zone |
| C3 Accuracy by zone | `<zone>_accuracy`, on attempts that drew no foul | Make or miss |

All four enter at stage 2, so a context built for stage 1 is what it was. The league's own numbers
come with them: the share of ended chances that are a turnover charged to a team (a value of C1),
the two turnover rates (values of C8), and two tables, `ShotMix` and `ZoneAccuracy`.

## The reader's view of chances

`known_chances` is one row a chance of a game whose result was known: how it began and ended, who
ended it and from where, and the five on offense and on defense at the action that ended it. The
stint gives the fives and the possession gives the team with the ball, when it began and the margin
then. The leak check has a rule for `core.possessions` and `core.chances`, as it has for the stints.

## What is counted

- **A chance is ended** by a field goal attempt, a trip to the line from a shooting foul, or a
  turnover, as the catalog defines usage. A chance that ended with the period, a jump ball, free
  throws in the penalty or the offense's own foul is ended by nobody and is in no rate.
- **Heaves and garbage time are left out**, garbage time by the design's starting rule: a margin of
  20 or more with under 8 minutes left when the possession began. The preseason is left out and the
  playoffs are counted with the regular season.
- **A made shot through a foul is an attempt for the mix and not for accuracy.** The simulator
  draws the zone before the foul, so the mix is of every attempt that has a zone. It then draws
  the make of a fouled shot from its own rate (C5, step 2.2b), so C3 is of the attempts left alone.
- **A fouled miss is in no zone's count.** The feed gives it a zone in some seasons and not in
  others, so the mix and the accuracy leave it out in all of them. The design counts shooting
  fouls by the shot's value for that reason, in C5, and step 2.2b puts the fouled misses back into
  the zones a simulated shot is drawn from:
  [shooting fouls and free throws](2026-12-11-shooting-fouls-and-free-throws.md).
- **Transition** is a chance that began with the defense's rebound or a live turnover and ended
  within 8 seconds, as E2 has it.

One statement, `CHANCE_COUNTS_OF_ROSTERS`, counts all of this for every rostered player of a
night's games, game by game, and the three tallied features read it once between them.

## Usage is a strength, fitted across the league

A player's share of his team's chances depends on who else is on the floor, so a plain share isn't
his. The catalog asks for a strength "fitted from which of the five on the floor ended each chance".

**The model.** The chance that a player ends a chance is his strength over the sum of the five
strengths on the floor. That sum is the usage sum, F1.

**The fit.** If every five had the same sum, a strength would be a plain rate, shrunk as every rate
is: the chances he ended plus k times the prior, over the chances he was on the floor for plus k.
With fives of different sums, each chance he was on the floor for counts as one over its five's
sum. A chance beside four players of low usage is an easy one to end, and counts for more against
him. So

    strength = (chances he ended + k x prior) / (sum over his chances of 1 / the five's sum + k)

which is `arithmetic.shrink` with that sum as his opportunities. Every strength depends on the
others through the sums, so the rule is applied to all of them, round after round, until none moves.
Each round is the step of the standard method for this model (Hunter, 2004), which never makes the
fit worse where the weights are alike.

- **The scale.** Only ratios of strengths matter to the model. The prior sets the scale: a fifth is
  the share an average player ends beside four average players, and the fives' sums come out near 1.
- **Recency.** A player's games are weighted by how many of his own games have come since, as for
  every rate, so one five's row can count for more with one of its players than with another. The
  rule above takes each player's own weights.
- **Two layers**, as for the per-minute rates: last season's games with every game alike, each
  player pulled toward a fifth by `prior_k`, then this season's pulled toward that by k. A player
  with no chance on the floor this season has last season's strength with a sample of k, as an
  empty layer gives everywhere else.
- **Weekly.** It is a fit over the league, so it is as of the latest Monday, kept for the week like
  the other fits.
- **`usual_sum`** is the sum of the five strengths averaged over the chances a player was on the
  floor for this season. The design stores each rate with the context it was earned in, and this is
  that context for the usage load of step 2.5.

**F1 has no entry of its own yet.** The usage sum is worked out for a five when it is on the floor,
in `swish.models.draws.who_ends`. Its entry comes with step 2.5, which tests whether a low sum costs
accuracy and turnovers.

**The team.** A turnover charged to a team and no player, such as a shot clock violation, is an
option of the draw at the league's rate, as the design has it.

## The tallied rates

- **Turnovers (C8)** are of two kinds, with a steal and without one, where the catalog has three.
  `core.chances` doesn't say which turnovers were offensive fouls, so they are among those without
  a steal. Splitting them needs the foul's action tied to the chance, which is parser work, and it
  matters first for the player's own foul count at stage 3 (H4).
- **Shot mix (C2)** pulls every zone by the same k, so the five shares add up to 1. In transition
  the prior is the player's mix of the half court moved as the league's mix moves in transition.
  The design says only "the half-court mix as the transition prior". Taken as it is, a player with
  few transition attempts would be given his half-court mix there, which is short of the rim for
  everybody.
- **Accuracy (C3)** is one tally over three seasons with a long half-life and each offseason
  counted as extra games, where the role rates use two layers. A half-life of 120 games is longer
  than a season, so a layer for each season would add nothing.
- **Nearby zones.** The design has accuracy "shrunk toward the player's accuracy in nearby zones
  and the league rate for the zone". Here the league's rate is multiplied by what the player makes
  in the other zones of the zone's kind, twos or threes, over what the league would make of the
  same attempts, with `nearby_k` makes added to both. The zone's own attempts are left out of its
  own prior. It is a switch, `nearby`, on to begin with and to be judged.
- **Not yet:** the role prior for C1, C2 and C8, and free-throw accuracy and three-point rate in
  the prior of the threes. Each is a step of its own to score, once the plain rates have been run.

## The model and its score

`swish.models.draws` turns a context into the chances of the four draws with no adjustment: it is
step 2.2a's model, and the reference for every step after it. `of_the_league` gives every player the
league's rates, which is what 2.2a itself has to beat.

`swish backtest draws` scores each draw by log loss on the chances of past games, each game's rates
built at the run's cutoff.

- **The five on the floor are the five who were.** This is the design's "actual rotation" run. It
  scores the rates and leaves the rotation out, which stage 2 doesn't project yet.
- **Only the four features are built**, by a registry with every other feature marked dropped, so a
  season doesn't wait on the whole context.
- **The chances are read through the reader**, opened the day after the games. What ends a chance,
  what transition is and what is left out are then said once, in `swish.features.queries`, for the
  rates and for what they are scored on.
- **Chances are too many to hold one by one**, about 270,000 a season for each draw. The walk adds
  up each date's losses and `scoring.compare_sums` resamples the dates from the sums, which gives
  what `compare_by_date` gives from the rows.
- **Expected against happened** is shown for who ends a chance by the chance a player was given,
  and for the other draws by the kind of turnover and by the zone. The design also asks for
  calibration by minutes tier, which is not built.

## What to run

From `swish_sim`, after `uv run swish db copy`:

```
uv run swish features leaks --at "2025-01-15 17:00" --stage 2
uv run swish backtest draws --from 2024-10-22 --to 2025-04-13
```

The leak check should say no feature changed, with rows of `core.possessions` and `core.chances`
among what it took out. The backtest should show the players' rates below the league's on the four
draws of this step. Usage and shot mix should win by the most, since players differ most in them,
and accuracy by the least. If the make draw is no better than the league's, the k of the zones is
the first thing to try.

## On 2024-25

Run 2026-12-10 at the pre-tip cutoff on 1,230 games, with feature set `fs_c9e23d00ad7b`. The leak
check at stage 2 found no leak: 39,016 values came out the same all three times, with 475,945 rows
of `core.possessions` and 547,835 of `core.chances` among what it took out.

| Draw | Scored | League | Players | Difference, with 90% of resamples | Better in |
| --- | --- | --- | --- | --- | --- |
| Who ends it | 262,892 | 1.6391 | 1.5962 | -0.0429 (-0.0442 to -0.0416) | 100.0% |
| Turnover | 261,111 | 0.4542 | 0.4503 | -0.0040 (-0.0044 to -0.0036) | 100.0% |
| Shot zone | 211,278 | 1.5042 | 1.3674 | -0.1368 (-0.1390 to -0.1346) | 100.0% |
| Make or miss | 205,977 | 0.6611 | 0.6589 | -0.0023 (-0.0025 to -0.0020) | 100.0% |

Every game had its rates and its chances, and no chance was left out of who ended it.

**Kept: C1, C2, C3 and C8.** Each is better on its draw in 95 percent of resamples, which is the
design's bar. Shot mix wins by the most and accuracy by the least, as expected.

What was expected against what happened says where the starting values are off:

- **Usage is close in every band and a little short at the ends.** Players given 30 percent or
  more averaged 32.8 and ended 33.5, and those given under 10 percent averaged 9.0 and ended 9.6.
  Between them no band is off by more than 0.3 points. A slightly smaller k is the first thing to
  try.
- **Shot mix lags the league's drift.** The players' mix gave the rim 28.5 percent and it took
  28.0, and midrange 10.5 against 9.9, with the paint and the threes under by the same amount
  between them.
  The league's own mix over two seasons is further off the same way. A shorter half-life, or a
  smaller `prior_k`, is what to try.
- **Turnovers with a steal came in above both**: 7.4 percent, against 7.2 from the players' rates
  and 7.0 from the league's.
- **Accuracy runs high above the break**: 35.9 percent given and 35.3 made, where the league's
  rate gave 35.5. The other four zones are within 0.5 points. The zone's k, and whether the other
  zones of its kind should move its prior, are what to try.

## Tuning

`swish backtest tune` scores one draw under each setting of one feature's numbers with `--draw`,
by the players' log loss, and compares the best with the registry's by resampling the dates. The
settings share one walk, so what doesn't depend on the numbers is read once. These are the first
to try, on the three development seasons, each for what the table above says:

```
uv run swish backtest tune C3 --from 2022-10-18 --to 2025-04-13 --draw make --set above_break_three_k=300,1200 --set nearby=0,1
uv run swish backtest tune C2 --from 2022-10-18 --to 2025-04-13 --draw zone --half-life 15,40 --k 30,120
uv run swish backtest tune C1 --from 2022-10-18 --to 2025-04-13 --draw who --k 100,400
uv run swish backtest tune C8 --from 2022-10-18 --to 2025-04-13 --draw turnover --k 75,300
```

Each setting costs about what `swish backtest draws` does for the same dates, and usage costs the
most, as each k is a fit across the league every week. A setting is changed in the registry only
where it is better in nearly every resample and its neighbours agree with it.

Still to do in step 2.2a: run these, and score points against stage 1 once the simulator reads
these rates.
