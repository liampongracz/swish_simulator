# Deploying

`swish deploy` moves the live copy, `~/projects/NBA_SIM/swish_sim_live`, to a commit on `main`. It is the
only way the live copy changes.

```
cd ~/projects/NBA_SIM/swish_sim
uv run swish deploy                     # the newest commit on main
uv run swish deploy --check             # test and rehearse only; nothing changes
uv run swish deploy --commit 51cb393    # an earlier commit on main: a rollback
uv run swish deploy --wait 3600         # wait up to an hour for running live programs to end
```

Merge the change to `main` on GitHub first. The working clone doesn't need to be on `main` or up to date
beyond having the deploy command: the commit is fetched from GitHub into the live copy and tested in a
fresh copy. A deploy takes a few minutes, nearly all of it the tests.

## What it does

| Step | What happens | If it fails |
| --- | --- | --- |
| 1. Fetch | `git fetch` in the live copy. The commit is the newest on `origin/main`, or the one `--commit` names if `main` holds it. | Nothing has changed. |
| 2. Test copy | A clone of that commit in a temporary folder, with its own environment built from `uv.lock`. From here on, the test copy's own code runs the deploy. | Nothing has changed. |
| 3. Tests | The fast tests, on every core at once, then the slow tests, one at a time, in the test copy. | Nothing has changed. |
| 4. Rehearsal | The commit's migrations and seed files are applied to a copy of the live database, in a temporary folder. | Nothing has changed. |
| 5. Hold | The file `~/projects/NBA_SIM/swish_sim_live.hold` is made. While it exists, no live program starts. The deploy then waits for the live programs that are running to end, for two minutes unless `--wait` says otherwise. | The hold is removed. Nothing has changed. |
| 6. Move | `git checkout` of the commit in the live copy, then `uv sync --locked --no-dev` there. | The live copy is put back at its old commit and let go, unless it was held before this deploy. |
| 7. Doctor | The live copy runs `swish doctor`, which also makes any missing folder under `data/live`. | The live copy is put back at its old commit and let go, unless it was held before this deploy. |
| 8. Migrate, seed and copy | The live copy runs `swish db migrate` and `swish db seed` on the live database, then `swish db copy`, which makes a fresh working copy for the long readers. | The live copy stays held at the new commit. See below. |
| 9. Let go | The hold file is removed. | |
| 10. Tag | The commit is tagged with the Eastern date and time, such as `deploy-2026-11-19-2032`, and the tag is pushed. | The deploy still counts. The message gives the command that pushes the tag. |

Steps 7 and 8 are the only ones that write under `data/live`, and they are the live copy's own program,
started with `SWISH_ENV=live`. The deploy command itself runs in dev and never writes there.

## When a deploy stops

Every message says what state the live copy is in. The common ones:

- **"The fast tests failed ..., so nothing was changed."**, or the slow tests. The test output is above
  the message. Fix the change, merge it and deploy again.
- **"... failed on a copy of the live database, so nothing was changed."** A migration works on an empty
  database and not on the real data. The live database was not touched. Fix the migration in a new commit.
- **"Still running after 120 seconds: ..."** A live program was still at work, such as a long collect
  typed by hand. Nothing was changed. Deploy again when it has ended, or pass `--wait` with more seconds.
- **"The live copy has files changed by hand ..."** Someone edited the live copy. The message lists the
  files and gives the command that sets them aside.
- **"The live copy is back at ... and running again."** The move or the doctor failed and was undone.
- **"The live copy is back at ..., and stays held ..."** The same, in a deploy that carried on from one
  that had stopped part way. The live database may still be part way too, so nothing starts from the live
  copy until a deploy has finished.
- **"... it stays held and nothing starts from it."** A migration or a seed file failed on the live
  database after passing its rehearsal, which should not happen. The live copy is at the new commit and
  the hold file is still there, so cron starts nothing. Running the deploy again once the cause is fixed
  finishes the job and removes the hold.

Ctrl-C ends a deploy in its own time: it waits for the command it is running to stop, and lets the live copy
go if nothing has moved. A deploy interrupted later than that, or by a closed lid, may leave the hold file
behind. Run the deploy again: it says it found the hold, carries on and removes it. Don't delete the hold
file by hand unless you know the live copy's code, environment and database belong together.

## Rolling back

`uv run swish deploy --commit <commit>` deploys an earlier commit on `main`, with the same tests and
rehearsal. The tags list what was deployed and when: `git -C ~/projects/NBA_SIM/swish_sim_live tag -n`.

A rollback can't cross a migration. The database is then newer than the earlier code, the rehearsal says
so, and nothing changes. The way back is forward: a new commit that undoes the change.

## What waits for a deploy, and what a deploy waits for

- **Live programs wait.** A live program started while the hold file exists ends at once with a message
  that says why. Cron starts each lane again a minute later.
- **A deploy waits for live programs.** Each live program lists itself under `data/live/state/running`
  while it works. A deploy starts its move only when that list is empty. The collectors' runs that take
  hours, such as a backfill, see the hold and end by themselves, so they needn't be stopped first. Start
  them again after the deploy.
- **The database viewer** is a live program too, while it is open. Close it before a deploy.
- **A deploy doesn't wait for the UI**, which is left running. While the hold file exists its pages say
  that a deploy is under way and ask the database nothing. Once the live copy has moved they ask for
  `swish live ui` to be stopped and started again, since the app still has the old code in memory.
