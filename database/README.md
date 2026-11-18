# database

Data definitions for the DuckDB database. The code reads these files and never writes them.

- `migrations/`: numbered SQL files. A migration on `main` is never edited; a fix is a new numbered file.
- `seeds/`: one CSV file for each lookup table.
- The corrections file and the data dictionary sit beside them. A test fails when the database has a
  column the dictionary lacks.

The database itself is not here. It lives at `~/projects/NBA_SIM/data/live/db/swish.duckdb` (and
`data/dev/db/` for development). The code that opens it is `src/swish/db/`.

Design: [Database schema](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.4eldpbnv485o).
