"""The ``swish archive`` commands: look at the raw archive, and keep its manifest in step with it.

None of these fetch anything, and none changes or removes an archive file.
"""

import json
import os
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Annotated

import typer

from swish.archive import importer, layout, queries
from swish.archive.check import check_files
from swish.archive.companion import Companion, read_companion
from swish.archive.errors import ArchiveError
from swish.archive.manifest import SyncReport, forget_all, pending_entries, sync
from swish.archive.reader import read_content
from swish.archive.writer import Archive
from swish.common import Clock, Environment, Paths, Runtime, SystemClock, is_within
from swish.db import visit

app = typer.Typer(
    help="The raw archive: list and read the files that were fetched, and keep the manifest in step.",
    no_args_is_help=True,
)

_TEXT = frozenset({"json", "html", "htm", "txt", "csv", "xml"})


def _size(count: float) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if count < 1024 or unit == "GB":
            return f"{count:,.0f} {unit}" if unit == "bytes" else f"{count:,.1f} {unit}"
        count /= 1024
    raise AssertionError


@dataclass
class _Tally:
    files: int = 0
    size: int = 0
    first: str = ""
    last: str = ""

    def add(self, size: int, day: str) -> None:
        self.files += 1
        self.size += size
        self.first = min(self.first or day, day)
        self.last = max(self.last, day)


def _data_files(root: Path, wanted: Sequence[str | None] = ()) -> Iterator[Path]:
    """The archive files below ``root``, without their companions, in name order.

    ``wanted`` names the source, endpoint, season and date to look in, with None for all of them. No
    other folder is opened.
    """
    for folder, folders, files in os.walk(root):
        depth = len(Path(folder).relative_to(root).parts)
        only = wanted[depth] if depth < len(wanted) else None
        folders[:] = sorted(
            name for name in folders if not name.startswith("_") and (only is None or name == only)
        )
        if any(want is not None for want in wanted[depth:]):
            continue  # A file here is above the folders that are looked for.
        there = set(files)
        yield from (
            Path(folder, name)
            for name in sorted(files)
            if layout.companion_name(name) in there and not name.endswith(layout.COMPANION_SUFFIX)
        )


Scratch = Annotated[
    bool,
    typer.Option(
        "--scratch",
        help="In dev, look at dev's own archive, where collectors being tried save, instead of the live one.",
    ),
]


def _archive(runtime: Runtime, scratch: bool) -> Paths:
    """The paths of the archive a command looks at: the archive of record, or with ``--scratch`` this
    environment's own. They are the same everywhere but dev."""
    return runtime.paths if scratch else runtime.paths.of_record()


def _which(runtime: Runtime, paths: Paths) -> str:
    if paths is not runtime.paths:
        return f"the archive of record, read from {runtime.environment.value}"
    if not runtime.paths.keeps_the_record:
        return f"{runtime.environment.value}'s scratch archive, which is never parsed"
    return "the archive of record"


@app.command("status")
def status_command(context: typer.Context, scratch: Scratch = False) -> None:
    """Show where the archive is and how many files each source and endpoint has.

    In dev this is the live archive, which dev reads. `--scratch` shows dev's own.
    """
    runtime: Runtime = context.obj
    paths = _archive(runtime, scratch)
    tallies: dict[tuple[str, str], _Tally] = defaultdict(_Tally)
    for file in _data_files(paths.archive):
        source, endpoint, _season, day = file.relative_to(paths.archive).parts[:4]
        tallies[source, endpoint].add(file.stat().st_size, day)
    rejected = sum(1 for _ in _data_files(paths.archive_rejected))
    if paths is runtime.paths and not paths.keeps_the_record:
        manifest = "none: a scratch archive's files are never listed in the database"
    else:
        with visit(runtime.paths) as db:
            [(in_manifest,)] = db.execute(queries.COUNT_FILES).fetchall()
        if paths is runtime.paths:
            waiting = len(pending_entries(paths))
            manifest = f"{in_manifest:,} rows, {waiting:,} files waiting to be loaded"
        else:
            # What waits in the live archive waits for the live database, and says nothing of this one.
            manifest = f"{in_manifest:,} rows in this database. `swish archive sync` catches it up"

    total = sum(tally.files for tally in tallies.values())
    typer.echo(f"environment  {runtime.environment.value}")
    typer.echo(f"archive      {paths.archive} ({_which(runtime, paths)})")
    typer.echo(
        f"files        {total:,} kept, {rejected:,} rejected, {_size(sum(t.size for t in tallies.values()))}"
    )
    typer.echo(f"manifest     {manifest}")
    if not tallies:
        typer.echo("Nothing has been saved yet.")
        return
    typer.echo("")
    width = max(len(f"{source}/{endpoint}") for source, endpoint in tallies)
    typer.echo(f"{'source/endpoint':<{width}}  {'files':>8}  {'size':>10}  dates")
    for (source, endpoint), tally in sorted(tallies.items()):
        typer.echo(
            f"{f'{source}/{endpoint}':<{width}}  {tally.files:>8,}  {_size(tally.size):>10}  "
            f"{tally.first} to {tally.last}"
        )


