# swish.parsers

The ten source parsers, the six builders, name matching and the checks.

- Design: [Parsers](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.33b8djgqasby)
- May import from: common, db and archive.

**Status:** parser step R10, the dated rosters. The schedule and reference parsers are built, with team matching and the
schedule context builder, and so are the box score and rotation parsers and the officials builder. The
event parser reads each game's play-by-play, puts the NBA's later fixes on it, works out who is on the
floor, builds possessions, chances and stints, and loads them with the game's actions when the game
passes the box score test. The corrections file puts right, or accepts by name, what holds a game: of
the 6,927 games in the archive on 2026-12-03, 6,924 load in full, 23 of them with a line of the file,
and every game of the five finished seasons does. The injury
report parser reads each report's PDF into `pregame.injury_reports`: all 27,117 reports in the archive
on 2026-12-03 are read. Step R7's four parts are here. The referee parser reads each saved version of
the referee assignments page into `pregame.referee_assignments`. The lineups parser reads the daily
lineups file into `pregame.lineups`: each team's expected five, active list and confirmed five, from the
time each was first seen. Where the file never had a team's confirmed five before the tip, as in every
season before collection began, one is recovered from the game's box score. The odds parser reads every saved response from The Odds API into
`market.odds_snapshots` and `market.odds`, leaves out the games that had started, and labels each
game's morning, afternoon, pre-tip and closing snapshots. The player names builder gives each row of
an injury report and each prop price its player, and keeps the names that fit nobody on a review list
in `ref.id_map`. A parser that has loaded rows of a few games has those games' names matched, and each
morning's run matches every name again. Three commands run the parsers: every one in order each morning, the pre-game ones each
minute, and a full rebuild from the archive that checks every table comes back the same. On the laptop
the first load of the real archive took 46 minutes and a rebuild 38, for 71.8 million rows:
see [the daily parse and the rebuild](../../../docs/decisions/2026-12-03-the-daily-parse-and-the-rebuild.md).
Step R10 added the transaction log parser, which loads the NBA's log of signings, waivers and trades
into `ref.transactions` with the time each move could first be known, and the rosters builder, which
works out `ref.rosters` from the log, the box score lists, the live roster pulls and the injury
reports: each player's spells on each team, with the time each arrival and each leaving could first be
known. All 9,638 moves of the real log are read. The builder's check against five seasons of real box
score lists is still to be run in dev: see
[building the rosters](../../../docs/decisions/2026-12-05-building-the-rosters.md).

## The commands

