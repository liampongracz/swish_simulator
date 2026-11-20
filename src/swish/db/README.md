# swish.db

The one door to the database, the migration runner and the seed loader.

- Design: [Database schema](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.4eldpbnv485o)
- May import from: common.

## What is here

| Module | What it does |
| --- | --- |
| `door.py` | `visit(paths)`: the only way the rest of swish opens the database. |
| `connection.py` | Opens the file behind the door: the lock file, the write guard and `transaction`. |
| `migrations.py` | Reads `database/migrations`, applies what is new and checks the database against the files. |
| `seeds.py` | Loads the CSV files in `database/seeds` into their tables. |
| `dictionary.py` | Reads `database/data_dictionary.toml` and compares it with a database. |
| `schema.py` | `schema_snapshot`: everything a database defines, for comparing two databases. |
| `copies.py` | `copy_database`: a copy made while no program is part way through a write. It can read another environment's database. |
| `viewer.py` | Copies the database between two visits and opens DuckDB's browser UI on the copy. |
| `queries.py` | Every SQL statement this folder runs. |
| `cli.py` | The `swish db` commands: `migrate`, `seed`, `status` and `view`. |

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
  ends. A visit over 5 seconds or a wait over 30 is logged.
- **One visit at a time in a program.** A visit opened inside another is refused. A second thread waits.
- **A visit is refused on the wrong schema.** The database must have had exactly this checkout's migrations
  applied. If it is behind, the error says to run `swish db migrate`.
- **A visit can't cross environments.** The door opens `paths.database_file` through `paths.writable`, so
  a program in dev can't open the live database.
- **Timestamps come back in UTC**, as `datetime` values that carry their time zone.
- **SQL goes in a `queries.py`** in the component that needs it, never inline.

Arriving with the scheduler (step J3): the working copy that long readers use, and the load test of the
door under the four lanes. `swish db view` makes its own copy until then. It copies the whole file while it
holds the lock, which takes moments now and will be worth changing to a clone once the database is large.
