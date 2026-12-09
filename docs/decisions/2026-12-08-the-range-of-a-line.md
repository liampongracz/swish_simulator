# The range of a line

Decided 2026-12-08, for the last part of baseline step 1.5 (step 1.5c): how far each statistic of a
player's line may fall from its average. The code is `swish.features.minutes` (B1),
`swish.features.box_rates` (C12), `swish.models.ranges` and `swish.backtest.ranges`, and the command
is `swish backtest ranges`.

**On 2024-25 the ranges of the minutes and of six of the seven statistics hold within 3 points.**
The ranges of points are too narrow, by about 5 points. `miss_scale` stays as it is. The spread of
each count is since fitted against a player's rate as it stood before each game, which was aimed at
that and didn't move it. What the season showed is under "On 2024-25" and "On 2024-25, refitted"
below, with what is looked at next.

## What the design asks for

- The Simulator tab, on stage 1: "For the range, each player's line is drawn: minutes from the
  spread of past minutes misses, then each statistic as a count around the rate times those
  minutes." "The spread of each count is one fitted curve for each statistic."
- The stage gate: the baseline's "50 and 80 percent ranges for player statistics cover within 3
  percentage points of their stated rates".
- It says why the minutes are drawn first: "Without the minutes draw, points went over the line 44
  percent of the time where the model said 41."

## The shape of it

A count misses its average for two reasons, and each has its own number:

1. **He plays more or fewer minutes than projected.** The feature builder gives how far minutes
   have fallen from what was expected (B1).
2. **At the minutes he plays, he does more or less than his rate.** The feature builder gives the
   spread of each count around the number expected (C12).

The model puts the two together into the chance of every whole count, and a range is the middle of
those chances.

## How far minutes fall from what was expected (B1)

- **The misses are measured against a stand-in.** The design wants the spread of the baseline's own
  past misses. The feature builder doesn't have them: the baseline is a model, and a feature can't
  read what a model made of an earlier game. So what was expected of a player in a past game is
  taken to be the mean of the last five games he played, and the miss is his minutes less that.
  The last five games are the reference the baseline's minutes are scored against, so how the two
  compare is known.
- **`miss_scale` closes the gap.** The baseline misses by less than the last five games do: 4.675
  minutes against 5.131 on 2024-25, a ratio of 0.91. The misses are multiplied by `miss_scale`,
  which starts at 0.9. It is to be set by what `swish backtest ranges` shows for the minutes: a
  50 percent range that holds more than half is too wide, and the scale comes down.
- **By band of expected minutes.** A starter's minutes miss differently from a reserve's: his can
  fall a long way and can't rise far. The bands are under 12 minutes, 12 to 19, 20 to 27, and 28
  or more.
- **As percents, not as one spread.** For each band the feature gives the miss at every fifth
  percent of the games, from the 5th to the 95th. A single spread would need a shape to go with
  it, and there is no reason to think minutes misses have one of the usual ones: a player who
  leaves hurt or sits out a blowout misses by far more than chance would have it. The percents
  take the misses as they fell.
- **Taken from their own mean.** A band's misses are spread around none, so that a player's
  projected minutes stay the middle of what he may play. The stand-in's own bias, which is the
  pull of a few games toward a player's usual level, is not the baseline's.
- **A game counts once the player has three before it,** of this season or last, and a band needs
  20 games before it is given.
- **When the live system has saved its own projections, the stand-in can go.** The misses can then
  be the baseline's own.

## The spread of each count (C12)

- **One curve for each statistic.** The average squared miss of a count expected to be m is
  `spread * m + growth * m**2`. For a count that falls by chance alone, like a Poisson count, the
  first number is 1 and the second 0. Points come two and three at a time, so their first number
  should be near 2. The second number is what is left when chance is taken out: nights when a
  player is simply better or worse than his rate.
- **The count expected is a stand-in here too.** For each line of the league's box scores of this
  season and last, it is the player's minutes in that game times his rate as it stood before the
  game: worked out as C12 works a rate out, from his earlier games of that season, the newest
  counting most, pulled toward his rate the season before, which is pulled toward the league's.
  The season before last is read for that and is not itself fitted on.
- **It began as his rate over all his other games of the two seasons,** the game itself left out.
  That rate has seen what came after the game too, and sits nearer what he did than a rate known
  on the night can, so the spread came out too small. "On 2024-25" below has what that did to the
  ranges of points.
- **What the stand-in still isn't.** It uses the league's rate over the whole two seasons where the
  baseline has it as of each Monday, and every player in the box scores where the baseline has
  those on a roster. Both are small beside a player's own games.
- **Fitted with each line weighed by one over its expected count.** A squared miss is noisier the
  more is expected, so the lines with more expected count for less. That weight also makes the
  curve give back the total of the squared misses exactly.
