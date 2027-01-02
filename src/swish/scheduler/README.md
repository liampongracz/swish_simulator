# swish.scheduler

Lanes, jobs, the run queue, alerts, the health summary and deploy.

- Design: [Scheduler](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.6kw4h0apl3z0)
- May import from: every folder above it, because it starts their commands.

**Status:** steps J2 to J8 and the deploy command. J3, the working copy of the database and the record
of long waits, lives in `swish.db`. The lanes run the jobs in `config/jobs.toml` and keep the run
log. Cron starts them from the live copy once `swish cron install` has run. The fetch lane makes the
collectors' timed pulls, and the bulk lane runs the morning chain: its collect step, the parse step,
the daily update, the health summary, the back up step and the signal to healthchecks.io, and on
Mondays the refit check, the export and the tidy steps. The react lane reads the pre-game files as
they arrive, prices new odds, asks for the projection runs that are due, watches for problems and
sends alerts and the morning message to the phone. The run lane works through the run queue (step
J7): the morning, afternoon and pre-tip run of every game, and a news run when a game changes.

## What is here

| Module | What it does |
| --- | --- |
| `lanes.py` | One start of a lane: the lock, the heartbeat, the pause mark, the time limit, and the loop that runs what is due. Also a job started by hand. |
| `due.py` | Which job a lane should start next, worked out from the jobs file, the run log and the time. Nothing is stored. |
| `run_log.py` | The run log as the lanes write it: a line when a job starts and one when it ends, in files under `state/job_runs`. |
| `job_runs.py`, `queries.py` | Loads those files into `ops.job_runs`, the database's copy. |
| `status.py` | What `swish status` shows. It reads only the files. |
| `awake.py` | Holds the laptop awake with `caffeinate`: after the morning wake, on a game day until the last timed pull, until a daily job that is due, waits to be tried again or is named under `awake_for` has had its turn, and while a lane runs a daily job. |
| `queue.py` | The run queue, `ops.run_requests`: asking for a scored run (a news run is asked for through `swish.db.run_queue`, which the overrides and the UI share), taking the next one, closing it, marking a scored run missed, and the queue's state as a file for the readers that don't open the database. |
| `request_runs.py` | `swish request-runs`: asks for each game's scored runs at their cutoffs and for a news run of a game whose injury listings, lineups, referees or tip time changed. |
| `projection_runs.py` | `swish run-projections`: takes each waiting request, builds the game's features, has it simulated with the database closed, keeps the run and prices it, with several games simulated at once. A scored run with an override in it is then made once more without it, its shadow run. |
| `crew.py` | The processes that play the run queue's games side by side, and what becomes of a game whose process is stopped. |
| `refit.py` | `swish refit`: the Monday check of the week's fits, which makes them the active `fitted_features` version. |
| `watch.py` | The watch job's checks: what is wrong at this minute. Each reads files only. |
| `alerts.py` | The alert rules: one alert for one problem, three messages an hour at most, quiet hours. The alerts file, and its copy in `ops.alerts`. |
| `phone.py`, `web.py` | Sends a message through Pushover and writes down every message made. `web.py` is the one place a request to Pushover or healthchecks.io is made. |
| `morning.py` | Builds the morning message from the open alerts and the health summary. |
| `health.py` | The daily health summary: one item each for pulls (with a warning when a tenth of a game day's injury reports were answered as not there, which is also how the NBA's host turns a computer away), the games loaded and held, the names waiting for a match, the head coaches the NBA names against the list kept by hand, credits, lanes, the morning chain, the audit of the last week's game files, yesterday's runs, the week's fits, the drift of the last 30 days' results, backups and disk. Kept in a file and in `ops.health_checks`. |
| `pulse.py` | The two signals to healthchecks.io: the morning chain's, and the game-day pulse with its pause after the last tip. |
| `backup.py` | The daily copy of new archive files to the backup target, the weekly export with the seed files, the kept features and models and a bundle of the repository, and the restore that builds a home folder from the backup and compares it with the original. |
| `tidy.py` | The weekly tidy step: deletes old job logs, exports, what-if runs, news runs and draft overrides, compares a sample of archive files with their hashes, and lists the archive files the database lacks. |
| `deploy.py` | `swish deploy`: tests a commit in a test copy, rehearses its migrations, then holds, moves and migrates the live copy. |
| `cli.py` | The scheduler's commands. |

