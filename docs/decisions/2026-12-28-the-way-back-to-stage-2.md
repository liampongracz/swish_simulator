# The way back to stage 2

Decided 2026-12-28, before live runs are moved to stage 3 and after
[it passed on the season held back](2026-12-28-stage-3-on-the-season-held-back.md).

## Why the plan's way back doesn't work

The plan undoes a bad switch by deploying the commit live is pinned to, a84474b. `swish deploy` applies main's
migrations to the live database, and migration 0026 is newer than that commit. A database that is newer than
the code is refused, so [a rollback can't cross a migration](../deploying.md), and it would be refused on the
morning it was needed.

Going back has to be done from main, and main couldn't play stage 2 as it was signed off.
`config/simulator.toml` and `[blend]` hold stage 3's numbers, and a live run at stage 2 read them.

## Each stage has its own numbers

- **`[stage_2]` in `config/simulator.toml`** holds the seven settings stage 3's calibration set again or could
  have, as stage 2 was signed off with them: 0.7 and 0.8 on the rates and the pace, 0.44 points and 5.0
  possessions for each log odds, and nights of 0, 0.022 and 4.85. `SimulatorSettings.at_stage` puts them in
  place for a run at stage 2.
- **`[blend_stage_2]` in `config/pricer.toml`** holds stage 2's thirteen blend weights.
- **A run is priced by the stage it was made at**, not by the stage new runs are made at. A stage 2 run's prices
  are read again each minute until its game starts, so on the day of the switch both kinds are being priced,
  and each morning's scoring goes back three days.
- **The live runs, their shadow runs, the Monday check of the fits, `swish simulate game` and the replays** all
  take a stage's settings this way, and so does the stage 2 that the stage 3 gate plays. The constant the gate
  kept for it is gone.
- **`--rate-weight` and `--pace-weight`** of `swish backtest simulator` still set the run's own weights at
  either stage.

So a deploy from main before the switch now runs stage 2 as it was signed off, where it would have run it on
stage 3's numbers. It isn't the same as staying at a84474b: the feature set is main's, so the week's fits are
made again under its ID, and the starter override is in.

## The switch, and the way back

The switch is three changes in one commit, on the day:

| File | Setting | The switch | The way back |
| --- | --- | --- | --- |
| `config/jobs.toml` | `[runs] stage` | 3 | 2 |
| `config/jobs.toml` | the command of `morning_chain.update` | `--stage 3` | `--stage 2` |
| `config/pricer.toml` | `live_test_from` | the day after the deploy | the day after that deploy |

A test holds the first two together. Either way it is merged to main and deployed, so the way back takes as long
as a deploy does. A live day under one stage never counts toward the other's 200 flagged bets, by the third.

Both ways are tested: a live request is worked through the queue at stage 2 and at stage 3 with the simulator
itself, each is played with its own settings, and a run is blended by the weights of the stage it was made at.
