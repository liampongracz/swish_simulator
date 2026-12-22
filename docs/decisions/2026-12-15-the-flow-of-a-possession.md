# The flow of a possession

Decided 2026-12-15, while building step 3.1: how a possession's start, the time its chance has run
and the end of a period move what happens in it. These are the choices the design left open. The
code is in `swish.features.flow`, with its statements in `swish.features.queries`.

**Nothing here has been run on real seasons yet.** Every feature is a candidate and every k is a
starting value. What to run is at the end.

## What is built

| Feature | What it gives | For |
| --- | --- | --- |
| H6 Start type and clock | For each start (made shot, defensive rebound, live-ball turnover, dead ball, period start, offensive rebound): `league_seconds_<start>`, and each team's `offense_seconds_<start>` and `defense_seconds_<start>`; for the two starts with the ball won in play, the same of the share in transition. The table `StartShifts`: what the start and the band of the shot clock do to the log odds of a turnover, a three, a two at the rim, a make and an assisted make, the league's own shift for a second chance among them; what transition does to each; and the league's team turnovers by start and band | How long a chance takes, whether it is in transition, and what it ends in |
| E8 Second-chance shots | Each team's `offense_<outcome>_shift` and `defense_<outcome>_shift` for a three, a two at the rim and a make after an offensive rebound, beyond the league's shift, which is H6's. The table `SecondChances`: the league's shot mix and accuracy by zone on first and second chances | The shot after an offensive rebound |
| H7 The end of a period | `after_heave_change`, and the table `EndOfPeriod`: for chances that begin with less than a shot clock left, by the seconds left, how often each ends at the horn, in a heave, in another shot, a turnover or a trip to the line, with the makes, the points and the seconds | Two-for-ones, holding for the last shot, and heaves |

## E1 and E2 by start type, without touching stage 2

The step asked for pace (E1) and transition (E2) split by start type "without breaking Stage 2
outputs or cached contexts". The split is H6's own values, not new values of E1 and E2:

- **E1 and E2 are unchanged**, in code, in values and in version. A stage 2 context built with this
  registry has the same values and tables as one built without the stage 3 entries, which
  `tests/features/test_stage_three.py` holds.
- **The feature set's ID changes anyway.** It hashes every feature that isn't dropped, whatever its
  stage, so any feature added makes a new one. That is how the registry has always worked: a
  stage 2 context saved before this has the old ID and is never mistaken for one of the new set.
- **One ridge regression for each number, as E1's.** A team's seconds to the end of a chance that
  began one way, in one game, are the league's for that start, plus the team's effect on offense,
  plus the opponent's on defense (pulled toward nothing by k games, as in E1), plus an effect of
  each team for that start on each side, pulled toward nothing by `start_k` games. A team with few
  chances of one kind keeps its pace over every start for it. Last season counts, with the offseason
  as 12 more games and a half-life of 20, as E1 has it.
- **`start_k` is 3 games, in games of 100 chances as k is**: 300 chances of one start. It started
  at 20, which is 2,000 chances, and held a team's own effect for a live-ball turnover (about 680
  chances a season) to a third of what it showed. On dev the spread of teams' own effects for one
  start, beyond their effect over every start, against what chance alone gives, matched a pull of
  about 250 chances after a made shot, 400 after a defensive rebound, 140 after a live-ball
  turnover, 200 to 740 after a dead ball, 90 at the start of a period and 60 after an offensive
  rebound, in 2024-25 and 2025-26 alike. The teams' differences by start are real, and 3 is near
  the middle of the common starts'. The backtest tunes it. A team's sample for a start counts the
  pull of `start_k` beside its games, not k's.
- **A chance after an offensive rebound is counted from the rebound**, with its own start, so the
  simulator draws a putback's length apart. A chance the horn ended and a heave are left out, as in
  E1.
