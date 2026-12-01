# Paid pulls land in the live archive

Decided 2026-11-17, while setting up the environments (step G2). It applies when the collectors are built.

## The problem

Live and dev share one settings file, so they share The Odds API key. Credits spent on a pull in dev come
out of the same budget as live, and the odds backfill (step C7) costs up to 3.8 million credits. Pulls
made in dev land in `data/dev/archive`, which the live system never reads, so they would be bought twice.

## The decision

The raw archive is what moves from dev to live, never the database.

1. **Dev pulls stay small.** While a collector is being built, it pulls a day or two in dev, after a dry
   run that prints the credit cost without fetching.
2. **The backfill runs as live.** Step C7 runs from the live copy once the collectors are merged, so its
   files land in `data/live/archive` directly.
3. **A one-time import for what is worth keeping.** A command run from the live copy, with
   `SWISH_ENV=live`, copies chosen raw files from `data/dev/archive` into `data/live/archive` with their
   companion files, and checks each hash. The live parsers then load them.
   Built 2026-12-01 as `swish live archive import --from dev`. See
   `2026-12-01-one-archive-of-record.md`.

## Why not copy the dev database to live

- The dev database holds dev runs, test overrides and possibly tables from a migration that isn't merged.
- The parsed schemas (ref, core, pregame and market) are rebuilt from the archive by the live code, so a
  copied database adds nothing the archive doesn't.
- Only live writes to live. The import reads dev and writes live from the live copy, so the guard holds.

## Still to decide with the collectors

- Whether dev may send phone alerts at all. The plan is that it doesn't.
- ~~Whether odds pulls in dev need an explicit flag, so a dev run can't spend credits by accident.~~
  Decided 2026-11-19, with step C6: they do. In dev, `swish collect timed` and `swish collect daily` plan
  and fetch no odds unless `--spend` is given, and say what the odds would cost. The live copy needs no
  flag.
