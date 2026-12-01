# One archive of record

Decided 2026-11-30 by Liam, from finding 5 of the design inspection before the parsers are built. It
applies to the raw archive of both environments.

## The problem

The game backfill of 2021-22 to 2025-26, and this season's games of November 9 to 18, were fetched in dev,
so they sit in `data/dev/archive`. The odds, the injury reports and every live pull sit in
`data/live/archive`. Each environment read only its own archive, so neither could see both the games and
the odds. The import that `2026-11-17-paid-pulls-land-in-live.md` calls for wasn't built, and the two
archives' file IDs overlap: on 2026-12-01 live's ran to 11,510 and dev's to 56,407.

## The decision

1. **The live archive is the archive of record.** Only the live copy writes it, and the live database is
   built from it.
2. **Dev's files are copied in once, with new IDs,** by `swish live archive import --from dev`, before
   anything is parsed, so no parsed row ever points at an old ID. Dev's files stay where they are.
3. **The games in neither archive are fetched from the live copy.** On 2026-12-01 that was 150 of this
   season's 296 finished games: October 20 to November 8, and November 19.
4. **Dev reads the live archive, read-only,** and keeps its own archive only as a scratch space for trying
   a collector. The database, the models and the runs are what tell the two environments apart. Dev's
   manifest is filled from the live archive with live's file IDs, and a scratch file never enters it.

## How the import keeps every file

- It copies and never moves: the dev archive is read through paths that refuse every write.
- Each file is checked against its hash before it is copied and after.
- `data/live/archive/_imports/from_dev.jsonl` pairs every dev file ID with its live ID, and each imported
  companion says where it came from in `imported_from`, with its dev file ID and dev pull ID.
- A stopped run is finished by the next one, and a file is never copied twice.
- Files that a collector's check turned down come too, under `_rejected`.

## What stays in dev

- **Plan files and the pull log.** Dev's pulls aren't live's: copying a plan for a past day into live
  would set live's daily run working on that day. The dev pull IDs are kept in the record and in each
  companion, so a file can still be matched with its dev plan.
- **The dev database.** As the 2026-11-17 note says, the raw archive is what moves, never the database.

## What needs nothing

The list of known gaps, `database/seeds/ops.source_gaps.csv`, names files by source, endpoint and game, not
by file ID. Both environments load the same seed file, so it applies to the imported files unchanged.
