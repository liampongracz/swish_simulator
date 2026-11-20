"""Step J1 of the Scheduler plan: a probe of how this MacBook runs timed jobs.

It measures the items in the last column of the Scheduler tab's laptop table: whether cron can use the
project folder, whether a scheduled wake works with the lid open or closed, on power or on battery,
how long the Mac then stays awake, and whether caffeinate holds it. Run it from the working clone:

    uv run python -m scripts.probe_j1 plan          the steps, in order
    uv run python -m scripts.probe_j1 install       add four lines to your crontab, one for each lane
    uv run python -m scripts.probe_j1 status        whether the lanes are starting each minute
    uv run python -m scripts.probe_j1 sleep-test    one test of sleeping and waking, about ten minutes
    uv run python -m scripts.probe_j1 lid-test      whether caffeinate keeps a closed Mac awake
    uv run python -m scripts.probe_j1 set-wake      set the repeating wake, for a night's test
    uv run python -m scripts.probe_j1 report        what was measured
    uv run python -m scripts.probe_j1 remove        take the crontab lines and the wake out again

Everything is kept under data/dev/probes/j1, and summary.md is the page to read.
"""

import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from scripts.probe_j1 import analysis, mac, report, ticks
from swish.common import Runtime, StartupError, start

# Read as the program starts, so a tick can say how long after the minute Python was running.
_BEGAN = datetime.now(UTC)

app = typer.Typer(
    help="Step J1: measure how this MacBook runs timed jobs, before the scheduler is built on it.",
    no_args_is_help=True,
    add_completion=False,
)

PLAN = """\
The whole probe takes about an hour and a half of the Mac's time, nearly all of it waiting, and one
night. Run each command from the working clone. `sleep-test` and `set-wake` ask for your password,
because scheduling a wake needs it.

1. Cron
     uv run python -m scripts.probe_j1 install
   Wait two minutes, then:
     uv run python -m scripts.probe_j1 status
   If macOS asks whether cron or Terminal may make changes, allow it. If status shows no starts, say so
   in the thread before going on.

2. Five tests on power. Plug the Mac in. Each takes about ten minutes and says when to come back.
     uv run python -m scripts.probe_j1 sleep-test                 lid open: the probe puts the Mac to sleep
     uv run python -m scripts.probe_j1 sleep-test --hold          the same, held awake after the wake
     uv run python -m scripts.probe_j1 sleep-test --lid closed    close the lid when it says to
     uv run python -m scripts.probe_j1 sleep-test --lid closed --hold
     uv run python -m scripts.probe_j1 lid-test                   close the lid when it says to

3. Two tests on battery. Unplug the Mac.
     uv run python -m scripts.probe_j1 sleep-test
     uv run python -m scripts.probe_j1 sleep-test --lid closed

4. One night. Plug the Mac in, leave the lid open, and before bed:
     uv run python -m scripts.probe_j1 set-wake
   It sets the repeating wake for 5:55 AM and holds the Mac awake for 30 minutes after it. Let the Mac
   fall asleep on its own, or choose Sleep from the Apple menu. Leave it alone until after 6:30 AM.

5. The results
     uv run python -m scripts.probe_j1 report
     uv run python -m scripts.probe_j1 remove

Don't touch the Mac during a test: a key press wakes it and spoils the measurement. A test that was
spoiled can simply be run again.
"""


