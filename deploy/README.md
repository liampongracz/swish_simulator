# deploy

The crontab lines and the setup notes for the live copy, `~/projects/NBA_SIM/swish_sim_live`.

Cron runs only the live copy, with `SWISH_ENV=live`. The live copy only moves to a new commit through the
deploy command, which runs the tests, pauses the lanes, migrates the database, moves the copy to the
pushed commit, rebuilds its environment from the lock file and resumes. Each deploy is tagged.

These arrive with the scheduler's build steps. Design: [Scheduler](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.6kw4h0apl3z0).
