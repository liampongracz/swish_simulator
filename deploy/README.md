# deploy

The crontab lines and the setup notes for the live copy, `~/projects/NBA_SIM/swish_sim_live`.

Cron runs only the live copy, with `SWISH_ENV=live`. The live copy only moves to a new commit through
`uv run swish deploy`, typed in the working clone. `docs/deploying.md` explains what a deploy does and
what to do when one stops.

The crontab lines arrive with the scheduler's lanes. Design: [Scheduler](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.6kw4h0apl3z0).

## Making the live copy

This is done once on a Mac. The live copy is a second clone of the repository, beside the working clone:

```
git clone https://github.com/liampongracz/swish_simulator.git ~/projects/NBA_SIM/swish_sim_live
cd ~/projects/NBA_SIM/swish_sim && uv run swish deploy
```

The first deploy builds the live copy's environment, creates the folders under `data/live`, builds the
live database from the migrations and loads the seed files. Nothing is typed inside `swish_sim_live`.

## Rules for the live copy

- **Never edit it.** A file changed there stops every live program at its next start, and stops the next
  deploy until the file is put back. Make the change in the working clone and push it to `main`.
- **Never run `git` or `uv` in it by hand.** The deploy command moves it, and rebuilds its environment
  with `uv sync --locked --no-dev`.
- **Start its programs with the full path and the environment**, as cron does:
  `SWISH_ENV=live ~/projects/NBA_SIM/swish_sim_live/.venv/bin/swish doctor`.
