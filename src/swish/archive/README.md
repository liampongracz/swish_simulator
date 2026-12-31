# swish.archive

Writes and reads raw files, their companion files and the manifest. The raw files themselves live under the data folder.

- Design: [Main plan](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.0) and [Data collectors](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.sm4ktqebgomi)
- May import from: common and db.

## How the archive is laid out

One request is one file, exactly as it arrived. Files are filed by what was asked for, then by when they
are about, so the folders can be browsed by hand:

```
data/<environment>/archive/
├── README.txt                              a short note on the layout, for a person browsing
├── nba_stats/                              the source: who was asked
│   ├── boxscoretraditionalv3/              the endpoint: what was asked for
│   │   └── 2025-26/                        the season
│   │       └── 2025-11-18/                 the date the files are about (Eastern)
│   │           ├── BOS-at-PHI_0022500123_20251119T110512Z.json.gz
│   │           ├── BOS-at-PHI_0022500123_20251119T110512Z.json.gz.meta.json
│   │           ├── BOS-at-PHI_0022500123_20251121T110731Z.json.gz           the pull two days later
│   │           ├── BOS-at-PHI_0022500123_20251121T110731Z.json.gz.meta.json
│   │           ├── DEN-at-LAL_0022500127_20251119T110547Z.json.gz
│   │           └── ...
│   └── playbyplayv3/ ...
├── nba_injury/injury_report/2025-26/2025-11-18/report-0515PM_20251118T221602Z.pdf
├── odds_api/odds/2025-26/2025-11-18/odds_20251118T221501Z.json.gz
├── _rejected/                              responses a collector's check turned down, in the same layout
├── _imports/from_dev.jsonl                 the record of files copied in from dev: old ID and new ID
├── _listed_gaps.jsonl                      the game files swish listed as gaps by itself, and when
├── _pending/  _staging/                    the archive's own bookkeeping
└── _next_file_id  _lock
```

- **The date folder** is the date the file is about: the game date for a game file, the report date for an
  injury report, the day of the slate for odds, lineups and referees. Every pull of a game lands in the one
  folder whenever it was fetched, so the first pull, the second pull two days later and a backfill sit side
  by side. A file that is about no date, such as the schedule, is filed under the Eastern date it was
  fetched on.
- **The file name** starts with a label for what the file covers and ends with the UTC fetch time. A game
  file's label is `AWAY-at-HOME_gameid`, from `game_label`, so a date folder sorts by game and
  `swish archive ls --game BOS-at-PHI` finds a game's files under every endpoint. A file with no label is
  named for its endpoint.
- **The season folder** is given by the collector, which knows it from the schedule. A file that belongs to
  no season goes under `no-season`.
- **JSON and HTML are gzipped. A PDF is kept as it arrived**, so an injury report opens with a click.
- **The companion file** sits beside its file, with `.meta.json` added to the name. It is readable JSON:
  the source, the request, the season, date and game, the fetch time, the status, the hash and size of the
  content as it arrived, whether it was a backfill, the file's ID, and the ID of the planned pull that
  asked for it, when one did.
- **Nothing is overwritten or changed.** A repeat pull is a new file, and files are saved read-only. Swish
  never deletes an archive file.
- **`layout.py` is the only module that decides** where a file goes and what it is called.

## What is here

| Module | What it does |
| --- | --- |
| `layout.py` | Where a file goes and what it is called. |
| `writer.py` | `Archive.save`: one response in, one whole file and its companion out. Hands out file IDs. |
| `companion.py` | The companion file's fields, and reading one. |
| `importer.py` | Copies another environment's archive files into this one, each with a new file ID. |
| `reader.py` | What the archive already holds (`saved_copy`, `newest`), the newest copy a check turned down (`rejected_copy`), a file's content as it arrived, and whether a file still matches its companion. A companion whose file has been deleted doesn't count as a saved copy. |
| `manifest.py` | Loads `ops.source_files` from the companion files: `load_pending` and `sync`. |
| `check.py` | Every file has its companion, and files match their hashes. |
| `queries.py` | Every SQL statement this folder runs. |
| `cli.py` | The `swish archive` commands. |

## How a collector uses it

