# The simulator's shell

Decided 2026-12-11, for simulator step S1: a run's inputs, outputs, record, seeds and blocks, with
stage 1's team scores and player lines drawn into them. The code is `swish.simulator` (`run`,
`record`, `seeds`, `stage1`, `output`, `checks`, `files`), the settings are `config/simulator.toml`,
and the command is `swish simulate game`.

**Two of step S1's three conditions hold, and the third waits for the pricer.** The same seed
repeats the output, and a 2,000 run equals the first block of a 10,000 run: both are tests, for
stage 1 and for the loop. "The pricer runs end to end" can't be shown until there is a pricer. What
it will read is here: a kept run's folder, through `swish.simulator.files`.

## What the design asks for

- Simulator tab, step S1: "Inputs, outputs, run record, seeds and blocks, with stage 1 team score
  and player line draws. Passes when the same seed repeats the output, a 2,000 run equals the first
  block of 10,000, and the pricer runs end to end."
- "Random numbers and repeating a run": one seed for each game from a base seed and the game's ID,
  one for each block, and a named stream for each kind of draw.
- "Outputs": full simulation results in Parquet files, with only summaries in the database.

## What was built

- **One function for every run.** `simulate(context, settings, config)` gives the simulated games
  and the run's record. It reads no table and writes nothing. Whoever calls it keeps the run.
- **Seeds.** A game's seed is the first 63 bits of the SHA-256 of the base seed and the game's ID,
  so it fits the BIGINT of `output.projection_runs`. A stream is seeded by the run's seed, the
  block's number and the stream's place in a fixed list. A new stream goes at the end of that list
  and none is ever moved, or every kept run would change.
- **Blocks of 2,000.** A run is whole blocks and what is left over in a last one. A shorter run is
  the first blocks of a longer one only where it ends on a block's edge: 2,000 is the first block of
  10,000, and 1,000 isn't the first half of it.
- **One shape for every stage.** `Simulations` holds the lines by game, team, place and statistic,
  who was active and who started, the two scores and the overtimes. The loop adds what a played
  game has: points and possessions by period, what is counted for a team and for none of its
  players, each player's share of the games on the floor at each step, and who fouled out when.
- **The run checks.** Six rules, each giving the number of simulated games that break it.
- **A kept run** is a folder, `data/<env>/runs/<game>/<run>/`, written whole or not at all.

## Choices that depart from the design, or that it leaves open

- **The margin and the total are drawn apart.** The margin is drawn around the baseline's with
  I1's `margin_spread`, and the total around the baseline's with the context's `total_spread`,
  each like a bell curve. The feature builder gives no `total_spread` yet, so it comes from
  `config/simulator.toml`, where 18.5 points is a starting value nobody fitted. I1 should fit it
  as it fits the margin's.
- **Each player is drawn by himself.** His minutes are the baseline's, which already count how
  often each teammate plays. They aren't moved for who was drawn out tonight, so in a simulated
  game where a starter sits his teammates don't play more. The lines don't add up to the team's
  drawn score either. Both are what the loop is for.
- **Counts are sampled, not looked up.** A statistic is drawn as the negative binomial or Poisson
  count that `swish.models.count_chances` describes, with points made one, two and three at a time.
  The tests hold the draws to the chances the ranges give.
- **A statistic with no rate is -1.** A zero would say the player did nothing. The pricer must
  leave such a line unpriced.
- **The run record is a file, not yet a row.** `RunRecord` has the columns of
  `output.projection_runs` and is written as `run.json` beside the run's files. The table and its
  migration are left to whoever first starts runs and keeps them: the scheduler's job or the
  backtest. Adding the migration here would have collided with the feature builder's next one.
- **Blocks run one after another.** They are independent by their seeds, so playing them on
  separate cores is a change to `run.py` alone, for when a slate of games needs it.
- **The trace isn't kept.** A run can trace its first games, and the arrays are handed over, but
  no file is written for them yet. Nothing reads one until the UI's game page.

## What a later step must know

- `Settings` now needs `config/simulator.toml`, as it needs every component's file.
- Stage 1's check list is the short one. A stage that plays games is asked all six.