## Lanes and jobs

The design is the Scheduler tab, and `docs/decisions/2026-11-20-how-the-lanes-run-jobs.md` records the
choices made while building. For someone changing the code:

- **Adding a job** is a table in `config/jobs.toml` and a command that is safe to run twice. Nothing here
  changes. A job due every minute is logged only when it fails or calls `report_run`, so a command
  that should leave a row says what it did.
- **A lane decides from files alone.** `due.py` takes the jobs, the runs and the time, and returns
  where every daily job stands. `lanes.py` runs the first one that is due and asks again. Neither opens
  the database, which is why the fetch lane never waits for it.
- **The clock is handed in.** Nothing here reads the system time except the time limit's timer, so a
  test replays a day by setting the clock and starting the four lanes for each minute.
- **A job's command runs inside the lane's program**, through `swish.cli`, with the lane's `Runtime` as
  `context.obj`. A test passes its own runner in its place.
- **A run with no end belongs to a lane that died.** Only the holder of the lane's lock may close such
  runs, which is why `close_unfinished` is called after the lock is taken and nowhere else. It is always
  the lane's last run, so its newest file is read however long ago the lane last ran.
- **The time limit ends the whole program** with `os._exit`, after writing the job's end as timed out.
  The lock is held by the program, so it is freed with it. Nothing may keep the program from ending: the
  end is written in a thread that gets ten seconds, and a write that fails or hangs is left.

## The morning chain

The chain is not code here. It is the jobs in `config/jobs.toml` named `morning_chain.<step>`, each a
daily job in the bulk lane, due at 6:00 AM Eastern, that names the steps it waits for. Retries, catch-up
after days asleep and skipping are the rules every daily job has.

- **Adding a step** is a table in the jobs file whose `waits_for` names the steps before it, and a
  command that is safe to run twice. A step that works on one day takes `{date}` in its command.
- **The collect step is `swish collect daily`**, which takes no date. It plans from the first day that
  isn't complete, so after days asleep the first run fetches every missed day in date order. The lane
  still starts it once for each missed day, and each later start finds only the schedule to ask. That
  gives every day its own row for the steps behind it to wait for.
- **A step tells its lane what it did** with `report_run`, and ends with an error when part of its
  work failed. The lane then tries it again after 5, 15 and 60 minutes, which for the collect step
  fetches only what is still owed.
- **The parse step is `swish parse daily`**, step 3, which waits for the collect step. It runs every
  parser over the files it hasn't read. A held game holds only itself. A file a parser can't read
  ends the step with an error once: the file is marked, so the second try has nothing left to read.
  The check step waits for the collect, parse, update, score and back up steps.
- **Pre-game files are read every minute** by `parse_timed` in the react lane, which is
  `swish parse pregame --limit 50`: it comes after the job that lists new files and before the watch.
- **The collect step runs again at 1:00 PM**, as the `afternoon_collect` job, so a game file the NBA
  hadn't filled in by the morning is tried again the same day. It has `catch_up = false`: it runs for
  today only, because after days asleep the morning run has already covered the missed days. The
  `afternoon_parse` job follows it and loads what it brought in.
- **The update step is `swish features update {date} --stage 2`**, step 4, which waits for the parse
  step: the working copy, and from it the day's features and the week's fits, which the day's runs read
  back. The check step waits for it. A game it can't build ends it with an error, so its lane tries
  again, and a run made before it has finished says in its record that its features were out of
  date. The reasons are in `docs/decisions/2026-12-08-the-daily-update.md`.