```python
from swish.archive import Archive, Pull, Reply, game_label, load_pending

archive = Archive(runtime.paths, written_by=runtime.checkout.commit)
pull = Pull(
    source="nba_stats",
    endpoint="boxscoretraditionalv3",
    params={"GameID": "0022500123"},
    season="2025-26",
    game_date=date(2025, 11, 18),
    game_id="0022500123",
    label=game_label("BOS", "PHI", "0022500123"),
    reason="scheduled",
)
result = archive.save(pull, Reply(content=response.content, extension="json", http_status=200))
...
load_pending(runtime.paths)  # after a batch of saves, and never needed for a save to succeed
```

- **`save` never touches the database.** A pull that must happen at a set minute is saved even while
  another job holds the database. Each save leaves a link in `_pending`, and `load_pending` turns those into
  manifest rows in short visits.
- **One bad entry keeps no other file waiting.** An entry `load_pending` can't read, or that disagrees with
  a row the manifest has on a file's ID, path or hash, stays in `_pending`. Every other file gets its row,
  and then `PendingError` names the ones left. The react lane's `load_logs` job fails each minute until
  somebody looks, which sends an alert, and what it loads is loaded all the same. `swish archive sync` names
  them too. It clears an entry only once its file has its row.
- **A polled page passes `only_if_changed=True`.** When the content is the same as the last saved copy of
  the same request for the same date, `save` returns `Unchanged` and writes nothing. A copy whose file has
  been deleted doesn't count, so the page is saved again.
- **A response that fails the collector's check passes `rejected="the reason"`.** It is kept under
  `_rejected`, in the same layout, and its manifest row is marked `skipped` so that it is never parsed.
- **A key never goes in.** `save` refuses a request whose parameters or address hold a key, and a response
  whose headers do, because all of them are written to the companion file. It looks inside nested
  parameters and at the values too, such as an address with `apiKey=` in it.
- **A backfill pull passes `is_backfill=True`**, so no parser uses its fetch time as the time its content
  was known.

## No partial files

A file is written in full to `_staging` and flushed to disk, and only then given its name in the archive
with a hard link, which either happens or doesn't. The companion follows the same way, straight after its
file. A program killed at any point leaves no partly written file under an archive name, and a test kills
a save before each step in turn to show it. Killed in the instant between the two links, a save leaves a
whole file with no companion: the pull was never recorded as done, so it is fetched again, and
`swish archive check` notes the leftover. The archive needs a disk that allows hard links, which the Mac's
internal disk does.

The link in `_pending` comes last. Killed just before it, a save leaves a whole file with its companion
that `load_pending` isn't told of. The weekly tidy step runs `sync`, which finds it. That step also
deletes what killed saves left in `_staging`.

## The manifest and file IDs

`ops.source_files` has one row for each archive file, and every parsed row points back to one through its
file ID. The writer hands out the ID, from a counter kept in the archive, and writes it in the companion
file. The counter is flushed to the disk before the ID is used, so after a power cut it is never behind
the files. Everything in a manifest row except the parse status comes from the companion file, so
`swish archive sync` on an empty table rebuilds the manifest exactly, IDs included. A rebuilt row starts
again as `pending`, which is right for a database that is being rebuilt. A companion that can't be read
is reported, and every other file still gets its row.

A save whose companion can't be made, such as one with a fetch time that has no time zone, is refused
before it takes an ID. If the counter is lost, the next save works it out from the companion files and the
links in `_pending`. One companion that can't be read doesn't stop that: where its ID can't be made out,
the IDs jump by a thousand, because a gap does no harm and one ID for two files would.

Each environment's archive has its own counter, so a file copied from the dev archive into the live one
needs a new ID. The import below gives it one. If the counter is ever lost or behind the files,
`swish archive sync` moves it past the highest ID on disk and in the manifest.

## The archive of record

The live archive is the archive of record: only the live copy writes it, and the live database and dev's
are both built from it. Dev's own archive, `data/dev/archive`, is a scratch space where a collector being
built saves its files.

- **`Paths.of_record()`** gives the paths whose `archive` is the archive of record: the paths themselves in
  live and in tests, and in dev the live environment's paths for reading, which refuse every write.
  Anything that reads the archive for what it holds, rather than to decide what to fetch, goes through it:
  the manifest's `sync`, the `swish archive` commands, the audit and, when they are built, the parsers.
