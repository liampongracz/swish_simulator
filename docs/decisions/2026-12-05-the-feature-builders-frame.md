# The feature builder's frame

Decided 2026-12-05, while building feature builder step FB1: the frame every feature runs through.
These are the choices the design left open. The code is in `swish.features`: `builder.py` is the entry
point, `known.py` the reader, `registry.py` the registry and the feature sets, and `cache.py` the cache.

Nothing here was measured on real data. The frame is built against the schema and tested on small
databases made by hand. Its first run on the dev database is still to come.

## When a game's result is known

The design gives every pre-game table a known-at time, and says of game data only that "games are used
by their date". The reader needs an exact moment, because a cutoff is one.

**A game's result is known from 6:00 AM Eastern on the day after the game's Eastern date.** That holds
for its score, its box scores and everything else the game produced.

- 6:00 AM is the hour of the morning's collection, when last night's files are fetched. The past
  rosters note already uses it for a move the transaction log dates and gives no time of day.
- Every run's cutoff is later in the day than that: 10:00 AM, 5:00 PM and before the tip. So a run sees
  every game through yesterday, live and in a backtest alike.
- A game that ends after midnight Eastern, as West Coast games do, is still a game of the day before.
  It isn't known at 1:00 AM, when it has only just ended, and it is at 6:00 AM.
- A backtest reads a past game's box score as it stands now, after the NBA's stat corrections. The
  design accepts that: the truth it scores against is the corrected box score too.

Only a game the schedule calls final has a result to read. A postponed game counts as postponed once
its day has passed, by the same rule, so a run on the morning of a game that was later postponed still
sees it as scheduled.

The schedule itself is known ahead: every game's date, tip, teams and arena. The design says a past
schedule needs no known-at time, because past tip times are final.

## One reader, and how it is held

A feature reads history through `Known`, which is opened on a connection for one cutoff.

- **The cutoff is a variable of the connection**, and the reader's views read it. A view such as
  `known_injury_reports` is the table with one more condition: printed at or before the cutoff. The
  views are temporary, so the reader works on the working copy, which is opened only for reading.
- **A feature's statement names only those views.** One that names a table or a view with its schema
  (`core.games`, `api.game_context`) is refused before it runs, as is one that names a `known_` view
  the reader doesn't have. A test reads every statement in `queries.py` the same way.
- **A feature's module has no connection of its own.** It is handed the reader. A test holds that only
  the frame's modules import the database.
- **The views leave out where a row came from and when it was loaded.** A rebuilt database has the
  same rows with new load times, and a context must not change with them.
- **One reader is open on a connection at a time.** A second would move the first one's cutoff. When a
  reader closes, the cutoff is cleared, and a view left on the connection gives no rows.
- **Each feature declares the views it reads**, under `sources` in the registry. The builder notes
  what a feature read and stops if one isn't declared, so the registry always says what a feature
  depends on. Step FB2's leak tests can then say which features a change to a table could reach.

The reader has eight views so far: the schedule, each team's schedule, results, team box scores, player
box scores, injury reports, posted lineups and, from step R10, each team's roster. Each has a test of
its boundary. More come with the features that need them: possessions, chances and stints, the referees
and season totals.

## A cutoff must be before the tip

`build_context` refuses a cutoff at or after the game's listed tip. A game is projected before it
starts, and the lineup a game was played with is written into `pregame.lineups` as known from the tip,
so a later cutoff would hand a feature the answer.

## The registry is a settings file

The design asks for "a registry file" in the repository. It is `config/features.toml`, read by the
settings loader like every other file in `config`, with a model that names each key.

- A key the model doesn't have stops every program when it starts, as for any setting.
- The rest can only be checked against the code, so `read_registry` does it when the feature builder
  is first used: a feature declared with no code, code with no entry, a source the reader doesn't
  have, a tuned number one side has and the other lacks, and a feature that needs one it can't have.
  A test runs the same check on the repository's own file, so a mismatch fails before a deploy.
- A feature is declared when it is built. The catalog's hundred features aren't listed ahead of their
  code, because an entry with no code stops the builder.
- An entry's `purpose` is required. The design asks that it be written down before a feature is tested.

## What makes a new feature set

The design's example of a feature set ID is a date and a letter, `fs_2026_11_a`, which a person would
have to remember to change. **The ID is worked out from the registry**: `fs_` and 12 characters of a
hash.

- **In the hash:** which features are built, and each one's stage, version, half-life, k and tuned
  numbers. A change to any of them is a new feature set with no one naming it.
- **Not in the hash:** the words. A name, a definition, a purpose, a window, a prior, the sources, the
  models, and whether a feature is a candidate or kept. Rewording an entry keeps the feature set, and
  with it the cache and every fitted model's link to its features.
- **A feature's code isn't in the hash.** Hashing the source would make a new feature set of every
  renamed variable. Each entry has a `version` instead, raised by hand when the code changes what the
  feature gives, as a parser's version is. A change that forgets it is caught only by review, and by
  a saved context that no longer builds to its hash.

The row in `model.feature_sets` is written the first time a command builds with a set. `description`
comes from the top of the registry file. `code_commit` is the commit that first built with it, and is
empty where git can't say.

