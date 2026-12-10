# The draft slot: a rookie's first prior

Decided 2026-12-09, for the first part of baseline step 1.5b. The code is
`swish.features.player_profile` (P5), `swish.features.box_rates` (C12) and `swish.backtest.stats`,
and the command is `swish backtest stats`.

**It is kept.** The rule is the one every part of the baseline is held to: it stays if it lowers
the error of the new players' lines in 95 percent of resamples and makes no statistic worse
overall. On 2024-25 it was better for them in every resample on all seven statistics, and their
points went from 0.497 high to 0.023. `slot_prior` in C12's entry switches it on and off.

## What the design asks for

- P5, "Draft slot": "Draft round and overall pick with age at the draft; undrafted is its own
  level."
- "Layered priors": the first layer is "the league rate for the player's role cluster and size, or
  for the draft slot and age of a rookie (P5), then the player's previous seasons adjusted for age,
  then the current season".
- The long-run curves, P1's and P5's, are "fitted on player season totals from 2010-11 on, in
  ref.player_seasons", and "each curve uses only seasons completed before the game being
  projected".

## Why it comes first of the four

Step 1.5b has four priors: age (P1), size (P2), role (P4) and the draft slot (P5). On 2024-25 the
lines of the 3,215 new players were worse than their season average on assists, threes, steals and
blocks, and their points ran 0.497 high. A new player has no rate of his own at first, so he is
given the league's, which is the rate of the league's average minute, a regular's. Rookies do less
than that for each minute. The draft slot is the prior that says how much less, so it is aimed at
the largest miss the baseline has left, and it is built and judged on its own before the other
three.

## What P5 gives

For each player on either roster who is on file in `ref.players`:

- `overall_pick`, missing for a player nobody drafted, and `undrafted`, 1 for him and 0 for the
  rest.
- For a rookie only: `points_times_league`, and the same for rebounds, assists, threes, steals,
  blocks and turnovers. Each is what rookies at his pick and age have done for each minute, as a
  multiple of what the league did. The sample is the number of rookie seasons behind the curves.

A rookie here is a player with no season's totals on file. That takes in a player in his second
year who sat out his first, which is right: he has no rate of his own either.

## The curve

One curve for each statistic, fitted by least squares on every rookie season on file:

    multiple = level + per_doubling * log2(pick) + per_year * (age - 21)      for a drafted rookie
    multiple = level + undrafted    + per_year * (age - 21)                   for an undrafted one

- **A multiple of the league's rate, not a rate.** The league made 6.5 threes a game for each team
  in 2010-11 and over 13 by 2024-25. A rookie's threes for each minute in 2012 say little about a
  rookie's in 2025, and his threes as a share of the league's say a good deal. Each rookie season
  is set against the league's rate in the same season, and tonight's rookie is given the multiple
  times the league's rate as C12 has it now.
- **Each doubling of the pick counts alike.** The first pick and the second differ by more than the
  thirty-first and the thirty-second. The round isn't a term of its own: the overall pick already
  says it, and a step at pick 31 on top of the slope would be fitted on little.
- **The undrafted have their own level,** as the design says, since they have no pick to put on the
  slope.
- **Age is in years from 21.** An older rookie has usually done more for each minute than a younger
  one at the same pick. The season totals give a whole number of years. Tonight's rookie is given
  his age on 1 February of the season, in whole years, from his birth date, which is close to how
  the totals count it, and 21 where his birth date isn't on file.
- **Each season counts by its minutes.** A rookie who played 2,000 minutes says more about what a
  rookie at his slot does than one who played 40.
- **No curve goes below zero.**
- **Which seasons are rookie seasons.** A player's first season on file, where it is later than the
  table's first season or is the year he was drafted. In the table's first season, 2010-11, a
  veteran's first row can't be told from a rookie's unless his draft year says so.

Nothing is penalised and nothing is tuned: four numbers for each statistic on several hundred
rookie seasons.