| Command | What it does |
| --- | --- |
| `swish parse schedule` | Loads each season's newest schedule file into `core.games`, with a row in `core.team_games` for each team in each game, then works out rest days, travel and time zone change. |
| `swish parse reference` | Loads `ref.players` from the player index, the draft history, the draft combines, the rosters and the player details, and each completed season's totals into `ref.player_seasons`. Each roster that was fetched live also goes into `ref.roster_pulls`, with its fetch time. |
| `swish parse transactions` | Loads the NBA's transaction log into `ref.transactions`: one row per player per signing, waiver, trade, waiver claim and change of contract, with the time the move could first be known. Says how many moves each copy added, and names any kind of move or contract it doesn't know. |
| `swish parse games` | Loads each finished game's box scores and spells: `core.player_games`, each team's line in `core.team_games`, `core.player_game_stats`, `core.player_matchups`, `core.game_officials` and `core.player_spells`, then makes `ref.officials` again. Reads the game's two play-by-plays and, when the game passes the box score test, loads `core.events`, `core.possessions`, `core.chances`, `core.stints` and `core.stint_players`. Logs every attempt in `ops.game_loads`. `--limit` loads that many games, oldest first, and `--game` loads the game it names, even if nothing of it has changed. |
| `swish parse injuries` | Loads each injury report into `pregame.injury_reports`: one row per player per report with his status, the reason as printed and its category, and one row for each team that hadn't filed. Rows of a game that isn't on the schedule are left out and counted. Says how long reading took. `--limit` reads that many reports, oldest first. |
| `swish parse referees` | Loads each saved version of the referee assignments page into `pregame.referee_assignments`: one row per official per game per version, with his role. Then matches the officials to `ref.officials` and gives every game no saved page lists its crew from the box score. |
| `swish parse lineups` | Loads what the daily lineups file said of each team into `pregame.lineups`: one row per player each time a team's entry changed, with whether he starts and whether he is active. Then writes the actual lineup of each loaded game, from its box score, and a confirmed lineup from the box score, dated 20 minutes before the tip and marked as a backfill, for each team whose own confirmed five the file doesn't have from before the tip. That is every team of the seasons before collection began. |
| `swish parse odds` | Loads the prices in each saved response from The Odds API: one row in `market.odds_snapshots` for each game a response has pre-game prices for, and one row in `market.odds` for each price. Then removes the snapshots taken after a game's real tip and labels the rest. Says what it left out: games that had started, games that aren't on the schedule, and books, markets and outcomes the seed files don't have. A long work list is read by several processes at once. `--limit` reads that many responses, oldest first. |
| `swish parse names` | Matches every name on the injury reports and in the prop odds to a player again: writes the player on each row of `pregame.injury_reports` and `market.odds`, and one row per name in `ref.id_map`. Shows the names that wait for review, each with the nearest player. Reads a copy of the database, and holds the database itself only while it writes the rows that differ. The injury report and odds parsers do the same after a load, for the names printed for the games they loaded rows of and no others. |
| `swish parse rosters` | Works out `ref.rosters` again from the transaction log, the box score lists, the roster pulls and the injury reports: each player's spells on each team, with the time each start and each end could first be known. Then sets each team's list in each regular season game against the roster known at 10:00 AM Eastern that morning, by season, and says why the roster lacked each player who went on to play 10 minutes or more. `--misses 2025` lists each of those for the season that starts in 2025. |
| `swish parse held` | Shows the held list: every game whose last load stopped at a step, with the step and the reason, and how many final games no load has tried. Changes nothing. |
| `swish parse daily` | Runs every command above but `held`, in this order: schedule, reference, transactions, games, injuries, referees, lineups, odds, names, rosters. One that ends badly doesn't stop the rest. Says how long each took. The morning chain's step 3, and how a first load or a catch-up is done. |
| `swish parse pregame` | Runs the transactions, injuries, referees, lineups and odds commands, each only if it has a file waiting, and the rosters command after the log or an injury report. Quiet when none has. The react lane runs it every minute. `--limit` caps the injury reports and odds responses of one run. |
| `swish parse rebuild` | Deletes every row of the tables the parsers fill (the ref, core, pregame and market schemas, but for the seeded tables), puts every file back on its work list, runs every parser as `daily` does, and says which tables came back with other rows than before, and in which columns. It labels the odds as of the time it began, so a game that has started since the last load doesn't count as a difference. Asks first unless given `--yes`. |
| `swish parse status` | Shows the files each parser has read or still has to read, and those that wait for the schedule, what the tables hold, how many games and injury reports are loaded in each season, how many games are held, and the games that couldn't be loaded. Changes nothing. |

Run `swish db migrate` and `swish db seed` first: the teams, their names, the arenas and the codes come
from the seed files in `database/seeds`. In dev, run `swish archive sync` as well, which lists the live
archive's files in dev's database. Each command reads only the files still on its work list, so it is
safe to run twice. In dev the files are read from the live archive and the rows go into dev's database.
`swish parse daily` runs the commands in the order they need. By hand, run `swish parse schedule`
before `swish parse games` and `swish parse injuries`: a game needs its row in `core.games`, and so
does an injury report's row. A name is matched among the players a team has listed, so
`swish parse reference` and `swish parse games` come before `swish parse names`. The rosters are worked
out from what the others loaded, so `swish parse rosters` comes last.