## The same context, to the last digit

A run records the hash of the context it read, and the design asks that the same inputs give the same
output. So a context must build to the same values every time.

- **Values are kept in one order**, by feature, name, team and player, whatever order the code gave
  them in.
- **A number must be finite.** Not-a-number and infinity stop the build, as does the same value given
  twice. A value with no number and no word is missing, and is kept as a row that says so.
- **Fractions are added in Python, not in SQL.** DuckDB adds numbers in whatever order its threads
  finish, so a sum of fractions can differ in its last digit from run to run and between two copies
  of the database. A feature's statement returns counts and rows in a stated order, and the code that
  reads it does the arithmetic. G1 only counts, so this rule is first used in step FB3.
- **The hash covers** the game, the cutoff, the feature set, the stage and every value.

## The cache

The design caches "by game, cutoff and feature version". A context is one Parquet file,
`features/<feature set>/<season>/<game>/<cutoff>.stage<n>.parquet`, below the data folder.

- **The stage is in the name.** A stage 1 context holds the features that enter at stage 1, and a
  stage 2 context holds more. The baseline shouldn't wait for, or change with, features it doesn't use.
- **A file is a long table**: one row per value, with the game and the cutoff on every row. Adding a
  feature never changes its columns, and a season's files read as one table for training.
- **A file holds what the database gave when it was built.** A game loaded again later doesn't change
  it. `cached=False`, or `--fresh` on the command, works the values out again and replaces the file.
  Whether the Monday refit should build its training rows afresh is for step FB5 to settle.
- **Ratings that are refitted each week aren't in the file's name yet.** A feature such as I1 depends
  on the fit it reads as well as on the registry. Step 1.1 adds what names the fit.

## A wrong answer from DuckDB, switched off at the door

The reader's view of each team's schedule read `api.game_context` twice in one statement, once for the
home teams and once for the away teams. **DuckDB 2.0.0 gave every away team its opponent's rest days.**
No error, and only at some sizes of table. A cut-down copy of the statement was wrong on 1 to 7 games
and on 500, and right on 8, on 50, on 3,000 and on 20,000.

The cause is a step new in DuckDB 2.0 that works out a part of a statement once when the statement
uses it twice. Here it kept only the home team's column and handed it to both uses. With that step
switched off the answer is right at every one of those sizes.

- **It is switched off for every connection swish opens**, in `swish.db.connection.CONFIG`, and so for
  the parsers, the scheduler and the working copy as well as the feature builder. A wrong answer that
  depends on a table's size can't be left to each statement's author to avoid.
- **The cost** is that such a statement works the shared part out twice, as DuckDB 1 did.
- **Two tests in `tests/db/test_door.py`** hold it: one that the statement is right through the door
  and on the working copy, and one that DuckDB left to itself still gets it wrong. When the second
  fails, a later DuckDB has put it right and the setting can go.
- **What it may have touched before today:** nothing known. The database had no view until this step,
  and every test of the parsers passes with the step off as it did with it on. That doesn't clear the
  loaded tables: a statement that uses one part twice could have gone wrong at the real tables' sizes
  and right in the tests. The way to find out is a rebuild in dev with this change in:
  `swish parse rebuild` says which tables come back with other rows than before.
- **The viewer isn't covered.** `swish db view` opens a copy with DuckDB's own settings, so a statement
  typed there can still be wrong.

## Where this departs from the design

- **`api.game_context` has no referees.** The design gives it "venue, rest, travel and referees". A
  game's crew is known from a time, 9:00 AM Eastern on game day at the earliest, and a plain view has
  no cutoff to apply. The feature builder reads the view, so a column that is only right after 9:00 AM
  would be a leak waiting for a cutoff before it. The crew will come through the reader with G5, at
  stage 2, from `pregame.referee_assignments` by its known-at time.
- **`api.player_status_asof` waits for the rosters.** The design has it give each player's status at a
  cutoff. "Each player" means the roster as it was known then, which is `ref.rosters`, step R10. It is
  built on top of that, in step 1.2.
- **`model.model_versions` waits for the first fit**, in step 1.1, when there is a row to write and so
  a test of its columns. `api.player_game_wide` and `api.lineup_stints` wait for the features that
  read them, when the columns they need are known.
- **The feature set's ID is a hash**, not a date and a letter, as above.
- **The registry has three fields the design doesn't list**: `version`, `window` and `tuned`. The
  catalog gives most features a window in words, such as "Two seasons" or "Latest report", and only
  some a half-life in games.

## Left for later steps

- **The first build on real data**, in dev, once this is merged: `swish db migrate`, then
  `swish features build` for a game of last night at 5:00 PM.
- **The leak tests on every registered feature**, step FB2. The reader's boundaries are tested here.
  FB2 plants a feature that reads past the cutoff, and builds every feature with later games removed
  and with the odds tables emptied.
- **Building many games at one cutoff.** The reader's views depend on the cutoff and not on the game,
  so a backtest can keep one reader open for a whole date's games. Step FB5 times it and decides.
- **Logging a gap.** A missing value is kept in the context. The design also wants it logged.
