# The loop at league rates

Decided 2026-12-11, for simulator step S2: the possession loop, with real rotations replayed and
every player at the league's rates. The code is `swish.simulator` (`loop`, `rates`, `rotation`,
`league`, `queries`), and the commands are `swish simulate league` and `swish simulate speed`.

**Step S2 passes.** On the MacBook, on 2024-25:

- **Every run check passes** in all 123,000 simulated games: each of the season's 1,230 games
  replayed 100 times on its own rotation.
- **The league's pace, scoring, free throw rate and rebound rate are matched**, each within half of
  what was allowed, and so are the eight other figures printed with them.
- **10,000 games of one matchup take 5.2 seconds on one core**, against a target of a minute.

The numbers are under "On the MacBook" below. Before that the loop was held to a season it played
itself: 300 games at known rates, written into a test database as the parser writes a real one,
give those rates back when counted and match themselves when replayed. That is still the test.

## What the design asks for

- Simulator tab, step S2: "The loop, with real rotations replayed and every player at league rates.
  Passes when every check passes, league pace, scoring, free throw and rebound rates are matched,
  and the speed target is measured on the MacBook."
- "One simulated game": half-minute steps, the ten players fixed within a step, and chances played
  one after another, each credited to the players on the floor when it ends.
- "Speed": all the simulations of a block advance together as arrays, and 10,000 games of one
  matchup take under a minute on one core.
- Possession model tab, "The draws": the ten draws of a chance, in order.

## What was built

- **The loop.** A block's games are all at the same step at the same moment. A step sets the ten
  players and gives each the half minute, and then every game plays chances until its next one ends
  past the step. A chance's length is drawn when it starts, and what happened in it when it ends.
  One chance uses 25 random numbers, drawn whether or not they are needed, so a change to one draw
  leaves the others as they were.
- **Rates with a place for every player.** `LeagueRates` is what the league does in one chance, as
  plain numbers. `Rates` is the same as arrays by team and place, which at this step hold the
  league's number in every place. Step S4 fills a player's place with his own, and the loop doesn't
  change.
- **Rotations.** A `Plan` is five places a team at each of the 96 steps, and ten more for each
  overtime. `replayed` makes one from a real game's stints: a step is given the ten who were on the
  floor for most of it, which moves each substitution to the nearest half minute.
- **The league's rates are counted.** `count_rates` reads a season's chances and box scores, and
  every rate is one count over another. Nothing is fitted.
- **The check.** `compare` replays each game at those rates and sets twelve figures of the
  simulated league against the real one. Four decide the step: possessions a team for each 48
  minutes within 0.5, points for each 100 possessions within 0.5, free throws tried for each field
  goal tried within 0.005, and the offense's share of rebounds within 0.005. The half point of
  scoring is the design's own flag for a run. The others are held as near for their size, and can
  be argued with once the real numbers are in.

## Choices that depart from the design, or that it leaves open

- **The chance the horn cuts counts for nothing, and the lengths are scaled to fit.** The parser
  writes the chance a period ends with as `period_end`, with no shot in it, so the loop does the
  same: the chance still running at the horn is dropped. The league's own lengths laid end to end
  then give a period fewer chances than the league's periods hold, because the chance the horn
  cuts is longer on average than the stretch a real period ends with. So every length is multiplied
  by one number, worked out once from the lengths, with which twelve minutes hold the league's
  count. It is the same kind of number as the scale reconciliation sets for each team at step S5.
  The check prints it. On 2024-25 it is 1.088, which is more than the horn alone accounts for:
  a chance averages 11.72 seconds and a quarter holds 56.14, which is 658 of its 720 seconds. The
  parser ends a chance at the shot and starts the next at the rebound, so the time a missed shot
  is in the air and loose belongs to no chance. How much of the 62 seconds that is hasn't been
  measured. The scale puts it back, spread over every chance.
- **`leftover`.** In the league's share of periods a chance is left unfinished at the horn. In the
  rest the period ended on a play, and the possession that play would have started is taken back.
  On 2024-25 a chance is left unfinished in 82 periods of a hundred. Without this the other 18
  would each have a possession too many.
- **A replay charges nobody a sixth foul.** At the league's rates every player fouls as often as
  the next, so a starter playing 36 minutes draws six fouls far more often than real starters do:
  on a made-up rotation, half the simulated games had somebody foul out. A sixth foul would take a
  player off the floor whom the real game kept on it, and the replay would no longer be the real
  rotation. In a replay a player with five fouls is charged no more, and the foul goes to a
  teammate. Outside a replay the sixth foul is his last: from the next step the teammate off the
  floor who has played the most takes his place, and a team with nobody left plays on short-handed.
- **A fouled-out player finishes his step.** The ten are fixed within a half minute, so he is
  replaced at the next step, and his seconds when he fouled out are a whole number of steps.
- **Fouls by the offense are what the box scores leave.** The chances record the defense's fouls.
  The offense's are the box scores' personal fouls less those, and are all charged as a player's
  own foul on a dead-ball turnover. A loose-ball foul by the offense is charged the same way.
