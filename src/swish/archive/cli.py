"""The ``swish archive`` commands: look at the raw archive, and keep its manifest in step with it.

None of these fetch anything, and none changes or removes an archive file.
"""

import json
import os
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer

from swish.archive import layout, queries
from swish.archive.check import check_files
from swish.archive.companion import Companion, read_companion
from swish.archive.errors import ArchiveError
from swish.archive.manifest import sync
from swish.archive.reader import read_content
from swish.archive.writer import Archive
from swish.common import Paths, Runtime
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


def _data_files(root: Path) -> list[Path]:
    """The archive files below ``root``, without their companions, in name order."""
    found: list[Path] = []
    if not root.is_dir():
        return found
    for folder, folders, files in os.walk(root):
        folders[:] = sorted(name for name in folders if not name.startswith("_"))
        found.extend(
            Path(folder, name)
            for name in sorted(files)
            if layout.companion_name(name) in files and not name.endswith(layout.COMPANION_SUFFIX)
        )
    return found


@app.command("status")
def status_command(context: typer.Context) -> None:
    """Show where the archive is and how many files each source and endpoint has."""
    runtime: Runtime = context.obj
    paths = runtime.paths
    tallies: dict[tuple[str, str], _Tally] = defaultdict(_Tally)
    for file in _data_files(paths.archive):
        source, endpoint, _season, day = file.relative_to(paths.archive).parts[:4]
        tallies[source, endpoint].add(file.stat().st_size, day)
    rejected = len(_data_files(paths.archive_rejected))
    waiting = len(list(paths.archive_pending.glob("*"))) if paths.archive_pending.is_dir() else 0
    with visit(paths) as db:
        [(in_manifest,)] = db.execute(queries.COUNT_FILES).fetchall()

    total = sum(tally.files for tally in tallies.values())
    typer.echo(f"environment  {runtime.environment.value}")
    typer.echo(f"archive      {paths.archive}")
    typer.echo(
        f"files        {total:,} kept, {rejected:,} rejected, {_size(sum(t.size for t in tallies.values()))}"
    )
    typer.echo(f"manifest     {in_manifest:,} rows, {waiting:,} files waiting to be loaded")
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
    limit: Annotated[int, typer.Option(help="The most files to list. 0 lists them all.")] = 200,
) -> None:
    """List archive files, with every pull of a game side by side. Paths are below the archive folder."""
    runtime: Runtime = context.obj
    paths = runtime.paths
    wanted = (source, endpoint, season, date)
    listed = 0
    matched = 0
    for file in _data_files(paths.archive_rejected if rejected else paths.archive):
        parts = file.relative_to(paths.archive_rejected if rejected else paths.archive).parts
        if any(want is not None and want != part for want, part in zip(wanted, parts, strict=False)):
            continue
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


def _find(paths: Paths, target: str) -> Companion:
    """The companion for a file ID, or for a path to a file or its companion."""
    if target.isdigit():
        with visit(paths) as db:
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
    return read_companion(file)


@app.command("show")
def show_command(
    context: typer.Context,
    target: Annotated[str, typer.Argument(help="A file ID, or the path of an archive file.")],
    lines: Annotated[int, typer.Option(help="The most lines of content to print. 0 prints it all.")] = 40,
    meta: Annotated[bool, typer.Option("--meta", help="Print only the companion file.")] = False,
) -> None:
    """Print one archive file: what its companion says, then its content, unzipped and laid out."""
    runtime: Runtime = context.obj
    paths = runtime.paths
    companion = _find(paths, target)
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
) -> None:
    """Add a manifest row for every archive file that lacks one. On an empty table, this rebuilds it.

    Safe to run at any time and as often as you like. It reads every companion file, never fetches
    anything and never changes or removes an archive file.
    """
    runtime: Runtime = context.obj
    paths = runtime.paths
    if not dry_run:
        cleared = Archive(paths).clear_stale_staging()
        if cleared:
            typer.echo(f"Cleared {cleared} unfinished file(s) left by a program that was stopped.")
    report = sync(paths, dry_run=dry_run)
    typer.echo(f"{report.on_disk:,} files in the archive, {report.in_manifest:,} already in the manifest.")
    if dry_run:
        typer.echo(f"{report.added:,} would be added. Nothing was changed.")
    else:
        typer.echo(f"{report.added:,} added.")
    if report.counter_raised:
        typer.echo("The file ID counter was behind the files, and has been moved past them.")
    for path in report.missing:
        typer.echo(f"in the manifest, not in the archive: {path}")
    for problem in report.problems:
        typer.echo(problem)
    if report.missing or report.problems:
        raise typer.Exit(1)


@app.command("check")
def check_command(
    context: typer.Context,
    sample: Annotated[int, typer.Option(help="How many files to compare with their hashes.")] = 200,
    every: Annotated[
        bool, typer.Option("--all", help="Compare every file with its hash. This reads the whole archive.")
    ] = False,
) -> None:
    """Check that every file has its companion and its manifest row, and that files match their hashes."""
    runtime: Runtime = context.obj
    paths = runtime.paths
    files = check_files(paths, sample=None if every else sample)
    manifest = sync(paths, dry_run=True)
    typer.echo(f"{files.files:,} files with companions, {files.hashed:,} compared with their hashes.")
    for note in files.notes:
        typer.echo(f"note  {note}")
    if manifest.added:
        typer.echo(f"note  {manifest.added:,} files aren't in the manifest yet. Run `swish archive sync`.")
    problems = [
        *files.problems,
        *manifest.problems,
        *(f"in the manifest, not in the archive: {path}" for path in manifest.missing),
    ]
    for problem in dict.fromkeys(problems):
        typer.echo(f"FAIL  {problem}")
    if problems:
        raise typer.Exit(1)
    typer.echo("Nothing is wrong.")
