# The reconciliation

Decided 2026-12-13, for step 2.7 of the possession model and the simulator's step S5. The design is
in the Possession model tab, under "Keeping totals in line", and in the Simulator tab as step 3 of a
run, "Reconcile": "simulate rotations only, work out the scoring rate and pace the possession model
implies, blend them with the team anchors, and set one shift and one scale for each team". S5
passes when "simulated scoring and pace land on the blend target", and step 2.7 is scored on
"margin and total error against stage 1 and the closing line".

The code is `swish.simulator.reconcile`, the run's step in `swish.simulator.run`, the two levers in
`swish.simulator.loop`, and the report of `swish backtest simulator`.

## Why it was needed

The fourth run of the simulator on a tenth of 2024-25 ([the game state](2026-12-13-the-game-state.md))
left three gaps that no layer of stage 2 closes: the simulated average margin missed what happened
by 11.6 points where stage 1 misses by 10.5, it had no home edge (-0.5 against stage 1's +1.1), and
the teams' averages were pressed toward each other, varying about 5 points from game to game where
real matchups vary about 10.

## First, where the pressed averages come from

The handoff asked first whether the teams' averages are pressed together because the players'
rates are shrunk too hard, since the reconciliation would hide that. Every game of 2024-25 was
played 200 times at stage 2 with the reconciliation off, and every third game of 2023-24 the same,
and each team's simulated points for each 100 possessions were set beside the anchors' and what
happened. A team's offense and defense were fitted on each, the rating of a team in a game being
the league's, its offense, the other team's defense and the home edge:

| 2024-25, 1,230 games                   | simulated | anchors | real  |
| -------------------------------------- | --------- | ------- | ----- |
| spread of the teams' offense, per 100   | 2.09      | 2.73    | 3.67  |
| spread of the teams' defense, per 100   | 1.15      | 2.25    | 2.95  |
| home edge, per 100                      | -0.09     | +2.13   | +1.60 |
| spread of the average margin, points    | 4.78      | 7.68    |       |

(The real spreads have each game's luck in them, so they are wider than the truth.) 2023-24 says
the same: offense 2.13 against the anchors' 2.80, defense 1.19 against 2.40, home edge +0.11
against +2.15.

- **The offense is a little pressed.** The simulated teams' offense follows the anchors closely, a
  correlation of 0.92, at 0.70 of their spread.
- **The defense is pressed most.** It follows the anchors less (a correlation of 0.80) at 0.41 of
  their spread. A defense moves a chance only through the defenders' effects (D1 to D7) and the
  team effects on rebounds, the shot's zone and fouls (E3 to E5): nothing but the rim's accuracy
  allowed (D2) moves how often an opponent's shot goes in.
- **There is no home court at all.** No rate of stage 2 knows which team is at home, so the
  simulated home edge is nil where the anchors have 2.1 points for each 100 possessions and the
  games had 1.6. That alone is about 2 points of the average margin, and it is most of why the
  simulated average margin missed by more than stage 1's.

**Not the shrinkage.** To say whether the players' rates are pulled too hard toward their priors,
every ninth game of 2024-25 (137 games) was played 200 times again with every shrinkage constant
of the offense's rates cut to a quarter (C1, C2, C3, C5, C7, C8 and C10: `k`, `prior_k` and the
zones' `_k`), and again with the defense's cut to a quarter (D1 to D7), each beside the same games
as they are:

| 137 games of 2024-25                      | as they are | offense's k / 4 | defense's k / 4 | anchors |
| ----------------------------------------- | ----------- | --------------- | --------------- | ------- |
| spread of the teams' offense, per 100     | 2.03        | 2.42            | 1.97            | 2.76    |
| spread of the teams' defense, per 100     | 1.22        | 1.11            | 1.35            | 2.18    |
| spread of the average margin              | 4.33        | 4.74            | 4.52            | 6.75    |
| margin, root mean squared miss            | 15.01       | 15.08           | 15.06           | 14.41   |
| total, root mean squared miss             | 17.97       | 18.24           | 17.80           | 17.45   |

Shrinking the offense's rates a quarter as hard spreads the teams' offense toward the anchors', but
the extra spread is noise: neither the margin nor the total is forecast better. Shrinking the
defense's a quarter as hard barely spreads the defense at all, so its press doesn't come from its
priors but from what a defense can move in the possession model. The reconciliation hides no
over-shrunk rates; what it makes up for is a defense and a home court the possession model doesn't
have. A home edge on the makes, and a team's defense on how often a jumper goes in, are the
candidates for it. The constants were left as they are.

## What a run does

1. **The pilot.** After the run is prepared, its first block is played short, `reconcile_sims`
   games (1,000), with everything as the run will have it: the rosters, the templates, the game's
   events, the game state, and the team's night and the game's pace once they are sized. Its
   bottom-up figures are each team's points over its possessions, summed over the pilot's games,
   and the possessions a team has on average.
2. **The top-down figures** are stage 1's: the team ratings and pace (I1, I2) moved for who is
   expected to play (I4), the home edge (G4) and what each team comes in with (step 1.6), as
   `swish.models.team_scores` gives them, in points for each 100 possessions and possessions.
3. **The target** is the bottom-up figure moved toward the top-down one by `rate_weight` for the
   two teams' scoring rates and `pace_weight` for the pace.
4. **The levers.** Each team's attempts have one number added to their log odds of going in, its
   rate's gap over `reconcile_points_per_log_odds`, and every chance's length is multiplied by one
   scale, the pilot's possessions with what the makes add to them over the target's. Both are the
   same in every game of the run, and a player's share of his team's outcomes is left alone.
5. **The check.** The run record keeps, under `reconciliation`, both forecasts, the weights, the
   target, the levers, the pilot's size and where the whole run landed, and flags a run whose
   scoring rates landed more than half a point for each 100 possessions from the target, as the
   design has it.

A run can switch it off as the layer `reconciliation`. A run with every player at the league's
rates isn't reconciled, nor is a replay of a real rotation, whose purpose is the error of play on
the floor alone, nor a context without the anchors.

## What the design left open, and what was chosen

- **A pilot of the run's own games, not the lineup tables.** The design works the bottom-up figure
  out "from the lineup tables, which give the exact expected points per chance and chance length for
  any two units", weighted by how long each pair shares the floor in 1,000 simulated rotations, so
  that it carries no noise. The loop has no such table: each chance's chances are worked out as it
  is drawn, from both fives, the shooter, the game state and the team effects, and the expected
  points of a chance would be a second copy of the possession model to keep in step with the
  first. A pilot is the possession model itself. Its noise is small where it matters: 1,000 games
  put a team's rating within about 0.35 points for each 100 possessions, and only the weight's
  share of it reaches the run. The pilot is the run's first block played short, from the same
  seed, so a run is still the same whatever its size, and the templates it edits are kept for the
  run.
- **What the make moves.** The design's "one shift to make probabilities" is a number on the log
  odds of every attempt, fouled or not, beside the game state's. Moving every make by 1 adds 0.44
  points a possession, measured on six games of 2025-01-15 played 1,500 times again with every make
  moved by 0.2 on the same random numbers (0.42 to 0.47), less than the 0.51 the game state's
  conversion gives, since a make leaves no offensive rebound behind it. The same games found that
  it adds about 5 possessions a team for each 1 on both teams' makes (3.6 to 6.8), as a make ends a
  possession sooner than a miss and a second chance, so the pace's scale allows for it.
- **One pace for the game.** The design sets "one scale on chance length for each team". The
  anchors give the game one pace, so the scale is the same for both teams.
- **The weights are fitted on the season before.** The design fits the weight "by walk-forward
  regression of actual results on both forecasts, separately for scoring rate and pace": what
  happened less the bottom-up figure, regressed on the top-down less the bottom-up, with no
  constant. The settings hold one weight for each, fitted on 2023-24 and scored on 2024-25, which
  is walking forward a season at a time. `swish backtest simulator` prints the weights its own games
  ask for, with the middle 90 percent over resamples of the dates, so a season's run says whether
  they still hold.
- **A backtest's pilot is smaller.** A backtest plays each game 100 times, and a pilot of 1,000
  would be ten times the run. `--pilot` sets it, 200 by default: the target is then about 0.4 points
  for each 100 possessions from the run's own, which is small beside a game's miss of about 12.

## The weights

Each game's bottom-up figures here are its 200 simulated games with the reconciliation off, and the
top-down ones the anchors, set against what happened. The weight a season asks for is what happened
less the bottom-up figure regressed on the top-down less the bottom-up, the two teams' rates
together, with the middle 90 percent over 1,000 resamples of the dates:

| season, games       | scoring rate         | pace                 |
| ------------------- | -------------------- | -------------------- |
| 2023-24, 410        | 0.72 (0.50 to 0.92)  | 0.80 (0.57 to 1.05)  |
| 2024-25, 1,230      | 0.76 (0.66 to 0.85)  | 0.80 (0.67 to 0.93)  |

The settings hold 2023-24's, rounded: `rate_weight = 0.7` and `pace_weight = 0.8`. 2024-25 asks for
the same, so they hold a season on.

On every game of 2024-25, the blend with 2023-24's weights against the bottom-up figures alone and
the anchors alone:

|                                   | bottom-up | blend  | anchors |
| --------------------------------- | --------- | ------ | ------- |
| margin, root mean squared miss    | 14.55     | 13.90  | 13.89   |
| margin, mean absolute miss        | 11.45     | 10.81  | 10.79   |
| margin, average miss              | +1.71     | +0.16  | -0.51   |
| total, root mean squared miss     | 18.38     | 18.03  | 18.09   |
| total, mean absolute miss         | 14.62     | 14.42  | 14.50   |
| spread of the average margin      | 4.78      | 6.63   | 7.68    |

**The finding.** The weights are near 1, which the design reads as "the model is only sharing out
the anchors among players". For the margin it is: the blend is as good as the anchors and no
better, and the bottom-up figure adds nothing to them. For the total the possession model adds a
little, 0.06 points of the root mean squared miss. What the bottom-up figures lack are the defense,
the home edge and a third of the offense's spread, above. Until stage 2's rates carry those, its
scores are stage 1's anchors shared out among the players, with stage 2 saying who scores them.

## The season check on a tenth of 2024-25

`swish backtest simulator --every 10 --pilot 100` over 2024-25, run in three stretches of dates
(22 October to 21 December, 22 December to 20 February, 21 February to 13 April: 124 games), each
game played 100 times with the reconciliation and again without it ("No reconcile"). Pooled over
the three, weighted by their games:

|                                              | reconciled | no reconcile | stage 1 |
| -------------------------------------------- | ---------- | ------------ | ------- |
| margin, root mean squared miss               | 14.79      | 15.35        |         |
| margin, mean absolute miss of the average    | 11.78      |              | 11.60   |
| total, root mean squared miss                | 17.68      | 18.32        |         |
| total, mean absolute miss of the average     | 14.31      |              | 14.61   |
| average margin (real +1.31)                  | +1.02      |              | +2.15   |
| margin inside the middle 50 and 80 percent   | 45% / 75%  | 40% / 74%    |         |
| total inside the middle 50 and 80 percent    | 47% / 84%  | 49% / 81%    |         |

Its own table of the forecasts, pooled the same way (root mean squared miss):

|                 | bottom-up | top-down | target | landed |
| --------------- | --------- | -------- | ------ | ------ |
| margin          | 15.26     | 14.65    | 14.65  | 14.74  |
| total           | 18.31     | 17.82    | 17.79  | 17.68  |

- **It passes S5.** The runs land on their targets: the scoring rates by +0.04, +0.19 and -0.02
  points for each 100 possessions on average in the three stretches, the possessions by -0.15,
  -0.12 and -0.11. Game by game they land about 1.2 points for each 100 possessions either way, which
  is the noise of a pilot of 100 and a run of 100: a live run's pilot of 1,000 and run of 10,000
  land within the design's half a point.
- **Step 2.7 is no worse than stage 1.** The reconciled average margin misses by 11.78 where stage
  1's misses by 11.60 (11.6 and 10.5 on the fourth run's tenth, before S5, a different set of
  games), and the total by 14.31 against stage 1's 14.61. The simulated games now have a home
  edge, +1.0 against +1.3 real.
- **The ranges.** The margin's ranges are narrow (45 and 75 percent) and the total's about right at
  the middle 80 and narrow at the middle 50. That is 2.6b's, below, and in
  [the team's night and the game's pace](2026-12-13-the-teams-night-and-the-games-pace.md).
- The weights each stretch asks for (1.17, 0.57 and 0.87 on the rates, 0.94, 1.13 and 1.46 on the
  pace) are each a few dozen games and wide; the probes above are what the weights stand on.

## To run

On the MacBook, from `~/projects/NBA_SIM/swish_sim`:

```
uv run swish db copy
uv run swish backtest simulator --from 2023-10-24 --to 2024-04-14 --every 3 --no-events
uv run swish backtest simulator --from 2024-10-22 --to 2025-04-13 --every 10
```

The first prints the weights 2023-24 asks for. The second scores the reconciliation on a tenth of
2024-25 beside the same games with it switched off ("No reconcile").
