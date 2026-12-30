# swish.simulator

The run steps, the three stages, run files and the run checks.

- Design: [Simulator](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.42cjmqjnnfer)
- May import from: common, db, features, models and overrides.
- Reads nothing from the market schema, and no view or macro built on it. The models never see betting lines, and `tests/test_market_wall.py` holds that.

**Status:** build steps S1 to S5 of the Simulator tab. A run has its inputs, its outputs, its
record, its seeds and its blocks, and stage 1 draws the baseline's scores and each player's line
into them. The loop plays a game chance by chance on the half-minute grid. At stage 2 it draws who
is in uniform and each team's rotation before the tip (a template, a closing five, when the bench
is emptied), changes the five in the game for close finishes, blowouts, foul trouble and fouls
out, and draws every chance from the players' own rates with the five on defense, the lineup
tables and the team effects. A pilot of the run then sets one make shift and one chance-length
scale for each team, so that the run lands on a blend of its own scoring and pace with the team
anchors (S5). Six rules are checked in every simulated game.
`swish simulate league` counts a season's rates, replays its rotations and sets the simulated league
against the real one, `swish simulate speed` times the loop, and `swish backtest simulator` walks a
season at stage 2.

- **S2 passes.** On 2024-25 every run check passes in 123,000 simulated games, pace, scoring, the
  free throw rate and the rebound rate match the league's, and 10,000 games take 5.2 seconds on one
  core of the MacBook.
- **S3 and S4 are built, and run on a tenth of 2024-25.** `swish backtest simulator` prints what
  both steps are judged on: each player's simulated minutes beside stage 1's, the four realism
  checks of the Minutes and rotation tab, the league's figures, and how often each player's line
  lands in its 50 and 80 percent ranges. Every run check passes and the ranges are close to
  calibrated. Neither step passes yet: a player's minutes are 1.39 from stage 1's on average, the
  starting five play together 11.56 minutes against 12.91 as played, a spell's length spreads 5.9
  minutes against 4.1, and players foul out 0.22 times a team-game against 0.085. 10,000 games of a
  real game take 23 seconds on the MacBook, and a pilot of 1,000 adds a tenth.
- **S5 passes.** The runs land on their targets, and the reconciled average margin misses what
  happened by 11.78 points where stage 1's misses by 11.60, the total by 14.31 against 14.61. The
  weights are near 1 (0.7 on the scoring rates, 0.8 on the pace): the possession model's own
  scoring adds little to the anchors, because it has no home court and its defenses barely differ.
  A game's margin spreads 13.5 points where the real misses are 14.8, so its ranges are narrow.
- **Open for S1:** "the pricer runs end to end" waits for the pricer, which isn't built. The same
  seed repeats a run and a 2,000 run is the first block of a 10,000 run.

Step 2.6b's team's night and game's pace are built and sized at 0, as the simulated games are
already as wide as the real misses. Garbage time's league adjustment, early exits and the minutes
cap are built, and the stage 2 gate runs at the end of `swish backtest simulator`, where it passes
on a tenth of 2024-25 with each player anchored to stage 1's line.

Stage 3 (step S6) is built: a run can ask for it, and its seven layers are substitutions held until the
ball is dead, how a possession began with the shot clock, second chances, the end of a period, the penalty,
the late game and who guards whom. The size mismatch and familiarity are named and do nothing, as they
were dropped. It passed [its gate](../../../docs/decisions/2026-12-22-the-stage-3-gate.md) against
stage 2 on 2022-23 to 2024-25, and [held up on 2025-26](../../../docs/decisions/2026-12-28-stage-3-on-the-season-held-back.md),
opened once. Live runs stay at stage 2 until the switch.

