# swish.db

The one door to the database, the migration runner and the seed loader.

- Design: [Database schema](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.4eldpbnv485o)
- May import from: common.

## What is here

| Module | What it does |
| --- | --- |
| `door.py` | `visit(paths)`: the only way the rest of swish opens the database. |
| `connection.py` | Opens the file behind the door: the lock file, how long to wait for it, the write guard and `transaction`. |
| `run_queue.py` | Adding a request to the run queue, `ops.run_requests`. The scheduler, the overrides and the UI all ask for runs, and none of them may import another. |
| `audit_notes.py` | The reviewed mark and the note on a miss the nightly audit flagged, `output.residual_flags`. The Audit page writes them, and the audit is the backtest's, which the UI may not import. |
| `migrations.py` | Reads `database/migrations`, applies what is new and checks the database against the files. |
| `seeds.py` | Loads the CSV files in `database/seeds` into their tables. |
| `dictionary.py` | Reads `database/data_dictionary.toml` and compares it with a database. |
| `schema.py` | `schema_snapshot`: everything a database defines, for comparing two databases. |
| `copies.py` | `copy_database`: a copy made while no program is part way through a write. It can read another environment's database. Also the working copy: `refresh_working_copy` makes it and `read_copy` opens it read-only. And the snapshot: `read_snapshot` opens a copy of the database as it is that moment, and deletes it after. |
| `visit_log.py` | The record of long waits for the database and slow visits to it, under `logs/<day>/database.jsonl`. |
| `exports.py` | The weekly export: the ops, model and output schemas as Parquet with a manifest of every table's row count and fingerprint. Also loading one into a new database and comparing the two. Every table is read from a snapshot, so an export and a comparison keep nobody waiting. |
| `viewer.py` | Copies the database between two visits and opens DuckDB's browser UI on the copy. |
| `queries.py` | Every SQL statement this folder runs. |
| `cli.py` | The `swish db` commands: `migrate`, `seed`, `status`, `copy`, `export` and `view`. |

## How other components use it

```python
from swish.db import transaction, visit

with visit(runtime.paths) as db:
    with transaction(db):
        db.execute(queries.DELETE_GAME, [game_id])
        db.execute(queries.INSERT_GAME, [...])
```

- **Keep a visit short.** One visit is one small piece of work, such as one game's load or one run's rows.
  DuckDB lets one program hold the file, so every other program waits at the lock file until the visit
  ends. A visit over 5 seconds or a wait of a second or more is written down in `logs/<day>/database.jsonl`,
  with the program that was waited for, the lane's job and the function that opened it, and how much of
  the time went on opening and closing the file. `swish status` shows the day's worst. A wait to copy the
  database is written down with the others, and so is one that ended in a database that couldn't be opened.
- **One visit at a time in a program.** A visit opened inside another is refused, and so is a copy of the
  database asked for inside one, which would wait for ever. A second thread waits.
- **A page can't wait for ever.** `visit(paths, timeout=5.0)` raises `DatabaseBusyError` if its turn
  hasn't come in that many seconds, naming the program that has the database. A job gives no timeout and
  waits its turn. A visit that gave up is written down with the long waits.
- **A visit is refused on the wrong schema.** The database must have had exactly this checkout's migrations
  applied. If it is behind, the error says to run `swish db migrate`.
- **A visit can't cross environments.** The door opens `paths.database_file` through `paths.writable`, so
  a program in dev can't open the live database.
- **Timestamps come back in UTC**, as `datetime` values that carry their time zone.
- **DuckDB uses a thread for each core**, unless `SWISH_DB_THREADS` gives a count. The tests set it to 1,
  since they run a worker on every core. It is unset in dev and live, and a deploy passes it on to no
  program it starts.
- **SQL goes in a `queries.py`** in the component that needs it, never inline.

## The working copy

DuckDB lets a program that only reads shut out every writer. So a program that reads for a long time
never opens the database itself. It opens the working copy:

```python
from swish.db import read_copy

with read_copy(runtime.paths) as db:
    rows = db.execute(queries.SEASON_OF_GAMES, [season]).fetchall()
```

- **Who uses it.** Backtests, model fits, the UI's history pages and notebooks. As many may have it open
  at once as like, for as long as they like. They never wait and never keep a job waiting.
- **What it lacks.** Anything loaded since it was made. The bulk lane makes a fresh one each morning,
  a deploy makes one after it migrates, and `swish db copy` makes one on demand.
- **It is replaced whole.** A reader that has the old copy open keeps reading it. A program picks up the
  new copy once it has closed every reader it had, because DuckDB keeps one open file for each path.
  Until then every reader in that program is given the old one. `copy_being_read(paths)` says which copy
  that is and `newest_copy(paths)` which one is there now, which is how the UI never keeps an old copy's
  answer as the new copy's.
- **Reading the live system from dev.** `read_copy(paths.for_reading(Environment.LIVE))` opens the live
  working copy and writes nothing on that side. This is how a backtest in the working clone reads live
  history.
- **A copy behind the code is refused**, with a message that says to run `swish db copy`.

**A snapshot** is for a program that reads for seconds and needs the database as it is this minute, which
the working copy isn't. `read_snapshot(runtime.paths)` makes a clone of its own in one turn at the lock,
which took 5 milliseconds for 3.25 GB on the laptop, and deletes it at the end of the block. The run
lane's job builds every game's features from one, and the weekly export reads every table from one. Each
call makes a copy named after its program, so any number may be open at once, and a copy that a stopped
program left behind is deleted by the next call.

The test for scheduler step J3 is `tests/integration/test_database_beside_lanes.py`: 1,000 game loads
beside three lanes that visit the database at every start, with no failed open, no wait over 5 seconds
and a reader on the working copy throughout.

`swish db view` makes a clone of its own too, which it deletes when the viewer closes.
