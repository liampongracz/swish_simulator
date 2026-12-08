# The roster adjustment

Decided 2026-12-08, while building baseline step 1.4: player impact (I3), the roster-adjusted rating
(I4), and what they do to a game's margin and total. The design gives each feature a line in the
Features tab. These are the choices it left open. The code is `swish.features.team_strength`,
`swish.models.roster`, `swish.models.baseline` and `swish.backtest.baseline`.

**The adjustment is kept on 2024-25** (see "On real seasons"). Its numbers aren't tuned yet: k, the
half-life and the weight are starting values, tried on a made-up league. `swish backtest tune` tries
other numbers on the development seasons. What that shows in dev, and any number changed for it, is
to be added at the end of this note.

## What the design asks for

- I3: "offensive and defensive points per 100 possessions attributed to each player by regularized
  plus-minus on stints, with a box-score prior", over three seasons, recency-weighted.
- I4: "team ratings rebuilt from the players expected to play, weighting I3 by projected minutes".
  It "corrects team ratings when injuries or trades change the roster, and gives the minutes model
  its expected margin".
- Step 1.4 is scored on "margin error in games missing a rotation player".

## Player impact (I3)

- **One regression over stints.** Each stint gives two observations: the home team's points per 100
  possessions in it, and the visitor's. Each is the league's average, plus the effects of the five
  on offense, plus those of the five on defense, plus or minus half the home edge. A lower defense
  is the better one, since it is points allowed, as a team's is in I1.
- **A stint counts by its possessions and its game's recency.** 100 possessions are one
  observation, so k is in hundreds of possessions. The recency weight is the game's, from the same
  code as the team ratings, with a half-life of 82 games: a game a season old weighs a little under
  half of last night's. The window is this season and the two before.
- **Garbage time is left out**, by the design's rule for skill rates: a stint that starts 20 or more
  points apart with under 8 minutes of regulation left. The preseason is left out too.
- **The box-score prior is fitted in the same regression.** A player's effect has two parts. The
  first is what his box score says: one league-wide weight on his minutes a game and on each of
  eleven counts for 36 minutes (points, shots, free throws, threes made, offensive and defensive
  rebounds, assists, steals, blocks, turnovers and fouls), the same weights for every player. The
  second is his own, and only it is pulled toward zero by k. So a player with few possessions is
  close to what players with his box score have been worth, and one with many is where the
  scoreboard puts him. There is one set of weights for offense and one for defense.
- **Why not fit the prior first and the players second.** That was tried first: fit every player
  pulled toward zero, regress those effects on the box score, then fit again around what that gave.
  The first fit's effects are already pulled toward zero, so the box score's weights came out too
  small and the prior understated how much players differ. On the made-up league the two-step fit's
  offense matched the planted one with a correlation of 0.62, and the one regression 0.84.
- **A player's rates are steadied.** His counts for 36 minutes have 250 minutes at the league's
  rates added, and his minutes a game are counted with 5 more games of none, so a player with a
  handful of minutes doesn't get a wild prior. Each term is measured from the average player's, in
  spreads, and carries a penalty of 1, which is next to nothing beside a season's possessions.
- **A player who has never played has the prior of the players with the fewest minutes a game**:
  the average prior of the lowest tenth. He is most like them. The prior's line isn't run out to
  no minutes at all, which is past every player it was fitted on.
- **The prior needs a league.** It is fitted when 50 or more players have a stint. Below that every
  player is pulled toward the league's average.
- **Why a player's own effect is so uncertain.** Five of a team's players are always on the floor,
  so what tells one player from his teammates is only the stints he sits. For a starter that is a
  quarter of the game. On the made-up league a starter's own effect, with no prior, was off by
  about 2.6 points for each 100 possessions after more than two seasons. This is why the prior
  matters, and why k will likely be tuned high.
- **It is refitted each Monday** on the games before it, inside the build, like the team ratings.
  A fit takes under a second: the regression has two columns for each player, and its sums are
  added up a stint at a time without ever writing the whole table of rows out.

## The roster-adjusted rating (I4)

- **The adjustment is a difference.** A team's rating (I1) says how it has done with the players
  it has had. So the question is how tonight's lineup differs from the lineups that rating was
  earned with. A lineup's impact is the sum of its players' impact, each counted by his share of
  the team's minutes, times five. I4 gives that for the team's past games: each game's lineup by
  the box score's minutes, and the games averaged with the rating's recency weights (a half-life of
  20 games, over this season and the last). The baseline works out the same sum for the minutes
  expected tonight. The team's offense moves by the difference in offense, and its defense by the
  difference in defense.
- **Why a difference and not a rating built from players alone.** A team is more than the sum of
  its players' ratings: coaching, fit and how its lineups are put together are in I1 and in no
  player's number. The difference keeps all of that and changes only what changed. A team at full
  strength, playing whom it has been playing, is moved by nothing.
- **The feature builder gives its half and the models finish it.** Projected minutes are the
  models', and a feature can't read a model. I4 gives each team's usual lineup, and
  `swish.models.roster` sets tonight's against it. Expected minutes are a player's minutes if he
  plays times his chance of entering, so a questionable star counts for part of his minutes.
