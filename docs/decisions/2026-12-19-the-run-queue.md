# The run queue

Decided 2026-12-19, building the scheduler's step J7 from Liam's Step 1 plan and the design's
Scheduler tab: the run queue, the scored cutoffs, the news runs, the daily update on the live chain
and the Monday refit. Each choice below is where the plan left room, or where the code that was
already there asked for something other than the plan's words.

The code is `swish.scheduler.queue`, `request_runs`, `projection_runs` and `refit`, migration 0023,
the settings `RunsSettings` in `swish.common.settings` and the table `[runs]` in `config/jobs.toml`,
the jobs `request_runs`, `projection_runs`, `morning_chain.update` and `monday_chain.refit`, and
additions to `watch`, `health`, `status` and `tidy`. Outside the scheduler: `Context.inputs_hash` in
`swish.features.context`, `kept_rates` in `swish.simulator.league`, and the pricer's `update`.

## The queue

- **Every run is a row in ops.run_requests.** A request has a kind (morning, afternoon, pre_tip,
  news or what_if), a status and, once it is taken, the run it made. The statuses are waiting,
  running, done, skipped, replaced, missed and failed, and each closed request says why in its
  message.
- **Two jobs, in two lanes.** `swish request-runs` runs every minute in the react lane, after the
  parsers and the pricer have had the minute's files and before the watch. It writes requests and
  simulates nothing. `swish run-projections` runs every minute in the run lane and works through
  them. The react lane therefore never waits for a simulation, and a slow run can't delay an alert.
- **Order.** A what-if request first, then the scored runs by cutoff, then news by the game's tip.
  A what-if is a person waiting at the screen. It is claimed first and, until the overrides page is
  built, fails with a message that says so.
- **One waiting news request per game.** A second change to a game folds into the request already
  waiting and adds its reason, so five changes in a minute make one run. A new scored request
  takes the place of the game's waiting news request, which is closed as replaced, when the news
  was asked for at or before the scored run's cutoff: the scored run reads all of it. News that came
  after the cutoff keeps its own request, since the scored run won't see it (after review).
- **A news run's cutoff is the minute it is taken**, not the minute it was asked for, so it reads
  everything that arrived while it waited.
- **A request the lane was stopped on is taken up again once.** A request found running at the
  job's start belongs to a program that died. It is put back to waiting the first time, and failed
  the second, so a run that kills its lane can't hold the queue for the night.
- **Only one program works through the queue.** The job holds a lock file for as long as it works,
  and a second start says the queue is busy and ends. The lane's own lock already gives this for
  cron. The file is for a job started by hand.
- **The queue's state for the files-only readers** is `state/run_queue.json`: what is waiting, what
  is running, and the requests that went wrong in the last 25 hours. The watch and `swish
  status` read it and never open the database. The plan named it `run_queue_status.json`. It is
  written only when it changes.

## The scored runs

- **The cutoffs are `swish.common.runs.cutoff_of`'s**, the function the backtests use, so a live
  morning run and a backtest's are at the same instant by construction.
- **All three are always made**, changed or not. They are what live scoring compares, and a game
  with a missing label can't be scored at that cutoff.
- **A scored run starts when its files are read, or five minutes after its cutoff.** The timed
  pulls planned for the cutoff's minute, for the game or for the whole slate, must have reached an
  end, and every file they saved must be parsed. Past `start_within_minutes` it starts with what
  there is. The collectors' record of tries keeps a file's path below the archive, and
  ops.source_files below the data folder, so the paths are put in the manifest's form before they
  are compared (`archive.manifest.path_in_manifest`, after review: compared as they were, no file
  ever counted as read and every scored run waited the full five minutes).
- **A scored run not started fifteen minutes after its cutoff is missed.** The laptop was asleep or
  the lane was stopped. A run made an hour late would carry the morning's label and an hour of
  later news, which is the leak the cutoffs exist to prevent. The request is closed as missed, a
  news run of the game is asked for with the reason `late` if the game can still be run, and the
  watch raises it to the phone.
- **A first start asks for nothing from before it.** The job's state file keeps the moment it first
  ran, and a cutoff before it gets no request. Without this the first deploy would mark every
  cutoff of the day as missed.

## The news runs

- **What asks for one:** a change in a game's injury listings, posted lineups, referees or tip
  time, for a game that tips within `news_days`. The job keeps a short hash of each in
  `state/request_runs.json` and compares. The first sight of a game stores its hashes and asks for
  nothing. **New odds never ask for a run.** The pricer prices the stored run against them, in
  under a second.
