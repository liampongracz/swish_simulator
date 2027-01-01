# How the lanes run jobs

Decided 2026-11-20, while building scheduler step J2: the lanes, the jobs file, lane locks, time limits
and the run log. The Scheduler tab says what the lanes do. This note records the choices it left open.

## The run log is files first

The design says the fetch lane writes its lines to a file and the react lane loads them. All four lanes
do that. Each one adds a line to a file under `state/job_runs` when a job starts and another when it
ends, and decides what is due from those files alone.

- No lane waits for the database before it knows what to do, and a failed migration can't stop the
  morning chain from starting.
- `ops.job_runs` is a copy, loaded by the react lane's `load_run_log` job. It can be emptied and rebuilt
  with `swish load-run-log --all`, like the pull log.
- A line that can't be read, such as half a line left by a power cut, is passed over. The run it belonged
  to has no end, so it is closed like any other run that was cut short. `swish status` names the line.

## A job runs inside its lane's program

A lane runs each job's command through the same `swish` command a person types, without starting a
second program.

- A test hands a lane a clock it sets and replays a whole day in seconds, which is how step J2 is
  tested.
- A command can tell its lane what it did with `report_run`, which is how `rows_written` is filled.
- The cost is that a job can't be stopped alone. At the lane's time limit the whole program ends itself,
  which is what the design asks for. The job is logged as timed out first.

## The morning chain is jobs in the jobs file

Added with step J5. The chain has no code of its own. Each step is a daily job in the bulk lane named
`morning_chain.<step>`, due at 6:00 AM, that names the steps it waits for. The rules above then give
the design's behaviour: a step that fails holds back only the steps that wait for it, and after days
asleep each missed day gets its steps, oldest first.

The collect step is `swish collect daily`, which already catches up by itself: it plans from the first
day that isn't complete. The lane still starts it once for each missed day. The first start does all
the fetching, and each later one costs one schedule request. That is kept, because the steps that come
later, such as parsing a day's games, wait for the collect step of their own day and need its row.

## "Left for the next morning"

The design says a failed step is tried again after 5, 15 and 60 minutes, and then left for the next
morning. Built, that is:

- A daily job has one set of tries each day: the first, and one after each wait in `config/jobs.toml`.
- A new set begins each time the job's time comes round. So a job that was given up on Tuesday is tried
  again on Wednesday morning for Tuesday, before Wednesday's own run, for as long as Tuesday is within
  `catch_up_days`.
- A weekly job is due for the last time its day came, whatever `catch_up_days` says, and the run log is
  read back that far. If it waits for a job that runs every day, `catch_up_days` must be 6 or more: after a
  Monday asleep that job would otherwise not be run for the Monday, and the weekly one would wait until
  the next. The jobs file is refused with fewer. (After review, F-031.)
- A job that waits for one that was given up gets one line saying it was skipped, each day that happens.
  It is not skipped while the other job still has tries left.

## What counts as a try

- **A job whose lane was killed, or that ran out of time, is tried again at the lane's next start.** It
  did nothing wrong, so it doesn't wait 5 minutes. It still counts as one of the day's tries, so a job
  that hangs every time is given up after four.
- **A try made by hand with `swish run` counts when it succeeds and is ignored when it fails.** Fixing
  something by hand never uses up the scheduler's tries, and a job done by hand isn't run again.
- **`partial` counts as done.** A job that reports part of its work held back, such as one game that
  failed its test, lets the jobs that wait for it start.

## Jobs due every minute are quiet

A job due every minute would add 1,440 rows a day for each lane. Its run is written down only when it
failed, or when it says it did something through `report_run`. What it printed is kept in memory until
then, and goes to a log file only with the row.

## No mornings from before the start

The first start of a lane in a data folder records the day in `state/job_runs/_first_day`. No daily job
is caught up for a day before it. Without that, a new setup would begin by running a week of mornings
that never happened.

## Still to come

- The crontab lines, which test for the deploy's hold file before starting Python (step J4).
- Alerts when a job is given up or a lane stops starting (step J6). `swish status` shows both for now.
- A job's own alert level, and the rules for the run queue (steps J6 and J7).
