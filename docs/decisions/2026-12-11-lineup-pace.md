# Lineup pace

Decided 2026-12-11, while building step 2.3: what the five on offense add to how long a chance
takes, beyond their team's pace (F8). These are the choices the design left open. The code is in
`swish.features.lineup_pace`, `swish.models.lineup_pace` and `swish.backtest.lineup_pace`. It
follows [pace and transition](2026-12-11-pace-and-transition.md), which has a team's pace (E1).

**Nothing here has been run on a real season yet.** Every number is a starting value. What to run
is at the end.

## What is built

| Feature | What it gives | Read by |
| --- | --- | --- |
| F8 Lineup pace | For each player, `pace_effect`: the seconds he adds, on offense, to the first chance of a possession, beyond his team's pace. For each team, `usual_lineup_pace`: the sum of the five's effects it usually has on the floor this season | The length of a chance |

It enters at stage 2 with a `lineup_weight`.

The design has F8 as the "sum of the five players' fitted effects on chance length, from
regularized regression on possessions", a candidate for "possessions per stint when the lineup
isn't the team's usual one, such as a bench unit".

## The choices

- **One regression across the league, refitted each Monday**, on the first chances of this
  season and last. The seconds a first chance took are the league's, plus the offense's own of
  the season, plus the defense's own of the season, plus an effect of each of the five players on
  offense. A player's effect is pulled toward nothing by k first chances, 2000 to start. A team's
  is pulled by one, which is next to nothing.
- **The teams are in the fit and their effects are thrown away.** They are there so that a
  player isn't credited with his team's pace. Pace (E1) has the teams' numbers already, fitted
  its own way with recent games counting more.
- **A team's own seconds are of one season.** A team is another team the next year, and a player
  who changed teams is then read against both.
- **What the model adds is a five's sum less what its team usually has on the floor.** A team's
  pace was earned with its usual lineups, so adding a five's whole sum would count them twice.
  `usual_lineup_pace` is the mean of the fives' sums over the team's first chances of this
  season. A team in its usual lineups is moved by nothing, and a bench unit by how far its sum is
  from the starters' and its own blended.
- **Only the five on offense have effects.** The offense chooses when to shoot. What a defense
  does to a chance's length is in pace's number for the defending team, and a defender's own
  effect is left until the offense's has been scored.
- **What is counted is what pace counts**: the first chance of each possession that the clock
  didn't end, garbage time in, the preseason out, and a chance with other than five listed on
  offense left out. Both seasons count alike.
- **A player the fit didn't see has no effect**, and a team with no first chance this season has
  no usual sum, so its fives are moved by nothing.
- **A five adds or takes no more than 3 seconds**, and the whole of what the two teams and the
  five do stays within half the league's seconds, as pace's bound already has it.

## The model

`swish.models.lineup_pace`:

- **`lineup_pace_of(context, player_ids)`** lays the players' effects out by place, with each
  team's usual sum and the weight.
- **`more_seconds(given, offense_team_id, five)`** gives, for many chances at once, the seconds
  the five adds: its sum less its team's usual, times the weight.

`swish.models.tempo.first_chance_seconds` and `length_scale` take that as an optional last
argument. Without it each is what it was, and a context without F8 has a weight of 0.

`swish.features.fits.linear_wide` is new: the fit of a number to weighted rows that each have a
few of many terms, as `logistic_wide` is for a chance.

## The score

`swish backtest lineup-pace` builds E1, E2 and F8 for each game at the run's cutoff, and scores
how many seconds each first chance took by squared error, by the five on offense, with the two
teams' pace alone and with the five in. A five's first chances in a game are scored together from
their mean, which sets the two versions apart exactly as scoring each chance would. It is given
over every first chance and once more over the fives with fewer than 50 earlier chances together.
Under it are the seconds expected each way and what a first chance took, by how many seconds the
five was expected to add. `swish backtest tune F8 --draw lineup-pace` scores other settings of k
and of the weight.

## What to run

From `swish_sim`, after `uv run swish db copy`:

```
uv run swish features leaks --at "2025-01-15 17:00" --stage 2
uv run swish backtest lineup-pace --from 2024-10-22 --to 2025-04-13
```

The leak check should say no feature changed. A first chance's length varies by many seconds
from one to the next, so the squared error will be large and the gain a small part of it: what
matters is whether it is there in 95 percent of resamples, and whether the fives expected to be
faster were. If it isn't, the weight goes to 0 and F8 is not kept. The fit has about a thousand
terms and may take a few seconds each week of the walk.

Still to do: tuning k and the weight on 2022-23 to 2024-25, and a defender's effect if the
offense's helps.