- **Impact is given for more than the roster.** A team's past lineups include players who have left
  it since. I3 gives a value for everyone on either roster and everyone who played for either team
  in the window.
- **One weight scales the shift.** `roster_weight` in I4's entry multiplies the difference. It
  starts at 1. Player impact is noisy, so a weight below 1 may do better on real seasons. At 0, or
  with I4 dropped, the baseline is the team anchors alone.
- **A recent absence is already partly in the rating.** If a star has missed the last ten games,
  the team's rating has been earned without him for those games and its usual lineup has him at
  fewer minutes, so the shift for an eleventh game without him is smaller. That is what the
  difference is for.

## How it is scored

`swish backtest baseline` now shows two steps for the margin and for the total: the team anchors
alone, which is the registry with I3 and I4 dropped, and the baseline. The baseline is compared with
the anchors on the same games, overall and for the games in which a team was missing a regular, a
player who had averaged 20 minutes or more. The second is the design's test for this step. The rule
is the one every step has had: kept if it is better in 95 percent of resamples on its own segment
and not worse overall.

`swish backtest tune I3 --by margin` tries other values of k, the half-life and the prior's switch,
and `swish backtest tune I4 --by margin --set roster_weight=...` other weights.

## On the made-up league

Stints were planted in the made-up league: every player was given an offense and a defense, part of
it tied to his minutes and part his own, each game was played as 28 stints by fives drawn by the box
score's minutes, and the box scores were rewritten so that points, assists, steals and blocks say
something of a player's effects, as they do in the real league. 510 players, 80,562 stints before
the fit's Monday.

| The fit | Offense: correlation with the planted | Its error, by possessions | Defense: correlation | Its error |
| --- | --- | --- | --- | --- |
| No prior, k 30 | 0.41 | 1.57 | 0.32 | 1.13 |
| Prior, k 30 | 0.79 | 1.13 | 0.69 | 0.93 |
| Prior, k 60 | 0.84 | 0.91 | 0.80 | 0.67 |
| Prior, k 120 | 0.87 | 0.82 | 0.86 | 0.54 |

The made-up box score says more about a player than a real one does, so the best k here says little
about the best k on real seasons. 60 is where it starts.

The games of that league are noisy: a margin's spread is 21 points, and nearly every game has a
regular out, so two weeks of results can't tell two projections apart. The planted effects give
each game the margin its players were expected to produce, with the game's own noise left out.
Against that, over 107 games:

| The projection | Mean absolute error against the expected margin |
| --- | --- |
| Team anchors | 2.94 |
| With the roster adjustment, weight 1 | 2.36 |
| Weight 0.5 | 2.46 |
| Weight 1.5 | 2.64 |
| Weight 1, no prior | 2.75 |
| Weight 1, k 120 | 2.31 |

## On real seasons

`swish backtest baseline --from 2024-10-22 --to 2025-04-13`, at the afternoon cutoff, on dev on
2026-12-07, with feature set fs_77a75c74370a: k 60, a half-life of 82 games for I3 and 20 for I4,
and a weight of 1. 1,230 games, 1,111 of them with a team missing a regular.

| | Team anchors | Baseline | Difference (90% of resamples) | Better in |
| --- | --- | --- | --- | --- |
| Margin, every game | 11.093 | 10.845 | -0.248 (-0.417 to -0.085) | 99.5% |
| Margin, a regular missing | 11.029 | 10.766 | -0.263 (-0.448 to -0.080) | 99.5% |
| Total, every game | 14.614 | 14.533 | -0.081 (-0.217 to +0.053) | 83.8% |
| Total, a regular missing | 14.650 | 14.608 | -0.042 (-0.192 to +0.103) | 68.5% |

- **The adjustment is kept.** It is better on the margin in more than 95 percent of resamples on
  its segment and over every game, and the total is no worse.
- **Nearly every game has a regular missing**, 1,111 of 1,230, so the segment says little more
  than the whole. A regular is a player of 20 minutes or more, and most teams have one out on most
  nights.
- **The closing line is still ahead**: 10.515 on the margin and 14.084 on the total.
- **The total's bias went from -0.995 to -1.593**, and from -1.140 to -1.921 with a regular
  missing. The adjustment takes about 0.6 points off the average total, so the lineups expected
  tonight are rated a little below the lineups the ratings were earned with, on average. On the
  made-up league the mean shift was -0.10 on offense and +0.05 on defense for each 100 possessions,
  the same way and smaller. The cause isn't found yet. It doesn't touch the margin, since both
  teams are moved alike. It is to be looked at with the tuning of k and the weight, which hasn't
  been run yet.

## What isn't built yet

- **The expected margin in the minutes.** Built since: see
  [the margin and the minutes](2026-12-08-the-margin-and-the-minutes.md).
- **A saved fit.** Each Monday's fit is worked out inside the build. Saving it as a row of
  `model.model_versions` is left to step FB5, as for the team ratings.
- **The player check.** The design compares the value each player adds in simulation with his I3.
  That comes with the simulator.
