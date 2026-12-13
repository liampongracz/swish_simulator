# The shot profile allowed

Decided 2026-12-12, while building the last part of step 2.3b: the shot profile a defense allows
beyond what its players explain (E4). These are the choices the design left open. The code is in
`swish.features.tendencies`, `swish.models.shot_profile` and `swish.backtest.shot_profile`. It
follows [crashing the glass](2026-12-11-crashing-the-glass.md) and [the team foul
tendency](2026-12-11-the-team-foul-tendency.md), which are fitted the same way, and sits on top of
[the defenders' effects](2026-12-11-the-defenders-effects.md).

**On 2024-25 it passed on the twos at the rim, and E4 is kept.** k and the weight are still starting
values. The numbers are at the end.

## What is built

| Feature | What it gives each of the game's two teams | Read by |
| --- | --- | --- |
| E4 Shot profile allowed | `threes_beyond`: what the team's defense adds to the log odds that an attempt against it is a three. `rim_beyond`: what it adds to the log odds that a two against it is at the rim | The shot zone |

It enters at stage 2 with the league's number for each, and a `weight`, which is how much of a
team's effect the zone draw uses.

The design has E4 as the opponents' rim and three frequency a defense allows beyond what its
players explain, with a half-life of 30 games. The possession model draws a three or a two first
and then, for a two, the rim or not, so E4 is two numbers, one for each step, as the defenders'
effects are (D5, D1).

## What the players explain

The zone draw already knows who shot and who was defending. An attempt's zone is the shooter's own
mix, with the log odds of a three moved by the five defenders' three-point deterrence (D5) and the
log odds that a two is at the rim moved by their rim deterrence (D1). E4 measures what that leaves
over for a defense: a team that runs shooters off the line by scheme, or packs the paint, beyond
who its defenders are.

- **What the players give each attempt is one regression for each step**, the same as D5's and
  D1's: the shooter's effect, the five defenders' and one for a chance in transition, over this
  season's attempts and last season's, these counted for half. A defender is pulled toward
  nothing by 3,000 attempts for the threes and 2,000 twos for the rim, which is the k D5 and D1
  start from, and a shooter by 10.
- **The fit is E4's own and not D5's or D1's.** A feature can't read another feature's settings,
  so E4 can't ask for their k or the weight of last season. It uses their starting values, which
  are still the registry's. Were D5's or D1's k to change, these should follow. The same attempts
  are read, with the game and the team with the ball beside them, and fitting on them gives the
  same effects as D5's and D1's own fits. The five's effects are counted in full, which is what the
  draw does while the defenders' `lineup_weight` and D1's `rest_weight` (F4) are 1, as they are.
- **What is left over in a game is the threes, or the twos at the rim, less the ones expected**,
  over the game's attempts or twos, turned into log odds at the league's rate, as E5's are.
- **One regression for each gives each defense's effect**, as pace's does (E1): a game's leftover
  is the league's, plus the defense's effect, plus one for the team with the ball, each pulled
  toward zero by k games. A game counts by its recency and by its attempts, 85 of them as one
  game, or by its twos, 50 as one. This season and last, with the offseason counted as 12 more
  games, and a half-life of 30 games, as the design has it.
- **The effect of the team with the ball is fitted and not given.** What a shooter takes is his
  own mix, which the draw reads. It is in the regression so that a defense isn't charged with the
  habits of the offenses it met. A shooter's effect in the first fit takes the average defense he
  faced, and this effect takes that back.
- **k starts at 20 games**, as E3's and E5's do. To be tuned.

As with the other team effects, a defender's own effect already has some of his team's scheme in
it, since he plays most of his minutes in it. So part of a team's tendency is in its players'
effects and only the rest is here. That is how the design words it, and it is why the feature is
judged by what it adds to the defenders' effects and not to the league's mix.

An attempt with other than five listed on defense is left out, with heaves, garbage time and the
preseason, as the defenders' effects leave them out.

## The model

`swish.models.shot_profile` reads the feature once for a context:

- **`more_threes(given, defense_team_id)`** and **`more_at_rim(given, defense_team_id)`**: what
  the defending team adds to the log odds that an attempt is a three and that a two is at the rim.
  Each is the team's number against the league's, times the weight, so an average team adds
  nothing, and so does a team the context says nothing of. No team adds more than 1 in log odds
  either way.
- **The league's own leftover is not added**, as with the other team effects.
- **It moves every attempt, in transition too.** The five on offense move only the half court,
  since a fast break is the same whoever is on the floor. A team's scheme was fitted on every
  attempt, the fast breaks with them.

The draws take it as optional arguments, and without them are what they were:

- `swish.models.laid_out.zones(laid, shooter, defenders, in_transition, beside, more_shots)` and
  `tries(laid, shooter, defenders, in_transition, beside, more_fouls, more_shots)`, one pair or a
  pair for each attempt: the threes first and the twos at the rim second.
- `swish.models.against.zones` and `tries`, with `more_threes` and `more_at_rim`, for one attempt.

Within the threes, and within the twos away from the rim, the shooter's own mix is kept, as it is
for the five defenders.

## The score

`swish backtest shot-profile` builds the rates of a chance, the five on defense (D1, D4, D5, D7)
and E4 for each game at the run's cutoff and scores each attempt twice: with the shooter's mix
moved by the five defenders alone, and with what the defending team adds.

- **Threes allowed**: whether each attempt was a three, by log loss. One row for each attempt.
- **Twos at the rim allowed**: whether each two was at the rim, by log loss. One row for each two.

A second table for each sets what was expected against what happened, by how far the defending team
was expected to move it. `swish backtest tune E4 --draw team-threes` and `--draw team-rim` score
other settings of k (`--k 10,20,40`) and of the weight (`--set weight=0,0.5,1`).

It runs in `swish backtest stage-2`, after crashing.

## What to run

From `swish_sim`, after `uv run swish db copy`:

```
uv run swish features leaks --at "2025-01-15 17:00" --stage 2
uv run swish backtest shot-profile --from 2024-10-22 --to 2025-04-13 | tee shot-profile.txt
```

The leak check should say no feature changed. Each score with the teams in should be a little
below the five defenders alone, in 95 percent of resamples, and in the second tables the defenses
expected to allow fewer threes should have allowed fewer than the players gave. The gain will be
small: most of a team's scheme is in its defenders' own effects. If one step shows a gain and the
other none, the weight is one number for both, so the next step would be a weight for each.

The walk fits two regressions of every attempt each week on top of D1's and D5's, so it takes
somewhat longer than `swish backtest team-fouls`.

## On 2024-25

`swish backtest stage-2 --only rim-protection,shot-profile`, run 2026-12-12 on 1,230 games, after a
leak check at 2025-01-15 17:00 that found no feature changed:

| Score | Rows | Five defenders alone | With the teams | Better in |
| --- | --- | --- | --- | --- |
| Threes allowed | 211,278 attempts | 0.6034 | 0.6034 (-0.0000) | 88.7% |
| Twos at the rim allowed | 122,938 twos | 0.6255 | 0.6252 (-0.0002) | 99.8% |

- **Twos at the rim passed.** Better in 99.8% of resamples, and the second table moves the right
  way in every band: where the defending team was expected to allow 0.5 to 2 points fewer at the
  rim, the five alone gave 45.9%, the team 45.0%, and 44.1% happened; where 0.5 to 2 points more,
  50.9%, 51.8% and 52.1%.
- **Threes moved the right way and too little to tell.** Better in 88.7%. The defenses expected to
  allow fewer threes allowed 44.7% against 45.2% from the five alone and 44.6% with the team, and
  those expected to allow more 48.3% against 47.9% and 48.5%. The team's number is nearer what
  happened in both, but most of a team's scheme on the line is already in its defenders' effects.
- **E4 is kept with one weight, 1, for both.** The rim earns the feature its place, and the threes
  part does no harm and points the right way, as the make through a foul did in step 2.2b. Were
  the threes to be held to 95% on their own, the next step is a weight for each, the threes' at 0.

Still to do: tune k and the weight on 2022-23 to 2024-25 (`swish backtest tune E4 --draw team-rim
--k 10,20,40`), and the share of threes and of shots at the rim per game once the simulator reads
these.
