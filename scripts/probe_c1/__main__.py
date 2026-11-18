"""Step C1 of the Data collectors plan: a one-off probe of every source, run once from the laptop.

Run it from the working clone, in this order:

    uv run python -m scripts.probe_c1 plan            what each command asks for; fetches nothing
    uv run python -m scripts.probe_c1 nba             the NBA checks, about 12 minutes
    uv run python -m scripts.probe_c1 odds --spend    three calls to The Odds API, 33 credits
    uv run python -m scripts.probe_c1 watch-lineups   one game day of the lineups file, until the last tip
    uv run python -m scripts.probe_c1 report          print the summary again

Everything is kept under data/dev/probes/c1: each response, what was measured, and summary.md. A
response that was fetched once is never fetched again, so a command that stopped can simply be rerun.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer

from scripts.probe_c1 import analysis, report, sections, watch
from scripts.probe_c1.fetch import Fetcher, FetchFailedError
from swish.common import Runtime, StartupError, start

app = typer.Typer(
    help="Step C1: measure what each data source serves, before the collectors are built on it.",
    no_args_is_help=True,
    add_completion=False,
)


class Check(StrEnum):
    FEED = "feed"
    FOULS = "fouls"
    INJURIES = "injuries"
    LINEUPS = "lineups"
    STATS = "stats"


@dataclass(frozen=True)
class Probe:
    runtime: Runtime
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


def today() -> date:
    """Today's date on the NBA's clock, which is Eastern."""
    return datetime.now(analysis.EASTERN).date()


@app.callback()
def _start(context: typer.Context) -> None:
    try:
        runtime = start()
    except StartupError as error:
        typer.echo(f"The probe can't start.\n{error}", err=True)
        raise typer.Exit(1) from None
    folder = runtime.paths.writable(runtime.paths.data / "probes" / "c1")
    folder.mkdir(parents=True, exist_ok=True)
    context.obj = Probe(runtime, folder)


@app.command()
def plan() -> None:
    """Say what each command asks each source for. Fetches nothing."""
    fridays = sum(len(analysis.weekly_days(*days)) for days in sections.SEASON_DAYS.values())
    stats = len(sections.STATS_ENDPOINTS) * (len(sections.GAMES_2021_22) + 1)
    calls = sections.odds_calls()
    lines = [
        "nba",
        "  feed       cdn.nba.com: about 10 existence checks and 1 game file",
        "  fouls      cdn.nba.com: 10 to 16 game files of about 1 MB, one a second",
        f"  injuries   ak-static.cms.nba.com: about {2 + 18 + 216 + fridays} existence checks, one a second,",
        f"             and no downloads. {fridays} are one Friday report a week over five seasons, and",
        "             each Friday without a report adds up to 6 more.",
        f"  lineups    the schedule file and up to {4 + len(sections.BACKFILL_SEASONS)} lineups files",
        f"  stats      stats.nba.com: {stats} requests, 2.5 seconds apart",
        "",
        "odds --spend",
        f"  The Odds API: {len(calls)} calls and {sum(cost for *_, cost in calls)} credits.",
        *(f"    {label}: documented at {cost} credits" for label, _, _, cost in calls),
        "",
        "watch-lineups",
        f"  stats.nba.com: the day's lineups file every {watch.REST_OF_DAY} minutes, and every",
        f"  {watch.BEFORE_A_TIP} in the hour before each tip, until the last tip. About 200 requests.",
    ]
    typer.echo("\n".join(lines))


@app.command()
def nba(
    context: typer.Context,
    only: Annotated[list[Check] | None, typer.Option(help="Run only this check. Repeat for several.")] = None,
    fresh: Annotated[bool, typer.Option(help="Ask again for everything, ignoring what was kept.")] = False,
) -> None:
    """Run the NBA checks: the live feed, foul zones, injury reports, the lineups file and stats.nba.com."""
    probe: Probe = context.obj
    fetcher = Fetcher(probe.folder, fresh=fresh)
    checks: dict[Check, Callable[[], dict[str, Any]]] = {
        Check.FEED: lambda: sections.probe_feed(fetcher),
        Check.FOULS: lambda: sections.probe_fouls(fetcher),
        Check.INJURIES: lambda: sections.probe_injuries(fetcher, today()),
        Check.LINEUPS: lambda: sections.probe_lineups(fetcher, today()),
        Check.STATS: lambda: sections.probe_stats(fetcher),
    }
    failed = _run({check.value: checks[check] for check in only or list(Check)}, probe)
    typer.echo(f"\nRequests made: {fetcher.made or 'none, everything was already kept'}\n")
    typer.echo(probe.summary())
    raise typer.Exit(1 if failed else 0)


@app.command()
def odds(
    context: typer.Context,
    spend: Annotated[
        bool, typer.Option(help="Make the calls. Without this, only the cost is shown.")
    ] = False,
) -> None:
    """Check that The Odds API charges what its documentation says. Costs 33 credits with --spend."""
    probe: Probe = context.obj
    for label, _, _, cost in sections.odds_calls():
        typer.echo(f"  {label}: documented at {cost} credits")
    key = probe.runtime.settings.local.odds_api.key
    if key is None:
        typer.echo(
            f"No key yet. Add it to {probe.runtime.paths.settings_file} under [odds_api] as key.", err=True
        )
        raise typer.Exit(1)
    if not spend:
        typer.echo("Nothing was fetched. Add --spend to make the calls.")
        return
    fetcher = Fetcher(probe.folder, secret=key.get_secret_value())
    failed = _run({"odds": lambda: sections.probe_odds(fetcher)}, probe)
    typer.echo(f"\n{probe.summary()}")
    raise typer.Exit(1 if failed else 0)


@app.command("watch-lineups")
def watch_lineups(
    context: typer.Context,
    day: Annotated[str | None, typer.Option(help="The game day, as YYYY-MM-DD. Today if left out.")] = None,
) -> None:
    """Poll the lineups file through one game day, to find when each version appears."""
    probe: Probe = context.obj
    fetcher = Fetcher(probe.folder)
    chosen = date.fromisoformat(day) if day else today()
    tips = _tips(fetcher, chosen)
    if not tips:
        typer.echo(f"The schedule shows no games on {chosen}, so there is nothing to watch.", err=True)
        raise typer.Exit(1)
    if max(tips.values()) < datetime.now(analysis.EASTERN):
        typer.echo(
            f"The last tip on {chosen} has passed. Choose a day whose games haven't started.", err=True
        )
        raise typer.Exit(1)
    try:
        watch.watch(fetcher, probe.folder, chosen, sorted(tips.values()))
    except KeyboardInterrupt:
        typer.echo("\nStopped. What was kept is summarized below.")
    probe.save("lineups_watch", watch.summarize(probe.folder, chosen, tips))
    typer.echo(probe.summary())


@app.command("report")
def show_report(context: typer.Context) -> None:
    """Print the summary of everything measured so far, and rebuild the lineups watch from its copies."""
    probe: Probe = context.obj
    watched = sorted(path.name for path in (probe.folder / "lineups_watch").glob("*-*-*"))
    if watched:
        chosen = date.fromisoformat(watched[-1])
        probe.save(
            "lineups_watch", watch.summarize(probe.folder, chosen, _tips(Fetcher(probe.folder), chosen))
        )
    typer.echo(probe.summary())


def _tips(fetcher: Fetcher, day: date) -> dict[str, datetime]:
    """The scheduled tip of each game on ``day``, from the schedule file."""
    schedule = fetcher.get(sections.SCHEDULE)
    tips = analysis.tips_by_game(schedule.json()) if schedule.ok else {}
    return {game: tip for game, tip in tips.items() if tip.astimezone(analysis.EASTERN).date() == day}


def _run(checks: dict[str, Callable[[], dict[str, Any]]], probe: Probe) -> bool:
    """Run each check and keep its result. Returns whether any stopped early."""
    failed = False
    for name, check in checks.items():
        typer.echo(f"\n{name}")
        try:
            result = check()
        except FetchFailedError as error:
            result = {"failed": str(error)}
            failed = True
            typer.echo(f"  stopped: {error}")
        probe.save(name, result)
    return failed


if __name__ == "__main__":
    app()
