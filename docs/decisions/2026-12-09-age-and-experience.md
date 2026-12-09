# Age and experience: carrying a rate into a new season

Decided 2026-12-09, for the third part of baseline step 1.5b. The code is
`swish.features.player_profile` (P1), `swish.features.box_rates` (C12) and `swish.backtest.stats`,
and the command is `swish backtest stats`.

**It is switched off.** It stays if it lowers the error of the lines overall in 95 percent of
resamples, and on 2024-25 it made five of the seven statistics worse. P1 still gives a player's
age and seasons, and the lines it fits. `age_prior` in C12's entry switches its use on and off,
and is 0.

## What the design asks for

- P1, "Age and experience": "Age on game day and seasons in the league". "Aging adjusts the prior
  carried over from previous seasons; young players tend to improve and older ones to decline, at
  different rates for each skill."
- "Layered priors": "then the player's previous seasons adjusted for age, then the current season".
- The long-run curves are "fitted on player season totals from 2010-11 on, in ref.player_seasons",
  and "each curve uses only seasons completed before the game being projected".
- "Start of a season: baselines carry over from the previous season, with the offseason counted as
  extra games and an adjustment for age (P1)."

## What P1 gives

For each player on either roster who is on file in `ref.players`:

- `age`, his age on the day of the game in years, missing where his birth date isn't on file, and
  `seasons`, the number of seasons' totals on file of his.
- `points_carried`, and the same for the other six statistics: the share of his rate last season
  that a player like him carries into this one.

And for the league, `points_level` and the rest: what a rate starts from before the player's own
is added. Both are in multiples of the league's rate, so a player's rate this season is expected to
be

    league's rate * level + his rate last season * carried

The sample of each is the number of pairs of seasons behind the lines.

## The line

One line for each statistic, fitted by least squares on every pair of seasons on file that a player
played one after the other, with each season's rate as a multiple of the league's that season:

    later = level + earlier * (at_prime + per_year * (age - 27) + second_year)

where `second_year` counts only if the earlier season was his first in the league.

- **A share of last season's rate, by age.** At 27 a player carries `at_prime` of it. Each year
  younger he carries `per_year` more, and each year older less, so the young improve and the old
  decline, and by a different amount in each statistic since each has its own line.
- **Experience is one step, after a first season.** The jump from a first season to a second is
  larger than age alone gives. Later seasons in the league add nothing that age doesn't say, so
  "seasons in the league" is given as a value and only the second season has a term.
- **The level is in the line so that age isn't asked to do its work.** A player far above the
  league one season is nearer it the next, whatever his age, and one far below is nearer it too.
  A line through the origin would put that into the share, and every player's rate would be
  lowered by what is really the best players coming back. With a level, the share says what is
  carried and the level what everyone drifts toward.
- **A pair counts by the minutes of its thinner season,** the harmonic mean of the two. A pair
  with 2,000 minutes and 40 says no more than 40 minutes can.
- **The share is held between 0.5 and 1.5,** for an age the line has hardly seen.
- **Age in whole years,** as the season totals give it. Tonight's player is given his age on 1
  February of the season in whole years for the line, and his age on the day as the value. With
  no birth date he is taken for 27.
- **Which seasons are first seasons** is told as [the draft slot](2026-12-09-the-draft-slot.md)
  tells it.

Nothing is penalised and nothing is tuned: four numbers for each statistic on a few thousand pairs.
The lines read `known_player_seasons`, so only seasons that were over, and are worked out once for
each season being played.

## How C12 uses it

A player's games of last season are added up as before, and the total is then carried: over the
same minutes, his count becomes the league's rate times the level for each minute, plus his own
count times his share. That stands in for last season's rate in the layers, so it is still pulled
toward the first layer by `prior_k` and this season's games are still pulled toward it by the
statistic's own k. A player with no game of last season has nothing to carry.

It matters most early in a season, when this season's minutes are few and the rate is mostly last
season's, and it fades as the season's own games take over.

One thing it doesn't do: "the offseason counted as extra games". A rate has no recency within last
season here, since last season is one total, so there is nothing for the offseason to age. The
minutes features count the offseason that way, where a player's recent games do matter.

## How it is judged

`swish backtest stats` builds the lines up a prior at a time: the league prior, the draft slot,
size, age and role, the last of which is the baseline. Age is judged on its step against the size
step, for every statistic, on all players. The new players' lines don't move.

## On real seasons

`swish backtest stats --from 2024-10-22 --to 2025-04-13` in dev on 2026-12-09, with the past seasons' totals loaded:
`ref.player_seasons` had 8,341 rows for the 16 seasons from 2010-11.
Age's step against size's, in mean absolute error over everyone (26,145 lines):

| Statistic | Change | In 90% of resamples | Better in |
| --- | --- | --- | --- |
| Points | +0.003 | +0.001 to +0.005 | 0.5% |
| Rebounds | -0.000 | -0.001 to +0.000 | 91.1% |
| Assists | +0.002 | +0.001 to +0.002 | 0.0% |
| Threes | +0.004 | +0.004 to +0.005 | 0.0% |
| Steals | -0.001 | -0.001 to -0.000 | 100% |
| Blocks | +0.001 | +0.001 to +0.001 | 0.0% |
| Turnovers | +0.001 | +0.001 to +0.001 | 0.0% |

**Age is switched off.** Points, assists, threes, blocks and turnovers are worse, steals are
better and rebounds are level. The new players' lines don't move, as they have no last season to
carry.

**Why, as far as the numbers say.** The line carries a share of last season's rate and starts the
rest from the league's, so it is a pull toward the league before it is anything about age. The
tuning already said how hard last season should be pulled: `prior_k` is 30 minutes, the lightest
tried, and lighter was better on every statistic. The line pulls again on top of that. A season's
totals regress toward the league from one season to the next partly because a season is a noisy
measure, and the layers already allow for that through the minutes behind the rate. Steals, the
noisiest of the seven and the one with the heaviest k, are the one it helps. Points' bias also
rose with it, from 0.085 high to 0.102.

**What might still be worth having** is the slope alone: what a year of age does to a rate, with a
player at his prime carrying all of it and no level. It is small, a few percent of a rate for a
year, and is left for now.

**The first run said nothing of age.** `ref.player_seasons` was empty in dev, as the past seasons'
reference data had not been fetched, so there was no finished season to fit on and its step
projected just what the step before it did. `swish backtest stats` now says so in words where that
happens. The totals come from `swish live collect backfill reference`, which fetches them into the
live archive, and then `swish archive sync` and `swish parse reference` in dev, which load them.
`swish parse status` has the count of seasons loaded.

## What is left out for now

- **A curve that bends,** with a different slope before and after the prime. One slope is a curve
  with one bend at no particular age, which is what a few thousand pairs can tell.
- **More than one season back.** A player who missed last season starts from the first layer.