- **Technical free throws are what the box scores leave** too: their free throws less the chances'.
  One is drawn for either team with even odds, and any of its five shoots it.
- **A trip to the line with no shot is drawn at the league's average rate.** The penalty itself,
  which depends on the team's fouls in the quarter, is stage 3's.
- **A missed last free throw goes dead as often as the ones known to have missed.** The chances
  don't say which free throw of a trip missed. The fouled shots whose free throws all missed are
  the only trips whose last one is known to have, so the dead balls are counted on those.
- **Nothing depends on the score or the clock.** No fouling when behind, no two-for-one, no
  holding for the last shot. Those are stage 3's.
- **Start types are worked out only for traced games.** Nothing in stage 2 draws from how a chance
  started, so the loop doesn't carry it unless a trace asks.
- **Overtime past a plan's end** is played by the fives of the plan's last step. A block still tied
  after 20 overtimes is stopped with an error, since only rates under which nobody scores do that.

## What it shows about the league's rates alone

Nothing in step S2 is asked to match these, and steps S3 and S4 are there to change them.

- **The simulated margin is spread 16.8 points and the real one 15.9. The simulated total is spread
  20.2 and the real one 19.8.** The real figures are of the season's scores as they stand, with
  good teams and bad ones and fast ones and slow ones in them. The simulated games have none of
  that, since every player is the league's, and are wider all the same. Two teams playing
  possessions that know nothing of each other or of the score is a wide game. Garbage time, the
  pace of a night and each team's own night are what change that.
- **About 2.5 percent of games go to overtime** on the made-up matchup, against about 6 in the
  league. Nobody plays for the tie at the end of regulation here.
- **Substitutions on the half minute cost little.** A player's replayed time on the floor is 14.5
  seconds from his real time, on average.

## On the MacBook

Run by Liam on 2026-12-10 from `~/projects/NBA_SIM/swish_sim`, on this step's branch and the dev
database.

`uv run swish simulate league --season 2024-25`:

```
The league's rates, counted from the 1,230 regular games of the season starting in 2024:
  A chance takes 11.72 seconds and a quarter holds 56.14. The lengths are scaled by 1.0880 to fit them.
  A player ends 99.29% of chances, and turns 12.0% of his over. 1.8% of the rest send him to the line with no shot.
  restricted area 29.2% of shots at 64.4%, paint 21.8% of shots at 42.2%, midrange 9.8% of shots at 40.9%, corner three 10.1% of shots at 38.6%, above break three 29.1% of shots at 34.9%.
  Free throws go in 77.9% of the time. 81.6% of periods end with a chance unfinished.
Replayed 1,230 games 100 times each: 123,000 simulated games in 272 seconds.
                                  real  simulated    apart
 *pace                          99.477     99.264   -0.214  matched
 *scoring                      113.806    114.043   +0.237  matched
 *free throw rate                0.243      0.243   -0.000  matched
 *offensive rebound rate         0.252      0.251   -0.001  matched
  three rate                     0.421      0.421   -0.000  matched
  turnover rate                 13.501     13.544   +0.043  matched
  free throw made                0.780      0.780   -0.000  matched
  field goal made                0.467      0.467   +0.000  matched
  assists                       26.406     26.375   -0.032  matched
  steals                         8.161      8.174   +0.013  matched
  blocks                         4.850      4.851   +0.002  matched
  fouls                         18.496     18.465   -0.030  matched
  * the four step S2 names: pace, scoring, the free throw rate and the rebound rate.
  Run check minutes: passed.
  Run check scoring: passed.
  Run check counts: passed.
  Run check possessions: passed.
  Run check players: passed.
  Run check result: passed.
  A player's replayed time on the floor is 14.5 seconds from his real time, on average: substitutions are moved to the half minute.
  The margin is spread 16.8 points in the simulated games and 15.9 in the real ones. Nothing is asked of this at league rates.
  The total is spread 20.2 points in the simulated games and 19.8 in the real ones. Nothing is asked of this at league rates.
Step S2's check passes.
```

`uv run swish simulate speed`:

```
10,000 games in 5.2 seconds on one core, and 0.0 more to check them.
  The target is 10,000 games in under 60 seconds: met.
  Team 1 at home 119.6 points, team 2 119.7.
  Margin -0.0, spread 17.4. Total 239.3, spread 20.6. The home team wins 50.0% of them.
  2.4% go to overtime.
  Every run check passed.
```

**The two gaps are one, and it isn't noise.** Pace times scoring is points a team for each 48
minutes: 113.21 in the real season and 113.20 in the simulated one. So the simulated teams score
what the real ones do, and the loop counts 0.21 fewer possessions a team to do it in, which is all
of both gaps. With 123,000 simulated games the simulated side is steady to a few hundredths, so
this is how the loop counts a possession and not chance. It is inside the half possession allowed
and hasn't been traced. The place to look is where a possession starts with no chance the loop
plays: the ends of periods, and the possessions the parser opens around jump balls and fouls.