- **The score step is `swish backtest live {date}`**, step 5, which waits for the parse step. It
  scores the live runs of the three days before against the close and what happened, each day in
  place of what it had, so a box score or a close that arrived late is picked up. It stands after the
  update step in the jobs file so that it reads the day's working copy, and doesn't wait for it. The
  check step waits for it, as for the update, so a try that failed is tried again before the summary
  and the signal go out. It holds the database only to read a day's rows and to write its scores.
  It ends with the residual audit and the drift alarm, and makes the working copy again for the pages.
  The reasons are in `docs/decisions/2026-12-20-closing-line-value.md` and
  `docs/decisions/2026-12-30-the-residual-audit-and-the-drift-alarm.md`.
- `tests/integration/test_morning_chain.py` runs the real collect step through the real bulk lane:
  two days asleep, and a morning without a network.

## The run queue

`docs/decisions/2026-12-19-the-run-queue.md` gives the reasons. For someone changing the code:

- **Every run is a request in `ops.run_requests`.** `request_runs` in the react lane adds them and
  `projection_runs` in the run lane works through them: what-if first, then scored runs by cutoff,
  then news by tip. Nothing else starts a live simulation.
- **A new reason for a news run** is a constant in `swish.db.run_queue` and a comparison in
  `request_runs._ask_for_news`, against what the job kept in `state/request_runs.json` the minute
  before. New odds are not a reason and must not become one: the pricer prices the stored run.
- **A game has at most one waiting news request.** `queue.enqueue_news` folds a second change into
  it. A new scored request replaces it if it was asked for at or before the scored run's cutoff.
- **The league's rates go through `refit.league_rates`**, which counts them from the working copy,
  never inside a visit to the live database, and always for the last regular season.
- **A news run of an unchanged game is skipped** by comparing `projection_runs.inputs_of` with the
  signature the game's newest run kept under `inputs` in its checks. Anything new that should force
  a run when it changes goes into that signature. It is built on `Context.inputs_hash`, which
  leaves out the cutoff and the values that only move with the clock. The models' versions and what was
  out of date are in it too, since the run's record says them.
- **Only the job opens the database, one visit at a time, and never to build a game's features.** Those
  are read from a snapshot, a copy made that moment, since a build takes seconds and on a busy laptop
  has taken 42. The games are simulated by the processes of `crew.py`, which never open the database,
  while the job takes the next request or prices the last. A game with
  a shadow run is priced first, and its request stays open until the shadow run is priced too.
  `docs/decisions/2026-12-29-several-games-at-once.md` gives the reasons for this and the next two.
- **What a run needs goes into its `Task`.** A process of the crew has nothing else: no settings, no
  paths and no state of the job's. A test plays its stand-ins with a crew of one, which is the job itself.
- **Around a scored cutoff** the job stands by when idle, builds the features of the whole slate with
  the first game's, and leaves the news of a later day's games waiting. `queue.scored_to_come` says
  when that is.
- **Which overrides a run applied** is read from `swish.overrides.for_game`, the notes left out. The
  shadow run is given `Context.without_overrides()` and the scored run's seed.
- **A what-if request is played twice**: its first block of games, which the page shows at once, and then
  all of them. `queue.note_run` points the request at the first while it is still running. It has the
  base run's cutoff, stage and seed, and the builder is given its drafts.
  `docs/decisions/2026-12-30-what-if-runs.md` gives the reasons.
- **The builder, the league's rates and the simulator are handed in**, so a test replays a day
  with stand-ins for the three. `tests/scheduler/run_helpers.py` has them.
- **Scored runs are never late.** One not started `late_after_minutes` after its cutoff is closed as
  missed and a news run takes its place, so a label always means its cutoff.
- **Failed requests don't fail the job.** It ends partial. The watch's `run_went_wrong` and
  `queue_waiting` read `state/run_queue.json`, which the two jobs write when the queue changes. Write it
  inside the visit that read the queue, so that an older look never takes the place of a newer one.
- **A start of the job first deals with what the last one left running** (`queue.recover`). A request
  whose run is in `output.projection_runs` is done. The pricer writes a run's row, projections and prices
  in one transaction, so a run with a row is a run that was priced, or one that failed its own checks and
  says so.
- `tests/integration/test_run_queue_day.py` replays a game day through the real react and run
  lanes.

## Backups and the Monday chain

