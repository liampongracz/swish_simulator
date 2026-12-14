# Fatigue and early exits

Decided 2026-12-13, for step 2.1f of the roadmap ("Fatigue and early exits: H5, B14"), scored as the
design asks on "coverage of the 50 and 80 percent ranges".

The code is `swish.features.exits` (B14), `swish.models.exits`, the draw before the tip in
`swish.simulator.stage2`, the check in the loop's step in `swish.simulator.loop`, and the layer
`early_exits` in `swish.simulator.record`. H5 isn't built.

## Fatigue (H5): no drag to build

The design's H5 is "a small efficiency drag for long stints or high cumulative minutes". The shots
of 2022-23 to 2024-25 (653,611 of them, each with the shooter's minutes in his spell and in the
game) were probed for one, each make set against the shooter's own rate in its zone that season,
from his other shots and pulled toward the league's by 20 shots:

- **By the minutes of the spell**, the shots of the first two minutes of a spell go in 1.0
  percentage points less often than his rate (a standard error of 0.13), and every minute after is 0
  to 0.3 points above it. A long spell costs nothing.
- **By the minutes of the game**, the makes drop at 30 minutes and more and again at 35 and more,
  but the drop is crunch time, not the legs. Within each quarter, by how close the game is, the
  fourth quarter of a close game is 1.3 to 1.5 percentage points below for everyone, whatever
  their minutes, and the 3.3 points below at 35 minutes and more are only in the fourth quarter of
  close games. With the game 11 to 19 points apart there is no drop at all.

So nothing is built for H5: the drag the design names isn't in the shots once the game state is
held, and the game state (H1, H2) already moves a close fourth quarter. "Cold off the bench", the
first two minutes of a spell, is a real 1 point and is noted, not built: it moves the makes of
every substitution about evenly and is inside what the players' rates already average over.

## Early exits (B14)

The design: "Early exit. A small chance each minute of injury or ejection. The player leaves for
good." The Features tab has B14 as a league rate per minute, "kept only if range coverage improves".

### What the design left open, and what was chosen

- **What an exit is: read off the minutes.** The play-by-play names no injury and an ejection
  doesn't say whether it cost any time, so an exit is a player whose last spell ended before the
  fourth quarter (`BEFORE`), with the game within 15 points as he left (`WITHIN`), who played under
  half his usual minutes (`SHARE`) and didn't foul out. A blowout or a coach's plan isn't an exit.
- **Whose:** only a player with a usual 15 minutes a game or more over 5 games or more
  (`LEAST_USUAL`, `LEAST_GAMES`), his average over his last 10 (`USUAL_GAMES`). A player who plays
  a short night by his coach's plan can't be told from one who left.
- **The rate:** the exits of the league's games of this season and last before the latest Monday,
  over the minutes those players played in their first three quarters, where an exit can be seen.
  About 2.3 percent of a regular's games end in one, which is 0.00102 to 0.00122 a minute with 450 to
  1,000 exits behind it.
- **One rate for the league.** A first game back from an injury has twice the exits of other games
  (8.4 against 3.9 percent, counted loosely), but those games are also the ones with a ramp, which
  stage 1's minutes already cut short; and a player listed in doubt has 2.79 against 2.25 percent,
  on 130 exits. Neither is fitted.
- **In the simulator:** before the tip each player of each simulated game is given how long he may
  be on the floor before he leaves, an exponential draw at the rate from its own seed stream
  (`exits`), so most draws are longer than any night. At each step of the loop a player who has
  played that long is done for the night, as one fouled out or at his cap, and his stand-in takes
  his place. It applies in every minute, the fourth quarter and overtime too. A run can switch it
  off as the layer `early_exits`, and the season check plays each game again without it ("No
  exits").

### Kept on 2024-25

Every 20th game of 2024-25 (62 games, 1,325 players who played) was played 200 times with early
exits on and again with them off, everything else as a run has it. Where each player's real
minutes fell among his simulated ones, over the games he entered:

| | Middle 50 | Middle 80 | Below the middle 80 | Above it | Minutes, scored by CRPS |
| --- | --- | --- | --- | --- | --- |
| Off | 48.2% | 77.7% | 11.6% | 10.6% | 3.4270 |
| On | 49.8% | 80.0% | 10.7% | 9.3% | 3.4359 |

- **The ranges land on their rates with it.** The middle 80 goes from 2.3 points narrow to on it,
  and the middle 50 from 1.8 points narrow to 0.2. Each half of the games moves the same way (the
  middle 80 by 2.1 and 2.4 points).
- **Both tails gain**, as an exit cuts one player's night short and lengthens his stand-ins'.
- **It is short of the 95 percent bar:** the coverage is closer to its rate in 73.2% (middle 50) and
  75.8% (middle 80) of resamples of the games, as 62 games are few for a few points of coverage.
  It is kept on the design's rule, that it stays if the coverage improves, and because nothing else
  makes a night cut short.
- **The minutes' CRPS is no better**, +0.009 on 3.43 (better in 18.2% of resamples): an exit moves
  the far end of a few nights and nothing of the middle.
- **The averages hardly move:** 22.43 simulated minutes against 22.47 without, 22.53 real.
- The season check on a tenth of 2024-25 with it on, other games, has the minutes at 52.2% and 79.1%,
  10.1% below the middle 80 and 10.8% above it ([the stage 2 gate](2026-12-13-the-stage-2-gate.md)).

## To run

    swish backtest simulator --from 2024-10-22 --to 2025-04-13 --every 10
