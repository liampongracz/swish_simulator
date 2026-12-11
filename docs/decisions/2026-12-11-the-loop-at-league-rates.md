# The loop at league rates

Decided 2026-12-11, for simulator step S2: the possession loop, with real rotations replayed and
every player at the league's rates. The code is `swish.simulator` (`loop`, `rates`, `rotation`,
`league`, `queries`), and the commands are `swish simulate league` and `swish simulate speed`.

**The loop is built and holds on a season it played itself. Step S2 isn't passed yet: its match
against the real league and its speed are to be measured on the MacBook.** Two commands measure
them, and their output goes under "On the MacBook" below.

- Every run check passes in every simulated game, with players fouling out and without.
- A season of 300 games played by the loop at known rates, written into a test database as the
  parser writes a real one, gives those rates back when counted. Replayed at the counted rates it
  matches itself on pace, scoring, the free throw rate and the rebound rate.
- On one core of the cloud machine this was written on, 10,000 games of one matchup take 5 seconds.
  The target is under a minute on the MacBook.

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
  The check prints it. Far from 1, the lengths and the count don't describe the same games.
- **`leftover`.** In the league's share of periods a chance is left unfinished at the horn. In the
  rest the period ended on a play, and the possession that play would have started is taken back.
  Without it about one period in fourteen would have a possession too many.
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

These come from made-up rates of about the league's size, on a made-up rotation. They are what
steps S3 and S4 are there to change, and nothing in step S2 is asked to match them.

- **The margin is spread about 17 points and the total about 21.** Both are wider than real games
  fall from a good projection: I1's `margin_spread` says how far real margins do. Two teams
  playing possessions that know nothing of each other or of the score is a wide game, and the two
  scores barely move together. Garbage time, the pace of a night and each team's own night are
  what change that. `swish simulate league` prints both spreads beside the real season's.
- **About 2.5 percent of games go to overtime**, against 6 in the league. Nobody plays for the
  tie at the end of regulation here.

## On the MacBook

To be filled in from these, run from `~/projects/NBA_SIM/swish_sim` on the dev database:

```
uv run swish db copy
uv run swish simulate league --season 2024-25
uv run swish simulate speed
```

The first replays every game of the season 100 times, which takes a few minutes. `--games 200`
replays 200 of them for a quicker look.