`docs/restoring.md` is the guide for a person, and
`docs/decisions/2026-11-20-how-backups-and-restores-work.md` gives the reasons. For someone changing
the code:

- **A weekly job is a daily job with `on = "monday"`.** It is due for the last Monday that has come,
  so after a Monday asleep it runs once on the next morning awake, after the jobs it waits for have
  run for that Monday. It gets fresh tries each morning until it is done. A job that runs every day
  can't wait for one, and the jobs file is refused if it tries. One that waits for a job that runs every
  day needs `catch_up_days` to reach back the week, and the file is refused with fewer than 6.
- **The Monday chain** is the jobs named `monday_chain.<step>`. The refit step waits for the morning
  chain's update, the export step for its back up step, and the tidy step for the export.
- **The refit step is `swish refit {date}`**, a check and not a fit: the morning's update has made the
  week's fits, and the step simulates the next game with them and, if the run passes its checks,
  writes the week's version to `model.model_versions` as active. The new version asks for a run of
  every game in view. If the check fails nothing is made active and the runs say so in their records.
- **The weekly reference files are not a step here.** They are in Monday's plan, so the morning
  chain's collect step fetches them, and a Monday slept through is made up the next morning.
- **The target is never created.** `backup.missing` says why it can't be used. A folder
  inside the home it is a copy of can't be. A step with no target
  reports itself as partial with `report_run`, so it is not retried and holds nothing back, and the
  health summary's `backups` item carries the warning.
- **The back up step comes before the check step,** which waits for it, so the summary gives the age of
  that morning's copy.
- **A file iCloud Drive took off this Mac** leaves `.name.icloud` in its place up to macOS 13, and its
  own name with a mark on it later. `swish.common.files` knows both. The daily copy counts such a file
  as there, and a restore is refused.
- **Only the archive, the exports, the seed files, `features/`, `models/` and a bundle of the
  repository are copied.** A new folder under the data folder that can't be rebuilt needs a line in
  `backup.py` and in `docs/restoring.md`.
- **A new table in ops, model or output is exported without any change here.** `swish.db.exports`
  lists the tables from the database. A new schema that can't be rebuilt is added to
  `EXPORTED_SCHEMAS`.
- **The tidy step deletes dated folders under `logs` and `exports`, run folders and draft
  overrides.** A game's three scored runs are always kept, and so is its newest run until it tips. Only
  whole exports count as the ones to keep. A folder that can't be deleted is a line in the step's problems
  and stops nothing else. The kept runs are read between two short visits to the database.
  Anything else it should delete is added to `tidy.tidy` with a setting under `[tidy]` for how long
  it is kept.
- **The tidy step also runs the archive's `sync`** in live, which adds any saved file the database's list
  lacks. A save killed between its last two steps leaves one, and no other job would find it. Files the
  list has and the archive hasn't fail the step, like a file that no longer matches its hash. They fail a
  restore in the same way.
- `tests/scheduler/test_backup.py` restores a home folder from a backup and compares every table,
  and `tests/scheduler/test_weekly_jobs.py` holds the rules for a weekly job.

## Alerts, the morning message and the outside watcher

`deploy/README.md` has the setup for a person, and
`docs/decisions/2026-11-20-how-alerts-reach-the-phone.md` gives the reasons. For someone changing the
code:

- **The watch job is `swish watch`,** every minute in the react lane. It runs the checks in
  `watch.CHECKS`, hands what they found to `alerts.record`, and sends what `alerts.to_send` returns.
  A check that breaks is reported and leaves its alerts as they are.
- **Adding a check** is a function that takes the runtime, the time and the alerts file and returns
  `Problem`s, added to `CHECKS` under its family name. The part of a problem's key before the first slash
  is its family, and `record` closes an open alert of a family that was checked and not found again. A
  message that names a time names when the problem began: one that changes each minute would send the
  alert to the database each minute. A check reads files only, so the watch works when the database
  doesn't. The `parse_failed` check reads the list the parse commands keep in `state/parse_failures.json`
  for that reason, and `pricing_failed` the run log, where the pricer's job ends partial when a run fails
  its checks.
