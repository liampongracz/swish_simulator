# Faster tests and deploys

Decided 2026-12-19, from Liam's plan "Speeding up swish deploy without compromising safety". A deploy
had come to take 30 to 40 minutes on the laptop, nearly all of it the tests, and the checks on GitHub
about 30. The plan keeps every test and every guard, and has two phases. Each choice below is where
the plan left room, or where the code asked for something other than the plan's words.

The first five sections are phase 1, and the next three are phase 2.

## The deploy tests in two rounds

`swish deploy` ran every test in one pytest, on one core. It now runs two, in the test copy as before:

1. The fast tests on every core at once, `pytest -n auto --dist worksteal -m "not slow"`, as the checks
   on GitHub run them.
2. The slow tests one at a time, `pytest -m slow`, once the first round has passed.

- **The slow tests stay out of the shared round.** Some of them time real waits.
  `test_database_beside_lanes.py` holds that no lane waits five seconds for the database, and beside a
  busy worker on every core it could fail on a commit that is sound.
- **Either round failing stops the deploy with nothing changed**, and the message says which round it
  was: "The fast tests failed ..." or "The slow tests failed ...".

## A lane builds the swish command once

`lanes.run_in_process` built the whole `swish` command for every job it ran, which took tens of
milliseconds each time. The two slowest tests run some 2,400 and 2,800 jobs. The command is now built
the first time a job needs it and kept for as long as the program lasts, as `swish.cli.app` is.

- **Nothing is kept between runs.** Each run gets a context of its own and the runtime the lane hands it.
- **A test changes what a command reads, never the command's function.** The kept command holds each
  command's function from when it was built. Every test already worked this way: they replace
  `new_clock`, `new_transport` and the like, which a command looks up as it runs.

## DuckDB has one thread in the tests

With the tests on every core, each worker's DuckDB started a thread for every core as well. The tests
now set `SWISH_DB_THREADS` to 1 for the whole run, in `tests/conftest.py`, and every connection swish
opens is given that many threads by `swish.db.connection.config`. With the variable unset, as it is in
dev and in live, DuckDB uses its own count.

- **The count goes by a variable the tests set, and not by the test environment.** Phase 1 gave DuckDB
  one thread wherever `SWISH_ENV` was test. A deploy's rehearsal runs there too, so it migrated the copy
  of the 2.6 GB live database on one thread. That was fine for the 23 migrations so far, and would have
  slowed the rehearsal of one that rewrites a large table. The review of phase 1 asked for the gate to
  move, and now the rehearsal has every core, as the live copy will. A deploy also leaves the variable
  out of every program it starts.
- **The working copy's readers get the same setting**, since they read in the same workers.
- **A program a test starts is given the variable**, with the rest of the test's environment.
- **A count that isn't a whole number of threads, 1 or more, is refused** when the database is opened.
- **A test's tables are far too small for DuckDB to split between threads**, so no test's answer
  depended on a second thread. The rule that keeps float arithmetic out of the SQL, because DuckDB adds
  in whatever order its threads finish, stands as it was.

## A database built once for a file, and a copy for each test

Five files built the same database of made-up games before every test: `test_leaks.py`,
`test_rotation.py`, `test_closing.py`, `test_benching.py` and `test_baseline.py`. Each now builds it
once, in a fixture with `scope="module"`, and each test gets a copy from `copy_of` in
`tests/helpers.py`. Copying the folder takes a few milliseconds.

- **Every test gets a copy, the leak tests too.** The plan had `test_leaks.py` share one database, as
  the check never changes it. Two of its tests call `check_scratch`, which forgets rows in the
  database it is given, so a shared one would have made the tests depend on their order.
- **A fixture of a whole file builds with functions that take `Paths`, never by running a swish
  command.** It runs before a test's own fixtures, so SWISH_HOME doesn't name its folder. For that
  reason `test_baseline.py` now starts from `seeded_database` and not from `swish doctor`, `db migrate`
  and `db seed`.
- **SWISH_HOME and SWISH_ENV are set for the whole run as well as for each test**, to a temporary
  folder and to test. Without that, a command started by mistake from a fixture of a whole file would
  have run in dev, in the real home folder.
- **The fixture is called `built`, and only a fixture takes it.** A test that took it and changed it
  would change it for the tests after it. `tests/test_fixture_rules.py` reads the test files and fails
  if a test takes `built`, or a fixture takes it and makes no copy with `copy_of`. `test_tune.py`
  imports `built` beside `paths` from `test_baseline.py` only so that pytest finds it.

## A small stage 2 run is small in its trial passes too

