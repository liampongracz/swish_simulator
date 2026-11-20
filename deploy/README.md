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
- **What starts happening.** The fetch lane makes the timed pulls due at each minute and saves them
  under `data/live/archive`, and the react lane lists them in the live database. Until the live copy
  has fetched a schedule, those are the injury reports only, which cost nothing. Once it knows the
  day's games it also polls the lineups file and the referee page and buys the odds snapshots, which
  spend Odds API credits.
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

## Rules for the live copy

- **Never edit it.** A file changed there stops every live program at its next start, and stops the next
  deploy until the file is put back. Make the change in the working clone and push it to `main`.
- **Never run `git` or `uv` in it by hand.** The deploy command moves it, and rebuilds its environment
  with `uv sync --locked --no-dev`.
- **Start its programs through `uv run swish live`**, typed in the working clone, such as
  `uv run swish live status`. It runs the live copy's own `swish` with `SWISH_ENV=live`, as cron does.
