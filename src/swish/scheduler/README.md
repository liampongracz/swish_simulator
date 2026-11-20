# swish.scheduler

Lanes, jobs, the run queue, alerts, the health summary and deploy.

- Design: [Scheduler](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.6kw4h0apl3z0)
- May import from: every folder above it, because it starts their commands.

**Status:** the deploy command, built ahead of the lanes. Cron and the lanes arrive with steps J1 to J4.

## What is here

| Module | What it does |
| --- | --- |
| `deploy.py` | `swish deploy`: tests a commit in a test copy, rehearses its migrations, then holds, moves and migrates the live copy. |
| `cli.py` | The scheduler's commands. |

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
