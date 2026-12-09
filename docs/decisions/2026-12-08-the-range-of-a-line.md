# The range of a line

Decided 2026-12-08, for the last part of baseline step 1.5 (step 1.5c): how far each statistic of a
player's line may fall from its average. The code is `swish.features.minutes` (B1),
`swish.features.box_rates` (C12), `swish.models.ranges` and `swish.backtest.ranges`, and the command
is `swish backtest ranges`.

**On 2024-25 the ranges of the minutes and of six of the seven statistics hold within 3 points.**
The ranges of points are too narrow, by about 5 points. `miss_scale` stays as it is. The spread of
each count is since fitted against a player's rate as it stood before each game, which was aimed at
that and didn't move it. Two tables added to the command then showed two causes, about half each,
and each now has its own part of the model: points are made in ones, twos and threes, and a count
grows faster than a player's minutes when he plays more than usual. Both are still to be judged on
the season. What it showed is under "On 2024-25", "On 2024-25, refitted" and "On 2024-25, by
minutes and by thirds" below.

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
   statistic's curve. Where the statistic has a lift, the count expected is also multiplied by
   those minutes over his projected minutes, to the power of the lift, and the twenty are then
   moved together so that their mean is still his rate times his projected minutes.
4. The chance of each whole count is the negative binomial's with that mean and spread. Where the
   curve gives a spread no wider than a Poisson count's, it is the Poisson's.
5. Points are made in ones, twos and threes. It is the number of makes that is negative binomial,
   each make is a free throw, a two or a three with the league's shares, and the makes are as many
   and as spread as give the points the mean and the spread of steps 3 and 4.
6. The chance of a count is its mean chance over the twenty.

What was chosen:

- **The negative binomial stands for every statistic but points.** It is a count that can be given
  any spread wider than chance alone. Points were first given it too, on the reasoning that the
  mean and the spread are what a range is made of. That was wrong for low scorers: see "Points in
  ones, twos and threes" below.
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

## On 2024-25, by minutes and by thirds

The same command on 2026-12-09, with feature set `fs_f9f112b021fb`. The ranges proper were as
above. Each count's ranges had the minutes each player went on to play been known:

| Statistic | In the 50% range | Below | Above | In the 80% range | Below | Above |
| --- | --- | --- | --- | --- | --- | --- |
| Points | 47.7% | 26.3% | 26.0% | 77.4% | 12.5% | 10.1% |
| Rebounds | 49.6% | 24.9% | 25.5% | 80.0% | 9.9% | 10.2% |
| Assists | 50.5% | 24.3% | 25.2% | 80.6% | 9.6% | 9.8% |
| Threes | 50.1% | 24.6% | 25.3% | 80.0% | 9.8% | 10.1% |
| Steals | 49.2% | 24.0% | 26.8% | 79.3% | 9.6% | 11.1% |
| Blocks | 50.0% | 25.1% | 24.9% | 79.9% | 10.1% | 10.0% |
| Turnovers | 49.6% | 24.6% | 25.8% | 79.4% | 9.8% | 10.8% |

And points by how many the baseline expected of a player:

| Third | As given, 50% | As given, 80% | Given minutes, 50% | Below | Given minutes, 80% | Below |
| --- | --- | --- | --- | --- | --- | --- |
| Lowest | 43.5% | 72.2% | 45.6% | 29.0% | 75.8% | 14.0% |
| Middle | 43.9% | 74.1% | 47.9% | 25.6% | 77.3% | 12.6% |
| Highest | 47.9% | 77.1% | 49.7% | 24.3% | 79.2% | 10.8% |

**Both readings were right, about half each.**

- **With the minutes known, points get back about half of what they lack:** 47.7 and 77.4 percent,
  from 45.1 and 74.5. The other six hold 50 and 80 once the minutes are known.
- **What is left is in the low scorers.** Given the minutes, the highest third holds 49.7 and 79.2
  percent and the lowest 45.6 and 75.8, and what the lowest third misses is below its ranges: 14.0
  percent of them scored less than the low end of a range that should leave 10 percent below.
- **The half that the minutes cost is points' own.** Rebounds lose 0.9 and 1.5 points between the
  two tables and assists 0.3 and 0.8, where points lose 2.6 and 2.9. A minutes draw that was too
  narrow would cost every count in step with how much of its spread comes from the minutes, and
  that share is about the same for a reserve's rebounds as for his points. So it is not the draw.

## Points in ones, twos and threes

**Why the low scorers' ranges were short.** A negative binomial count with the right mean and
spread is still a count made one at a time. A player expected to score 4 has no points about one
night in five, as 4 points are two makes or fewer. The negative binomial with a mean of 4 and
points' spread says one night in twelve. So the low end of his range sat above none, and the
nights he didn't score fell below it. For a scorer of 20 the lumps are small beside the count and
the two agree, which is why the highest third already held.