To read every file again after a parser's rules change, raise its version in `config/parsers.toml`.
The next run of its command, or of `swish parse daily`, reads them. To load everything again from
nothing, run `swish parse daily` and then `swish parse rebuild`. In live, `swish pause` first.

To let a held game through, add a line to `database/corrections.toml` and run `swish parse games`. A game
held by something the parser has since learned to read is tried again with `swish parse games --game ID`.
`swish parse held` names each held game with its reason, and the newest row of the game in
`ops.game_loads` has every check with what differed. The file's own first lines say how a line is
written.

To match a name that waits for review, add a line to `database/seeds/ref.player_names.csv` with the
source or `all`, the name first name first, and the player's NBA ID. Then run `swish db seed` and
`swish parse names`.

## How a parser is put together

- **A reader** in `sources/` takes one file's content and gives back plain values. It opens no file and
  no database, and reads no clock, so the same content always gives the same values.
- **A loader** (`load_*.py`) takes the files on the work list, hands each to its reader and writes the
  rows in one transaction, with the mark on each file.
- **A builder** in `builders/` reads parsed rows and never a file.
- **The work list** is the manifest, `ops.source_files`. A file is due while it is pending, and again
  once its parser's version in `config/parsers.toml` is higher than the version that last read it. A
  parser leaves each file parsed, skipped with the reason, or failed with the error.
- **A file that waits for the schedule** lists a game that isn't in `core.games` and may still be put
  there. It stays pending, with the time it was read, and is read again only once a schedule has been
  loaded. Past two days after its fetch, or for a game more than two weeks away, the listing is taken
  for a mistake and the file is marked parsed with what it left out
  ([decision](../../../docs/decisions/2026-12-29-files-that-wait-for-the-schedule.md)).
- **A version** is on every row. Raise a parser's number in `config/parsers.toml` when its rules change,
  and its files are read again on the next run.

## How a game is loaded

The schedule and the players are loaded file by file. A game is loaded whole:

- A game is due when one of its files is still to read, when the list of known gaps,
  `ops.source_gaps`, says something of its files that its last load didn't know, or when its lines in
  the corrections file aren't the ones its last load logged.
- The newest good copy of each file is read. Older copies are skipped, and a copy that can't be read is
  marked failed and the one before it is used.
- `game_load.py` turns what the readers found into the game's rows and runs the checks. It opens no
  file and no database.
- The game is written in one transaction: its old rows go and the new ones come.
- A game that meets an error nobody expected stops no other game. Nothing of it is written, its files
  stay on the work list, the command names it and ends badly, and the next run tries it again. An error of
  the database that has nothing to do with the rows, such as a full disk, ends the run.
- `ref.officials` is made again after the games, also when the run ended with an error, and by the next
  run when an official of a loaded game isn't in it.
- A game goes through the design's nine steps and is held at the first that fails. A traditional box
  score that is missing or doesn't add up leaves the game as it was. A live play-by-play that is
  missing, or whose running score doesn't follow its actions, holds the game at the events. After
  that come who is on the floor, possessions and chances, stints and the box score test, in
  `game_events.py`. A game held at any of them has its box scores and spells loaded and keeps the
  events it had, or none. Spells that came from the play-by-play it is held for don't replace the ones its
  events were built on, and neither does a load without any.
- A game whose rotation doesn't put five players a side on the floor at every moment gets its spells
  from the play-by-play's substitutions, where those add up to the box score's minutes.
- The checks that hold nothing are written in `ops.game_loads.checks` with the rest.
- The live play-by-play is never changed after a game, and the box score is. `event_fixes.py` takes
  the changes from the NBA's second play-by-play, PlayByPlayV3, and lists each one. An action that file
  has under another number is found by its kind, team, player and time. A steal or block
  given to somebody who isn't in the box score, as once to a referee, is left out. They are written in
  `ops.game_loads.corrections`.
