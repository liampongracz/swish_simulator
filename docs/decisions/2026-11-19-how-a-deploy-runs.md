# How a deploy runs

Decided 2026-11-19, while building `swish deploy` (part of scheduler step J8, built first because the
backfill's import into live needs a live copy that can move).

## The commit being deployed runs its own deploy

`uv run swish deploy` is typed in the working clone, which may be on any branch with half-written
changes, the deploy code among them. So the working clone does only the start: it fetches, builds a test
copy of the commit in a temporary folder, and hands over. The test copy's code does the rest.

- The steps that move the live copy are then always code that is on `main` and about to pass its tests.
- The tests run on exactly the commit that goes live, with an environment built from its lock file, and
  not on whatever the working clone has checked out.

## The database is migrated after the live copy moves

The design lists "migrates the database" before "moves the live copy". Built that way, the migration
would be run by code outside the live copy, and only the live copy's own program may write under
`data/live`. So the order is: move the live copy, then have its new code migrate.

What the design's order was for is kept another way. Before anything is held or moved, the commit's
migrations and seed files are applied to a copy of the live database in a temporary folder. A migration
that fails on the real data stops the deploy there, with nothing changed.

## The hold is a file beside the live copy

While a deploy moves the live copy, its files are part old and part new, so nothing may start from it.
The mark for that is `~/projects/NBA_SIM/swish_sim_live.hold`.

- It is outside `data/live` because the deploy command, which runs in dev, makes it.
- It is a file and not a lock because it has to outlast a deploy that is interrupted part way. The next
  deploy finds it, finishes the move and removes it.
- It is separate from pausing the lanes, which arrives with them. A paused lane still starts each
  minute and reports that it is alive. A held live copy starts nothing.

## Live programs announce themselves

A deploy must not move the code under a program that is at work, such as a backfill started by hand
that runs for hours. Each live program writes a file under `data/live/state/running` and keeps it locked
until it ends. The deploy reads that folder, without writing, and waits until no file is locked.

## Still to come with the lanes

- Each crontab line will test for the hold file before it starts Python, so a held live copy isn't even
  asked to start.
- A lane that works for a long time looks for the hold between jobs and ends early. This arrived with
  step J2.
- The deploy will check the day's plan and warn when a labeled snapshot is due within a few minutes.