@app.command("ls")
def ls_command(
    context: typer.Context,
    source: Annotated[str | None, typer.Option(help="Only this source, such as nba_stats.")] = None,
    endpoint: Annotated[str | None, typer.Option(help="Only this endpoint.")] = None,
    season: Annotated[str | None, typer.Option(help="Only this season, such as 2025-26.")] = None,
    date: Annotated[str | None, typer.Option(help="Only this date folder, such as 2025-11-18.")] = None,
    game: Annotated[
        str | None,
        typer.Option(help="Only files whose name holds this, such as BOS-at-PHI, BOS or a game ID."),
    ] = None,
    rejected: Annotated[bool, typer.Option("--rejected", help="List the rejected files instead.")] = False,
    limit: Annotated[int, typer.Option(help="The most files to list. 0 lists them all.", min=0)] = 200,
    scratch: Scratch = False,
) -> None:
    """List archive files, with every pull of a game side by side. Paths are below the archive folder.

    In dev these are the live archive's files, which dev reads. `--scratch` lists dev's own.
    """
    runtime: Runtime = context.obj
    paths = _archive(runtime, scratch)
    listed = 0
    matched = 0
    root = paths.archive_rejected if rejected else paths.archive
    for file in _data_files(root, (source, endpoint, season, date)):
        if game is not None and game not in file.name:
            continue
        matched += 1
        if limit and listed >= limit:
            continue
        listed += 1
        typer.echo(f"{file.relative_to(paths.archive).as_posix()}  {_size(file.stat().st_size)}")
    if not matched:
        typer.echo("No files match.")
    elif matched > listed:
        typer.echo(f"{matched - listed:,} more. Narrow the search, or pass --limit 0.")


def _find(runtime: Runtime, paths: Paths, target: str) -> Companion:
    """The companion for a file ID, or for a path to a file or its companion, in the archive of
    ``paths``. An ID is looked up in this environment's manifest."""
    if target.isascii() and target.isdigit():
        if not paths.keeps_the_record:
            raise ArchiveError("A scratch archive's files aren't in the manifest. Give the file's path.")
        with visit(runtime.paths) as db:
            rows = db.execute(queries.FILE_BY_ID, [int(target)]).fetchall()
        if not rows:
            raise ArchiveError(
                f"No file has ID {target} in the manifest. "
                "If it was only just saved, run `swish archive sync`."
            )
        file = paths.data / rows[0][0]
    else:
        given = Path(target).expanduser()
        candidates = [given, paths.archive / target, paths.data / target]
        file = next((candidate for candidate in candidates if candidate.is_file()), given)
    if not file.name.endswith(layout.COMPANION_SUFFIX):
        file = file.with_name(layout.companion_name(file.name))
    if not file.is_file():
        raise ArchiveError(f"There is no archive file at {target}. `swish archive ls` lists what is there.")
    if not is_within(file, paths.archive):
        # Its companion would be this file's, and the content that of the file at its place in the archive.
        scratch = not runtime.paths.keeps_the_record and is_within(file, runtime.paths.archive)
        raise ArchiveError(
            f"{target} isn't in the archive at {paths.archive}. "
            + (
                f"It is in {runtime.environment.value}'s own, which `--scratch` looks in."
                if scratch and paths is not runtime.paths
                else "Only a file in the archive can be shown."
            )
        )
    return read_companion(file)