- Step 4 is the corrections kept by hand. `corrections.py` puts the game's lines of
  `database/corrections.toml` on its actions: a reorder before the running score is checked, a set,
  drop or add after the NBA's own fixes, and a waiver when a check finds the difference it names. Each
  line is logged after the NBA's fixes, used or not. A line that no longer fits the game holds it at
  the step `corrections`.

See [the schedule and the players](../../../docs/decisions/2026-12-03-the-schedule-and-the-players.md)
for the choices step R2 made, [box scores and spells](../../../docs/decisions/2026-12-03-box-scores-and-spells.md)
for step R3's, [the events and the later fixes](../../../docs/decisions/2026-12-03-the-events-and-the-later-fixes.md)
for step R4's, and [possessions, chances and stints](../../../docs/decisions/2026-12-03-possessions-chances-and-stints.md)
for step R5's, with the measured pass rate and the games that are held,
[the corrections file](../../../docs/decisions/2026-12-03-the-corrections-file.md) for step R8's, with
what became of each held game, and
[the injury reports](../../../docs/decisions/2026-12-03-the-injury-reports.md) for step R6's, with the
two layouts and what was measured over every report in the archive, and
[the referee page](../../../docs/decisions/2026-12-03-the-referee-page.md) and
[the lineups file](../../../docs/decisions/2026-12-03-the-lineups-file.md) for the first two parts of
step R7, [the odds](../../../docs/decisions/2026-12-03-the-odds.md) for the third, with the label
rules and how they fall on three seasons of snapshots, and
[matching names to players](../../../docs/decisions/2026-12-03-matching-names-to-players.md) for the
fourth, with the rules, what was measured over every stored name, and where the build departs from the
design.

## What is here