- **A problem has a level:** `now` goes to the phone, `morning` waits for the morning message, `log`
  is only shown. A check may raise or lower the level of a problem that is still open.
- **The alerts file is the truth** and `ops.alerts` is a copy, loaded when an alert changes.
  `alerts.changing` holds the file's lock, so the watch job and the morning message can't write over
  each other.
- **Nothing is sent while nothing can be reached.** `sources_unreachable` keeps its alert open after
  the network is back until the phone has been told, and the problems that follow from the same hour,
  such as a missed snapshot, stay at `morning`. That is how an hour without a network sends one alert.
- **The alerts file is saved before each message goes,** with `alerts.save`, so that what was sent is
  known whatever stops the program, and nothing is sent that couldn't be remembered.
- **The health summary is `swish health DAY`,** the chain's check step. A new item is a function in
  `health.ITEMS`. The items read one copy of the database between them, through `health._reading`. The
  morning message, a daily job in the react lane at 7:30 AM Eastern, reads the
  summary's file, so it goes out even when the database can't be opened.
- **`status.healthchecks_lines` shows the outside watcher** from `state/pulse.json`: the last signal to
  each check and the day the game-day check is paused for, which the next signal clears. The fetch and
  bulk lanes both write it, each through `pulse._note`, which reads the file again under its lock once
  the signal has gone. The doctor checks the addresses themselves.
- **A signal that fails, or a pause, fails the `pulse` job,** so the run log has it, and `job_failing`
  after 15 minutes. While nothing can be reached that alert stays at `morning`, as the timed pulls' does.
- **Keys and addresses never reach a log.** `web.py` raises errors that name the service and nothing
  else, and follows no redirect, which would take the keys along, and the messages file holds each
  message's words and whether it went.
- **No test reaches Pushover or healthchecks.io.** `tests/conftest.py` blocks the network, and a test
  puts `FakeWeb` over `scheduler.cli.web`. `tests/integration/test_an_hour_without_a_network.py`
  replays a game day with an hour's outage through the real fetch and react lanes.

## Cron and the laptop

`deploy/README.md` has the steps for a person, and
`docs/decisions/2026-11-20-how-cron-starts-the-lanes.md` gives the reasons. For someone changing the
code:

- **The crontab lines are worked out in `swish.common.cron`**, so that the doctor, which can't import
  from here, checks the same text that `swish cron install` writes. A line in any other form counts as
  missing, and a second install replaces the whole block between its two marks.
- **The fetch lane's jobs never open the database.** `collect timed --no-load` saves files and writes
  the plan's record of tries. The react lane's `collect load-logs --changed` then lists the files and
  loads the pull log for the days whose files changed. A new job for the fetch lane must keep to this.
- **`keep_awake` is a job like any other**, first in the fetch lane. Each minute it asks for 150
  seconds awake if `awake.reason_to_hold` gives a reason, so there is nothing to stop or clean up.
- **No test touches the real crontab, wake schedule or `caffeinate`.** `tests/conftest.py` stands in
  for all three, and for the network. A test that wants one puts its own stand-in over it.

## Deploy

`docs/deploying.md` is the guide for a person, and `docs/decisions/2026-11-19-how-a-deploy-runs.md`
gives the reasons. For someone changing the code:

- **Two halves.** `begin` runs from the working clone and ends by starting `swish deploy-staged` in the
  test copy, which runs `finish`. Only `finish` touches the live copy, so a change to the steps takes
  effect in the deploy of the commit that holds it.
- **Keep the handover small.** The start passes the commit, the wait and `--check`, and names the test
  copy in `SWISH_DEPLOY_STAGE`. An older working clone must still be able to start a newer `finish`.
- **Nothing here writes under `data/live`.** The live copy's own `swish` does, started with
  `SWISH_ENV=live` and `SWISH_DEPLOYING=1`, which lets it start during the hold.
- **Every outside command goes through one `Shell`.** The tests run git for real against a stand-in for
  GitHub, and stand in for uv, pytest and each copy's `swish`.