@app.command("show")
def show_command(
    context: typer.Context,
    target: Annotated[str, typer.Argument(help="A file ID, or the path of an archive file.")],
    lines: Annotated[
        int, typer.Option(help="The most lines of content to print. 0 prints it all.", min=0)
    ] = 40,
    meta: Annotated[bool, typer.Option("--meta", help="Print only the companion file.")] = False,
    scratch: Scratch = False,
) -> None:
    """Print one archive file: what its companion says, then its content, unzipped and laid out.

    In dev the file is found in the live archive, which dev reads. `--scratch` finds it in dev's own.
    """
    runtime: Runtime = context.obj
    paths = _archive(runtime, scratch)
    companion = _find(runtime, paths, target)
    typer.echo(f"{'file':<14}{paths.archive / companion.path}")
    for name, value in companion.model_dump(mode="json", exclude={"path", "version"}).items():
        if value not in (None, {}, ""):
            typer.echo(f"{name:<14}{json.dumps(value) if isinstance(value, dict) else value}")
    if meta:
        return
    typer.echo("")
    extension = companion.path.removesuffix(".gz").rsplit(".", 1)[-1]
    if extension not in _TEXT:
        typer.echo(f"The content is a {extension} file, which isn't printed. Open it from the path above.")
        return
    content = read_content(paths, companion)
    try:
        text = json.dumps(json.loads(content), indent=2, ensure_ascii=False)
    except ValueError:
        text = content.decode("utf-8", errors="replace")
    shown = text.splitlines()
    for line in shown[:lines] if lines else shown:
        typer.echo(line)
    if lines and len(shown) > lines:
        typer.echo(f"... {len(shown) - lines:,} more lines. Pass --lines 0 for all of them.")


@app.command("sync")
def sync_command(
    context: typer.Context,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Say what would be added, and change nothing.")
    ] = False,
    rebuild: Annotated[
        bool,
        typer.Option(
            "--rebuild",
            help="Only in dev: empty the database's list of files and load it again from the live archive.",
        ),
    ] = False,
) -> None:
    """Add a manifest row for every archive file that lacks one. On an empty table, this rebuilds it.

    Safe to run at any time and as often as you like. It reads every companion file, never fetches
    anything and never changes or removes an archive file. In dev it reads the live archive, which is
    the archive of record, and fills dev's database.
    """
    runtime: Runtime = context.obj
    paths = runtime.paths
    if rebuild and dry_run:
        typer.echo("Choose --rebuild or --dry-run, not both.", err=True)
        raise typer.Exit(2)
    if not dry_run:
        cleared = Archive(paths).clear_stale_staging()
        if cleared:
            typer.echo(f"Cleared {cleared} unfinished file(s) left by a program that was stopped.")
    if rebuild:
        forgotten = forget_all(paths)
        typer.echo(
            f"Emptied this database's list of files, which had {forgotten:,} rows. No file was touched."
        )
    report = sync(paths, dry_run=dry_run)
    typer.echo(f"{report.on_disk:,} files in the archive, {report.in_manifest:,} already in the manifest.")
    if dry_run:
        typer.echo(f"{report.added:,} would be added. Nothing was changed.")
    else:
        typer.echo(f"{report.added:,} added.")
    if report.counter_raised:
        typer.echo("The file ID counter was behind the files, and has been moved past them.")
    for problem in report.wrong:
        typer.echo(problem)
    if report.wrong:
        raise typer.Exit(1)


@app.command("check")
def check_command(
    context: typer.Context,
    sample: Annotated[int, typer.Option(help="How many files to compare with their hashes.", min=0)] = 200,
    every: Annotated[
        bool, typer.Option("--all", help="Compare every file with its hash. This reads the whole archive.")
    ] = False,
    scratch: Scratch = False,
) -> None:
    """Check that every file has its companion and its manifest row, and that files match their hashes.

    In dev this checks the live archive, which dev reads, against dev's database. `--scratch` checks
    dev's own archive, whose files have no manifest rows.
    """
    runtime: Runtime = context.obj
    paths = _archive(runtime, scratch)
    read = cache(read_companion)
    files = check_files(paths, sample=None if every else sample, read=read)
    listed = paths.keeps_the_record or not scratch
    manifest = sync(runtime.paths, dry_run=True, read=read) if listed else SyncReport()
    typer.echo(f"{paths.archive} ({_which(runtime, paths)})")
    typer.echo(f"{files.files:,} files with companions, {files.hashed:,} compared with their hashes.")
    for note in files.notes:
        typer.echo(f"note  {note}")
    if manifest.added:
        typer.echo(f"note  {manifest.added:,} files aren't in the manifest yet. Run `swish archive sync`.")
    problems = [*files.problems, *manifest.wrong]
    for problem in dict.fromkeys(problems):
        typer.echo(f"FAIL  {problem}")
    if problems:
        raise typer.Exit(1)
    typer.echo("Nothing is wrong.")


def new_clock() -> Clock:
    return SystemClock()