`SMALL` in `tests/simulator/test_stage2.py` played 300 games a run and left `reconcile_sims` at the
settings file's 1,000. Stage 2 makes four trial passes before the run, so each test played 4,300
games. `SMALL` now sets `reconcile_sims` to 100. `test_reconcile.py` and `test_anchor.py` keep their
full counts, since they hold how near the trial passes land.

## The tests' rows go in as a batch

Each helper in `tests/features/helpers.py` opened the database to put in its one row, which takes some
15 milliseconds for a row that takes a fraction of one. `add_game` then worked out every team's rest
and travel again, with two more visits. In `tests/features/test_availability.py` the visits were over
half of the file's time.

`batch(paths)` holds one visit and one transaction for a block, and the helpers inside it write
through the open connection. Some 80 fixtures and helpers that build games are now batches, and
`tests/features/test_batch.py` holds that a batch leaves every row as the helpers alone would.

- **The rest and travel are worked out once, when the batch ends.** `schedule_context.build` works every
  team's row out from the whole schedule each time, so the rows are the same as after a build for each
  game. `test_a_postponement_not_yet_known_changes_no_feature` still reads the stored rest it expects.
- **The plan's `rebuild_context` argument to `add_game` isn't there.** A batch holds the database open,
  so a build inside it would be refused. The batch does the one build itself, which a caller can't
  forget.
- **A batch inside a batch is part of the outer one.** A helper that puts in a whole game is a batch,
  and so is the fixture that calls it eighteen times.
- **The inner batch is no transaction of its own.** There is one transaction, the outer batch's, and
  nothing is undone where an inner one ends. An error that leaves the outer batch undoes every row.
  An error caught inside it undoes nothing, so the rows put in before it are kept. A row the database
  itself refused ends the transaction, and then all of it is undone.
- **An open batch is found by the database file's resolved path**, as the database's own locks are in
  `swish.db.connection`, so a path through a link finds it too.
- **A batch only puts rows in.** A visit inside one, to read or to run a command, is refused with
  "The database is already open in this program", so a helper that reads between its rows is left as
  it was.
- **A helper outside that file joins a batch by writing through `writing(paths)`**, which is the open
  batch's connection, or a visit and a transaction of its own.

## The fixtures that aren't about the commands start from the seeded database

Seventeen files set their database up by running `swish doctor`, `db migrate` and `db seed` before
every test. They now call `seeded_database`, which copies a database built once in each worker.
`tests/test_cli.py`, `tests/db/` and `tests/common/test_doctor.py` still run the three commands, and
are where they are tested. What the doctor makes beyond the data folders, the settings folder, no
converted test read.

## The seed files load a file at a time

`load_seeds` ran a statement for each of the 733 rows. It now hands DuckDB a file's rows together with
`executemany`, which takes about half the time.

- **A refused row is found by loading again, a row at a time.** DuckDB doesn't say which row of a batch
  it refused, and the transaction is gone by then. So when a batch fails, everything is rolled back and
  all the files are loaded again the old way, which stops at the row and names its file and line as
  before. The whole load is done again and not only the file that failed, since a row may be refused
  for what an earlier file put in.
- **No table changes when a row is bad**, as before: both passes are one transaction each.

## What was measured

On a four-core Linux machine, at the commit before, with phase 1 and with both phases:

| | Before | Phase 1 | Phase 2 |
| --- | --- | --- | --- |
| The fast tests, `-n auto --dist worksteal` | 16 min 35 s | 12 min 8 s | 7 min 33 s |
| The slow tests, one at a time | 4 min 48 s | 2 min 31 s | 3 min 1 s |

Phase 2 changes nothing the slow tests run: with phase 1 they took between 2 min 31 s and 3 min 1 s
over three runs.

The deploy's own gain is larger, since it ran the fast tests on one core: before, they were some 50
minutes of one core's work, and with both phases they are 27.

On GitHub, where a runner has fewer cores and runners differ:

| | Before | Phase 1 | Phase 2 |
| --- | --- | --- | --- |
| The fast tests step of `checks.yml` | 20 min 48 s | 18 min 30 s | 9 min 57 s |
| The whole job | 21 min 34 s | 19 min 16 s | 10 min 30 s |

Before is the last commit on main before phase 1. The three commits before that took between 12 and 21
minutes for the same step, and earlier in stage 2 it had reached 26 to 30.

Still to measure on the laptop: `uv run swish deploy --check` from start to end, with the time of each
round, and whether "This takes a few minutes." is still what the deploy should say.

## Left alone

As the plan has it, none of these was done: keeping the migration files read between visits, keeping
resolved paths in `Paths.writable`, fewer games in `test_database_beside_lanes.py`, a smaller registry
for the leak tests' planted views, and letting a deploy trust the checks on GitHub for the fast tests.
