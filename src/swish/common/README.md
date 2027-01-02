# swish.common

Paths, settings, the clock, logging and the environment guard. Only this folder knows where anything sits on disk.

- Design: [Repository layout](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.qmn354hhu5b0)
- May import from: Nothing else in swish.

## What is here

| Module | What it does |
| --- | --- |
| `environment.py` | The three environments (live, dev and test) and `SWISH_ENV`, which chooses one. Unset means dev. |
| `paths.py` | `Paths`: every folder and file swish uses, worked out from `SWISH_HOME` and the environment. `is_within`: whether a path is in a folder, however either is written. The Mac's disk takes capital and small letters for the same, and so does this. |
| `checkout.py` | Which copy of the repository is running, its commit, whether it has changes and whether the commit is on `origin/main`. |
| `guard.py` | Stops a live program unless it runs from a clean live copy at a commit on `origin/main`, and while a deploy holds the live copy. |
| `programs.py` | Which live programs are running, and the hold that keeps new ones from starting. The deploy command uses both. A program whose file is locked always counts as running, even if the file doesn't say whose it is. |
| `jobs.py` | `report_run`: how a command tells the lane running it how many rows it wrote, or that part of its work was held back. |
| `heartbeat.py` | `read_heartbeat` and `is_paused`: when cron last started a lane, and whether it is paused, read from the files the lanes leave. The scheduler and the UI both read them. |
| `names.py` | `first_name_first`: a name printed last name first, the other way around. The parsers match names with it and the UI prints the line that matches one by hand. |
| `odds.py` | `american_of`: a decimal price as American odds. |
| `files.py` | `clone_file`: copies a large file in moments on the Mac's file system, and leaves the file that was there if the copy fails. `write_whole`: writes a small file whole or not at all, also where two programs write it at once, and flushes it to the drive first if asked. `add_lines`: adds whole lines to the end of a file, one program at a time, and ends a line that a crash cut short. `flush_folder`: flushes a folder's list of names. `put_in_place`: puts a whole new folder where an old one is, and never leaves neither. Also the free disk space, and the files that are only in iCloud Drive and not on the Mac. |
| `settings.py` | The settings models and the one loader, which stops on an unknown key or a bad value. |
| `runtime.py` | `start()`, which does all of the above once and returns a `Runtime`. With `announces=False` a live program doesn't list itself as running, so a deploy doesn't wait for it: the UI alone starts that way. |
| `cron.py` | The crontab lines that start the four lanes from the live copy, and how to read the Mac's wake schedule. The scheduler's `swish cron` commands write the lines, and the doctor checks them. A crontab that can't be read is an error and never counts as an empty one. |
| `doctor.py`, `cli.py` | The `swish doctor` command. |
| `clock.py` | `Clock`: the time and a pause, which a test can set. `EASTERN` is the NBA's time zone. |
| `runs.py` | The three scored runs of a game day, morning, afternoon and pre-tip, and `cutoff_of`: the moment each projects a game from. It counts back from the tip in UTC, so a change of the clocks doesn't move it, and it refuses a tip without a time zone. The backtest walks by it, and a model fitted on past games reads them as they stood then. |
| `errors.py` | The errors swish raises on purpose, each with a message for a person. |

Logging arrives with the first component that needs it.

## How other components use it

- **A command gets a `Runtime`.** The `swish` command calls `start()` before any command runs and puts the
  result in `context.obj`. It holds `paths`, `settings`, `checkout` and `environment`. Nothing else reads
  `SWISH_ENV`, `SWISH_HOME` or a settings file.
- **Paths come from `Paths`.** No other module joins folder names together. A path that isn't there yet is
  added to `Paths`, not built where it is needed.
- **Everything that writes a file calls `paths.writable(target)` first.** It returns the path, or raises
  `WrongEnvironmentError` if the path is under another environment's data folder. This is what keeps a
  command in dev from writing under `data/live`. Reading another environment's data is allowed, because
  development reads raw files from the live archive.
- **A component adds its settings in `settings.py`.** It writes a model that names every key with its type
  and range, and adds it to `Settings` as a field named after its file: the field `collectors` is read from
  `config/collectors.toml`. A key without a place in a model stops the program, and so does a `.toml` file
  in `config/` without a field.
- **Another environment's data is read through `paths.for_reading(environment)`.** It gives that
  environment's paths, and refuses every write made through them. Asking those paths for any environment
  again gives paths for reading only.
- **Code that needs the time takes a `Clock`.** It never calls `datetime.now` or `time.sleep` itself, so a
  test can plan any day and never waits.
- **A key is a `Secret`.** Its value is never shown when settings are printed, logged or reported in an
  error.
