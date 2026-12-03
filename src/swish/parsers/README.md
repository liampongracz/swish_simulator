# swish.parsers

The nine source parsers, the five builders, name matching and the checks.

- Design: [Parsers](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.33b8djgqasby)
- May import from: common, db and archive.

**Status:** parser step R4. The schedule and reference parsers are built, with team matching and the
schedule context builder, and so are the box score and rotation parsers and the officials builder. The
event parser reads each game's play-by-play, puts the NBA's later fixes on it and compares it with the
box score. It writes no event yet: `core.events` loads with the possessions, chances and stints of the
next step (R5). The closing-line rules the odds parser will use are here too, and the heave rule the
chance builder will use.

## The commands

| Command | What it does |
| --- | --- |
| `swish parse schedule` | Loads each season's newest schedule file into `core.games`, with a row in `core.team_games` for each team in each game, then works out rest days, travel and time zone change. |
| `swish parse reference` | Loads `ref.players` from the player index, the draft history, the draft combines, the rosters and the player details, and each completed season's totals into `ref.player_seasons`. |
| `swish parse games` | Loads each finished game's box scores and spells: `core.player_games`, each team's line in `core.team_games`, `core.player_game_stats`, `core.player_matchups`, `core.game_officials` and `core.player_spells`, then makes `ref.officials` again. Reads the game's two play-by-plays, checks the running score and compares each player's counts with the box score. Logs every attempt in `ops.game_loads`. `--limit` loads that many games, oldest first. |
| `swish parse status` | Shows the files each parser has read or still has to read, what the tables hold, how many games are loaded in each season, and the games that couldn't be loaded. Changes nothing. |

Run `swish db migrate` and `swish db seed` first: the teams, their names, the arenas and the codes come
from the seed files in `database/seeds`. In dev, run `swish archive sync` as well, which lists the live
archive's files in dev's database. Each command reads only the files still on its work list, so it is
safe to run twice. In dev the files are read from the live archive and the rows go into dev's database.
Run `swish parse schedule` before `swish parse games`: a game needs its row in `core.games`.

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

## How a game is loaded

The schedule and the players are loaded file by file. A game is loaded whole:

- A game is due when one of its files is still to read, or when the list of known gaps,
  `ops.source_gaps`, says something of its files that its last load didn't know.
- The newest good copy of each file is read. Older copies are skipped, and a copy that can't be read is
  marked failed and the one before it is used.
- `game_load.py` turns what the readers found into the game's rows and runs the checks. It opens no
  file and no database.
- The game is written in one transaction: its old rows go and the new ones come.
- Three checks hold a game. A traditional box score that is missing or doesn't add up leaves the game
  as it was. A rotation that doesn't put five players a side on the floor at every moment leaves the
  game without spells. A live play-by-play that is missing, or whose running score doesn't follow its
  actions, holds the game at the events. Every other check is written in `ops.game_loads.checks` and
  holds nothing.
- The live play-by-play is never changed after a game, and the box score is. `event_fixes.py` takes
  the changes from the NBA's second play-by-play, PlayByPlayV3, and lists each one. They are written in
  `ops.game_loads.corrections`.

See [the schedule and the players](../../../docs/decisions/2026-12-03-the-schedule-and-the-players.md)
for the choices step R2 made, [box scores and spells](../../../docs/decisions/2026-12-03-box-scores-and-spells.md)
for step R3's, and [the events and the later fixes](../../../docs/decisions/2026-12-03-the-events-and-the-later-fixes.md)
for step R4's.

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
| `sources/box_scores.py` | The readers of the traditional, tracking, hustle and matchup box scores, the summary and the live box score, and the rule that gives a player his status. |
| `sources/rotation.py` | The rotation reader: each player's spells on the floor, and whether they put five a side on the floor for the whole game. |
| `sources/events.py` | The event parser's reader: one row for each action of the live play-by-play, the check that the running score follows the actions, the box score counts the actions add up to, and the five shot zones. |
| `sources/stats_events.py` | The reader of the NBA's second play-by-play, PlayByPlayV3, which has what was changed after the game. |
| `event_fixes.py` | Puts the second play-by-play's changes on the live feed's actions, and lists each one. |
| `game_load.py` | One game: from what its files say to its rows, its checks and how far it got, following the list of known gaps. |
| `load_games.py` | Finds the games that are due, reads the newest copy of each file, and writes each game in one transaction. |
| `builders/officials.py` | `ref.officials` from the officials of every loaded game. |
| `queries.py` | Every SQL statement the parsers run. |
| `closing.py` | Which odds prices were taken before a game started, and which snapshot is a game's closing line: the books' start, the real tip from the play-by-play, and the late mark. See [the closing line](../../../docs/decisions/2026-11-25-the-closing-line.md). |
| `heaves.py` | Which shots are end-of-period heaves: the action the feed logs from 2025-26, credited to the team with no player, and the same shot in the seasons before, by the league's rule of 36 feet or more with 3 seconds or less left. See [heaves](../../../docs/decisions/2026-11-30-heaves.md). The chance builder will use it. |
