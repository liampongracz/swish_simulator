# Restoring from the backup

The backup is a folder outside this laptop's data, named in `settings/config.toml`:

```toml
[backup]
target = "/Volumes/Backup/NBA_SIM"
```

`deploy/README.md` has the one-time setup. This page says what the backup holds, how to check that it
works (the restore drill), and what to do when the laptop's copy is gone.

## What the backup holds

Each environment has its own folder in the target. The lanes back up only live, into `<target>/live`:

| Folder | What it holds | Written |
| --- | --- | --- |
| `archive/` | Every raw file the collectors saved, laid out as under `data/live/archive` | Every morning, by the chain's back up step, and with the export on Monday |
| `exports/<day>/` | The ops, model and output schemas as Parquet, one file a table, and `manifest.json`, which lists every table's row count and a fingerprint of its rows | Every Monday. The newest eight are kept |
| `seeds/` | The lookup tables' CSV files from `database/seeds` | Every Monday |
| `features/` and `models/` | The kept feature files with the weeks' fits, and the league's rates | Every Monday, whole. One copy is kept |
| `repository/swish.bundle` | The repository with its whole history, in one file | Every Monday |

What it doesn't hold, and why:

- **The tables built from the archive** (games, events, odds and the rest). The parsers build them
  again from the archive's files.
- **The keys.** `settings/config.toml` is never copied anywhere. After a loss, fetch the keys again
  from The Odds API, Pushover and healthchecks.io.
- **Logs, plans and the lanes' state.** They describe the laptop that was lost.

The features and models could be worked out again too, by `swish features update` and `swish refit`
once the archive is parsed. They are about 110 MB, and with them a restored machine can simulate as soon as
its tables are built. A fit is used only by the feature set that made it, so after a restore onto newer code
some are worked out again.

What a loss costs: the archive files saved since the last morning's copy, and the changes to the ops,
model and output tables since the last Monday's export.

```bash
uv run swish live backup status    # where the backup goes, and when each part was last copied
```

The health summary, and so the morning message, warns when the archive hasn't been copied for 36 hours,
and when no weekly export has been copied yet or the last is over nine days old.

A backup in iCloud Drive needs **Keep Downloaded** set on its folder: right-click it in Finder. Without
it macOS may take files off this Mac that haven't been used lately. Up to macOS 13 a hidden
`.name.icloud` file then stands in for each one. Later versions keep the file's name and size, and
download it when it is read, which needs the network. swish knows both. The daily copy doesn't copy
those files again, and `swish doctor` counts them. A restore stops before it copies anything, since it
would leave them out or wait for the network at each one.

## The restore drill

A backup that has never been restored isn't known to work. Run the drill once after setting the
backup up, and again at the start of each season. It reads only the backup and writes only the folder
you name, so it is safe while the lanes run.

```bash
cd ~/projects/NBA_SIM/swish_sim
uv run swish live backup daily      # so the backup holds this morning's files
uv run swish live backup weekly     # a fresh export, so the comparison is with the database as it is now
uv run swish live backup restore --to ~/projects/NBA_SIM_restore_drill
```

The restore:

1. copies the archive back from the backup,
2. builds a new database from the migrations and the seed files,
3. loads the newest export into it, and copies the kept features and models back,
4. compares every exported table and every seed table with the row count and fingerprint the export
   wrote down for the original,
5. compares a sample of the restored archive files with their hashes, and
6. looks for each file the export's list of archive files names, and adds a row to that list for each
   file saved after the export.

It ends with `Every one of the N tables matches the original as it was at the export.` and exit code 0,
or it lists each table and file that differs or is missing and ends with exit code 1. The tables built from the
archive are not compared: the restore says how many there are and how many rows they held, and they
stay empty until the archive is parsed again. The folder must be new or
empty, and outside `~/projects/NBA_SIM`. When you have looked at it:

```bash
rm -rf ~/projects/NBA_SIM_restore_drill
```

## When the laptop's copy is gone

1. **Make the home folder and the working clone**, as in the main README's Setup. If GitHub is gone
   too, clone from the bundle: `git clone <target>/live/repository/swish.bundle swish_sim`.
2. **Write `settings/config.toml`** with the keys and the `[backup]` table.
3. **Make the live copy**: `uv run swish doctor`, then `uv run swish deploy`. Don't install the cron
   lines yet.
4. **Restore into a folder of its own**: `uv run swish live backup restore --to ~/projects/NBA_SIM_restored`.
   If it stops with `Use the code the export was made with, commit <id>`, the migrations have moved
   on since the export. Run `uv run swish deploy --commit <id>`, restore, and deploy the newest commit
   afterwards, which applies the newer migrations to the restored database.
5. **Put the restored data in place**, once the restore says every table matches:

   ```bash
   mv ~/projects/NBA_SIM/data/live ~/projects/NBA_SIM/data/live_empty
   mv ~/projects/NBA_SIM_restored/data/live ~/projects/NBA_SIM/data/live
   ```

6. **Look, then start the lanes**: `uv run swish live db status`, `uv run swish live archive status`
   and `uv run swish live archive check`, then `uv run swish cron install`. The next morning chain
   fetches what the days since the loss still allow.

## When something is wrong

| What you see | What it means | What to do |
| --- | --- | --- |
| `not backed up: no backup target is set` in `swish live status` | The settings file has no `[backup]` table | Add it, as in `deploy/README.md` |
| `the backup folder ... isn't there` | The drive isn't plugged in, the cloud folder isn't signed in, or the folder was never made. swish never creates it, so a missing drive can't become a folder on the laptop's own disk | Plug the drive in, or create the folder once by hand |
| `the backup folder ... is inside ...` | The target is inside the home folder, so losing the laptop's disk would lose both | Name a folder outside `~/projects/NBA_SIM` in the settings file |
| `The newest backup of the archive is N days old.` in the morning message | The back up step hasn't copied for more than 36 hours | `uv run swish live backup status`, fix the target, then `uv run swish live backup daily` |
| `N files of the backup are only in iCloud` from a restore, or a warning like it from the daily copy or the doctor | macOS took files of the backup off this Mac to save room | In Finder, right-click the backup folder, choose Keep Downloaded and wait for the download |
| `No weekly export has been copied to the backup yet` in the health summary | The target was set after the last Monday chain ran | `uv run swish live backup weekly`, or wait for Monday |
| `... holds no export yet` from a restore | No Monday has passed with a target set | `uv run swish live backup weekly` |
| `N problems. ...` from the tidy step, with the first of them | A sampled archive file no longer matches the hash written when it was saved, or a file, its companion and the database's list of files don't agree | `uv run swish live archive check` lists them. Copy the good file back from the backup's `archive/` |
| `... couldn't be deleted` from the tidy step | An old folder of logs or of a run is still there | Look at why, such as a folder open in another program or without permission. Next Monday's step tries again |
