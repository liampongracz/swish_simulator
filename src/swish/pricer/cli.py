"""The ``swish pricer`` commands: the market's view, a run priced, and new odds priced.

``consensus`` reads snapshots into market.consensus: the new ones, a game's, or every one, which is
how a rebuild of the market schema ends, since the parsers may not import the pricer. ``price``
prices a kept run against its snapshots. ``reprice`` prices a stored run again against later
snapshots from its kept games, and ``update`` is what the react lane runs every minute: the
consensus of every new snapshot, and the newest live run of each of its games priced against it.
"""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated

import typer

from swish.common import Runtime, report_run
from swish.db import visit
from swish.pricer import queries, store
from swish.pricer.compare import STATUSES
from swish.pricer.errors import PricerError
from swish.pricer.price import Priced, build_consensus, price_run, reprice, update
from swish.simulator.files import read_record, read_simulations

app = typer.Typer(
    help="The pricer: projections, the market's view of each snapshot, and the model beside the market.",
    no_args_is_help=True,
)


# A read of fewer snapshots than ten times this says nothing until it is done.
_SHOWN_EVERY = 1_000


def _many(count: int, thing: str) -> str:
    return f"{count:,} {thing}" if count == 1 else f"{count:,} {thing}s"


def _now() -> datetime:
    return datetime.now().astimezone()


def _shown(priced: Priced) -> list[str]:
    if priced.failed:
        return [
            f"Run {priced.run_id} failed the pricing checks: {', '.join(one.name for one in priced.failed)}."
        ]
    lines = [f"Run {priced.run_id}: {priced.projections:,} projections and {priced.lines:,} priced lines."]
    for snapshot_id, statuses in sorted(priced.edges.items()):
        counts = ", ".join(
            f"{statuses[status]:,} {status.replace('_', ' ')}" for status in STATUSES if statuses[status]
        )
        lines.append(f"  Snapshot {snapshot_id}: {counts or 'nothing to compare'}.")
    return lines


@app.command("consensus")
def consensus_command(
    context: typer.Context,
    games: Annotated[
        list[str] | None, typer.Option("--game", help="A game's snapshots, every one of them.")
    ] = None,
    every: Annotated[
        bool, typer.Option("--all", help="Every snapshot in the database, as after a rebuild.")
    ] = False,
    missing: Annotated[
        bool,
        typer.Option(
            "--missing", help="Every snapshot not read yet, of any age: a first read, or one that stopped."
        ),
    ] = False,
    days: Annotated[
        int, typer.Option(help="Without --game, --all or --missing: snapshots taken this many days back.")
    ] = 2,
) -> None:
    """Read odds snapshots into market.consensus, and say what was left out and why.

    Without an option it reads the snapshots taken in the last few days that it hasn't read yet. A
    snapshot read again is replaced whole. The snapshots are written a batch at a time, so a long
    read that stops keeps what it had done, and --missing takes it up again.
    """
    runtime: Runtime = context.obj
    config = runtime.settings.pricer
    with visit(runtime.paths) as db:
        if every:
            asked = [int(one) for (one,) in db.execute(queries.EVERY_SNAPSHOT).fetchall()]
        elif games:
            asked = [int(one) for (one,) in db.execute(queries.GAME_SNAPSHOTS, [games]).fetchall()]
        else:
            asked = store.without_consensus(db, None if missing else _now() - timedelta(days=days))
        typer.echo(f"Reading {len(asked):,} snapshots.")
        shown = [0]

        def progress(done: int, total: int) -> None:
            # A line at each tenth of a long read.
            tenth = done * 10 // total
            if total >= 10 * _SHOWN_EVERY and tenth > shown[0]:
                shown[0] = tenth
                typer.echo(f"  {done:,} of {total:,} read.")

        report = build_consensus(
            db, asked, store.market_data(db), config, runtime.checkout.commit, progress=progress
        )
    for line in report.lines():
        typer.echo(line)


