# The kind of game

Decided 2026-12-13, for step 2.1e of the minutes and rotation model: rotation depth (B11), coach
tenure (E9), season phase (G6) and game type (G7). The design's score for the step is the minutes
error in the playoffs, late in the season and after coaching changes.

The code is `swish.features.depth`, `swish.features.game_type`, `swish.features.coaches`,
`swish.models.depth`, the coach's discount in `swish.models.rotation`, and the backtests
`swish backtest depth` and `swish backtest coaches`.

## What stage 1's minutes miss

Stage 2 fits each template to the minutes stage 1 gives a player tonight, so stage 2's minutes are
stage 1's. Stage 1's minutes are each player's recent nights, mostly of the regular season, and
know nothing of the kind of game. Stage 1's minutes if a player plays, set against those who
played, by the player's place in his team's projected minutes (projected less played, in minutes):

| stretch                      | average miss | top three | fourth, fifth | sixth to eighth | ninth, tenth |
| ---------------------------- | ------------ | --------- | ------------- | --------------- | ------------ |
| 2024-25, 5 Jan to 9 Feb      | 4.43         | +0.97     | +0.19         | -0.01           | +0.33        |
| last three weeks, 2022-23    | 5.22         | +1.40     | -0.06         | -0.43           | -0.81        |
| last three weeks, 2023-24    | 5.01         | +1.14     | -0.10         | +0.03           | +0.56        |
| last three weeks, 2024-25    | 5.06         | +1.47     | -0.12         | -0.36           | +0.21        |
| playoffs, 2022-23            | 5.21         | -1.84     | -0.40         | +0.57           | +2.92        |
| playoffs, 2023-24            | 4.90         | -1.45     | -1.38         | +1.49           | +2.78        |
| playoffs, 2024-25            | 5.04         | -0.94     | -0.75         | +1.19           | +2.16        |

In the playoffs the top three play one to two minutes more than projected and the ninth and tenth
men two to three less. The real top eight had 93 to 95 percent of the minutes, against 90 to 92
in stage 1's. By the team's game of the postseason, over the three seasons:

| team's postseason game | games | average miss | top three | ninth on |
| ---------------------- | ----- | ------------ | --------- | -------- |
| first and second       | 48    | 5.28         | -2.06     | +3.49    |
| third and fourth       | 48    | 5.15         | -2.19     | +2.53    |
| fifth to seventh       | 60    | 5.07         | -1.98     | +1.71    |
| eighth to twelfth      | 69    | 4.79         | -0.37     | +0.80    |
| thirteenth on          | 52    | 4.61         | +0.28     | +1.05    |

The gap closes as the postseason's games come into the players' recent nights (B1's half-life is
8 games).

Late in the season the miss is larger, but mostly for the teams with nothing left to play for. On
the last three weeks of the three seasons, by G6's flags (below):

| team                               | team-games | average miss | top three |
| ---------------------------------- | ---------- | ------------ | --------- |
| seed settled                       | 93         | 6.72         | +4.94     |
| out of contention                  | 215        | 5.59         | +2.31     |
| more than 0.5 behind the tenth     | 46         | 5.21         | +2.43     |
| the rest                           | 578        | 4.65         | +0.29     |

## What was built

- **G7, game type:** whether the game is a playoff, play-in or NBA Cup game, and for each team its
  games of this season's postseason before tonight and, in the playoffs, its wins and losses in
  the series.
- **G6, season phase:** for each team the days since its season opened and, in a regular season
  game, its games left, whether it is out (ten teams of its conference already have more wins
  than it can reach), whether its seed is settled (no team of its conference can pass it or be
  passed by it), and the wins it is behind the tenth seed for each game left. All from the results
  known before tonight, by wins and losses alone, with tiebreaks ignored. A team is flagged out or
  settled in 4.3 percent of its days of 2021-22 to 2024-25.
- **B11, rotation depth:** each team's top eight's share of its minutes in its regular season
  games, a game by its age with a half-life of 20, and apart from them in its postseason games.
  With them are the two numbers the model tightens a team's minutes by.
- **The model (`swish.models.depth`):** tonight's minutes are stage 1's, each raised to a power
  and scaled back to the team's expected total. In the postseason the power is 1.4 in a team's
  first game and what it adds halves with every 5 of its postseason games: 1.2 in its sixth, 1.1
  in its eleventh. In a regular season game of a team out, settled or 0.3 wins or more behind the
  tenth seed for each game left, it is 0.85. Elsewhere it is 1. A power keeps the players' order,
  and moves a team whose projected minutes are already concentrated less than one whose aren't,
  which is what the playoffs show: a team's gap between its real and projected top-eight share
  in its first four playoff games correlated -0.76 with its projected share.

Two new views of the reader serve them: `known_teams`, each team's conference, and
`known_coaches`, the hand-kept list of who coached each team when, with each spell that had
begun by the cutoff's date and its end only where that day had passed. The leak check has a rule
for `ref.coach_spells` and lists `ref.teams` as timeless.

