# The shared arithmetic

Decided 2026-12-05, while building feature builder step FB3: the arithmetic every rate shares. The
design gives the formulas in the Features tab, under "How every feature is built": recency weights,
shrinkage toward a prior, an estimate stored with its effective sample size, layered priors and the
garbage-time rule. These are the choices it left open. The code is `swish.features.arithmetic`.

Nothing here is fitted or measured on real data. The module is formulas, tested by examples worked by
hand and by rates planted in made-up games. No feature uses it yet. Steps 1.1 to 1.5 do.

## The pieces

A feature counts what happened in each of a player's or a team's past games, then:

1. `games_ago` gives each game an age;
2. `recency_weights` turns ages into weights;
3. `tally` adds the games up under the weights;
4. `shrink` pulls the tally's rate toward a prior and gives an `Estimate`: a rate and a sample;
5. `layered` does that through several layers.

## Choices

- **A game's age is the number of the subject's own games since.** The newest game has age 0. The
  design says half-lives "count the player's or team's own games", so a player who sat out a month is
  no staler for it. Which games are his own is the feature's to say: for most rates, the games he
  played in.
- **Each offseason between a game and tonight adds a number of games to its age.** A game of last
  season is a summer older than its place in the list says, and a season missed whole adds its summer
  too. The design doesn't give the number. It is an argument, and the first feature to use it will
  declare it in the registry as a tuned number, to be fitted with the half-lives.
- **One tally serves three kinds of rate.** For makes per attempt, a game gives its makes and
  attempts. For the mean of a quantity such as minutes, it gives the quantity and one opportunity. For
  a rate over time such as points a minute, the opportunities are the minutes. The shrinkage formula
  is the same for all three, with k in the unit of the opportunities.
- **The effective sample size of a tally is Kish's**: the weighted opportunities squared, over the sum
  of weight squared times opportunities. With every weight 1 it is the opportunities themselves. With
  a short half-life it is far fewer, since the estimate leans on a few recent games.
- **The prior counts as k opportunities in the sample.** The estimate is the design's
  (successes + k x prior) / (opportunities + k), and its sample is (opportunities + k) squared over
  (the sum of weight squared times opportunities, plus k). With every weight 1 that is opportunities
  plus k. The design defines k as the opportunities at which a player's own rate is half signal, so a
  prior is worth k opportunities of knowledge about him and no more, however many players the league
  rate was counted over. A rookie with nothing counted then has the prior on a sample of k, which
  gives him the wide range the design asks for.
- **A layer's estimate is the next layer's prior, and each layer's sample is worked out the same way.**
  The league rate is shrunk toward by the previous seasons, and the result by this season. The sample
  of the last layer is this season's opportunities plus k: last season's thousand attempts reach it
  only through the prior, as k of them. That is what the formula's weights say. Carrying them in full
  would claim more than the estimate uses.
- **The age adjustment sits between layers, in the feature.** `layered` takes plain tallies. A feature
  that moves last season's estimate along the aging curve (P1) before it becomes this season's prior
  calls `shrink` layer by layer.
- **A layer with nothing to give is passed over.** With no prior and nothing counted there is no
  estimate, and the feature gives a missing value. It is never zero.
- **Every sum is `math.fsum`.** It gives the correctly rounded sum whatever order the numbers come in.
  The frame keeps fractions out of SQL because DuckDB's sums depend on the order its threads finish.
  This is the other half: the Python that adds the rows up doesn't depend on their order either, and a
  test shuffles the games to hold it.
- **Plain Python, no arrays.** A player's history is a few hundred games. Step FB5 times the daily
  update, and the sums can move to numpy then if they are what is slow. numpy's sum isn't `fsum`, so
  that would need the rows in a stated order.
- **The spread is the weighted standard deviation**, corrected for the mean coming from the same
  games. B1 needs it for the width of a player's minutes. Fewer than two games' worth of weight gives
  no spread.
- **Garbage time is asked of a possession's start**: its seconds from the tip and the margin then, as
  `core.possessions` has them. The rule is a margin of 20 or more, either way, with under 8 minutes of
  regulation left. Exactly 8:00 isn't under 8. Both numbers are arguments, since the design tunes them
  in backtests. Overtime is after the 40th minute too, and no overtime starts 20 points apart.

## What was checked

- **By hand:** two games at weights 0.5 and 1 give a tally of 6.5 in 15 on a sample of 18. Shrunk
  toward 0.4 with a k of 5 it is 0.425 on a sample of 400 / 17.5. At exactly k opportunities the
  estimate is halfway between the player's rate and the prior. A league rate of 0.35, then 400 of
  1,000, then 30 of 60, each with a k of 200, give 0.391667 and then 0.416667.
- **Planted:** 400 made-up games by a 37 percent shooter give 37 percent back within two standard
  errors, against a prior of 30. A shooter who goes from 30 to 42 percent is found at 42 by a
  half-life of 10 games, and at the average of the two by no decay. Three hot games against a k of
  300 stay at the prior.

## Left for later steps

- **Fitting k and the half-lives.** k comes from comparing odd and even games, and the two are fitted
  together on the design's grid. That needs scoring, which is step FB4, and real features.
- **The context a rate was earned in.** The design stores with each rate the average of every context
  feature over the chances behind it. That is for the possession model, in stage 3.
- **Where the garbage-time numbers live.** No reader view has possessions yet. The first feature that
  reads them brings the view, its rule in the leak check, and the two numbers into the registry.
- **Opponent adjustment and the fitted ratings.** Those are regressions, not this arithmetic. Step 1.1
  builds the first.
