# The flow of a possession

Decided 2026-12-15, while building step 3.1: how a possession's start, the time its chance has run
and the end of a period move what happens in it. These are the choices the design left open. The
code is in `swish.features.flow`, with its statements in `swish.features.queries`.

**Nothing here has been run on real seasons yet.** Every feature is a candidate and every k is a
starting value. What to run is at the end.

## What is built

| Feature | What it gives | For |
| --- | --- | --- |
| H6 Start type and clock | For each start (made shot, defensive rebound, live-ball turnover, dead ball, period start, offensive rebound): `league_seconds_<start>`, and each team's `offense_seconds_<start>` and `defense_seconds_<start>`; for the two starts with the ball won in play, the same of the share in transition. The table `StartShifts`: what the start and the band of the shot clock do to the log odds of a turnover, a three, a two at the rim, a make and an assisted make, and the league's team turnovers by start and band | How long a chance takes, whether it is in transition, and what it ends in |
| E8 Second-chance shots | `league_<outcome>_shift`, and each team's on offense and on defense, for a three, a two at the rim and a make after an offensive rebound. The table `SecondChances`: the league's shot mix and accuracy by zone on first and second chances | The shot after an offensive rebound |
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
- **A chance after an offensive rebound is counted from the rebound**, with its own start, so the
  simulator draws a putback's length apart. A chance the horn ended and a heave are left out, as in
  E1. In dev on 2024-25, first chances took 15.8 seconds after a make, 9.4 after a defensive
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
player's own rate of the season, in the half court or in transition for the shot mix and by zone
for makes and assists, pulled toward the league's by 20 trials. The full stage 2 draw, with the
five on the floor and the defenders, isn't laid out for every chance of two seasons; the player's
own rate takes the biggest part of it, who shoots late in the clock, out of the shift. If the
backtest shows the shifts carry lineup effects, the offsets can move to the stage 2 draw.

The turnovers no player is charged with, the shot clock violations among them, are their own
table: about 2,100 a season in dev. The simulator can draw them for the team without picking a
player.

## Second chances

A shot after an offensive rebound comes against a scrambled defense and close to the rim. E8 fits,
for a three, a two at the rim and a make on an attempt that drew no foul, what the league adds
beyond the shooter's own half-court rate, or his zone's accuracy for a make, and what the team
with the ball and the team defending add beyond that. The league's term is pulled only enough to
stay finite. Each team's is pulled toward nothing by k attempts, 200 to start. The table has the
league's two mixes and accuracies side by side, for the simulator and for checking.

## The end of a period

The design has a chance cut short by the end of a period drawn from a league table at stage 2,
and stage 3 "replaces this with two-for-ones and heaves". H7 is that table, by the seconds left as
a chance began, in bands that start at 0, 2, 4, 6, 9, 13 and 18 seconds, for the first three
quarters and for the fourth quarter and overtime apart: the share that end at the horn, in a heave,
in another shot, a turnover or a trip to the line, how often heaves and other shots go in, the
points, and how long the chance took. In dev, chances that begin with under 4 seconds left end at
the horn 57% of the time and in a heave 21%. Two-for-ones are E7's (step 3.3), as a team's choice.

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

## A first look on dev

Built for the first game of 20 November 2026, as of Monday the 16th:

- H6's league seconds by start: 15.8 after a made shot, 10.7 after a defensive rebound, 6.9 after a
  live-ball turnover, 13.8 after a dead ball, 16.9 at the start of a period and 4.6 after an
  offensive rebound.
- Late in the 24-second clock a make is less likely (-0.12 in log odds), and so is an assist
  (-0.13), a three (-0.16) and a two at the rim (-0.46). A player's own turnovers are rarer late
  (-0.42), as a late chance mostly ends in a shot; the team's are 1 to 4% of late chances against
  under 0.4% in the middle band: the shot clock violations.
- After an offensive rebound, a two at the rim is likelier (+0.92) and a three less (-0.31).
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
