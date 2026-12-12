# Pace and transition

Decided 2026-12-11, while building step 2.3a: how long a chance takes and how often a possession
is in transition, from the two teams' own tendencies. These are the choices the design left open.
The code is in `swish.features.tendencies`, `swish.models.tempo` and `swish.backtest.tendencies`.

**Nothing here has been run on real seasons yet.** Every k and half-life is a starting value. What
to run is at the end.

## What is built

| Feature | What it gives each of the game's two teams | Read by |
| --- | --- | --- |
| E1 Pace | `offense_seconds` and `defense_seconds`: the seconds from the start of a possession to the end of its first chance, on each side, against an average opponent | How long a chance takes |
| E2 Transition frequency | `offense_transition_share` and `defense_transition_share`: of the possessions begun with the ball won in play, the share whose first chance ended within 8 seconds | Whether a chance is in transition |

Both enter at stage 2, and each comes with the league's number for a game of tonight's kind.

Step 2.3 is in two parts. This is the first: what a team does that needs no player's rate to
measure. The second, the team effects "beyond what the players explain" (E3 crashing, E4 shot
profile allowed, E5 team fouls) and lineup pace (F8), are each fitted on top of the players'
rates, and E4 and E5 on top of the defenders' (D1, D5, D7), which step 2.4 builds. They follow it.

## Two halves of pace

Stage 1 has team pace (I2): one number for a team, its possessions in 48 minutes. A game's pace is
both teams' together, and I2 can't say which team's possessions are the short ones. The simulator
draws each chance's length for the team with the ball, so it needs the halves: how fast a team
shoots, and how fast its opponents shoot against it.

- **One regression across the league, as the team ratings (I1) are fitted.** The seconds a team's
  first chances took in a game, on average, are the league's, plus that team's effect on offense,
  plus its opponent's on defense. The effects are pulled toward zero by k games. A tally of a
  team's own games would count its opponents' habits as its own.
- **A game counts by its recency and by its first chances**, 100 of them as one game, so k is in
  games as I1's is. For transition it is 40 possessions won in play as one game.
- **This season and last, with the offseason counted as 12 more games**, a half-life of 20 games,
  and a league-wide shift for play-in and playoff games, all as I2 has them.
- **Transition is fitted the same way, on the share itself.** A team's share is the league's plus
  its offense's effect plus the opponent's defense's. Over the range teams differ in, a sum of
  shares and a sum of log-odds give nearly the same number, and the sum of shares is the one
  ridge regression the other fits already use. The value is held between 0 and 1.

## What is counted

- **The first chance of a possession**, as the design words E1. A second chance after an offensive
  rebound is a few seconds long whoever plays, and how many of those a team gets is its
  rebounding, which the rebound draw decides. Counting them would call a team that rebounds its
  misses a fast team.
- **Not a chance the horn cut, nor one that ended in a heave.** The clock chose their length.
- **Garbage time is in.** The rates of a chance leave it out, as reserves play it. A game's
  possessions are counted to its end, and a simulated game is played to its end at the same pace.
- **The preseason is out.**
- **Transition is of possessions begun with the ball won in play**, after a defensive rebound or a
  steal, as the design has it, and is the same 8 seconds that the shot mix in transition (C2) is
  counted by. The simulator knows how each possession began, so the share it needs is of these.

The reader's view of chances gained one column for this, a chance's place in its possession.

## At stage 2 it is one average

The design has E1 "by start type" at stage 3 and "as one average" at stage 2. This is the
average: every first chance, however its possession began. A team that forces many turnovers
plays faster by that average, as it should at stage 2, where the simulator plays the usual mix of
starts.

## The model

`swish.models.tempo` reads the two features once for a context and gives:

- **`first_chance_seconds(offense, defense)`**: the league's seconds, plus what the offense adds
  to them, plus what the defense does.
- **`length_scale(offense, defense)`**: the same over the league's. The simulator draws a chance's
  length from the league's own lengths, and multiplies it by this for the two teams on the floor.
  It scales second chances with the first, which is a small error in the direction of the truth:
  roughly one chance in ten is a second chance, and a fast team's putbacks are not much faster.
  No pair of teams is taken to be more than half the league's seconds faster or slower.
- **`runs(offense, defense)`**: the chance that a possession begun with the ball won in play is
  in transition, held off 0 and 1.

A team the context says nothing of is at the league's. Nothing moves these yet for the lineup
(F8), the margin or the time left.

## The score

`swish backtest tendencies` builds the two features for each game at the run's cutoff and sets the
game's own first chances against them, with each team given its own numbers and with every team
given the league's:

- **Chance length**: the seconds each team's first chances took on average over the game, by
  absolute error. One row for each team in each game.
- **Transition**: whether each possession begun with the ball won in play was in transition, by
  log loss. One row for each such possession.

A second table sets what was expected against what happened, by how far from the league's a team
was expected to be. `swish backtest tune E1 --draw length` and `tune E2 --draw transition` score
other settings the same way.

The design's test of the whole step, possessions per game and totals, needs simulated games. It
waits for the simulator to read `length_scale`.

## What to run

From `swish_sim`, after `uv run swish db copy`:

```
uv run swish features leaks --at "2025-01-15 17:00" --stage 2
uv run swish backtest tendencies --from 2024-10-22 --to 2025-04-13
```

The leak check should say no feature changed. The backtest should show the teams' numbers below
the league's on both lines. One game is a noisy measure of a team, and teams differ by a few
tenths of a second, so the gain on chance length will be small beside the error itself, and what
matters is that it is there in nearly every resample. In the second table, the teams expected to
be fastest should have been the fastest.

Still to do: tune each k and half-life on 2022-23 to 2024-25, the second part of step 2.3, and
possessions per game once the simulator reads these.