- **Two more reasons.** A new active model version asks for a run of every game in view that has
  been run (`model_version`), which is how a check made later in the day brings the games already
  run onto the new fits. A game not yet run waits for its morning run, so the Monday check at
  about 6 AM starts no run before the first cutoff (after review: it asked for every game within
  two days, 15 to 25 full runs at dawn that the morning runs then made again). A morning update
  that finishes after a game was already run that day asks for it again (`features`), and so does one that
  a person runs again later in the day (after review).
- **A news run of a game that hasn't changed is skipped.** The plan compared the context's hash
  with the last run's. That hash includes the cutoff, and one value, the age of the injury report
  in hours, moves with the clock, so the two hashes never match and nothing would ever be skipped.
  `Context.inputs_hash` is the same hash without the cutoff and without the values listed in
  `CLOCK_VALUES`. A run stores a signature under `inputs` in its record's checks: the inputs hash,
  the league's rates, the overrides in force, the simulation count, the code's commit, the versions of
  the fitted models, and the names of what was out of date. The last two were added after review: a run
  made on a Monday before the fits had passed their check already reads the new fits, so the run asked
  for once they passed had the same signature, was skipped, and the game's newest run went on saying
  that its fits weren't checked. A news request whose signature equals the game's newest run's is
  closed as skipped and names that run.
  A test holds the real builder to this: the same inputs hash at two cutoffs, a different one when
  a status changes.
- **A game's injury listings are those of the newest report of its day,** and not of the newest report
  that lists the game (after review). When the last player listed for a game is cleared, the next report
  has no row for it at all, and by the older rule nothing seemed to have changed.
- **The skip costs a build and no simulation.** The features are built to know whether they
  changed. That is a second or two with the week's fits on disk.

## Making a run

Since 2026-12-29 the job plays several games at once, and the visits, the shadow runs and what is taken
around a cutoff are as [several games at once](2026-12-29-several-games-at-once.md) has them.

- **Two short visits to the database, and none while simulating.** The first claims the request,
  builds the context and reads the league's rates and the overrides in force. The simulation runs
  with the database closed. The second prices the run and closes the request. The fetch and react
  lanes get the database between the two.
- **The league's rates are kept in a file**, `models/league_rates/`, by `kept_rates`. They are last
  season's and don't change during one, and reading a season of box scores for every run would
  hold the database for seconds each time.
- **They are the regular season's, for every kind of game**, as in the backtests, the command line
  and the refit. A preseason game has no preseason before it with play-by-play, and the playoffs'
  are a few dozen games that the simulator wasn't reconciled on (after review: a run asked for the
  game's own kind).
- **Where they have to be counted, it is from the working copy**, between the claim's visit and the
  build's, by `refit.league_rates`. A finished season is all in the copy, so the count never holds
  the live database. With no working copy yet, they are counted on a visit of their own (after
  review: the count ran inside the visit). The refit counts them afresh the same way, after its
  visit; on a Monday the update has just made the copy.
- **A run that fails its checks is kept and its request fails.** The folder stays for whoever looks
  into it, nothing of it is priced, and the queue moves on to the next request. A game whose
  features can't be built fails alone in the same way.
- **A run whose pricing fails a check has no row.** Its folder stays and the request's message names it.
  Everything the pricer writes of a run goes in one transaction, after the checks (after review: the row
  went first and said that the run had passed, so a run without a price became its game's newest).
- **A request whose run was priced is done**, though the lane stopped before it was closed. The next start
  closes it and doesn't make the run again (after review: a scored run whose shadow run was still to come
  was made twice, or called missed after fifteen minutes with a news run in its place).
- **The job stops taking requests after `stop_after_seconds`**, fifteen minutes, so the run it is
  on ends before the run lane's time limit. The next minute's start goes on from there.
- **Failed requests don't fail the job.** The job ends as partial and says how many failed. A job
  that ended with an error would be retried by its lane, and the queue already holds what is owed.
  The watch reads the failures from the queue's file.
- **Stale inputs are written on the run.** A run made before the day's update finished says its
  features were out of date, and a run made on fits that haven't passed the Monday check says that.
  Both go in the record's `stale_inputs`, as the design asks, and the run is made again once the
  update or the check is done.
