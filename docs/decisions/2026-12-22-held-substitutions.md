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
  each half minute, so there is nothing to hold.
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
- **A change for the last half minute of a period is made at once.** The next period starts with a five
  of its own, so waiting would mostly mean never.
- **Two fives are compared as sets of players**, so a different order of the same five is no change.

## Seconds

- **Each team has a second its time is counted to.** When its five changes, and at the horn, the five
  going off are given the whole seconds since then. The counts run on from one another, so a team's
  seconds come to exactly 14,400 in regulation and 1,500 more for each overtime, however often it
  changes.
- **A change's time is the end of the chance rounded to the nearest second.** The plan limits it to
  lie between the last count and the end of the period. A chance ends after the one before it and by
  the horn, and rounding keeps that order, so the limit never does anything and isn't there.
- **A player who fouls out is counted to the second of his sixth foul.** His seconds and
  `fouled_out_at` are the same number, which the players check asks for.
- **The minutes by half minute (`on_floor`) and the traced fives have the five on the floor at the
  middle of each half minute**, so the realism checks read them as they read stage 2's.
- **`emptied_at` is still the half minute the coach empties his bench.** The bench itself comes on at
  the next dead ball, up to a minute later.
