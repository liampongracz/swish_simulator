# swish.scheduler

Lanes, jobs, the run queue, alerts, the health summary and deploy.

- Design: [Scheduler](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.6kw4h0apl3z0)
- May import from: every folder above it, because it starts their commands.

**Status:** steps J2 to J6 and the deploy command. J3, the working copy of the database and the record
of long waits, lives in `swish.db`. The lanes run the jobs in `config/jobs.toml` and keep the run
log. Cron starts them from the live copy once `swish cron install` has run. The fetch lane makes the
collectors' timed pulls, and the bulk lane runs the morning chain, which so far is its collect step,
the health summary, the signal to healthchecks.io and the working copy. The react lane watches for
problems and sends alerts and the morning message to the phone. The run queue arrives with the
projections, step J7, and the backups with step J8.

## What is here

| Module | What it does |
| --- | --- |
| `lanes.py` | One start of a lane: the lock, the heartbeat, the pause mark, the time limit, and the loop that runs what is due. Also a job started by hand. |
| `due.py` | Which job a lane should start next, worked out from the jobs file, the run log and the time. Nothing is stored. |
| `run_log.py` | The run log as the lanes write it: a line when a job starts and one when it ends, in files under `state/job_runs`. |
| `job_runs.py`, `queries.py` | Loads those files into `ops.job_runs`, the database's copy. |
| `status.py` | What `swish status` shows. It reads only the files. |
| `awake.py` | Holds the laptop awake with `caffeinate`: after the morning wake, on a game day until the last timed pull, and while a lane runs a daily job. |
| `watch.py` | The watch job's checks: what is wrong at this minute. Each reads files only. |
| `alerts.py` | The alert rules: one alert for one problem, three messages an hour at most, quiet hours. The alerts file, and its copy in `ops.alerts`. |
| `phone.py`, `web.py` | Sends a message through Pushover and writes down every message made. `web.py` is the one place a request to Pushover or healthchecks.io is made. |
| `morning.py` | Builds the morning message from the open alerts and the health summary. |
| `health.py` | The daily health summary: one item each for pulls, credits, lanes, the morning chain and disk. Kept in a file and in `ops.health_checks`. |
| `pulse.py` | The two signals to healthchecks.io: the morning chain's, and the game-day pulse with its pause after the last tip. |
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
  runs, which is why `close_unfinished` is called after the lock is taken and nowhere else.
- **The time limit ends the whole program** with `os._exit`, after writing the job's end as timed out.
  The lock is held by the program, so it is freed with it.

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
- `tests/integration/test_morning_chain.py` runs the real collect step through the real bulk lane:
  two days asleep, and a morning without a network.

## Alerts, the morning message and the outside watcher

`deploy/README.md` has the setup for a person, and
`docs/decisions/2026-11-20-how-alerts-reach-the-phone.md` gives the reasons. For someone changing the
code:

- **The watch job is `swish watch`,** every minute in the react lane. It runs the checks in
  `watch.CHECKS`, hands what they found to `alerts.record`, and sends what `alerts.to_send` returns.
  A check that breaks is reported and leaves its alerts as they are.
- **Adding a check** is a function that takes the runtime, the time and the alerts file and returns
  `Problem`s, added to `CHECKS` under its family name. The part of a problem's key before the first
  slash is its family, and `record` closes an open alert of a family that was checked and not found
  again. A check reads files only, so the watch works when the database doesn't.
- **A problem has a level:** `now` goes to the phone, `morning` waits for the morning message, `log`
  is only shown. A check may raise or lower the level of a problem that is still open.
- **The alerts file is the truth** and `ops.alerts` is a copy, loaded when an alert changes.
  `alerts.changing` holds the file's lock, so the watch job and the morning message can't write over
  each other.
- **Nothing is sent while nothing can be reached.** `sources_unreachable` keeps its alert open after
  the network is back until the phone has been told, and the problems that follow from the same hour,
  such as a missed snapshot, stay at `morning`. That is how an hour without a network sends one alert.
- **The health summary is `swish health DAY`,** the chain's check step. A new item is a function in
  `health.ITEMS`. The morning message, a daily job in the react lane at 7:30 AM Eastern, reads the
  summary's file, so it goes out even when the database can't be opened.
- **Keys and addresses never reach a log.** `web.py` raises errors that name the service and nothing
  else, and the messages file holds each message's words and whether it went.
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
