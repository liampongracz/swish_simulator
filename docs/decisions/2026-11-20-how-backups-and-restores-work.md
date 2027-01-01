# How backups and restores work

Decided 2026-11-20, while building scheduler step J8: the morning chain's back up step, the Monday
chain's export and tidy steps, and the restore. The Scheduler and Database tabs say what is backed up
and when. This note records the choices they left open.

## The target is a plain folder that swish never creates

The backup target is one folder named in the outside settings file. swish copies files into it and
knows nothing about what kind of folder it is: a cloud-synced folder, an external drive, a network
share.

- **It must exist already.** An external drive that isn't plugged in is a path that isn't there. If
  swish created the path, the "backup" would land on the laptop's own disk and look healthy.
- **No target, or a target that isn't there, is not a failed step.** The step ends as partial and says
  why, the steps behind it go on, and the health summary's backups item warns: at once with no target,
  and once the newest copy is more than 36 hours old. Retrying every few minutes can't plug a drive in.
- **A copy that breaks part way is a failed step,** retried like any other.
- **One folder per environment** inside the target, so a drill run from dev can't touch live's backup.
- **The doctor is stricter than the lanes.** Added 2026-12-30. A target that isn't there, is inside the
  home folder or can't be written to fails `swish doctor`, since whoever typed it can put it right. The
  doctor a deploy runs only warns of it: a deploy is undone when its doctor fails, and an unplugged
  drive is no reason to keep new code off live.

## The copy is made before the health summary

Changed 2026-12-30. The back up step ran after the check step, so the summary always gave the age of
the day before's copy, and a copy that macOS refused was first spoken of a day later. It now runs
before, and the check step waits for it. A missing target still holds nothing back, since the step ends
as partial. A copy that breaks is tried four times like any other step, and then the day has no summary
and no signal, so healthchecks.io emails at noon.

## Files that iCloud Drive took off this Mac

Added 2026-12-30. With "Optimize Mac Storage" on, macOS takes files that haven't been used off the
disk. Up to macOS 13 it renames each to a hidden placeholder, `.name.icloud`, so to a program the file
is gone: the daily copy would have copied it again, and a restore would have left it out and said
nothing.

- **The daily copy counts a placeholder as a file the backup has.** Archive files never change, so the
  copy in iCloud is the right one.
- **A restore is refused while it would meet one,** before it copies anything. An export with a
  placeholder in it counts too: it would otherwise be passed over for an older week's.
- **From macOS 14 on there is nothing to find.** The file keeps its name and size and is downloaded when
  it is read, so the daily copy is right as it is and a restore works, only slower.

## The daily copy compares names and sizes

Archive files are written once and never changed, so a file of the same name and size in the backup
is the same file, and the daily step copies only what the backup lacks. Each file is copied under a
temporary name and renamed when whole. The weekly tidy step and the restore compare a sample of files
with their hashes, which is where a damaged copy would show.

The weekly step makes the same copy before it copies the export (after review). The export lists every
file saved until then, and the pulls go on between the morning's copy and the export, so without it a
restore from a fresh export would miss the files of those minutes.

The archive's own working files (its staging folder, its lock, the list of files not yet loaded) are
left out. Nothing is ever deleted from the backup's archive.

## The kept features and models are copied whole, once a week

Added 2026-12-29. `data/live/features` holds each week's fitted tables and `data/live/models` the
seasons' league rates. Both are worked out from the archive, so the first backup left them out. But a
run's record names the exact fit it used, and a restored machine can't simulate until every week it
needs is fitted again. Together they are about 110 MB, so copying them is cheaper than waiting.

- **They go with the weekly copy, not the daily one.** The fits change on Mondays, and the weekly step
  runs after the export of the tables that name them.
- **Each folder is copied whole and then swapped in,** where the archive's copy adds what is missing.
  These files can be written again under the same name, so a name and a size don't prove a file is the
  same. The old copy stays until the new one is complete.
- **Files another lane is still writing are left out,** and one that goes while the copy is made is
  passed over: the next week's copy has it.

## The export is Parquet with a manifest of fingerprints

The weekly step exports every table of the ops, model and output schemas, the three that can't be
rebuilt from the archive, in one transaction, so the files agree with each other. `manifest.json`
lists **every** table in the database, exported or not, with its row count and a fingerprint: the
exclusive-or of a hash of each row. It also records the migrations the database had had and the commit
of the code.

- The fingerprint doesn't depend on row order, so it can be compared after a load.
- A restore refuses an export made under a different list of migrations, and names the commit to use.
  Loading old columns into a newer schema by guesswork is how a restore goes quietly wrong.
- The seed tables are noted in the manifest and not exported. They are loaded from the seed files and
  must then match, which checks the seed files in the backup too.
- The export is written to the data folder first, so a Monday without the drive still has its export
  and the next daily copy doesn't need it. Eight are kept, here and in the backup. Only whole ones count
  (after review): eight that were cut short would otherwise have pushed out the last good one.

## A restore proves itself

`swish backup restore --to FOLDER` builds a home folder from the backup alone and compares each
exported table and each seed table with the manifest. The tables built from the archive are counted
and left for the parsers, since a restore can't fill them. "Matches the original" means the original
as it was at the export, which is the only original a backup can know. Archive files saved since then
get their manifest rows after the comparison, so they can't hide a difference.

The list of archive files is held against the files that came back as well (after review). At first only
the files that were there were checked, so a restore from a backup with no archive in it at all said that
everything matched. Now each file the export lists and the backup lacks, or has with another hash, path or
ID, is a line of its own, and the restore fails. This isn't done in dev, whose list is of the live
archive's files.

The drill is a command a person runs, after setup and at the start of each season. It is not a
scheduled job: a restore copies the whole archive, and a weekly copy of everything onto the laptop's
disk would be a poor trade for a check the tidy step's sample mostly covers.

## A weekly job is a daily job with a day

The Monday chain needed "on Mondays after the morning chain, or on the next morning the laptop is
awake". A job with `on = "monday"` is due for the last Monday that has come, runs once however long
the laptop slept, gets a fresh set of tries each morning until it is done, and may wait only for jobs
that run on its day. Nothing new is stored.

## Left open

- **The models folder.** Fitted models will be saved under the data folder and recorded in
  `model.model_versions`. The table is exported, the files are not copied yet. Decide with the model
  fits whether to copy them or to rely on the weekly refit.
- **What-if runs.** The design's tidy step also deletes what-if runs older than a week and their
  draft overrides. That arrives with the projections, step J7.
