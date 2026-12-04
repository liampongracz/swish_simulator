# database

Data definitions for the DuckDB database. The code reads these files and never writes them.

- `migrations/`: numbered SQL files. A migration on `main` is never edited; a fix is a new numbered file.
- `seeds/`: one CSV file for each lookup table. `ops.source_gaps.csv` is also read by the games collector,
  which doesn't ask for a file the list has as unavailable. It is the part of the list of known gaps a
  person keeps. The daily run keeps a second part in the live archive and loads both into the table, so
  between a `swish db seed` and the next daily run the table has only this file's rows.
  `ref.coach_spells.csv` is kept by hand: when a team changes its head coach, end the old row and add a new
  one.
  `ref.teams.csv`, `ref.team_names.csv`, `ref.venues.csv`, `ref.venue_names.csv` and `ref.codes.csv` are what
  the parsers match against. When `swish parse schedule` reports an arena with no match, add a line to
  `ref.venue_names.csv` (a new name for a building already listed) or to both arena files (a new building).
  When a source uses a team name the file lacks, add a line to `ref.team_names.csv`.
- `data_dictionary.toml`: what every table and column means. A test fails when the database has a column
  the dictionary lacks, or the dictionary has one the database lacks.
- `corrections.toml`: the corrections kept by hand for single games. Each line names a game, what to do
  there and why: move, change, remove or add one action of its play-by-play, or accept one named
  difference between the play-by-play and the box score. `swish parse games` reads it, and
  `swish parse held` lists the games that wait for a line. A line that no longer fits its game holds the
  game until it is removed. See
  [the corrections file](../docs/decisions/2026-12-03-the-corrections-file.md).

The database itself is not here. It lives at `~/projects/NBA_SIM/data/live/db/swish.duckdb` (and
`data/dev/db/` for development). The code that opens it is `src/swish/db/`.

Design: [Database schema](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.4eldpbnv485o).

## Adding a migration

1. Add the next numbered file to `migrations/`, such as `0002_add_pulls.sql`. The name is four digits, an
   underscore and lowercase words. The numbers run with no gap.
2. Write plain SQL. Leave out `BEGIN` and `COMMIT`: the runner applies each file as one transaction, so a
   file that fails leaves nothing behind.
3. Add every new table and column to `data_dictionary.toml` in the same commit.
4. Run `uv run swish db migrate`, then `uv run pytest`.

Follow the design's rules: new columns are nullable or have a default, and renaming or removing a column
takes two migrations.

**While a migration is still on your branch** you can edit it, but your dev database has recorded the old
version and will refuse the new one. Delete `~/projects/NBA_SIM/data/dev/db/swish.duckdb` and run
`uv run swish db migrate` again. Never do this to the live database: once a migration is on `main`, it
stays as it is.

## Adding a seed file

A seed file is named for its table, such as `seeds/ref.venues.csv`. Its first line names the columns, and a
column it leaves out is left empty. An empty field is loaded as a missing value.

`uv run swish db seed` replaces every row of each table with its file's rows. All files load as one
transaction, so a bad row in any file changes no table, and the error names the file and the line.

## The data dictionary

```toml
[ops.schema_migrations]
about = "One row per applied migration."
key = ["version"]

[ops.schema_migrations.columns]
version = "Number from the migration file name"
```

Each table has `about` (what one row means), `key` (the columns that identify a row) and one line for each
column. Views are documented the same way.