def _folder(runtime: Runtime, run: str) -> Path:
    """A run's folder, from its path or its ID."""
    given = Path(run)
    if given.is_dir():
        return given
    found = sorted(runtime.paths.runs.glob(f"*/{run}"))
    if not found:
        raise PricerError(f"There is no run {run} kept below {runtime.paths.runs}.")
    return found[0]


@app.command("price")
def price_command(
    context: typer.Context,
    run: Annotated[str, typer.Argument(help="A kept run: its folder, or its ID.")],
    only_posted: Annotated[
        bool, typer.Option("--only-posted", help="Store only the lines the books post, as a backtest does.")
    ] = False,
) -> None:
    """Price a kept run: its row, its projections, its priced lines, and its edges against the
    snapshots made for its cutoff, 15 minutes after a morning or afternoon cutoff, and the close."""
    runtime: Runtime = context.obj
    folder = _folder(runtime, run)
    record, sims = read_record(folder), read_simulations(folder)
    with visit(runtime.paths) as db:
        priced = price_run(
            db,
            runtime.paths,
            runtime.settings.pricer,
            sims,
            record,
            _now(),
            runtime.checkout.commit,
            only_posted,
        )
    for line in _shown(priced):
        typer.echo(line)
    if priced.failed:
        raise typer.Exit(1)


@app.command("reprice")
def reprice_command(
    context: typer.Context,
    run_id: Annotated[str, typer.Argument(help="A run in output.projection_runs.")],
    snapshots: Annotated[
        list[int] | None,
        typer.Option(
            "--snapshot", help="A snapshot to price it against. Every one since its cutoff by default."
        ),
    ] = None,
) -> None:
    """Price a stored run again against later snapshots, from its kept games. Nothing is simulated."""
    runtime: Runtime = context.obj
    with visit(runtime.paths) as db:
        record = store.read_run(db, run_id)
        if record is None:
            raise PricerError(f"There is no run {run_id} in output.projection_runs.")
        asked = list(snapshots or store.snapshots_from(db, record.game_id, record.cutoff_at))
        priced = reprice(
            db, runtime.paths, runtime.settings.pricer, run_id, asked, _now(), runtime.checkout.commit
        )
    for line in _shown(priced):
        typer.echo(line)
    if priced.failed:
        raise typer.Exit(1)


@app.command("update")
def update_command(
    context: typer.Context,
    days: Annotated[int, typer.Option(help="Look at the snapshots taken this many days back.")] = 2,
) -> None:
    """Read the new odds snapshots into market.consensus, and price the newest live run of each of
    their games against them. The react lane runs it every minute, after the parsers."""
    runtime: Runtime = context.obj
    now = _now()
    with visit(runtime.paths) as db:
        done = update(
            db,
            runtime.paths,
            runtime.settings.pricer,
            now - timedelta(days=days),
            now,
            runtime.checkout.commit,
        )
    if done.snapshots:
        typer.echo(f"Read {done.snapshots:,} new snapshots.")
        for line in done.report.lines():
            typer.echo(line)
    for priced in done.priced:
        for line in _shown(priced):
            typer.echo(line)
    if not done.snapshots and not done.priced:
        return
    # A minute with new odds leaves a row in the run log. A run that fails its checks makes the run
    # partial, which the watch's pricing_failed check sends to the phone: the job itself carries on
    # with the other games, and the run is priced again with the next snapshot.
    edges = sum(sum(statuses.values()) for priced in done.priced for statuses in priced.edges.values())
    failed = [priced for priced in done.priced if priced.failed]
    said = f"{_many(done.snapshots, 'snapshot')} read, {_many(len(done.priced) - len(failed), 'run')} priced"
    if failed:
        said += "; failed the pricing checks: " + "; ".join(
            f"{priced.run_id} ({', '.join(one.name for one in priced.failed)})" for priced in failed
        )
    report_run(rows=edges, message=said, partial=bool(failed))
