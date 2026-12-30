# Files that wait for the schedule

Decided 2026-12-29 from Liam's review of the live system. It applies to the four pre-game files that name
games: the injury reports, the referee page, the lineups file and the odds.

## The problem

A file can list a game that isn't in `core.games`. The schedule may only be behind, so the loaders left
such a file on the work list until the game was there or its day had passed, and read it again on each run.
The react lane runs the parsers every minute.

On 2026-12-23 two odds responses, fetched at 10:15 and 10:30 PM Eastern, listed Dallas at Sacramento on
2027-01-05, and one of them on 2027-12-23. Neither game exists. From then on every minute read both files,
deleted and wrote again their 672 prices, labeled the snapshots and matched the names, with the live
database held for 6 to 43 seconds. It went on for five days, and would have for a year.

The same files also held back the scored runs. A scored run starts once the files pulled for its cutoff
are read, and a file on the work list didn't count as read. A response like these at a cutoff would have
had every run of that cutoff wait the full five minutes.

## The decision

1. **A game is waited for only while it may still come.** It must be a game of today or the next 14 days,
   in a file fetched in the last 48 hours. The schedule is fetched every morning, so a game it still
   lacks after two days isn't on its way. Past that the file is marked parsed, with what it left out in its
   note, as any other file that lists a game the NBA doesn't.
2. **A file that waits is read again only once a schedule has been loaded.** Until then it would give what
   it gave before. It stays pending, and `parsed_at` says when it was read. A pending file whose
   `parsed_at` is later than the newest `loaded_at` in `core.games` isn't due.
3. **A file that waits counts as read** for the start of a scored run, and isn't among the files the health
   summary says were passed over: its other games' rows are in the tables.

The rule is in one place, `swish.parsers.worklist`, for all four loaders.

## What it gives up

A book can list a playoff game days before the NBA schedules it. If the NBA takes more than two days, the
snapshots from before then stay left out. Every later response has the game, so its labeled snapshots and
its close aren't touched. A higher number for the parser in `config/parsers.toml` reads the old files again.
