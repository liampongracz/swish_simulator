# Held substitutions and stage 3's shell

Decided 2026-12-22, building the first part of step 4 of the post-pricer roadmap (the simulator's step
S6) from the plan written for it. Step 4 comes in six parts, each a pull request. This one lets a run
ask for stage 3 and builds its first layer, substitutions held until the ball is dead. The live copy
stays on stage 2 until the last part.

The code is `swish.simulator.loop` (`_want`, `_whistle` and `_change`), the names of the layers are in
`swish.simulator.record`, and the tests are in `tests/simulator/test_stage3_invariance.py`.

## Stage 3 is stage 2 with layers

- **Every part of stage 3 is a layer a run can switch off**: `held_subs`, `flow`, `second_chances`,
  `end_of_period`, `penalty`, `late_game`, `matchups`, `mismatch` and `familiarity`. Only the first
  does anything yet. The others are named now so that the test below doesn't change as they are built.
- **With all of them off, stage 3 is stage 2 number for number.** The test compares every array of the
  two runs, with the anchor and the reconciliation and without them, on a game with nights, a minutes
  cap, early exits, garbage time and a player in doubt. Each later part has to keep it passing, which
  is what lets a difference between the stages be put down to the layers.
- **Stage 3's draws have a stream of their own, `stage3`, at the end of the list.** A stream is seeded
  by its place, so adding it anywhere else would have changed every kept run. Nothing draws from it
  yet: holding a substitution needs no draw.
- **A replay of a real rotation is the same at both stages for now.** Its fives are the real game's at
  each half minute, so a replay never holds a change, whatever layers are on. The first version did hold
  them, and the review of the pull request caught it: the test had only a rotation that changes at the
  half, where nothing waits. It now has one that changes in the middle of a quarter too.
- **`swish backtest simulator` still plays stage 2**, and its `--switch` still names stage 2's layers.
  `--stage` comes with the stage 3 gate in part 4.5.

## When the five may change

At stage 2 the five change on the half minute, whatever the ball is doing. At stage 3 the rotation says
at each half minute, as before, which five a team wants. Where that isn't the five it has, the change
waits for the ball to be dead.

- **The ball is dead** after a foul of any kind, a turnover nobody stole, a ball lost with nothing
  charged, a technical foul, and a miss no player rebounded. It is live after a made shot, a steal and
  a player's rebound.
- **A miss that goes to a team, on offense or defense, counts as a dead ball.** The plan names the
  dead rebound alone. A team rebound is a ball that went out of bounds, so play has stopped there too.
- **A change waits a minute at most.** At the first half minute that is 60 seconds or more after it was
  wanted, it is made, as the coach would call time.
- **Four changes don't wait**: the five that starts a period; a player who would pass his minutes cap,
  at the half minute stage 2 stops him at; a player who fouls out; and a player sat for a foul, since
  the foul that sits him is itself a whistle. The plan has the first three.
- **When a team stops for one of these, every change it is waiting to make is made too.**
- **A player who leaves early (B14) waits for the dead ball**, as he would for any change.
- **No short spell is dropped.** A change can still be waiting when the rotation already wants somebody
  it was to send on off again. It is then made at that half minute, as if for a timeout, and its five
  plays the half minute before the change back starts to wait. The first version forgot such a change,
  and the numbers below say what that did. A change is still forgotten where one of its five has been
  sat or is done since.
- **Only the rotation's own short spells are played that way.** In the last half minute of a period, and
  where the closing five or an emptied bench is what the team wants now, a sub who still waits is
  forgotten and the team gets that five. The second version sent the sub on first, which held those
  fives back by half a minute or more. The review caught it. The same goes the other way: a bench that
  is still waiting to come on when the regulars are called back has no spell to play.
- **A change for the last half minute of a period is made at once.** The next period starts with a five
  of its own, so waiting would mostly mean never.
- **Two fives are compared as sets of players**, so a different order of the same five is no change.

## Seconds

- **Each team has a second its time is counted to.** When its five changes, and at the horn, the five
  going off are given the whole seconds since then. The counts run on from one another, so a team's
  seconds come to exactly 14,400 in regulation and 1,500 more for each overtime, however often it
  changes.
- **A change's time is the end of the chance rounded to the nearest second**, kept between the last
  count and the end of the period as the plan has it. A chance ends after the one before it and by the
  horn, and rounding keeps that order, so the limit does nothing yet. It is there for the later parts
  that change how the clock runs near the horn.
- **A player who fouls out is counted to the second of his sixth foul.** His seconds and
  `fouled_out_at` are the same number, which the players check asks for.
- **The minutes by half minute (`on_floor`) and the traced fives have the five on the floor at the
  middle of each half minute**, so the realism checks read them as they read stage 2's.
- **`emptied_at` is still the half minute the coach empties his bench.** The bench itself comes on at
  the next dead ball, up to a minute later.

## What it did

On Liam's MacBook, 123 games of 2024-25 (every tenth from 22 October to 13 April) were each played 100
times at stage 2 and at stage 3, from what was known at the pre-tip run, all from the same seeds. The
first version is the one that forgot a short spell. The second is the one that sent a waiting sub on
ahead of the closing five, an emptied bench and the last half minute's five. Every run check passed in
every run.

| A team-game | Real | Stage 2 | First version | Second version | Stage 3 |
| --- | --- | --- | --- | --- | --- |
| Minutes the starting five play together | 13.25 | 11.16 | 12.01 | 11.96 | 11.99 |
| Players subbed on | 22.37 | 23.16 | 20.22 | 22.17 | 22.11 |
| Minutes the two who play together most share | 29.95 | 29.54 | 29.91 | 29.81 | 29.77 |
| Spread of a spell's length, in minutes | 4.11 | 6.03 | 6.11 | 6.11 | 6.09 |
| Simulated minutes from stage 1's, either way | | 1.16 | 1.15 | 1.14 | 1.14 |

- **The rotation is closer to the real one on three of the four figures**, and as wide as before on the
  fourth. The spread of a spell's length comes from the templates, which are at 5.97 before the loop
  plays them, so holding a substitution can't narrow it.
- **The first version dropped two substitutions a team-game.** That is what showed that short spells
  were being forgotten while they waited.
- **The minutes don't suffer for it.** They miss the real ones by 4.729, against 4.772 at stage 2 and
  4.854 at stage 1.
- **Letting the closing five, the emptied bench and the last half minute come first barely moves the
  figures**, which are averages over whole games.
- **The stage 2 gate, read on these games, fails 14 of its 31 checks at stage 3 and 16 at stage 2.** With
  100 plays of each of 123 games, most of what separates the two is noise. The gate is judged on 10,000
  plays of each game in part 4.5.
- **Held substitutions cost about a third more time in the loop**: 10,000 made-up games take 5.1 seconds
  against 3.7. A real game played 10,000 times took 26.5 seconds, against 26.2 at stage 2 in a separate
  run, so on a whole run the difference is within the noise. The design's limit is a minute, and the
  plan's mark for this part 40 seconds.