- **A curve that would bend down, or start below none, is the straight line with the same total.**
- **The minutes are the ones he played.** The curve is the spread at known minutes. The minutes'
  own part is added by the model.
- **It is the league's.** One curve for every player. A player who is steadier or streakier than
  most is not told apart.

## The chances of a count (`swish.models.ranges`)

Nothing is drawn at random. The chance of every count is worked out, so the ranges are the same on
every run, and the simulator can draw from the same chances when it needs whole lines.

1. A player's projected minutes are the baseline's.
2. The misses of his band, added to them and held between none and 48, give the minutes he may
   play. Twenty of them, each as likely as the next, stand in for the rest. They are moved together
   so that their mean is his projected minutes.
3. At each of the twenty, the count expected is his rate times those minutes, and its spread is the
   statistic's curve.
4. The chance of each whole count is the negative binomial's with that mean and spread. Where the
   curve gives a spread no wider than a Poisson count's, it is the Poisson's.
5. The chance of a count is its mean chance over the twenty.

What was chosen:

- **The negative binomial stands for every statistic.** It is a count that can be given any spread
  wider than chance alone. Points aren't made one at a time, so their true chances are lumpier
  than this, but the mean and the spread are right, and those are what a range is made of.
- **A range's ends fall between whole counts.** The chance of a count is spread evenly from half
  below it to half above. Without that a 50 percent range of blocks could only be "0" or "0 to 1",
  and would hold far more than half.
- **The line stays the average.** The ranges are around the same minutes times rate that step 1.5a
  scores.
- **The 48 minutes are regulation's.** Overtime is left out of a player's range.
- **Each player alone.** As the design says, the lines don't add up to the team's score, and
  teammates move together only through who is expected to play.

## How it is scored

`swish backtest ranges --from … --to …` walks the dates like the other backtests. For minutes and
each of the seven statistics it prints, for the 50 percent range and the 80 percent range, how
often what a player did was inside, below and above. The same is shown for the players in their
first five games back and for those with no game of an earlier season.

- **A count is spread as the range was made:** from half below it to half above. A count on a
  range's end is partly inside. Minutes are inside or not.
- **The rule is the design's:** each range within 3 percentage points of its stated share.
- **Below and above say which way a miss leans.** A 50 percent range that holds half with 30
  percent above it and 20 below is around the wrong middle.

## On a made-up league

Two weeks of the made-up league (107 games, 2,375 lines):

| Statistic | In the 50% range | In the 80% range |
| --- | --- | --- |
| Minutes | 45.9% | 83.2% |
| Points | 51.3% | 81.9% |
| Rebounds | 50.8% | 80.8% |
| Assists | 50.4% | 80.9% |
| Threes | 49.8% | 80.1% |
| Steals | 50.1% | 79.7% |
| Blocks | 49.7% | 79.9% |
| Turnovers | 50.0% | 79.0% |

The seven counts are within 2 points of their stated shares. The minutes are not: the made-up
league's minutes aren't made the way the NBA's are, and `miss_scale` was set from a real season.
What the real seasons show decides it.

## On 2024-25

`swish backtest ranges --from 2024-10-22 --to 2025-04-13` in dev on 2026-12-08, at the afternoon
cutoff, with feature set `fs_69c2a824aaad`: 1,230 games on 163 dates and 26,145 lines of players
who played.

| Statistic | In the 50% range | Below | Above | In the 80% range | Below | Above |
| --- | --- | --- | --- | --- | --- | --- |
| Minutes | 50.0% | 28.0% | 22.1% | 79.6% | 11.4% | 9.1% |
| Points | 45.2% | 29.3% | 25.5% | 74.5% | 15.3% | 10.3% |
| Rebounds | 48.5% | 27.0% | 24.5% | 78.1% | 11.4% | 10.4% |
| Assists | 49.8% | 26.9% | 23.2% | 79.6% | 11.0% | 9.4% |
| Threes | 49.6% | 26.3% | 24.1% | 79.3% | 10.7% | 10.0% |
| Steals | 49.2% | 25.0% | 25.8% | 79.1% | 10.0% | 10.9% |
| Blocks | 50.7% | 25.6% | 23.7% | 80.2% | 10.3% | 9.5% |
| Turnovers | 50.5% | 25.1% | 24.4% | 80.3% | 10.0% | 9.7% |

- **The minutes pass,** at 50.0 and 79.6 percent, so `miss_scale` stays at its value. They lean
  low: 28.0 percent of players fell below their 50 percent range and 22.1 above. The likely reason
  is that a player who leaves a game early falls far below, and nothing sends one as far above.