## Only seasons that were over

`known_player_seasons` is the reader's view of the totals. It holds a season from 1 July of its
second year, the day the reference loader takes a season to be over, and not while a regular
season game of it is still to be played, which is the summer of 2020. The leak check has the same
rule for `ref.player_seasons`, said a second time as what a database wouldn't have held yet, and
`known_players`, which has what no game changes, is listed as timeless. A player's first season
isn't in that view, since it isn't known until he has played.

The curves are worked out once for each season being played and kept with the week's fits.

## How C12 uses it

A player with no game of last season in the box scores, whom P5 gives a multiple, is pulled toward
the league's rate times it, where he was pulled toward the league's rate. His own minutes this
season pull him away from it by the statistic's own k, as before. Nothing changes for a player with
a game of last season, or for one who isn't on file.

## How it is judged

`swish backtest stats` builds the lines up a prior at a time. The first step, shown as "league
prior", has every prior of step 1.5b off, and each step after it switches one on: the draft slot,
size, age and role, the last of which is the baseline. Each statistic has each step against the
one before, overall and for the players with no game of an earlier season. The draft slot is
judged on its step against the league prior, for those players.

## On real seasons

`swish backtest stats --from 2024-10-22 --to 2025-04-13` in dev on 2026-12-09, with the past seasons' totals loaded:
`ref.player_seasons` had 8,341 rows for the 16 seasons from 2010-11.
The draft slot's step against the league prior, in mean absolute error:

| Statistic | New players (3,215) | Better in | Their bias, before and after | Everyone (26,145) | Better in |
| --- | --- | --- | --- | --- | --- |
| Points | -0.107 | 100% | +0.497, +0.023 | -0.013 | 100% |
| Rebounds | -0.013 | 100% | -0.029, -0.103 | -0.002 | 100% |
| Assists | -0.027 | 100% | +0.105, -0.008 | -0.003 | 100% |
| Threes | -0.016 | 100% | +0.048, -0.006 | -0.002 | 100% |
| Steals | -0.001 | 100% | +0.006, +0.002 | -0.000 | 100% |
| Blocks | -0.002 | 100% | +0.003, +0.003 | -0.000 | 100% |
| Turnovers | -0.005 | 100% | +0.026, +0.012 | -0.001 | 100% |

**The draft slot stays.** It is better for the new players in every resample on every statistic,
and for everyone too. The league's rate had a rookie scoring half a point a game too many, and
his slot's rate has him right. With it the new players' points are 3.726 against a season average
of 3.959, and their assists beat the season average, 1.076 against 1.092, where they were behind it.

- **Rebounds are the one bias it makes worse,** from 0.029 low to 0.103 low, while the error still
  falls. Size then speaks for rebounds.
- **It helps the players back from an absence too,** by 0.039 on points: a rookie back from an
  injury has few games, so his prior still counts.

**The first run said nothing of the draft slot.** `ref.player_seasons` was empty in dev, as the past seasons'
reference data had not been fetched, so there was no finished season to fit on and its step
projected just what the step before it did. `swish backtest stats` now says so in words where that
happens. The totals come from `swish live collect backfill reference`, which fetches them into the
live archive, and then `swish archive sync` and `swish parse reference` in dev, which load them.
`swish parse status` has the count of seasons loaded.

## What is left out for now

- **The other three priors of step 1.5b** came after it: [size](2026-12-09-size.md),
  [age and experience](2026-12-09-age-and-experience.md) and
  [the role cluster](2026-12-09-the-role-cluster.md).
- **A slope of its own for each round,** and a term for a rookie who came from another league at
  25 or more, whose rates are a veteran's. The age term carries some of that.
- **A rookie's minutes.** The draft slot says nothing yet about how much a rookie plays. The
  minutes features have their own priors.
- **The spread of a count** (C12) is still fitted against rates that start every player from the
  league's rate, with none of the four priors. The priors move few lines of the thousands it is
  fitted on.