- **Shadow runs are not built.** The plan's dormant hook for a second run without overrides needs a
  way to build a context that ignores them, and the builder has none. The overrides in force are
  recorded on each run. The shadow run arrives with the overrides package. Built on 2026-12-21:
  [overrides and the UI](2026-12-21-overrides-and-the-ui.md).

## The update and the refit

- **The update is on the live chain**, as `morning_chain.update`, at stage 2. The `working_copy`
  job is gone, since the update makes the copy. The check step waits for the update. Two things
  follow that weren't true before: a morning whose parse step failed gets no fresh working copy
  until it passes, and a morning whose update can't build one game ends that step with an error,
  so the health summary and the signal to healthchecks.io wait for its retries.
- **The refit step is a check, not a fit.** The first update of a week already makes the week's
  fits (`2026-12-08-the-daily-update.md`). `swish refit` reads them back, simulates the next game
  of the schedule 200 times with them, and if the run passes its checks writes the week's version,
  `ff_<feature set>_<Monday>`, to model.model_versions as the active `fitted_features`. The new
  version is what asks for a run of every game in view.
- **A failed check can't roll back.** The plan kept last week's fits in use when the refit fails.
  The fits are kept by their Monday and a build reads the week of its cutoff, so there is no switch
  that makes a Wednesday build read last week's. What a failed check does: nothing is made active,
  every run until it passes says so in `stale_inputs`, and the health summary's `model` item
  warns each morning. The numbers are this week's, unchecked, and marked as such.
- **Before the first Monday** there is no active version, so runs carry the mark and the `model`
  item warns. `swish live run monday_chain.refit` after the first deploy checks the week's fits at
  once.

## The pricer

- **A scored run overtaken before it was priced.** The pricer prices the newest run of a game
  against each new snapshot. A morning run is priced for its flags against the first snapshot at or
  after its cutoff. If a news run of the game lands between the morning run and that snapshot, the
  morning run is no longer the newest and was never priced against it. `update` now also prices a
  morning or afternoon run that isn't the newest against a new snapshot taken between its cutoff
  and `stand_in_minutes` after it.
- **Not done here:** pricing the earlier scored runs against the closing line. Live scoring by
  cutoff needs it, and it belongs with the nightly scoring step.

## Watching it

- **Two checks in the watch.** `run_went_wrong` raises one alert for each request that failed or
  was missed in the last 25 hours: a scored run goes to the phone now and a news run waits for the
  morning message. (It was twelve hours before the review, so a news run that failed before 7:30
  PM was closed before the message that should have named it.) `queue_waiting` goes to the phone
  when a request has waited longer than `queue_wait_minutes` past the time it was due to start.
  (Since 2026-12-29 a scored run has a limit of its own, `scored_wait_minutes`.)
- **Two items in the health summary.** `runs` counts yesterday's scored runs made, missed and
  failed, and fails on any missed or failed. It warns on a failed news run, on a run that waited
  too long, and on a request of yesterday still waiting or running in the morning (after review).
  What-if runs are counted apart and judged by nobody. `model` says whether the week's fits have
  passed their check.
- **`swish status` shows the queue**: what is running, what waits and since when, and what went
  wrong.

## Tidy

The three scored runs of every game are kept for the season. A news run's folder is deleted two
days after it ran, once its game has tipped or a later run has overtaken it. Only a run that was
priced and passed its checks overtakes one (after review): until then the pricer goes on pricing
the run before it, from the games in its folder. A what-if run's folder and a draft override are
deleted after seven days. A news run that a kept what-if run is compared with is kept as long as
the what-if is. The rows in output.projection_runs stay, with their folder marked as gone.

## What is tested

`tests/integration/test_run_queue_day.py` replays a game day minute by minute through the real react
and run lanes, with the builder and the simulator stood in for: every scored run starts within five
minutes of its cutoff, an unchanged game is skipped, five changes in a minute make one run, a scored
run slept through is missed with a news run in its place, and new odds price the stored run and
cause none. One test in `tests/scheduler/test_projection_runs.py` runs the real builder's context
through the real simulator.

## Still to measure

On the laptop, in dev, before the first deploy: the time of `swish features update --stage 2` on a
full slate, and the time of one stage 2 run at the live simulation count. Fifteen games three times
a day plus news runs all go through one lane, one at a time. If a run takes more than about a
minute, the pre-tip runs of a busy night will queue, and `queue_waiting` is the alert that will say
so.