## How the numbers were chosen

The postseason's two numbers were fitted on the playoffs and play-in of 2022-23 and 2023-24 and
held out on 2024-25, by the average miss over the players who played, with the power scaled over
them. The best on the two fitted seasons ran from 1.35 to 1.45 with a half-life of 4 to 8 games,
and 1.4 and 5 scored 4.807 against 5.056 on them and 4.901 against 5.039 on 2024-25. Fitted on
2023-24 and 2024-25 the best was 1.4 to 1.45 with a half-life of 3 or 4, and 1.4 and 5 held out on
2022-23 scored 4.979 against 5.212. One power for every playoff game, without the half-life, did
less well: 1.2 at best, 4.986 on 2024-25.

The easing was chosen on the last three weeks of 2022-23, 2023-24 and 2024-25, each held out in
turn: fitted on the other two, each flag's best power was 0.8 to 0.9 for a team out or behind and
0.6 to 0.8 for one settled. One power of 0.85 for all three did better than none in every season,
held out or not.

Elimination games, which the design expects to lengthen starters' minutes further, show no more
tightening than the rest: after the power, the top three ran 0.31 minutes high in the 71
elimination games of the three postseasons and 0.78 high in the others. The series state is in
G7 and nothing reads it.

## On 2022-23 to 2024-25

`swish backtest depth`, from the last three weeks of each regular season to the end of its
playoffs, the average miss in minutes for each player who played:

| season  | postseason, stage 1 | moved | better in | nothing to play for, stage 1 | moved | better in |
| ------- | ------------------- | ----- | --------- | ---------------------------- | ----- | --------- |
| 2022-23 | 5.212               | 4.927 | 100.0%    | 6.155                        | 5.984 | 98.4%     |
| 2023-24 | 4.897               | 4.589 | 100.0%    | 5.749                        | 5.740 | 55.5%     |
| 2024-25 | 5.039               | 4.846 | 99.8%     | 5.618                        | 5.499 | 100.0%    |

(2024-25's postseason numbers were held out of the fit.) In the postseason the top three now run
0.4 to 1.2 minutes high where they ran 0.9 to 1.8 low, and the ninth man on 0.0 to 1.0 high where
he ran 1.3 to 2.5. The ninth man's remaining miss is partly who plays: the walk scores the players
who played, and fewer do in the playoffs (10.25 a team against 10.7), which the chance of entering
doesn't yet know. B11, G6 and G7 are kept.

Stage 2's minutes now differ from stage 1's in these games by design, so the stage match of
`swish backtest simulator` reads apart there.

## Coach tenure is dropped

The design discounts the games under the previous coach after a change, takes their rotations out
of the template library, and has the discount tuned in backtests. The template library is each
team's own rotations, so a new coach starts from his predecessor's. `swish backtest coaches`
scores the templates of the first 20 games of each coaching change, 29 from 2021-22 to 2024-25
(mid-season and in the offseason), with the previous coach's rotations at full weight and at
discounts, by log loss on who was on the floor at each step. A first probe, by the average of each
team-game's loss:

| new coach's games   | full weight | at 0.2 | at 0.05 | taken out |
| ------------------- | ----------- | ------ | ------- | --------- |
| his first           | 0.555       | 0.555  | 0.555   | 1.311     |
| his second and third | 0.489      | 0.580  | 0.692   | 0.854     |
| fourth to sixth     | 0.510       | 0.547  | 0.577   | 0.596     |
| seventh to tenth    | 0.497       | 0.510  | 0.518   | 0.527     |
| eleventh to fifteenth | 0.494     | 0.504  | 0.508   | 0.513     |
| sixteenth to twentieth | 0.478    | 0.482  | 0.484   | 0.484     |
| all 552             | 0.496       | 0.517  | 0.537   | 0.599     |

`swish backtest coaches --games 20 --discounts 0.2,0.05` gives the same, by each projected
player-step's log loss with the dates resampled: at 0.2 the loss is +0.0215 against full weight
(+0.0175 to +0.0257 in 90% of resamples, better in none), +0.0000 in his first game, +0.0667 in his
second to fifth and +0.0100 after; at 0.05 it is +0.0419, and +0.1411 in his second to fifth.

Taken out, a new coach's first game has no rotation of his own and plays the stock rotation, and
his next few are drawn from one or two. In his first game, where every rotation is the previous
coach's, a discount changes nothing, and it is worse in every stretch after: the players and their
roles carry over the change, and the new coach's own games are too few to stand alone. E9
is built and dropped, with `previous_coach` at 0.2, so that it can be scored again; the closing
fives (B8) and the substitution pairs (B13) were left alone for the same reason.

## Not done

- The playoffs' slower pace, which the design names beside the tighter rotation (G7).
- A lower chance of entering for the deep bench in the postseason.
- A team's own playoff depth: the league's power, with the gap that closes as the postseason goes
  on, stands in for it. B11's two shares are there to try it.
