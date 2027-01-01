# How cron starts the lanes

Decided 2026-11-20, while building scheduler step J4: the fetch and react lanes around the collectors'
timed run, the crontab lines and the doctor's checks. The Scheduler tab says what the lanes do. This
note records the choices it left open.

## A command writes the crontab lines

The design has the crontab lines in the repository's `deploy/` folder. They are worked out by the code
instead, and `swish cron install` writes them.

- The lines hold this Mac's home folder, so a file in the repository could only hold a pattern for a
  person to fill in. The command fills it in and can't get it wrong.
- `swish doctor` compares the crontab with the same text, so a line that was edited, commented out or
  written by an older version shows up as missing.
- The lines sit between two marks. An install replaces what is between them and leaves every other
  line alone, and `swish cron remove` takes only them out.

Each line looks for the deploy's hold file before it starts Python, and sets `PATH` itself, because
cron gives a program almost none and the lanes need `git` and `caffeinate`.

## The fetch lane's pulls never open the database

The design says the fetch lane writes its log lines to files for the react lane to load. The
collectors' timed run already kept its plan and its record of tries in files, and loaded the database
when it finished. In a lane it now skips that load (`--no-load`), and the react lane loads instead.

- A load of a thousand games can hold the database for seconds at a time. A closing odds snapshot
  can't wait for it and can't be fetched again.
- The react lane's load looks at the size and the time of each day's two files and opens the database
  only when one changed. On most minutes it opens nothing.
- A pull whose status changes only because time passed, such as a poll that was missed, has no file
  change to show for it. The daily run's full load each morning picks those up.

The integration test replays a game day with the database's lock held from morning to night. Every
labeled odds snapshot is still fetched within a minute of its time.

## The laptop is held awake a minute at a time

macOS allows one repeating wake, which is set a few minutes before the morning chain. Nothing would
wake a laptop that went back to sleep for the evening's pulls, so on a game day it is kept from
sleeping instead.

- The fetch lane's first job each minute asks `caffeinate` for 150 seconds awake when there is a
  reason: the wake was less than 20 minutes ago, today's plan has timed pulls that haven't run out, a
  daily job is due or waits to be tried again, or a job named under `awake_for` in `config/jobs.toml`
  is still to come today. When the reason ends, the job stops asking and the laptop sleeps as it
  normally would.
- The last two came later (after review: at first only the wake and the plan held it). When the
  morning's collect run failed twice, as it does while the Wi-Fi comes back after a wake, the laptop
  slept before the third try and no plan was ever made, so the whole game day was missed. And on a day
  without games it slept before the morning message of 7:30, which is always meant to be sent.
  `awake_for` names that message and the afternoon's collect run. With the second, the laptop stays
  awake until about 1 PM on a day without games. It is held for them from the wake of the job's own
  day where the laptop is, so one taken west of Eastern still sleeps at night (after review).
- Nothing is left running to be stopped, and a crash can't leave the laptop awake for good.
- A lane that is running a daily job holds the laptop until its program ends, so the morning chain
  isn't cut off when the 20 minutes are up.
- This holds on power with the lid open. A closed lid sleeps whatever is asked. The outside watcher of
  step J6 is what notices that.

The injury reports go on all night and keep nothing awake. Tomorrow's daily run fetches the ones a
sleeping laptop missed, because the NBA keeps the files.

## `swish live` runs a command in the live copy

Asking how the live lanes are doing means starting the live copy's own `swish` with `SWISH_ENV=live`.
`uv run swish live status` does that from the working clone, so nobody types the long path or forgets
the environment, and the working clone's code never runs against the live data.
