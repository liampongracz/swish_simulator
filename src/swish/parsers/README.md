# swish.parsers

The nine source parsers, the five builders, name matching and the checks.

- Design: [Parsers](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.33b8djgqasby)
- May import from: common, db and archive.

**Status:** parser step R2. The schedule and reference parsers are built, with team matching and the
schedule context builder. The game parsers come next: box scores and rotation (R3), then events (R4).
The closing-line rules the odds parser will use are here too, and the heave rule the event parser and
the chance builder will use.

## The commands

| Command | What it does |
| --- | --- |
| `swish parse schedule` | Loads each season's newest schedule file into `core.games`, with a row in `core.team_games` for each team in each game, then works out rest days, travel and time zone change. |
| `swish parse reference` | Loads `ref.players` from the player index, the draft history, the draft combines, the rosters and the player details, and each completed season's totals into `ref.player_seasons`. |
| `swish parse status` | Shows the files each parser has read or still has to read, and what the tables hold. Changes nothing. |

Run `swish db migrate` and `swish db seed` first: the teams, their names, the arenas and the codes come
from the seed files in `database/seeds`. In dev, run `swish archive sync` as well, which lists the live
archive's files in dev's database. Each command reads only the files still on its work list, so it is
safe to run twice. In dev the files are read from the live archive and the rows go into dev's database.

## How a parser is put together

- **A reader** in `sources/` takes one file's content and gives back plain values. It opens no file and
  no database, and reads no clock, so the same content always gives the same values.
- **A loader** (`load_*.py`) takes the files on the work list, hands each to its reader and writes the
  rows in one transaction, with the mark on each file.
- **A builder** in `builders/` reads parsed rows and never a file.
- **The work list** is the manifest, `ops.source_files`. A file is due while it is pending, and again
  once its parser's version in `config/parsers.toml` is higher than the version that last read it. A
  parser leaves each file parsed, skipped with the reason, or failed with the error.
- **A version** is on every row. Raise a parser's number in `config/parsers.toml` when its rules change,
  and its files are read again on the next run.

See [the schedule and the players](../../../docs/decisions/2026-12-03-the-schedule-and-the-players.md)
for the choices step R2 made.

## What is here

| Module | What it does |
| --- | --- |
| `cli.py` | The `swish parse` commands. |
| `worklist.py` | Which archive files a parser still has to read, how it marks them, and how it reads one from the archive of record. |
| `names.py` | Cleaning a name, and matching a team's name or code to its NBA ID through `ref.team_names`. |
| `seeds.py` | The seed tables the parsers read: the teams with their names, and the arenas with theirs. |
| `sources/schedule.py` | The schedule parser: which listed games become games, and what is read of each. |
| `load_schedule.py` | Writes each season's newest schedule into `core.games` and `core.team_games`, matches arenas and marks neutral sites. |
| `builders/schedule_context.py` | Rest days, back-to-backs, travel and time zone change for each team in each game. |
| `sources/reference.py` | The readers of the six reference files. |
| `load_reference.py` | Assembles `ref.players` and `ref.player_seasons`. |
| `queries.py` | Every SQL statement the parsers run. |
| `closing.py` | Which odds prices were taken before a game started, and which snapshot is a game's closing line: the books' start, the real tip from the play-by-play, and the late mark. See [the closing line](../../../docs/decisions/2026-11-25-the-closing-line.md). |
| `heaves.py` | Which shots are end-of-period heaves: the action the feed logs from 2025-26, credited to the team with no player, and the same shot in the seasons before, by the league's rule of 36 feet or more with 3 seconds or less left. See [heaves](../../../docs/decisions/2026-11-30-heaves.md). |