- **Six of the seven statistics pass.** Rebounds are the furthest from the mark, at 48.5 and 78.1.
- **Points don't.** Their ranges hold 45.2 and 74.5 percent, 4.8 and 5.5 short, and more fall
  below than above, as the points run 0.264 high.
- **Returning players** (2,643 lines) are the same: points at 44.0 and 73.7, and everything else
  within 3, the nearest to the edge being rebounds at 77.9 in the 80 percent range.
- **New players** (3,215 lines) miss on points, at 45.3 and 73.8, and on rebounds, at 46.4 and
  75.7. Their points and assists lean low, 33.0 and 30.5 percent below the 50 percent range,
  which is the line running high for them. Step 1.5b's priors are for that.

**Why points, as it is read.** Not checked yet. The spread of a count is fitted against a stand-in
for the line: a player's minutes in a game times his rate over all his other games of the two
seasons. That rate has seen the rest of both seasons, and the rate the baseline has on the night
has seen only what came before. The baseline's line is therefore further from what happens than
the stand-in is, by however much a player's rate moves over a season, and the spread fitted on the
stand-in is too small by that. Points are where a rate moves most, with a player's part in his
team's offense.

**What was changed for it.** The spread is now fitted against a player's rate as it stood before
each game, as "The spread of each count" above lays out. On the made-up league it changes little,
points from 51.3 and 81.9 percent to 51.5 and 82.4, because a made-up player's rate doesn't move
over a season.

## On 2024-25, refitted

`swish backtest ranges --from 2024-10-22 --to 2025-04-13` in dev on 2026-12-08, with feature set
`fs_4a8aca2447cc`, which fits the spread against a player's rate as it stood:

| Statistic | In the 50% range | Below | Above | In the 80% range | Below | Above |
| --- | --- | --- | --- | --- | --- | --- |
| Minutes | 50.0% | 28.0% | 22.1% | 79.6% | 11.4% | 9.1% |
| Points | 45.1% | 28.2% | 26.7% | 74.5% | 14.5% | 11.0% |
| Rebounds | 48.7% | 26.4% | 24.9% | 78.5% | 11.0% | 10.5% |
| Assists | 50.1% | 25.3% | 24.5% | 79.8% | 10.3% | 9.9% |
| Threes | 49.0% | 25.7% | 25.3% | 78.9% | 10.5% | 10.7% |
| Steals | 49.1% | 24.5% | 26.4% | 79.1% | 9.8% | 11.1% |
| Blocks | 50.0% | 25.4% | 24.6% | 79.8% | 10.2% | 10.0% |
| Turnovers | 50.3% | 24.8% | 25.0% | 80.1% | 9.9% | 10.1% |

**Points didn't move:** 45.1 and 74.5 percent, against 45.2 and 74.5. The minutes and the other six
still pass. Returning players' points are at 43.9 and 74.0, and new players' at 45.5 and 74.2, with
their rebounds at 47.0 and 76.8.

**So the stand-in wasn't the cause.** The reading above was wrong, or was a small part of it. The
refit stays, as it is the more honest fit and costs nothing.

**What the numbers do say.** Both of points' ranges are short by the same amount: a 50 percent
range that holds 45.1 percent and an 80 percent range that holds 74.5 are each what a range 11
percent too narrow would hold. So the spread of points is about a fifth too small in the square,
at every width, and it is the same for returning players and new ones. Rebounds are short by 3
percent in width, and the rare counts by nothing. Two things could do that, and they are told
apart by `swish backtest ranges`, which now shows both:

1. **The count's own spread is too small for some players,** though right on average: the two
   numbers for a statistic give the squared miss as `spread * m + growth * m**2`, and what happens
   may not follow that shape from a bench player's 3 points to a star's 28. The ranges by how many
   were expected say: the thirds would then differ.
2. **A player's minutes and what he does with each of them move together,** which the ranges take
   to be separate. On a night a player plays more than expected he may also score more for each
   minute, as a coach leaves in the one who is scoring, and less on a night he is in foul trouble.
   The squared miss is fitted given the minutes he played, so it is right there, and the range
   around his expected minutes is then too narrow. The ranges given the minutes each played say:
   they would then hold 50 and 80 percent of the points while the ranges proper hold 45 and 75.

Points lead both readings, as the statistic with the widest spread and the one a coach watches.
What is done next depends on which the two tables show.

## What is left out for now

- **The baseline's own misses** in place of the stand-ins, once the live system has saved its
  projections.
- **Tuning `miss_scale` by a command.** `swish backtest tune` lists settings by an error, and a
  range has none of its own yet. Until it has, the scale is set by reading the coverage.
- **A player's own steadiness,** and his statistics moving together: a night of more minutes is a
  night of more of everything, which the minutes draw carries, and nothing else is shared.
- **Ranges by tier of minutes.** The design lists bias by minutes tier as a diagnostic.
