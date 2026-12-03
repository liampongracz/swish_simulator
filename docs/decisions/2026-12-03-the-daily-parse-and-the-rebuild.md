# The daily parse and the rebuild

Decided 2026-12-03, while building parser step R9, the last of nine. The commands are in
`swish.parsers.cli`, the rebuild is `swish.parsers.rebuild`, and where the parsers stand is
`swish.parsers.standing`. The jobs are in `config/jobs.toml`.

## The problem

Steps R2 to R8 built a parser for each kind of file, each with its own command. Nothing ran them. The
design asks for four things to finish the parsers:

- **The work list.** A file the manifest lists and no parser has read is the work to do.
- **The timed parse.** Pre-game files are in the tables within a minute of arriving, and last night's
  games each morning.
- **Reparse by version.** Raising a parser's version puts its files back on the list.
- **The full rebuild.** The ref, core, pregame and market schemas can be emptied and loaded again
  from the archive. The step passes when a rebuild reproduces every table exactly, and its time is
  recorded.

The first and third were built with each parser: every parser reads its own list, and a file is on
it while it waits or once the parser's version in `config/parsers.toml` is higher than the one that
read it. This step adds what runs them.

## Three commands

| Command | Does | Run by |
| --- | --- | --- |
| `swish parse daily` | Every parser over what it still has to read, in order | The morning chain's step 3, and again at 1:00 PM after the second collect run |
| `swish parse pregame` | The four pre-game parsers, each only if it has a file waiting | The react lane, every minute |
| `swish parse rebuild` | Empties every table the parsers fill, loads it again and compares | A person |

**The order of a full run** is the schedule, the players, the games, the injury reports, the referee
page, the lineups file, the odds, and the names. A game needs its row on the schedule. A pre-game row
needs its game, and a name is looked for among the players of a game's two teams, so the games come
before the pre-game files.

**One parser that ends badly doesn't stop the others.** Each says what it couldn't do, the run goes
on, and it ends with code 1 and the names of the parsers that ended badly. A held game is not that:
it holds only itself, as the design has it, and the run ends well. A file a parser couldn't read is
marked failed and isn't read twice, so the scheduler's second try of the morning step, five minutes
on, finds nothing left and lets the health summary follow.

**`daily` is also the first load and the catch-up.** After days asleep, or with nothing loaded yet,
the first run reads everything that waits.

**`pregame` is quiet when nothing waits**, which is most minutes: it looks at the four lists in one
visit to the database and ends. Before the schedule is loaded it says how many files wait and ends
well, since a job that failed every minute would set off an alert for no reason. Its `--limit` caps the
injury reports and odds responses of one minute. The job uses 50, so that reading a backlog can't hold
up the watch job that runs after it.

**Two runs can meet.** The morning run and the every-minute run read the same lists. A parser writes a
file's rows in one transaction that first deletes them, and the database lets one program in at a time,
so two readers of one file leave the rows one reader would. They only do the work twice.

## The rebuild

`swish parse rebuild` does this:

1. Takes the number of rows and a fingerprint of every table the parsers fill: the tables of the ref,
   core, pregame and market schemas, but for those loaded from the seed files. On the test games that
   is 21 tables.
2. Asks first, naming the environment and the number of rows. `--yes` skips the question.
3. In one transaction, deletes every row of those tables and puts every file a parser has read,
   skipped or failed on back on its list.
4. Runs every parser in order, as `daily` does, timing each.
5. Takes the rows and fingerprints again, and says how long each parser took and which tables came
   back different: another number of rows, or the same number with other values.

It ends with code 1 if any table differs.

- **The fingerprint leaves out `loaded_at`**, the one column a rebuild must change on every row. Every
  other value is in it, including each row's file ID and parser version.
- **The seed files aren't loaded again.** `swish db seed` replaces every seeded table, and one of them,
  `ops.source_gaps`, also holds the rows the daily run adds for itself. A rebuild leaves the seeded
  tables and the ops, model and output schemas exactly as they are.
- **A file a collector's check turned down stays skipped.** It was never a parser's to read.
- **`ops.game_loads` keeps its history.** A rebuilt game has one more row there.
- **Run `swish parse daily` first.** If a file was still waiting before the rebuild, the rebuild reads
  it and a table differs for that reason alone. The command counts the waiting files and says so.