The choices made are in [the simulator's shell](../../../docs/decisions/2026-12-11-the-simulators-shell.md),
[the loop at league rates](../../../docs/decisions/2026-12-11-the-loop-at-league-rates.md),
[stage 2 in the loop](../../../docs/decisions/2026-12-13-stage-2-in-the-loop.md),
[the game state](../../../docs/decisions/2026-12-13-the-game-state.md),
[garbage time](../../../docs/decisions/2026-12-13-garbage-time.md),
[fatigue and early exits](../../../docs/decisions/2026-12-13-fatigue-and-early-exits.md),
[the stage 2 gate](../../../docs/decisions/2026-12-13-the-stage-2-gate.md),
[the reconciliation](../../../docs/decisions/2026-12-13-the-reconciliation.md),
[the players' anchor](../../../docs/decisions/2026-12-14-the-players-anchor.md),
[the team's night and the game's pace](../../../docs/decisions/2026-12-13-the-teams-night-and-the-games-pace.md),
[held substitutions](../../../docs/decisions/2026-12-22-held-substitutions.md),
[the flow in the loop](../../../docs/decisions/2026-12-22-the-flow-in-the-loop.md) and
[the penalty and the late game](../../../docs/decisions/2026-12-22-the-penalty-and-the-late-game.md).

## How it works

```python
from swish.simulator import RunSettings, keep, simulate

run = simulate(context, RunSettings(stage=1), runtime.settings.simulator)
run.simulations.stat("points")  # by simulated game, team and place
run.simulations.margin  # the home team's points less the visitor's, by game
run.record.checks_passed  # a run that fails a check is never priced
keep(runtime.paths, run.simulations, run.record)  # data/<env>/runs/<game>/<run>/
```

- **One function runs every kind of run.** `simulate` takes a game's context, the run's settings and
  `config/simulator.toml`. Live runs, backtests and what-if runs differ only in what they hand it.
- **Stage 1 plays no game.** It draws the two scores around the baseline's, and each player's line
  by himself: whether he is in uniform, his minutes, then each statistic as the count the baseline's
  ranges are made of. A statistic the context has no rate for is -1, not zero.
- **Stage 2 is the loop.** With the roster mode `drawn` it plays a game from its context: who is
  in uniform by each player's chance, a rotation template for each team, a closing five, and the
  bench emptied, players sat for fouls and players who leave early (B14) as the game goes. Each of
  those four events is a layer a run can switch off (`closing`, `benching`, `foul_trouble`,
  `early_exits`). A player with a minutes cap entered by hand (B12) is done for the night once he
  has played it, as one who has left early or fouled out, and his first stand-in takes his place. A player is sat for his fouls only
  from his fifth (`foul_trouble_from` in `config/simulator.toml`) until the templates hold no foul
  trouble of their own, as they hold the earlier fouls' sits already. With `actual_rotation` it
  replays a real game's stints, each half-minute step given the ten who were on the floor for most
  of it.
- **Every chance is the players' own** at stage 2, drawn by `swish.models` for the five on offense
  and the five on defense. The league's rates give only what no player's model does, such as the
  length of a chance before the teams' pace. Switching off the layer `players` puts everybody at
  the league's rates, which is how step S2's check plays.
- **The score moves the makes.** The game state (H1, H2) adds to the log odds that each attempt of
  the team with the ball goes in, by its margin and the time left: a team with a lead scores a
  little less than its players give, and a team behind a little more, so leads shrink as real
  ones do. It is the layer `game_state`, which a run can switch off.
- **Garbage time.** Once both teams have emptied their benches, the league's adjustment for those
  stretches (H1's garbage time) is added to the log odds of every attempt going in and multiplies
  the length of every chance, until either team's regulars come back. It is the layer
  `garbage_time`, which a run can switch off.
- **Each player is anchored to stage 1's line.** Before the reconciliation, a pilot of the run's
  games says what each player does in a game he enters, and his minutes in tonight's templates and
  his draws are moved, the same in every game of the run, so that he does what stage 1 says
  instead: his minutes and his share of his team's points on a blend of the two, his shares of its
  rebounds, assists and steals, his team's steals by the other team's stolen turnovers, and his
  threes, turnovers and blocks outright (`anchor.py`). After the reconciliation a third pilot,
  played with everything in, moves each player the rest of the way. It is the layer `anchor`,
  which a run can switch off.
- **A player's night.** Each player's usage strength and rebounding shares are multiplied, for
  each simulated game, by a draw whose log has a spread of `usage_night_spread` and
  `rebounding_night_spread` and whose average is 1, which widens his points and rebounds without
  moving his team's (`stage2.nights_of`). They switch off with the team's night (`nights`).
- **Stage 3 is stage 2 with layers of its own**, each of which a run can switch off
  (`STAGE3_LAYERS` in `record.py`). With all of them off it is stage 2 number for number, which
  `tests/simulator/test_stage3_invariance.py` holds it to. Its draws come from a stream of their own.
- **At stage 3 a substitution waits for a dead ball.** The rotation still says every half minute which
  five a team wants. The change is made at the next foul, dead turnover, technical foul or miss nobody
  rebounded, and after a minute without one, as a timeout would, or sooner where a short spell would
  otherwise be skipped or the period is about to end. A short spell gives way to the period's last half
  minute, the closing five and an emptied bench. A period's first five, a player at
  his minutes cap and one who fouls out or is sat for a foul don't wait. Seconds are counted to the
  second he comes on and goes off. It is the layer `held_subs`. A replay of a real rotation holds nothing.
- **At stage 3 a chance knows how it began** (`flow`, H6). Its length and whether it is in transition
  are drawn by its start, and the start and how much of the shot clock it used move its turnover, zone,
  make and assist. The zone of a shot after an offensive rebound also has what the two teams add
  (`second_chances`, E8).
- **At stage 3 a period ends as the league's do** (`end_of_period`, H7). A chance that begins with less
  than a shot clock left ends at the horn, in a heave or in play by the league's shares for the seconds
  left, and one in play uses them up as the league's do. Before that a chance is drawn from the lengths of
  the league's that began there, and the scale on them is worked out again, so a quarter keeps the
  league's count.
- **At stage 3 a foul gives free throws by the rule** (`penalty`, H3). The loop keeps each team's fouls in
  the period and in its last two minutes, and a defense's standing moves how often a chance has a foul not
  on a shot and whether it ends at the line. Both that and a shooting foul go by the clock as well, as a
  defense fouls less in a game's first minutes.
- **At stage 3 the end of a game is played as teams play it** (`late_game`, E7). A defense that trails
  late fouls on purpose, before anything else of the chance is drawn; a team ahead takes longer over a
  possession and one behind less; a quarter's last possession but one goes for two; and the last chances of
  a game end by the margin. Each quarter has the league's pace for it, as teams slow down in the fourth.
  Garbage time has none of it.
- **At stage 3 a shooting foul goes more often to the man on the shooter** (`matchups`, D8), of the five on
  the floor. How many fouls there are, and the rest of what the five do, is still theirs together.
- **Six features of a chance can be switched off** for the backward pass (`FEATURE_SWITCHES` in
  `record.py`): `crashing` (E3), `usage_load`, `spacing` and `creation` (F1 to F3), `lineup_pace` (F8)
  and `referees` (G5).
- **A team with no rotation of its own** in this season and last is given a stock one (its
  starters spelled by the next five), fitted to its players' minutes, and the run's record names it.
- **A chance is drawn in the Possession model tab's order:** how long it takes, who ends it,
  a turnover, a trip to the line, the shot's zone, a foul on it, whether it goes in, an assist or a
  block, the free throws, the rebound, and the fouls that didn't end it.
- **All the games of a block advance together** as arrays, 2,000 to a block. Each block has random
  numbers of its own from the run's seed and its number, with a stream for each kind of draw, so a
  2,000 run is the first block of a 10,000 run and the same seed gives the same games.
- **A game's seed** comes from `base_seed` in `config/simulator.toml` and the game's ID, so every
  run of a game shares it.
- **The checks** count the simulated games that break a rule: minutes, scoring, counts, possessions,
  players and result. A failure is always a bug. Stage 1 is asked only the last two, since its
  lines are drawn one player at a time and don't add up to the drawn score.
- **A kept run** is a folder with `players.parquet`, `teams.parquet`, `on_floor.parquet` where a
  game was played, `adjustments.json` with what moved each projection, and `run.json`, the run's
  record. It reads back number for number.
- **What moved a projection is told in steps that add up** (`adjustments.py`): a player's usual minutes to
  his simulated average, and the league's scoring and pace to the game's. It is read off what the run
  worked out, draws nothing, and changes no simulated game.
- **The league's rates are counted, not fitted:** every one is a count over another, from a
  season's chances and box scores. The loop is handed those rates, so a gap between the simulated
  league and the real one is a fault in the loop and not in a model.

## Modules

| Module | What it holds |
| --- | --- |
| `run.py` | `simulate`: the run's steps, from the context to the simulated games and the record |
| `record.py` | `RunSettings` and `RunRecord`, whose fields are the columns of `output.projection_runs` |
| `seeds.py` | A game's seed, a block's streams, and how a run splits into blocks |
| `stage1.py` | Stage 1's drawn scores and lines |
| `rates.py` | `LeagueRates`, the same laid out for the loop with a place for each player, and the scale on chance lengths |
| `rotation.py` | `Roster`, `Plan`, a plan from a real game's stints, a made-up plan for tests and timing, and `Nights`, the rotations drawn before the tip |
| `players.py` | `Players`: every number the players' draws of a chance read, laid out by place for both teams |
| `stage2.py` | Stage 2 from a game's context: who is in uniform, the templates, closing fives and benches, and the stock rotation |
| `stage3.py` | Stage 3 from a game's context: what `swish.models.flow` says of the two teams by how a chance began, their second chances and the end of a period, with the scale on the lengths that goes with it, and what `swish.models.penalty` and `swish.models.late_game` say of the penalty and the late game, with who guards whom from `swish.models.matchups` |
| `anchor.py` | The players' anchor: `lines_of` reads stage 1's minutes and line a game for each player, `pilot_of` what a pilot gave him, `anchors_of` how far his minutes move and the number each of his draws is multiplied by, `refined` the rest of the way from a second pilot, and `anchored` the draws with them applied |
| `adjustments.py` | `adjustments_of`: what moved each player's minutes, each team's scoring and the pace, for the file a kept run has of it |
| `loop.py` | One block of games played chance by chance, with the trace of the games asked for |
| `output.py` | `Simulations`: the arrays every stage hands over, and how blocks are joined |
| `checks.py` | The six rules checked in every simulated game |
| `files.py` | Keeping a run in its folder and reading it back. The pricer and the UI import only this |
| `league.py` | Step S2's check: counting a season's rates, replaying its games, and the comparison |
| `queries.py` | Every SQL statement of the simulator |
| `cli.py` | The `swish simulate` commands |

## Commands

| Command | What it does |
| --- | --- |
| `uv run swish simulate league --season 2024-25` | Step S2's check. Counts the league's rates from the season, replays each game's rotation 100 times at them, and prints each figure for the real league and the simulated one. It passes when every run check passes and pace, scoring, the free throw rate and the rebound rate match. `--games 200` replays that many games, spread over the season, and `--sims` sets how many times each. `--stage 3` plays them at stage 3 with two average teams. It reads the working copy, so run `swish db copy` first |
| `uv run swish simulate speed` | Times 10,000 games of a made-up matchup on one core against the target of a minute, and checks them. `--stage 3` times them with substitutions held until the ball is dead |
| `uv run swish simulate game 0022600315 --at '2026-12-05 17:00'` | Builds the game's context at the cutoff and runs stage 1 from it. `--keep` keeps the run in its folder |
| `uv run swish simulate game 0022600315 --at '2026-12-05 17:00' --stage 2 --sims 10000` | The same at stage 2, with the league's rates of the season before. It prints each player's simulated minutes beside stage 1's and the time the run took. `--stage 3` plays it with stage 3's layers |