- **A later chance after a dead ball is in no count by start type.** The possession builder gives a
  chance the offense keeps the ball for after free throws (a flagrant, a clear path, a foul away
  from the play) a dead-ball start, though it is the possession's second chance. In dev there are
  2,351 of them, 0.15% of chances, 2,131 after a trip to the line. Counted, they mixed into the first
  chance's dead ball; so every count by start (`queries.A_FRESH_START`) takes the first chance of a
  possession or one after an offensive rebound, and leaves them out. They are no second chance
  either: no miss came before them, so E8 leaves them out too. In dev on 2024-25, first chances took 15.8 seconds after a make, 9.4 after a defensive
  rebound, 6.9 after a live-ball turnover, 13.7 after a dead ball and 17.0 at the start of a period,
  and a chance after an offensive rebound 3.4.

## The shot clock, read from a chance's length

The play-by-play has no shot clock. A chance begins with 24 seconds, or 14 after an offensive
rebound (the rule since 2018-19), and its length stands in for how much of the clock it used. It
ended **early** before a third of its clock had run (8 of 24 seconds) and **late** from five sixths
on (20 of 24, 11.7 of 14). The two shares are constants, not tuned numbers: they say where the
bands are, and the shifts are fitted on them.

The shifts are one penalized logistic regression for each outcome, on the start and on the early
and late band of each clock, the middle band being nothing. The design fits stage 3 terms "with the
stage 2 log-odds, transition included, as a fixed starting point". Here the starting point is the
player's own rate of the season, by zone for makes and assists. The full stage 2 draw, with the five
on the floor and the defenders, isn't laid out for every chance of two seasons; the player's own
rate takes the biggest part of it, who shoots late in the clock, out of the shift. If the backtest
shows the shifts carry lineup effects, the offsets can move to the stage 2 draw.

**Transition is in every outcome's starting point, the same way.** At first only the shot mix's
own rates were split by transition, so a defensive rebound's shift and the early band's were beyond
transition for a three and a two at the rim, and held transition itself for a turnover, a make and
an assist. Now each outcome's own rate is the player's in the half court or in transition, as the
chance was. His rate in the half court is pulled toward the league's there by 20 trials, and his
rate in transition toward his own in the half court moved by the league's move in transition, as
C2 moves a shot mix: a player who seldom runs keeps his own habits. So every start's shift and every
band's is what is left beyond transition. What transition does to the league's log odds of each
outcome, by zone for a make and an assist, is in `StartShifts` beside the shifts: a starting point
with no transition in it adds it on a chance in transition, and one that has it, as C2's shot mix
does, doesn't.

**The players' own rates come to what the league did.** Pulling each toward the league's moves the
players with few shots most, and they are assisted on more of theirs than the ones with many. So the
pulled rates came to fewer assists than there were, and every start's shift was a little too high to
make up for it. Added to the simulator's own rates, which have nothing to make up for, that gave a
team 0.4 of an assist a game too many. Since 2026-12-22 the pulled rates are moved by one number for
each season, in transition and not, so that over everybody's chances they add up to what happened
(`_levelled`), which raises H6 to version 2.

The turnovers no player is charged with, the shot clock violations among them, are their own
table: about 2,100 a season in dev. The simulator can draw them for the team without picking a
player.

## Second chances

A shot after an offensive rebound comes against a scrambled defense and close to the rim. Both H6
and E8 fitted the league's shift for it, on the same chances against the same offsets: a model that
took both would count it twice. **H6 has it, and E8 doesn't give it.** H6's is the start term for
`offensive_rebound` with the bands of the 14-second clock, measured from the middle band, which is
where a second chance's shift depends most: a putback within 4.7 seconds goes to the rim far more
than one reset to a set play. It covers a turnover and an assist too, which E8 has none of. E8 still
fits a league term with the teams', pulled only enough to stay finite, so that what each team on
offense and on defense adds is its own and not the league's; each team's is pulled toward nothing by
k attempts, 200 to start. The table has the league's two mixes and accuracies side by side, for the
simulator and for checking.

## The end of a period

The design has a chance cut short by the end of a period drawn from a league table at stage 2,
and stage 3 "replaces this with two-for-ones and heaves". H7 is that table, by the seconds left as
a chance began, in bands that start at 0, 2, 4, 6, 9, 13 and 18 seconds, for the first three
quarters and for the fourth quarter and overtime apart: the share that end at the horn, in a heave,
in another shot, a turnover or a trip to the line, how often heaves and other shots go in, the
points, and how long the chance took. In dev, chances that begin with under 4 seconds left end at
the horn 57% of the time and in a heave 21%. Two-for-ones are E7's (step 3.3), as a team's choice. Since
version 2 it also has how the seconds left are used up to the start of the next chance, in twentieths,
which [the loop](2026-12-22-the-flow-in-the-loop.md) draws from.