class Lid(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


@dataclass(frozen=True)
class Probe:
    runtime: Runtime
    folder: Path
    start_seconds: float

    def summary(self, now: datetime) -> str:
        kept = ticks.read(self.folder)
        outcomes = []
        for expected in ticks.expected_wakes(self.folder, now):
            log = mac.sleep_log(expected.armed_at, min(expected.end_at + timedelta(minutes=2), now))
            outcomes.append((analysis.outcome(expected, kept, now), log))
        text = report.build(
            analysis.cron(kept),
            outcomes,
            str(self.runtime.paths.home),
            mac.power_settings(),
            mac.wake_schedule(),
            now,
        )
        (self.folder / "summary.md").write_text(text)
        return text


@app.callback()
def _start(context: typer.Context) -> None:
    began = time.perf_counter()
    try:
        runtime = start()
    except StartupError as error:
        typer.echo(f"The probe can't start.\n{error}", err=True)
        raise typer.Exit(1) from None
    folder = runtime.paths.writable(runtime.paths.data / "probes" / "j1")
    folder.mkdir(parents=True, exist_ok=True)
    context.obj = Probe(runtime, folder, time.perf_counter() - began)


def _needs_a_mac() -> None:
    if sys.platform != "darwin":
        typer.echo("This command uses macOS's own tools, so it runs only on the Mac.", err=True)
        raise typer.Exit(1)


def _clock(when: datetime) -> str:
    return f"{when.astimezone():%-I:%M %p}"


@app.command()
def plan() -> None:
    """Print the steps of the probe, in order. Changes nothing."""
    typer.echo(PLAN)


@app.command(hidden=True)
def tick(context: typer.Context, lane: str) -> None:
    """One start of a lane by cron. The crontab lines run this; it isn't typed by hand."""
    probe: Probe = context.obj
    power = lid = held = None
    if lane == "fetch":
        power, lid = mac.power(), mac.lid()
        last = ticks.last_at(probe.folder, lane)
        if last is not None and _BEGAN - last > ticks.JUST_WOKE_AFTER:
            minutes = ticks.hold_due(probe.folder, _BEGAN)
            if minutes and mac.keep_awake(minutes * 60):
                held = minutes
    ticks.record(
        probe.folder,
        ticks.Tick(
            at=_BEGAN,
            lane=lane,
            late_seconds=round(_BEGAN.second + _BEGAN.microsecond / 1e6, 2),
            start_seconds=round(probe.start_seconds, 3),
            power=power,
            lid=lid,
            held_minutes=held,
        ),
    )


@app.command()
def install(
    context: typer.Context,
    yes: Annotated[bool, typer.Option("--yes", help="Add the lines without asking.")] = False,
) -> None:
    """Add the probe's four lines to your crontab. Lines that are there already are left alone."""
    _needs_a_mac()
    probe: Probe = context.obj
    lines = mac.cron_lines(str(probe.runtime.paths.checkout), str(probe.folder / "cron.log"), ticks.LANES)
    typer.echo("These lines start each lane once a minute, as the scheduler will:\n")
    typer.echo("\n".join(f"  {line}" for line in lines))
    current = mac.read_crontab()
    others = mac.without_block(current)
    typer.echo(
        f"\nYour crontab has {len(others.splitlines())} other lines, which stay as they are."
        if others
        else "\nYour crontab is empty apart from these."
    )
    if not yes and not typer.confirm("Add them?"):
        raise typer.Exit(1)
    if not mac.write_crontab("\n".join(filter(None, [others, *lines]))):
        typer.echo("crontab refused the lines. Nothing was changed.", err=True)
        raise typer.Exit(1)
    typer.echo("Added. Wait two minutes, then run: uv run python -m scripts.probe_j1 status")


@app.command()
def remove(context: typer.Context) -> None:
    """Take the probe's lines out of your crontab, and cancel the repeating wake if the probe set it."""
    _needs_a_mac()
    probe: Probe = context.obj
    current = mac.read_crontab()
    if mac.without_block(current).strip() != current.strip():
        if not mac.write_crontab(mac.without_block(current)):
            typer.echo("crontab refused the change. The lines are still there.", err=True)
            raise typer.Exit(1)
        typer.echo("The probe's lines are out of your crontab.")
    else:
        typer.echo("Your crontab has no probe lines.")
    if (probe.folder / "repeat.json").is_file():
        typer.echo("Cancelling the repeating wake, which needs your password.")
        if mac.cancel_repeat_wake():
            ticks.save_repeat(probe.folder, None, 0, datetime.now(UTC))
            typer.echo("The repeating wake is cancelled. The scheduler sets it again when it is built.")
        else:
            typer.echo("pmset didn't cancel it. To cancel it by hand: sudo pmset repeat cancel", err=True)


@app.command()
def status(context: typer.Context) -> None:
    """Show whether each lane is being started, and what the power, the lid and the wakes are."""
    probe: Probe = context.obj
    now = datetime.now(UTC)
    quiet = []
    for lane in ticks.LANES:
        last = ticks.last_at(probe.folder, lane)
        if last is None:
            typer.echo(f"  {lane:<6} has never started")
            quiet.append(lane)
            continue
        ago = (now - last).total_seconds()
        typer.echo(f"  {lane:<6} last started at {_clock(last)}, {ago:.0f} seconds ago")
        if ago > 150:
            quiet.append(lane)
    if quiet:
        log = probe.folder / "cron.log"
        typer.echo(
            f"\nNot started in the last two minutes: {', '.join(quiet)}. If the lines were added more "
            f"than two minutes ago, look at {log} and at `mail`, where cron reports an error. On a Mac, "
            "System Settings > Privacy & Security > Full Disk Access may need cron (/usr/sbin/cron)."
        )
    else:
        typer.echo("\nEvery lane is starting each minute.")
    if sys.platform == "darwin":
        typer.echo(f"\nPower: {mac.power() or 'unknown'}. Lid: {mac.lid() or 'unknown'}.")
        typer.echo(f"Scheduled wakes:\n{mac.wake_schedule() or '  none'}")


def _lanes_are_starting(probe: Probe, now: datetime) -> None:
    last = ticks.last_at(probe.folder, "fetch")
    if last is None or now - last > timedelta(seconds=150):
        typer.echo(
            "Cron isn't starting the lanes, so a test would measure nothing. Run `install` first, wait "
            "two minutes and check `status`.",
            err=True,
        )
        raise typer.Exit(1)


def _next_name(folder: Path, prefix: str) -> str:
    return f"{prefix}-{len(list((folder / 'tests').glob(f'{prefix}-*.json'))) + 1}"


def _count_down(seconds: int) -> None:
    for left in range(seconds, 0, -5):
        typer.echo(f"  {left} seconds")
        time.sleep(min(5, left))


@app.command("sleep-test")
def sleep_test(
    context: typer.Context,
    lid: Annotated[
        Lid, typer.Option(help="open: the probe puts the Mac to sleep. closed: you close the lid.")
    ] = Lid.OPEN,
    hold: Annotated[
        bool, typer.Option("--hold", help="Run caffeinate at the first start after the wake.")
    ] = False,
    asleep_minutes: Annotated[int, typer.Option(min=2, max=120, help="Minutes asleep before the wake.")] = 3,
    watch_minutes: Annotated[int, typer.Option(min=2, max=120, help="Minutes watched after the wake.")] = 5,
) -> None:
    """Put the Mac to sleep, wake it at a set time, and see whether cron runs and for how long."""
    _needs_a_mac()
    probe: Probe = context.obj
    now = datetime.now(UTC)
    _lanes_are_starting(probe, now)
    # A minute to get to sleep, then the minutes asleep, then on to the top of a minute.
    wake_at = (now + timedelta(minutes=asleep_minutes + 2)).replace(second=0, microsecond=0)
    end_at = wake_at + timedelta(minutes=watch_minutes)
    typer.echo(f"Scheduling a wake for {_clock(wake_at)}, which needs your password.")
    if not mac.schedule_wake(wake_at):
        typer.echo("pmset didn't schedule the wake, so the test was not started.", err=True)
        raise typer.Exit(1)
    name = _next_name(probe.folder, "sleep")
    ticks.save_test(
        probe.folder,
        ticks.Expected(
            name=name,
            armed_at=datetime.now(UTC),
            wake_at=wake_at,
            end_at=end_at,
            hold_minutes=watch_minutes if hold else 0,
            lid=lid.value,
            power=mac.power(),
        ),
    )
    come_back = f"Leave it alone until {_clock(end_at)}. Then wake it and run the next step of the plan."
    if lid is Lid.CLOSED:
        typer.echo(f"\n{name}: close the lid now. {come_back}")
        return
    typer.echo(f"\n{name}: the Mac goes to sleep in 15 seconds. Leave the lid open. {come_back}")
    _count_down(15)
    if not mac.sleep_now():
        typer.echo("pmset didn't put the Mac to sleep. Choose Sleep from the Apple menu now.", err=True)


@app.command("lid-test")
def lid_test(
    context: typer.Context,
    minutes: Annotated[int, typer.Option(min=2, max=60, help="Minutes with the lid closed.")] = 5,
) -> None:
    """Hold the Mac awake with caffeinate, then close the lid, and see whether cron keeps running."""
    _needs_a_mac()
    probe: Probe = context.obj
    now = datetime.now(UTC)
    _lanes_are_starting(probe, now)
    if not mac.keep_awake((minutes + 2) * 60):
        typer.echo("caffeinate didn't start, so the test was not started.", err=True)
        raise typer.Exit(1)
    end_at = (now + timedelta(minutes=minutes + 1)).replace(second=0, microsecond=0)
    name = _next_name(probe.folder, "lid")
    ticks.save_test(
        probe.folder,
        ticks.Expected(
            name=name,
            armed_at=now,
            wake_at=end_at,
            end_at=end_at,
            hold_minutes=minutes,
            kind="stay",
            lid=Lid.CLOSED.value,
            power=mac.power(),
        ),
    )
    typer.echo(
        f"{name}: caffeinate is holding the Mac awake. Close the lid now and leave it closed until "
        f"{_clock(end_at)}. Then open it and run the next step of the plan."
    )


@app.command("set-wake")
def set_wake(
    context: typer.Context,
    at: Annotated[str, typer.Option(help="The time of the repeating wake, on this Mac's clock.")] = "05:55",
    hold_minutes: Annotated[
        int, typer.Option(min=0, max=240, help="Minutes to hold the Mac awake after the wake. 0 for none.")
    ] = 30,
) -> None:
    """Set the Mac's one repeating wake, as the scheduler will, and watch what happens each morning."""
    _needs_a_mac()
    probe: Probe = context.obj
    try:
        datetime.strptime(at, "%H:%M")
    except ValueError:
        typer.echo(f'"{at}" isn\'t a time such as 05:55.', err=True)
        raise typer.Exit(1) from None
    schedule = mac.wake_schedule()
    if "Repeating power events" in schedule:
        typer.echo(f"This replaces the repeating power event the Mac has now:\n{schedule}\n")
    typer.echo(f"Setting a wake for {at} every day, which needs your password.")
    if not mac.repeat_wake(at):
        typer.echo("pmset didn't set the wake.", err=True)
        raise typer.Exit(1)
    ticks.save_repeat(probe.folder, at, hold_minutes, datetime.now(UTC))
    typer.echo(
        f"Set. Each morning the first start after {at} holds the Mac awake for {hold_minutes} minutes. "
        "Run `report` after that, and `remove` when the probe is over."
    )


@app.command("report")
def show_report(context: typer.Context) -> None:
    """Print what was measured so far, and write it to summary.md."""
    probe: Probe = context.obj
    typer.echo(probe.summary(datetime.now(UTC)))
    typer.echo(f"Written to {probe.folder / 'summary.md'}")


if __name__ == "__main__":
    app()