- **The league's shares of its makes (C12).** `points_in_ones`, `points_in_twos` and
  `points_in_threes` are the shares of the league's makes that are free throws, twos and threes,
  over this season and last as of the latest Monday. A make is then worth about 1.9 points, and a
  point comes with about 2.2.
- **The makes are the negative binomial count.** Their mean is the points expected over what a
  make is worth. Their spread is what gives the points the squared miss the curve asks for, so the
  mean and the spread of points are just what they were. Where the curve asks for less than a
  Poisson number of makes would give, it is the Poisson number.
- **Worked out, not drawn.** The chances of a sum of makes come from the two generating functions,
  one read at the other, at each turn of a circle wide enough to hold every count kept.
- **One set of shares for everyone.** A shooter's points come in threes more than a center's. A
  player's own shares could be made from his rate of threes. Left for now: the spread is the
  league's too.
- **Free throws come in pairs,** which the shares don't know, so the chance of no points is still
  a little low. On a made-up scorer with pairs, the ranges of a player expected to score 3 held
  44.6 and 73.0 percent as a count made one at a time and 47.8 and 78.7 with the makes, and those
  of a player expected to score 25 held 49.6 and 79.5, and then 49.9 and 79.9.
- **Only points.** `LUMPED` in `swish.features.box_rates` lists the statistics not made one at a
  time, and there is the one.
- **Switched by `lumps`** in C12's entry.

## The lift of a count

**Why the minutes cost points more than the rest.** The ranges took a player's minutes and what he
does with each of them to be separate. They aren't: the nights a player plays more than expected
are nights he is scoring, or a teammate is out and the shots are his, and the nights he plays less
are the foul trouble and the blowouts. The spread is fitted given the minutes he played, so it is
right there, and around his expected minutes the range is too narrow.

- **A count grows as the minutes to the power of one plus the lift.** With a lift of none a count
  grows just as the minutes do, which is what the ranges assumed. With a lift of 0.3, a player who
  plays twice his usual minutes does 2 to the power of 1.3 times his usual count.
- **Fitted for each statistic, each Monday (C12),** on the lines the spread is fitted on. What was
  usual for a player before a game is a stand-in, as it is for the minutes' misses: the mean of his
  earlier minutes this season, the newest counting most, or last season's mean before his first
  game. The lift is the one at which the misses no longer lean with how far his minutes were from
  that. It is held between minus one and one, and minutes under one count as one.
- **The spread is then fitted around the lifted counts,** so the two don't count the same misses
  twice.
- **The line stays the average.** The counts expected at the twenty minutes are moved together so
  that their mean is his rate times his projected minutes. The lift changes how far a count may
  fall, not where it is expected.
- **Nothing is assumed.** A statistic whose count grows just as the minutes do is fitted a lift of
  none, and its ranges are what they were. On the made-up league, which has no such thing, every
  lift came to within 0.02 of none.
- **The stand-in is not the baseline's projection,** which knows who is out. The minutes the
  baseline misses by are more often the foul trouble and less often the teammate who sat, so the
  lift the ranges need may be smaller than the one fitted. `swish backtest ranges` says: its last
  table has the lift of each statistic, and the ranges proper against the ranges given the minutes
  say whether it was enough.
- **Switched by `lifts`** in C12's entry.

**How the two are judged.** `swish backtest ranges --from 2024-10-22 --to 2025-04-13`, against the
tables above. The lumps are right if points' ranges given the minutes hold 50 and 80 percent in
each third. The lift is right if the ranges proper then hold what the ranges given the minutes do.
The command also has the minutes' own ranges by thirds now, as the minutes' ranges hold 50.0 and
79.6 percent over everyone and could still be too wide for some and too narrow for others.

## What is left out for now

- **The baseline's own misses** in place of the stand-ins, once the live system has saved its
  projections.
- **Tuning `miss_scale` by a command.** `swish backtest tune` lists settings by an error, and a
  range has none of its own yet. Until it has, the scale is set by reading the coverage.
- **A player's own steadiness,** and his statistics moving together: a night of more minutes is a
  night of more of everything, which the minutes draw carries, and nothing else is shared.
- **A player's own makes.** The shares of ones, twos and threes are the league's.
- **Where the minutes' ranges sit.** They are the right width and a little high: 28.0 percent of
  the minutes played fell below the 50 percent range and 22.1 percent above. The baseline's minutes
  run a little high, as its points do, by 0.14 a game.
- **Ranges by tier of minutes.** The design lists bias by minutes tier as a diagnostic.