| Module | What it does |
| --- | --- |
| `cli.py` | The `swish parse` commands. |
| `worklist.py` | Which archive files a parser still has to read, how it marks them, and how it reads one from the archive of record. |
| `rebuild.py` | The full rebuild: which tables the parsers fill, emptying them and putting every file back on its list, and each table's rows and fingerprint before and after. |
| `coaches.py` | The check on `ref.coach_spells`, the list of head coaches kept by hand: each team's newest live roster names its head coach, and the health summary speaks of a team where the two differ. |
| `standing.py` | Where the parsers stand, for the scheduler: the files that wait or couldn't be read, the games held, the names waiting, and the small file of what couldn't be read lately that the watch job reads. |
| `names.py` | Cleaning a name, matching a team's name or code to its NBA ID through `ref.team_names`, matching an official's name to his ID, and saying which player a printed name fits among those it could mean. |
| `seeds.py` | The seed tables the parsers read: the teams with their names, and the arenas with theirs. |
| `sources/schedule.py` | The schedule parser: which listed games become games, and what is read of each. |
| `load_schedule.py` | Writes each season's newest schedule into `core.games` and `core.team_games`, matches arenas and marks neutral sites. |
| `builders/schedule_context.py` | Rest days, back-to-backs, travel and time zone change for each team in each game. |
| `sources/reference.py` | The readers of the six reference files. |
| `load_reference.py` | Assembles `ref.players` and `ref.player_seasons`, and keeps each live roster pull in `ref.roster_pulls`. |
| `sources/transactions.py` | The transaction log reader: each player's move in one copy of the log, with its kind, its contract and the order the moves of a day were made in. |
| `load_transactions.py` | Reads the copies of the log in the order they were fetched and writes each move with the time it could first be known. |
| `builders/rosters.py` | `ref.rosters`: every record of who was on a team taken in the order it could be known, the 10-day and offseason rules, and the check against the morning roster. |
| `sources/box_scores.py` | The readers of the traditional, tracking, hustle and matchup box scores, the summary and the live box score, and the rule that gives a player his status. |
| `sources/rotation.py` | The rotation reader: each player's spells on the floor, and whether they put five a side on the floor for the whole game. |
| `sources/events.py` | The event parser's reader: one row for each action of the live play-by-play, the check that the running score follows the actions, the box score counts the actions add up to, and the five shot zones. |
| `sources/stats_events.py` | The reader of the NBA's second play-by-play, PlayByPlayV3, which has what was changed after the game. |
| `event_fixes.py` | Puts the second play-by-play's changes on the live feed's actions, and lists each one. |
| `on_floor.py` | The ten players on the floor for every action: the rotation says who, the play-by-play's substitutions say in which order, and the feed alone gives the spells of a game with no usable rotation. |
| `game_state.py` | The score, each team's fouls toward the penalty and each player's personal fouls at any point of a game. |
| `possessions.py` | Possessions and chances from a game's actions. |
| `stints.py` | Stints: the stretches with the same ten players, and the possessions and points of each. |
| `corrections.py` | The corrections kept by hand: reads `database/corrections.toml`, and puts one game's lines on its actions and before its checks. |
| `box_test.py` | The box score test: what a game's actions, possessions and chances must add up to. |
| `checks.py` | A check: its name, whether it passed, and what differed. |
| `game_events.py` | Steps 5 to 9 for one game: the rows of the five event tables, or the step the game is held at. |
| `game_load.py` | One game: from what its files say to its rows, its checks and how far it got, following the list of known gaps. |
| `load_games.py` | Finds the games that are due, reads the newest copy of each file, and writes each game in one transaction. |
| `sources/injury_reports.py` | The injury report reader: the rows of one report from its PDF. Columns from the header row, rows from the table's ruled lines, words from the gaps between letters. |
| `reasons.py` | Sorts an injury report's printed reason into a category, by the keywords in `ref.reason_keywords`. |
| `load_injuries.py` | Ties each report's rows to a game and a team and writes them, a batch of files in one transaction. A long work list is read by several processes at once. |
| `sources/referees.py` | The referee page reader: the NBA crews of one day, each official with his role and number. |
| `load_referees.py` | Ties each crew to its game and each official to his ID, and writes every saved version of the page. |
| `builders/referee_assignments.py` | Gives an official named before his first game his ID once he has worked one, and copies from the box scores the crews of the games no saved page lists. |
| `sources/lineups.py` | The lineups file reader: each team's entry in one copy, as one line a player. |
| `load_lineups.py` | Reads a day's copies in order and writes a team's entry each time it changes. |
| `builders/actual_lineups.py` | Writes each loaded game's actual lineup, from its box score. |
| `builders/recovered_lineups.py` | Writes a confirmed five and active list from the box score, dated 20 minutes before the tip, for each team whose own the file doesn't have from before the tip. |
| `builders/player_names.py` | Gives each row of an injury report and each prop price its player, from the players the team or the game's two teams have listed and, failing that, those a live roster or the transaction log brought to them, and keeps `ref.id_map` with the names that wait for review. Matches every name, or those of the games it is given. |
| `sources/odds.py` | The odds reader: the games in one response from The Odds API, each with its prices as columns, and what was left out. |
| `load_odds.py` | Ties each game a response lists to its game, and writes a snapshot and its prices for each one that hadn't started. A long work list is read by several processes at once. |
| `builders/snapshot_labels.py` | Removes the snapshots taken after a game's real tip, and labels each game's morning, afternoon, pre-tip and closing snapshots. |
| `builders/officials.py` | `ref.officials` from the officials of every loaded game. |
| `queries.py` | Every SQL statement the parsers run. |
| `closing.py` | Which odds prices were taken before a game started, and which snapshot is a game's closing line: the books' start, the real tip from the play-by-play, and the late mark. See [the closing line](../../../docs/decisions/2026-11-25-the-closing-line.md). |
| `heaves.py` | Which shots are end-of-period heaves: the action the feed logs from 2025-26, credited to the team with no player, and the same shot in the seasons before, by the league's rule of 36 feet or more with 3 seconds or less left. See [heaves](../../../docs/decisions/2026-11-30-heaves.md). The chance builder uses it. |