- **A collector in dev reads and writes dev's own archive,** so trying one never touches live, and its
  plans judge what is done from what dev has fetched.
- **A scratch file never enters a manifest.** A save in dev leaves no link in `_pending`, and
  `load_pending` does nothing there. Dev's manifest is filled from the live archive by
  `swish archive sync`, with live's file IDs, so a file has one ID wherever it is read.
- **Dev's manifest from before** may still list dev's own files under their dev IDs. `sync` names the
  mismatch, and `swish archive sync --rebuild`, which only works in dev, empties dev's list of files and
  loads it again from the live archive. No file is touched.
- **The commands** look at the archive of record. In dev, `--scratch` on `status`, `ls`, `show` and
  `check` looks at dev's own instead.

## Importing dev's archive into live

The live archive is the archive of record: only the live copy writes it, and the live database is built
from it. The game backfill of 2021-22 to 2025-26 and this season's first games were fetched in dev, so
they are copied in once, before anything is parsed, because a parsed row points at its file by ID.
`docs/decisions/2026-12-01-one-archive-of-record.md` has the decision.

```
uv run swish live archive import --from dev --dry-run     # what it would copy, with sizes
uv run swish live archive import --from dev               # copy, check and record
```

- **Copy, never move.** The dev archive is read through paths that refuse every write, and nothing there
  is changed or removed.
- **Same file, new ID.** The file is copied byte for byte, to the same place below the archive folder.
  Its companion is written again with a new live file ID, and the IDs keep the order the files were first
  saved in. The pull ID, which pointed at dev's plans, moves into `imported_from` with the dev file ID,
  when it was copied and by which commit. Everything else in the companion is as it was.
- **Checked twice.** Each file is compared with its hash before it is copied, and its copy is read back
  before it gets its name. A dev file that no longer matches is left out and named. A copy that isn't
  the same is deleted, the import stops, and the next run copies the file again.
- **A record of every file.** `_imports/from_dev.jsonl` gets a line for each file, pairing its dev ID with
  its live ID. The line is written before the file is copied, so a run that is stopped is finished by the
  next one with the same ID.
- **No duplicates.** A file live already holds for the same request, with the same content, isn't copied
  again, and its line points at live's copy. A different file already at the same place is left alone
  and named. So are a companion whose file is missing, a companion that can't be read and two dev files
  with one ID, and the import goes on with the rest.
- **Rejected files come too**, under `_rejected`, so the games collector in live sees what dev saw: a box
  score the NBA turned down is fetched from its stand-in, not asked for again.
- **What stays in dev:** its plan files and its pull log. Dev's pulls aren't live's, and a live plan for a
  past day would set the daily run working on it. The record and `imported_from` keep the dev pull IDs,
  so a file can still be matched with its dev plan.
- **The manifest** gets a row for each copy at the end of the run, and for any that an earlier run was
  stopped before it could list.

## Commands

None of these fetch anything, and none changes or removes an archive file. The import adds files to the
archive it runs in.

| Command | What it does |
| --- | --- |
| `uv run swish archive status` | Where the archive is, and the files, size and dates for each source and endpoint. In dev, the live archive; `--scratch` shows dev's own |
| `uv run swish archive ls` | Lists files. Narrow with `--source`, `--endpoint`, `--season`, `--date` and `--game` |
| `uv run swish archive show <id or path>` | Prints what the companion says and then the content, unzipped and laid out. `--lines 0` prints it all |
| `uv run swish archive sync` | Adds a manifest row for every file that lacks one. `--dry-run` says what it would add. In dev it reads the live archive, and `--rebuild` first empties dev's list of files |
| `uv run swish archive check` | Every file has its companion, its row and an ID of its own, and a sample matches its hash. `--all` compares every file. It notes files that can be written to |
| `uv run swish live archive import --from dev` | Copies the dev archive's files into the live archive, with new file IDs. `--dry-run` writes nothing |

To read a file without swish: `gunzip -c <file> | less`, or `gunzip -c <file> | python -m json.tool | less`
for laid-out JSON. Don't unzip a file in place by double-clicking it in Finder, which leaves a second copy
in the archive. `swish archive check` notes any file that has no companion.
