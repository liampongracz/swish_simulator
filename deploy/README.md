# deploy

The crontab lines and the setup notes for the live copy, `~/projects/NBA_SIM/swish_sim_live`.

Cron runs only the live copy, with `SWISH_ENV=live`. The live copy only moves to a new commit through
`uv run swish deploy`, typed in the working clone. `docs/deploying.md` explains what a deploy does and
what to do when one stops.

The crontab lines are not kept in a file here. `swish cron install` works them out from where the home
folder is and writes them, so they can't drift from the code. Design: [Scheduler](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.6kw4h0apl3z0).

## Making the live copy

This is done once on a Mac. The live copy is a second clone of the repository, beside the working clone:

```
git clone https://github.com/liampongracz/swish_simulator.git ~/projects/NBA_SIM/swish_sim_live
cd ~/projects/NBA_SIM/swish_sim && uv run swish deploy
```

The first deploy builds the live copy's environment, creates the folders under `data/live`, builds the
live database from the migrations and loads the seed files. Nothing is typed inside `swish_sim_live`.

## Starting the lanes

This is done once on a Mac too, after the first deploy. All of it is typed in the working clone.

```
cd ~/projects/NBA_SIM/swish_sim
uv run swish cron install                             # shows the four lines and asks before it writes them
sudo pmset repeat wakeorpoweron MTWRFSU 05:55:00      # the laptop wakes each morning. Asks for your password
uv run swish doctor                                   # "cron" and "wake" should both say OK
uv run swish live status                              # a minute later: each lane "last started" seconds ago
```

- **What cron gets.** Four lines, one for each lane, between two marks. Each starts
  `swish_sim_live/.venv/bin/swish lane NAME` every minute with `SWISH_ENV=live`. No job time is in the
  crontab: the lanes read `config/jobs.toml` and decide what is due. Lines of your own are left alone.
- **macOS may ask** whether Terminal may change the crontab, the first time. Allow it.
- **What starts happening.** At 6:00 AM Eastern, or at once if that has passed, the bulk lane runs the
  morning chain: `swish collect daily`, the parse step, and the daily update, which builds the day's
  features and makes the working copy of the database. From then on the react lane asks for each
  game's projection runs at their cutoffs and the run lane makes them.
  The fetch lane makes the timed pulls due at each minute and saves them under `data/live/archive`,
  and the react lane lists them in the live database.
- **It spends Odds API credits.** The live copy always may. Once the collect step has saved a
  schedule, the timed pulls include the day's odds and prop snapshots, about 230 credits for a day
  with two games, and each morning's collect step buys back yesterday's missed labeled snapshots at 30
  credits each. To start the lanes without that, run `uv run swish live pause bulk` before
  `uv run swish cron install`. With no schedule saved, the fetch lane collects the injury reports
  only, which cost nothing. `uv run swish live resume bulk` then starts the rest.
- **What the lanes print** goes to `data/live/logs/cron.log`: one line for each run they wrote down.
  Each job's own output is in `data/live/logs/<day>/`.
- **The wake time** is the one in `config/jobs.toml` under `[laptop]`. macOS allows one repeating wake.
  After it the fetch lane holds the laptop awake for 20 minutes, and on a game day until ten minutes
  after the last timed pull, which is just after the last tip. That works on power with the lid open.
  A lane that is running a daily job also holds it until the job ends.

To stop everything for a while, pause the lanes. To stop cron starting them at all, take the lines out.

```
uv run swish live pause --all      # every lane, the fetch lane too. A job that is running finishes
uv run swish live resume
uv run swish cron remove           # the four lines come out, and yours stay
```

A deploy needs neither: while it holds the live copy the cron lines start nothing.

## Setting up the alerts

Until this is done the lanes still watch for problems, and `uv run swish live status` lists them, but
nothing reaches the phone and nothing outside the laptop notices when it goes quiet.

**Pushover**, which sends the alerts and the morning message to the phone:

1. Install the Pushover app on the phone and make an account. The account page at pushover.net shows
   "Your User Key".
2. On pushover.net choose "Create an Application/API Token", name it `swish`, and copy its token.
3. Put both in `~/projects/NBA_SIM/settings/config.toml`:

```
[pushover]
app_token = "the application's token"
user_key = "your user key"
```

**healthchecks.io**, which emails when the laptop goes quiet:

1. Make an account at healthchecks.io and add two checks to its project.
2. "swish morning chain": a simple schedule with a period of 1 day and a grace time of 6 hours. The
   chain signals at about 6:10 AM Eastern, so a morning without one brings an email around noon.
3. "swish game day": a period of 5 minutes and a grace time of 15 minutes. On a game day the fetch
   lane signals every 5 minutes from 9:00 AM Eastern to the last tip, so 20 minutes of quiet brings
   an email. After the last tip swish pauses this check, and the next game day's first signal starts
   it again.
4. Under the project's Settings, create an API key (the read-write one). swish uses it only to pause
   the game-day check. Without it the check is never paused and emails every evening.
