"""A one-off probe for the Reference collector: what stats.nba.com's roster, coach, draft and player
calls serve, measured before the collector is built on them.

Run it from the working clone:

    uv run python -m scripts.probe_r1 plan      what it asks for; fetches nothing
    uv run python -m scripts.probe_r1 run       the checks, about 3 minutes
    uv run python -m scripts.probe_r1 report    print the summary again

Everything is kept under data/dev/probes/r1: each response, what was measured, and summary.md. A
response that was fetched once is never fetched again, so a run that stopped can simply be rerun.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer

from scripts.probe_c1.fetch import PACE, STATS_HOST, Fetcher, FetchFailedError
from scripts.probe_r1 import report, sections
from swish.common import StartupError, start

app = typer.Typer(
    help="Measure what the reference calls serve, before the Reference collector is built on them.",
    no_args_is_help=True,
    add_completion=False,
)


class Check(StrEnum):
    ROSTERS = "rosters"
    SEASONS = "seasons"
    DRAFT = "draft"
    PLAYERS = "players"


@dataclass(frozen=True)
class Probe:
    folder: Path

    def save(self, name: str, result: dict[str, Any]) -> None:
        results = self.folder / "results"
        results.mkdir(parents=True, exist_ok=True)
        (results / f"{name}.json").write_text(json.dumps(result, indent=1, default=str))

    def summary(self) -> str:
        results = {
            file.stem: json.loads(file.read_text()) for file in (self.folder / "results").glob("*.json")
        }
        text = report.build(results)
        (self.folder / "summary.md").write_text(text)
        return text


@app.callback()
def _start(context: typer.Context) -> None:
    try:
        runtime = start()
    except StartupError as error:
        typer.echo(f"The probe can't start.\n{error}", err=True)
        raise typer.Exit(1) from None
    folder = runtime.paths.writable(runtime.paths.data / "probes" / "r1")
    folder.mkdir(parents=True, exist_ok=True)
    context.obj = Probe(folder)


@app.command()
def plan() -> None:
    """Say what the run asks for. Fetches nothing."""
    calls = sections.calls_planned()
    lines = [
        f"run: {calls} requests to {STATS_HOST}, {PACE[STATS_HOST]:g} seconds apart, about "
        f"{round(calls * (PACE[STATS_HOST] + 1) / 60)} minutes",
        f"  rosters   CommonTeamRoster for each of the 30 teams in {sections.PAST_SEASON}, and that "
        "season's totals",
        f"  seasons   CommonTeamRoster for {sections.ONE_TEAM} in {', '.join(sections.ONE_TEAM_SEASONS)}",
        f"  draft     DraftHistory once, DraftCombineStats for {len(sections.COMBINE_SEASONS)} seasons and "
        f"DraftCombinePlayerAnthro for {len(sections.ANTHRO_SEASONS)}",
        "  players   PlayerIndex twice, CommonAllPlayers, CommonPlayerInfo for one player, and "
        f"LeagueDashPlayerStats for {' and '.join(sections.TOTALS_SEASONS)}",
    ]
    typer.echo("\n".join(lines))


@app.command()
def run(
    context: typer.Context,
    only: Annotated[list[Check] | None, typer.Option(help="Run only this check. Repeat for several.")] = None,
    fresh: Annotated[bool, typer.Option(help="Ask again for everything, ignoring what was kept.")] = False,
) -> None:
    """Run the checks: a past season's rosters and coaches, older seasons, the draft and the player lists."""
    probe: Probe = context.obj
    fetcher = Fetcher(probe.folder, fresh=fresh)
    checks: dict[Check, Callable[[], dict[str, Any]]] = {
        Check.ROSTERS: lambda: sections.probe_rosters(fetcher),
        Check.SEASONS: lambda: sections.probe_seasons(fetcher),
        Check.DRAFT: lambda: sections.probe_draft(fetcher),
        Check.PLAYERS: lambda: sections.probe_players(fetcher),
    }
    failed = False
    for check in only or list(Check):
        typer.echo(f"\n{check.value}")
        try:
            result = checks[check]()
        except FetchFailedError as error:
            result = {"failed": str(error)}
            failed = True
            typer.echo(f"  stopped: {error}")
        probe.save(check.value, result)
    typer.echo(f"\nRequests made: {fetcher.made or 'none, everything was already kept'}\n")
    typer.echo(probe.summary())
    raise typer.Exit(1 if failed else 0)


@app.command("report")
def show_report(context: typer.Context) -> None:
    """Print the summary of everything measured so far."""
    probe: Probe = context.obj
    typer.echo(probe.summary())


if __name__ == "__main__":
    app()