def _show_survey(found: importer.Survey, source: Paths, target: Paths) -> None:
    typer.echo(
        f"From the {source.environment.value} archive ({source.archive}) into the "
        f"{target.environment.value} archive ({target.archive}). The {source.environment.value} archive "
        "is only read."
    )
    typer.echo("")
    if found.groups:
        width = max(len(group.name) for group in found.groups)
        typer.echo(f"{'to copy':<{width}}  {'files':>7}  {'size':>9}  seasons")
        for group, tally in sorted(found.groups.items(), key=lambda pair: (pair[0].rejected, pair[0].name)):
            seasons = sorted(tally.seasons)
            span = seasons[0] if len(seasons) == 1 else f"{seasons[0]} to {seasons[-1]}"
            typer.echo(f"{group.name:<{width}}  {tally.files:>7,}  {_size(tally.stored_bytes):>9}  {span}")
        typer.echo("")
    typer.echo(
        f"To copy: {len(found.to_copy):,} files, {_size(found.stored_bytes)}. Each gets a new file ID here, "
        "and its companion is written again with it."
    )
    if found.unfinished:
        typer.echo(
            f"To finish: {len(found.unfinished):,} files an earlier run began, with the IDs it gave them."
        )
    if found.same:
        typer.echo(
            f"Already here with the same content: {len(found.same):,} files. They aren't copied again, and "
            "the record pairs their IDs."
        )
    if found.imported:
        typer.echo(f"Imported by an earlier run: {found.imported:,} files.")
    if found.no_companion:
        typer.echo(
            f"Left out: {found.no_companion:,} files with no companion in the {source.environment.value} "
            "archive. They were never in its manifest."
        )
    for problem in found.problems:
        typer.echo(problem)


@app.command("import")
def import_command(
    context: typer.Context,
    from_: Annotated[
        Environment, typer.Option("--from", help="The environment whose archive is copied in, such as dev.")
    ],
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Say what would be copied, with sizes, and write nothing.")
    ] = False,
    source: Annotated[str | None, typer.Option(help="Only this source, such as nba_stats.")] = None,
    endpoint: Annotated[str | None, typer.Option(help="Only this endpoint.")] = None,
    season: Annotated[str | None, typer.Option(help="Only this season, such as 2025-26.")] = None,
) -> None:
    """Copy another environment's archive files into this one, each with a new file ID.

    Run from the live copy, as `swish live archive import --from dev`. The other archive is only read,
    and nothing in it is changed or removed. Each file is checked against its hash before it is copied
    and after. The record in _imports pairs each file's old ID with its new one. Stopped part way, it can
    be run again: it carries on, and never makes a second copy.
    """
    runtime: Runtime = context.obj
    target = runtime.paths
    if target.environment is Environment.DEV:
        typer.echo(
            "The archive of record is the live one, and only the live copy writes it. Run this as "
            "`uv run swish live archive import --from dev`.",
            err=True,
        )
        raise typer.Exit(2)
    if from_ is target.environment:
        typer.echo(
            f"This is the {from_.value} archive already. Say which other archive to copy from.", err=True
        )
        raise typer.Exit(2)
    origin = target.for_reading(from_)

    def progress(done: int, total: int) -> None:
        typer.echo(f"  {done:,} of {total:,} files copied and checked")

    try:
        report = importer.run(
            origin,
            target,
            new_clock(),
            commit=runtime.checkout.commit,
            only_source=source,
            only_endpoint=endpoint,
            only_season=season,
            dry_run=dry_run,
            on_survey=lambda found: _show_survey(found, origin, target),
            on_progress=progress,
        )
    except KeyboardInterrupt:
        typer.echo("Stopped. What was copied is kept, and running the import again carries on.")
        raise typer.Exit(130) from None
    found = report.survey
    if dry_run:
        typer.echo("This was a dry run. Nothing was written.")
        raise typer.Exit(1 if found.problems else 0)

    typer.echo("")
    handled = report.copied + report.finished
    if handled:
        typer.echo(
            f"Copied {handled:,} files, each checked against its hash after the copy. Their new IDs run "
            f"from {report.first_id:,} to {report.last_id:,}."
        )
    elif not report.recorded_same:
        typer.echo("Nothing to copy.")
    if report.recorded_same:
        typer.echo(f"Recorded {report.recorded_same:,} files that were already here with the same content.")
    record = target.archive_import_record(from_)
    if record.is_file():
        typer.echo(f"The record of old and new IDs is {record}.")
    for problem in report.damaged:
        typer.echo(f"Not copied, because it no longer matches its hash: {problem}")
    # An earlier run may have been stopped before its files had their rows, so every file is looked at.
    manifest = sync(target)
    if manifest.added:
        typer.echo(f"Added {manifest.added:,} files to the manifest.")
    for problem in manifest.wrong:
        typer.echo(problem)
    typer.echo(f"Nothing in the {from_.value} archive was changed.")
    if report.damaged or found.problems or manifest.wrong:
        raise typer.Exit(1)
