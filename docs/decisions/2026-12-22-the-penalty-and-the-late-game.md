# The penalty and the late game in the loop

Decided 2026-12-22, building part 4.3 of the post-pricer roadmap (the simulator's step S6). It puts
steps 3.2 and 3.3 into the stage 3 loop and gives each a backtest: the penalty (H3) and late-game
tactics (E7), which are fouls on purpose, the pace of the last five minutes and two-for-ones. What the
features give is in [the penalty](2026-12-15-the-penalty.md) and
[late-game tactics](2026-12-15-late-game-tactics.md).

Both are kept, with the league's tables alone: what a coach does beyond them told the simulator nothing.

The draws are in `swish.models.penalty` and `swish.models.late_game`, the state they read and the
draws themselves in `swish.simulator.loop`, and the scoring in `swish.backtest.penalty` and
`swish.backtest.late_game`. The two are layers a run can switch off: `penalty` and `late_game`.

## The penalty

- **The loop keeps each team's fouls toward the penalty**, in the period and in its last two minutes,
  and places a defense by them as each chance begins, by the rule the parser and H3 have.
- **The defense's fouls count, on a shot and off one, and so does the offense's loose-ball foul.** The
  plan had the offense's fouls count for nothing. An offensive foul does count for nothing, being a
  turnover, but the league counts a loose-ball foul by the team with the ball, and so do the parser and
  H3's table. Leaving it out would have put the simulated defenses further from the penalty than the
  ones the rates were counted from.
- **The standing moves both parts of a foul not on a shot**: whether a chance has one, by the standing's
  rate over the league's in log odds, and whether it gives free throws. Stage 2 had one share for the
  second, about 28 in 100 whatever the standing.
- **A standing's share of trips is pulled toward its side of the penalty by 50 fouls**, as some have only
  a few on file.

## Fouls on purpose

- **They are drawn before anything else of a chance**, as it begins, in the last two minutes of the
  fourth quarter and of an overtime, by the margin and the seconds left. One comes
  1.6 to 2.5 seconds in, as the league's do, and ends the chance or stops it.
- **In the penalty it is two free throws. With a foul to give the offense keeps the ball**, and the
  defense, now in the penalty, does it again as often as the league's do: about 3 times in 4 with under
  a minute left. The first version of E7 didn't say how long such a foul takes or how often it is
  followed. Version 2 does.
- **The rest of those chances have the league's later fouls of the same spot.** The plan had them read
  the penalty's rate of the rest of a period. On dev a defense that is behind and didn't foul within 6
  seconds still fouls later in the chance far more often: 24 in 100 when down 4 to 6 with 24 to 60
  seconds left, against 3 to 8 in 100 elsewhere. It chases the ball first and fouls when it can't get it.
  The rate of the rest of a period would have left out a good part of a close game's late free throws.
- **Every other chance of the last two minutes of the fourth quarter or an overtime reads the penalty's
  rate of the rest of a period** while fouls on purpose are drawn. H3's own rates for those two minutes
  hold them, whatever the margin, and would count them twice.
- **The last two minutes of the first three quarters have rates of their own.** Nobody fouls on purpose
  there, so version 2 of H3 counts them by themselves. The first version of this step gave them the rate
  of the rest of a period as well, which expected 0.63 free throws a team in the first quarter from fouls
  not on a shot where there were 0.44.

## The end of a game goes by the margin

H7 has how a chance that begins with less than a shot clock left ends, by the seconds left. Over the
fourth quarter and overtime it had one row for every margin, and that hid the most about the end of a
close game. With 9 to 13 seconds left on dev, the horn ends 0 to 2 in 100 of the chances of a team that
is tied or behind by 8 or fewer, 61 in 100 of those of a team ahead by 4 to 6, and 89 in 100 at 7 to 15.
A tied team uses 0.75 to 0.88 of the seconds left, and one behind 0.3 to 0.6.

So version 3 of H7 has the fourth quarter and overtime by seven bands of the margin as well, without the
chances fouled on purpose. The loop reads those rows while the late game is on, and the pooled row
otherwise, since only the late game draws the fouls the rows leave out.

## The clock

- **The pace of the last five minutes multiplies a first chance's seconds** by the league's number for the
  margin, for a team ahead, tied or behind. It is on only with more than a shot clock left, where H7
  hasn't taken over.
- **Every other quarter has its pace too**, the fourth before its last five minutes by the same margins.
  The first version of this step had the last five minutes only. In 100 games of 2024-25 it played the
  fourth quarter of a close game with 50.0 possessions where the league has 47.9, and gave it 2.4 points
  too many, with the points for each possession right. There were two reasons:
  - Teams slow down as the fourth quarter begins. Over 2022-23 to 2024-25 a first chance took 13.7
    seconds in its first seven minutes and 12.9 in the first three quarters. No feature had that.
  - The late paces were too low. E7 compared a late chance with the usual one, and took the usual one to
    be half a second longer than it is: the feed's clock is in whole seconds until a period's last minute,
    and each length had been moved to the middle of its second.
- **In the fourth quarter a margin of 20 or more has a pace of its own**, from the four minutes before
  garbage time begins by the design's rule. The first version held such a margin to 9 to 19, and gave the
  fourth quarter of a game 16 or more apart 48.4 possessions where the league has 49.7.
- **All of these paces are over the same usual lengths**, those of every first chance of the season with
  more than a shot clock left, which are the lengths the loop draws from. So they come to 1 between them,
  and a game keeps its possessions while its quarters share them out as the league's do.
- **The paces come after how a chance ends is settled.** Whether a chance is in transition, and the band
  of the shot clock it ends in, are read off its length before E7's pace, as they are before the night's
  own pace. What each is worth is fitted over whole games, so it goes with the lengths of whole games. The
  first version of the paces was in the length both are read from, which moved the league's shares of both.
  Over the season check it took the steals from 0.055 above the league's to 0.132, past the 0.1 allowed.
- **A two-for-one moves the length a possession draws and draws nothing new.** The league's lengths are
  split at the last second that leaves 26 on the clock, and the number the length is drawn by is moved so
  that the league's share falls before it. A possession that goes for two is
  therefore as long as one that would have been over in time anyway, and in transition as often.
- **Garbage time has none of it.** With both benches in, the game state's pace and makes (H1) are the
  ones that count, and nobody fouls on purpose.

## The trace

A chance stopped by a foul on purpose and played on is one chance in the league's play-by-play, so it is
one in the trace: it keeps the second and the way it began, and has the fouls of all its parts.

## How they are scored

    swish backtest penalty --from 2022-10-18 --to 2025-04-13
    swish backtest late-game --from 2022-10-18 --to 2025-04-13

Each game's context is built from what was known at the run's cutoff, and the chances it really had are
scored with the part and without it.

- **The penalty** by the log loss of what each chance's foul not on a shot was, none, one it went on
  after or one that ended it at the line, and by the free throws those gave each team in each quarter,
  against stage 2's fouls by the players, the teams and the crew.
- **Fouls on purpose** by the same log loss, over the spots a defense may foul in, against the penalty
  alone.
- **The pace** by the seconds each team's first chances of the last five minutes took, and those of each
  quarter before then, against the usual for the same starts at the two teams' pace.
- **Two-for-ones** by whether the first chance left 26 seconds or more, against how often the league's
  lengths would.
- **The margin at the end** by whether the horn, a heave or a play ended each chance, against every
  margin's together.
- **The coach is scored apart**: the league's table alone against going without, and each team's ratio
  against the table alone.
- **A part is kept** where it is better in 95% of 2,000 resamples of the dates and in two seasons of the
  three. Of the values of k that can't be told apart, the larger is taken.

## The coach's own ratio

E7 has a ratio for each team: how much more than the league its coach fouls on purpose, milks the clock
or goes for two. Over the 3,690 games it was better than the league's table alone in this share of
resamples, where 95% is asked:

| k | Fouls on purpose | The pace of a team ahead | Two-for-ones |
| --- | --- | --- | --- |
| 3 | 8.2% | 0.0% | 19.1% |
| 5 | 22.2% | 0.0% | 30.5% |
| 10 | 57.7% | 0.0% | 52.8% |
| 20 | 89.2% | 0.0% | 77.0% |

The more it is pulled toward the league the better it does, and for the pace it was worse in every
season at every k. So `coach_weight`, how much of the ratios the draws use, is 0. The feature still gives
them, and the backtest scores them whole.

## What is watched

A team ahead that takes longer has more of its chances late in the shot clock, where H6 has them go in
less. The game state (H1) already takes points off a team that leads late, 0.70 to 0.85 for each 100
possessions and each point of the lead. The two may overlap, so the fourth quarter is measured by itself:
100 games spread evenly over 2024-25, each drawn 500 times at stage 3 from its afternoon context, with
the late game on and with it off, against what the season's real games did. A game counts by its margin
after three quarters, and the figures are:

- the spread of what the fourth quarter did to that margin, as a standard deviation,
- the points for each possession of the fourth quarter of the team that led, for leads of 1 to 8, 9 to 15
  and 16 or more,
- the two teams' points in the fourth quarter of the games within 8, which is what stage 3's gate scores.

## Left as they are

Two things the same counts showed are in no feature, and the step doesn't add them. A team behind late
takes a three on 65 to 72 in 100 of its shots, against 38 usually. And a team ahead by 11 to 15 with 24
to 60 seconds left turns the ball over on 43 in 100 of its chances, which is the shot clock running out
on purpose. Both move who scores at the end of a decided game more than how much is scored.
