# The daily update

Decided 2026-12-08, while building step FB5 of the feature builder: the daily update, its step in
the morning chain and the Monday refit. The code is `swish.features.update`, `swish.features.kept`
and `live_context` in `swish.features.builder`.

**The update is on the live chain since 2026-12-19**, as `morning_chain.update` at stage 2, switched
on with the run queue. What changed with it is in `2026-12-19-the-run-queue.md`, and the two
sections that it changes are marked below.

## What the design asks for

- The morning chain's step 4, Update: "player rates and the other daily features, then a fresh
  working copy of the database". It waits for the parse step. If it fails, "today's runs use
  yesterday's features and are marked stale".
- The Monday chain's step 2, Refit: "the fitted features and the models, on all games before that
  date".
- "Fitted features: ratings and effects that come from a regression are refitted weekly. Backtests
  refit them at the same weekly steps, using only games before each cutoff."
- The step passes when "a live context and a backtest's context at the same cutoff are identical,
  and the update's time on the laptop is known".

## What there is to update

- **A feature here isn't a table that is brought up to date.** It is worked out when a game's
  context is built, from the rows known at the cutoff. A player's rate at this afternoon's cutoff
  already has last night's game in it once the parse step has loaded it. So there is no table of
  player rates for the update to write.
- **What costs time is the fits.** A team's ratings, player impact, the shifts when a teammate sits
  and the rest are regressions over seasons of games. They are as of the latest Monday: they read
  only games of before that day, so they are the same for every game of the week. A backtest keeps a
  week's fits in memory while it walks the week. A live system builds in many short programs, one
  for each run of the day, and each would fit the league again.
- **So the update makes the week's fits and keeps them on disk.** It builds the context of each of
  the day's games that hasn't tipped, as known now, through one reader, the way a backtest builds a
  date. Every fit those builds ask for is worked out and written to a file. The day's runs read
  them back and work out only what changes during the day: who is listed, who is confirmed, what
  was entered by hand. Then the update replaces the working copy of the database, as the design's
  step does. (Since 2026-12-29 it replaces the working copy first and builds from it, so that the live
  database isn't held for the minute the fits take:
  [several games at once](2026-12-29-several-games-at-once.md).)

## The Monday refit

- **There is no separate refit step for the fitted features.** A fit is as of the latest Monday
  whenever it is made: on a Thursday it still reads only the games of before Monday. So the first
  update of a week is the refit. The Monday chain's refit step is left for the models that come
  after the baseline, which are fitted and versioned on their own. (Since 2026-12-19 the Monday
  chain has a refit step, `swish refit`. It fits nothing: it checks the week's fits on one game and
  writes their version to model.model_versions.)
- **Every morning's update makes the week's fits again**, and doesn't read the ones it kept the day
  before. The games of before the Monday can still change during the week: a game is loaded late, or
  a box score is corrected two days after. A backtest run later would fit on the corrected games.
  Refitting each morning keeps the live fits as close to that as the data allows, and costs
  seconds.
- **A Monday morning before the night's results are in.** The reader counts a day's results as
  known from the morning after. A fit is kept under its Monday and the last day whose results it
  could use, so a fit made before Sunday's games counted isn't taken for one made after.

## Where the fits are kept

- Below the environment's own data folder: `models/fitted_features/<feature set>/<Monday>/`, one
  file for each fit. The feature set is in the path, so a changed registry never reads an older
  registry's fits. This week's and last week's are left, and the update deletes older weeks.
- A file is a Python pickle of the fit and the key it was kept under. The fits are plain numbers in
  dictionaries and arrays, of many shapes, and they are this program's own files, written and read
  nowhere else. The key inside the file is checked when it is read.
- They are a cache and not a record. Deleting the folder costs the next build the time to fit
  again, and changes no value.

## A live context is a backtest's

The values a build gives don't depend on where a fit came from: kept in memory by a backtest, read
from a file by a run, or worked out on the spot by `swish features build`. The tests hold the three
against each other at the same cutoff on the same database, by the context's hash. A run later in
the day, at a cutoff the update never saw, reads every fit from disk and works none out, and gives
the context a fresh build gives.

They can differ only when the database differs: a live fit made on Tuesday morning doesn't have a
correction loaded on Wednesday, until Wednesday's update. That is the staleness the design accepts
for weekly fits.

## The command

`swish features update [DAY] [--at TIME] [--no-copy]`. With no day it is today's, and with no time
it is as known now. It says each game it built, how many fits it kept and how long that took, and
tells its lane the same. A game whose features can't be built is held alone: the others are built,
the working copy is still made, and the command ends with an error so that its lane tries again. A
day with no game still to tip builds nothing and makes the working copy.

`live_context` is what a run calls: `build_context` with the kept fits handed to the reader. If the
update didn't run, the first build works the fits out and keeps them, so a missed update costs time
and not correctness.

## Switching it on

Done on 2026-12-19, with `--stage 2` added to the command so that stage 2's fits are kept, and with
the check step waiting for it. What was written here before:

When the feature builder is to run in live, the step is this table in `config/jobs.toml`, and the
`working_copy` job there goes, since the update makes the copy:

```toml
[jobs."morning_chain.update"]
lane = "bulk"
due = "daily"
at = "06:00"
command = ["features", "update", "{date}"]
waits_for = ["morning_chain.parse"]
```

The check step should then wait for it as well. Run for a day that has passed, as after days
asleep, it finds no game still to tip and only makes the working copy.

## Its time

On two weeks of the made-up league, three seasons deep, the update built a night of seven games and
kept 49 fits in 3.3 seconds, and the copy took 0.4 seconds. The real database is larger. Its time on
the laptop is to be added here once `swish features update` has been run in dev.
