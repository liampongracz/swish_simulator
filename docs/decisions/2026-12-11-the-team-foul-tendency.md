# The team foul tendency

Decided 2026-12-11, while building step 2.3b: a team's defensive fouls beyond what its defenders'
own rates explain (E5). These are the choices the design left open. The code is in
`swish.features.tendencies`, `swish.models.team_fouls` and `swish.backtest.team_fouls`.

**Nothing here has been run on a real season yet.** Every number is a starting value. What to run
is at the end.

## What is built

| Feature | What it gives each of the game's two teams | Read by |
| --- | --- | --- |
| E5 Team foul tendency | `shooting_fouls_beyond`: what the team's defense adds to the log odds that a try against it draws a shooting foul. `other_fouls_beyond`: what it adds to the log odds that a chance against it has a foul that isn't on a shot | The shooting foul, and the fouls not on a shot |

It enters at stage 2 with the league's number for each, and a `weight`, which is how much of a
team's effect the two draws use.

The design has E5 as "defensive fouls per possession beyond the players' own rates", for "bonus
timing and opponent free throws", with a half-life of 30 games. The possession model draws a
shooting foul for each try and the other fouls for each chance, so E5 is two numbers, one for each
draw. The shooting fouls are the opponents' free throws, and the others are what puts a team in
the penalty.

## What the defenders explain

Both draws already know who is defending. A try's chance of a shooting foul is the shooter's own
rate (C5), with its odds moved by the five defenders' rates of being charged against five of the
league's (D7). A chance's chance of a foul not on a shot is the league's, moved by the offense's
five (C6) and the defense's five (D7) the same way. E5 measures what that leaves over for a
defense: a team that presses and reaches, or one that is coached to go straight up.

- **For each five that defended in the window, the fouls its defenders' rates give are worked
  out**: the tries, or the chances, it defended times the sum of its five defenders' rates. A
  defender's rate is his own over this season and last, pulled toward the league's for one
  defender by 800 tries or chances, which is the k D7 starts from. It is a plain count over the
  window, without D7's recency and layers, so that the league's rates are read once a week.
- **What is left over in a game is the fouls the defense was charged with less the ones
  expected**, over the game's tries or chances, turned into log odds at the league's rate.
- **One regression for each kind of foul gives each defense's effect**, as pace's does (E1): a
  game's leftover is the league's, plus the defense's effect, plus one for the team with the
  ball, each pulled toward zero by k games. A game counts by its recency and by its tries, 95 of
  them as one game, or by its chances, 110 as one. This season and last, with the offseason
  counted as 12 more games, and a half-life of 30 games, as the design has it.
- **The effect of the team with the ball is fitted and not given.** Who draws fouls is in the
  players' own rates (C5, C6), which the draws read. It is in the regression so that a defense
  that has met teams who live at the line isn't charged with their fouls.
- **k starts at 20 games.** To be tuned.

Only a foul charged to one of the five defenders on the floor is counted, as D7 counts them. A
chance with other than five listed on defense is left out, with heaves, garbage time and the
preseason.

As with crashing the glass, a defender's own rate already has some of his team's habit in it, so
part of a team's tendency is in its players' rates and only the rest is here.

## The model

`swish.models.team_fouls` reads the feature once for a context:

- **`more_shooting_fouls(given, defense_team_id)`** and **`more_other_fouls(given,
  defense_team_id)`**: what the defending team adds to the log odds of each kind of foul. Each
  is the team's number against the league's, times the weight, so an average team adds nothing,
  and so does a team the context says nothing of. No team adds more than 1 in log odds either
  way.
- **The league's own leftover is not added**, as with crashing the glass.

The draws take it as an optional last argument, and without it are what they were:

- `swish.models.laid_out.fouled(laid, shooter, defenders, more_fouls)` and `tries(laid, shooter,
  defenders, in_transition, beside, more_fouls)`, one number or one for each try.
- `swish.models.against.fouled` and `fouled_on`, for one try.
- `swish.models.other_fouls.foul_chance(given, offense, defense, more_fouls)`, one number or one
  for each chance.

Who is charged among the five, and who drew it, are as they were.

## The score

`swish backtest team-fouls` builds the rates of a chance, C6, D4, D7 and E5 for each game at the
run's cutoff and scores the game twice: with the players' rates alone, and with what the defending
team adds.

- **Shooting fouls**: whether each try drew one, by log loss. One row for each try.
- **Fouls not on a shot**: how many each team drew in the game, against the chance of one summed
  over its chances with the fives on the floor. One row for each team in each game, by the loss
  of a count: what was expected, less what happened times its natural log. That is a Poisson
  count's log loss, and it is lowest where what was expected is what happens on average.
  `swish backtest other-fouls` scores the same count by absolute error, which says how far off a
  game is and is less sure to reward the right average.

A second table for each sets what was expected against what happened, by how far the defending
team was expected to move it. `swish backtest tune E5 --draw team-shooting-fouls` and `--draw
team-other-fouls` score other settings of k (`--k 10,20,40`) and of the weight (`--set
weight=0,0.5,1`).

The design's test of step 2.3, fouls and free throws per game, waits for simulated games.

## What to run

From `swish_sim`, after `uv run swish db copy`:

```
uv run swish features leaks --at "2025-01-15 17:00" --stage 2
uv run swish backtest team-fouls --from 2024-10-22 --to 2025-04-13
```

The leak check should say no feature changed. Each score with the teams in should be a little
below the players alone, in 95 percent of resamples, and in the second tables the defenses
expected to foul more should have fouled more than the players' rates gave. The gain will be
small. If one kind of foul shows none, the weight is one number for both, so the next step would
be a weight for each.

Still to do: tune k and the weight on 2022-23 to 2024-25, referees (G5), and fouls and free throws
per game once the simulator reads these.