**Heaves changed in 2025-26.** From that season the NBA stopped charging a missed heave to the
shooter's field goals, and heaves nearly doubled. In dev, the share of the chances the horn would
end that ended in a heave went from 0.102 to 0.179 with under 2 seconds left, from 0.400 to 0.559
with 2 to 4, and from 0.286 to 0.428 with 4 to 6. The odds rose by 1.92, 1.90 and 1.87 times: the
change is one multiple of the odds across the bands, and not of the share. So:

- **A game of 2025-26 or later** reads the share of heaves among the chances the horn would end
  from 2025-26 on, pulled toward the earlier seasons' share with its odds times `heave_change`
  (1.9) by k chances (200). Early in 2025-26 the new season's few chances move it little.
- **A game before 2025-26** reads the seasons before alone, so a backtest of 2023-24 never sees the
  new rule. Once the window holds no season before the change (2026-27 on), a game reads its own
  share with nothing to pull it: the clean fallback.
- **Everything else is pooled over both rules**: how often the horn and a heave together end a
  chance, the other endings, the makes and the seconds. The rule moved who throws, not how often the
  clock runs out.

`after_heave_change` says which rule a game is under, so the simulator and a backtest can tell.

**A fouled heave is a heave.** The five endings are counted apart: a chance that ended in a heave is
in no other, a turnover or a trip to the line included, so their shares add up to 1. The possession
builder makes a heave a shot, so in dev none ends otherwise; the count holds if a feed ever has one.

## A first look on dev

Built for the first game of 20 November 2026, as of Monday the 16th, after the review:

- H6's league seconds by start: 15.8 after a made shot, 10.7 after a defensive rebound, 6.9 after a
  live-ball turnover, 13.9 after a dead ball, 16.9 at the start of a period and 4.6 after an
  offensive rebound.
- Late in the 24-second clock a make is less likely (-0.12 in log odds), and so is an assist
  (-0.14), a three (-0.16) and a two at the rim (-0.46). A player's own turnovers are rarer late
  (-0.41), as a late chance mostly ends in a shot; the team's are 1 to 4% of late chances against
  under 0.4% in the middle band: the shot clock violations.
- Transition, now beside the shifts: +1.08 in log odds for a two at the rim, +0.38 for a make at
  the rim and +0.25 for a turnover. With it out of the early band, the early band's shifts fell: a
  two at the rim +0.41 (from +0.60), a turnover +0.38 (from +0.53), a make -0.05 (from +0.05).
- After an offensive rebound, a two at the rim is +1.53 for a putback in the early band of the
  14-second clock, +0.13 in the middle and -0.46 late; a three -0.54 early. E8's single league
  shift had been +0.92 for the rim and -0.31 for a three, close to the average over those bands.
- At the ends of periods, chances that begin with under 2 seconds left end at the horn 73% of the
  time and in a heave 17%.

## What to run

Each of the three needs the possession simulator's stage 3 loop before it can be scored on games.
Before then, each can be held against the draws on 2024-25:

- H6: the seconds of each first chance by start, with the two teams' pace pooled (E1) and by start,
  by absolute error; the shifts by log loss on the turnover, the zone, the make and the assist
  against the player's own rates.
- E8: log loss on the zone and the make of shots after an offensive rebound, with and without the
  shifts.
- H7: the simulator's share of periods that end at the horn and in a heave, against real ones, by
  season.

## Version 2 of H7

On 2026-12-22, for the [late game in the loop](2026-12-22-the-penalty-and-the-late-game.md), the end of a
period got a second reading of the fourth quarter and overtime: the same bands of the seconds left by
seven bands of the margin of the team with the ball (behind by 9 or more, 4 to 8 and 1 to 3, tied, and ahead
by 1 to 3, 4 to 6 and 7 or more, 20 at most either way). A chance fouled on purpose is left out, being the
late game's (E7), and each cell is pulled toward every margin's by 10 chances. The rows of version 1 are
unchanged, and are what the loop reads with the late game off.