5. Add each check's ping address and the key to the same settings file:

```
[healthchecks]
morning_chain_url = "https://hc-ping.com/the-first-check's-id"
game_day_pulse_url = "https://hc-ping.com/the-second-check's-id"
api_key = "the project's API key"
```

Then try all of it. The settings file is read at each start, so there is nothing to deploy or restart.

```
uv run swish live alerts --test    # a test message on the phone, and a signal to each check
uv run swish live alerts           # the problems that are open now
uv run swish live health           # today's health summary
```

- **What goes to the phone at once:** a lane cron has stopped starting, a daily job that failed its
  last retry, a job due every minute that has failed for 15 minutes, a labeled odds snapshot that was
  missed, a host stopped for three hours, Odds API credits under the reserve, and less than 20 GB of
  free disk. Each is sent once, and once more each day while it lasts.
- **At most three messages an hour.** When more problems are waiting, the third gives their count.
- **Nothing between 11:00 PM and 7:30 AM Eastern.** What is still open then is in the morning message.
- **The morning message goes every day at 7:30 AM Eastern,** one line on a good day. A morning
  without it means the laptop was asleep or the react lane isn't running.
- **An hour without a network is one message,** sent when the network is back, since nothing can be
  sent before. healthchecks.io's email is what arrives while it lasts.
- **A test signal starts the game-day check,** so outside game hours `alerts --test` pauses it again
  and says so.
- **Use each check's address with the long ID in it** (the UUID), not the one with a name (the slug).
  Signals to a named address arrive, but swish can't pause the check by it. `uv run swish live doctor`
  says so if one was pasted, and what else of the two checks isn't set.
- **Pushover can be left out.** The doctor lists its keys as not set and nothing fails.
- **`uv run swish live status` ends with what healthchecks.io last got:** when the morning chain and the
  game day were last signaled, and the day the game-day check is paused for.
- The times and limits are in `config/jobs.toml` under `[alerts]`. Every message made for the phone,
  sent or not, is in `data/live/logs/<day>/messages.jsonl`.

## Setting up the backup

Until this is done the archive has only the copy on this laptop, and the morning message says so every
day. Pre-game files can't be fetched again, so this is worth doing before the first game day.

1. **Choose a folder outside the laptop's own data** and create it once by hand. swish never creates
   it, so that an unplugged drive can't turn into a folder on the laptop's disk. A cloud-synced folder
   is copied to every morning without anyone present. An external drive is copied to only on the
   mornings it is plugged in.

   ```bash
   mkdir -p "$HOME/Library/Mobile Documents/com~apple~CloudDocs/NBA_SIM_backup"   # iCloud Drive
   ```

   A folder in iCloud Drive must also stay on this Mac: in Finder, right-click it and choose **Keep
   Downloaded**. Otherwise macOS takes files that haven't been used off the disk when it runs short of
   room. A restore then has to download each one, and up to macOS 13, where a hidden `.name.icloud` file
   is left in its place, it is refused until they are all back.

   A folder on this Mac's own disk works too, such as `~/projects/NBA_SIM_backup`. It covers a deleted or
   damaged file, and not a lost laptop or a failed disk. It must be outside `~/projects/NBA_SIM`.

2. **Name it in `~/projects/NBA_SIM/settings/config.toml`:**

   ```toml
   [backup]
   target = "~/Library/Mobile Documents/com~apple~CloudDocs/NBA_SIM_backup"
   ```

   `uv run swish live doctor` then says whether the folder is there, is outside the home folder and can
   be written to.

3. **Make the first copy and run the restore drill:**

   ```bash
   uv run swish live backup daily
   uv run swish live backup weekly
   uv run swish live backup status
   uv run swish live backup restore --to ~/projects/NBA_SIM_restore_drill
   rm -rf ~/projects/NBA_SIM_restore_drill
   ```

   The restore should end with `Every one of the N tables matches the original as it was at the export.`
   `docs/restoring.md` explains each step and what to do when it doesn't.

4. **Check the next morning that cron could write there too.** `uv run swish live status` should list
   `morning_chain.back_up` with a count of files copied. macOS guards iCloud Drive and external
   drives, and a program started by cron may be refused where the same command typed in Terminal is
   allowed. If the step failed with `Operation not permitted`, or says the folder isn't there although
   it is, give `/usr/sbin/cron` Full Disk Access in System Settings, under Privacy & Security.

The whole backup is the size of `data/live/archive` plus eight weekly exports, so check that the target
has room for it as the archive grows. `uv run swish live archive status` gives the archive's size.

## Rules for the live copy

- **Never edit it.** A file changed there stops every live program at its next start, and stops the next
  deploy until the file is put back. Make the change in the working clone and push it to `main`.
- **Never run `git` or `uv` in it by hand.** The deploy command moves it, and rebuilds its environment
  with `uv sync --locked --no-dev`.
- **Start its programs through `uv run swish live`**, typed in the working clone, such as
  `uv run swish live status`. It runs the live copy's own `swish` with `SWISH_ENV=live`, as cron does.