- **In live, pause the lanes first** with `swish pause`, so the every-minute run doesn't work beside
  it. In dev nothing else is running.

A table that comes back different has found a parser whose rows depend on something that isn't in the
archive or the seed files: the order the files arrived in, or what was loaded at the time.

## What was measured

On the saved test games every table comes back the same: a game loaded in full, a game with box
scores and no play-by-play, an injury report, a prop response, an evening's odds, a season's schedule
and a player index, 5,983 rows in all. That is a test, and it runs on every commit.

**The rebuild of the real archive has not been run, and its time is not recorded yet.** The parsers
can't be run on the laptop from where they were written. Once the tables are loaded in dev, this
gives the design's number:

```
uv run swish parse daily
uv run swish parse rebuild
```

The first is the first full load, and it prints each parser's time as well. The earlier steps
estimated that load, from every file read with nothing written, at about an hour. What the rebuild
prints goes in this note, and if a table differs, its name says which parser to look at.

## The scheduler

- **`morning_chain.parse`** is step 3 of the morning chain, in the bulk lane, after the collectors'
  daily run. The health summary now waits for both, as the design has it.
- **`afternoon_parse`** follows the 1:00 PM collect run, which fetches the game files the NBA hadn't
  filled in by the morning.
- **`parse_timed`** is in the react lane every minute, after the job that lists the new files and
  before the watch job.
- **An alert when a file can't be read.** The watch job reads files only, so that it works when the
  database doesn't. So the parse commands write the files fetched in the last day that a parser
  couldn't read to `state/parse_failures.json`, and the new check `parse_failed` reads that. An injury
  report, a referee page, a lineups file or an odds response goes to the phone at once, since it is
  wanted today. A game file, a schedule or a reference file waits for the morning message. The alert
  closes when a later version of the parser reads the file, or a day after the file was fetched.
- **Two new items in the health summary**, `games` and `names`, from `standing`:

| Item | Says | Speaks when |
| --- | --- | --- |
| `games` | Games loaded in the last day, games held, final games no load has tried, and by parser the files waiting over an hour and the files that couldn't be read | A game is held for the first time, a final game from before yesterday was never loaded, a file has waited over an hour, or a file couldn't be read |
| `names` | The names on injury reports and prop odds with no player, by source | More names wait than the last summary had |

A held game is spoken of on the morning it is first held. After that it is on the held list, which
`swish parse held` shows, and the summary only counts it.

## The first load in live

Live's tables are empty until the first `swish parse daily` there. After a deploy:

- **The every-minute run waits.** It says that files wait and the schedule isn't loaded, and ends well.
- **The next morning chain does the first load**, as its step 3, at 6:00 AM. `swish live run
  morning_chain.parse` starts it sooner.
- **It can take longer than the estimate.** The bulk lane ends a job after three hours. Each parser
  marks a file as it finishes it, so a run that is cut short loses nothing, and the next try goes on
  from where it stopped.
- **The health summary and the signal to healthchecks.io wait for it** on that one morning.
- **Load dev first.** The load in dev shows what the real archive does to the parsers before live
  depends on it.

## Where the build departs from the design

- **No separate reparse command.** Raising a version in `config/parsers.toml` is the command: the next
  `daily` run reads the files again. The design's "reparse the affected games" is what the games
  parser's own list already does.
- **`swish parse rebuild`, not `swish db rebuild`.** The design lists a rebuild under both. The one
  that exists empties rows and keeps the tables, so it belongs with the parsers. No migration is run.
- **Games are read one after another.** The design reads files in worker processes. The injury report
  and odds parsers do. The games parser doesn't yet, and the rebuild's time will say if it should.
- **The market's view isn't rebuilt.** The design ends a rebuild of the market schema by reading
  every snapshot again with the pricer's rules. The pricer isn't built.

## Still open

- **The measured time of a full rebuild**, above.
- **Which games' injury rows changed between two reports.** The design has the parser hand these to
  the scheduler, which asks for a new projection run. Nothing asks for runs yet, so it comes with the
  scheduler's step that does.
- **The three games still held** need events built from the second play-by-play. See
  [the corrections file](2026-12-03-the-corrections-file.md).
- **`ref.rosters`**, the dated rosters, is not built. See [past rosters](2026-12-01-past-rosters.md).
