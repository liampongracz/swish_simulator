"""The probe's summary, as a page to read and to copy into the Scheduler tab."""

from datetime import datetime

from scripts.probe_j1.analysis import MINUTE, Cron, Outcome
from scripts.probe_j1.ticks import LANES


def _time(when: datetime) -> str:
    """A time on this Mac's clock, such as 5:55 AM."""
    return f"{when.astimezone():%-I:%M %p}"


def _day(when: datetime) -> str:
    return f"{when.astimezone():%b %-d}"


def _minutes(count: int) -> str:
    return "1 minute" if count == 1 else f"{count} minutes"


def _cron_lines(cron: Cron | None, home: str) -> list[str]:
    if cron is None:
        return [
            "No lane has started yet. Run `uv run python -m scripts.probe_j1 install`, wait two minutes "
            "and run `status`."
        ]
    return [
        f"- Cron started a lane in {_minutes(cron.minutes)}, from {_day(cron.first)} {_time(cron.first)} "
        f"to {_day(cron.last)} {_time(cron.last)}.",
        f"- All {len(LANES)} lanes started in {cron.minutes_with_every_lane} of those minutes.",
        f"- A lane's Python was running {cron.late_median:.1f} seconds after the minute at the median, "
        f"and {cron.late_worst:.1f} at worst.",
        f"- `swish` then took {cron.start_median:.2f} seconds to start at the median, and "
        f"{cron.start_worst:.2f} at worst.",
        f"- Each start read the settings and wrote under {home}, so cron can use the folder.",
    ]


def _conditions(outcome: Outcome) -> str:
    expected = outcome.expected
    lid = expected.lid or outcome.lid
    power = expected.power or outcome.power
    lid_words = {"open": "lid open", "closed": "lid closed"}.get(lid or "", "lid not recorded")
    power_words = {"power": "on power", "battery": "on battery"}.get(power or "", "power not recorded")
    if expected.kind == "stay":
        asked = f"held awake for {_minutes(expected.hold_minutes)} from the start, no wake scheduled"
    elif expected.hold_minutes:
        asked = f"wake at {_time(expected.wake_at)}, then held awake for {_minutes(expected.hold_minutes)}"
    else:
        asked = f"wake at {_time(expected.wake_at)}, with nothing holding it awake"
    return f"{lid_words}, {power_words}; {asked}"


def _found_differently(outcome: Outcome) -> list[str]:
    """A line for a lid or a power source that wasn't as arranged when the Mac woke."""
    expected = outcome.expected
    lines = []
    if expected.lid and outcome.lid and expected.lid != outcome.lid:
        lines.append(f"- The lid was {outcome.lid} at the wake, not {expected.lid} as arranged.")
    if expected.power and outcome.power and expected.power != outcome.power:
        was = {"power": "on power", "battery": "on battery"}
        lines.append(f"- It was {was[outcome.power]} at the wake, not {was[expected.power]} as arranged.")
    return lines


def _marks(outcome: Outcome) -> str:
    marks = "".join("#" if started else "." for started in outcome.started)
    return f"{_time(outcome.first_minute)}  {marks}  (one mark a minute: # a start, . none)"


def _outcome_lines(outcome: Outcome, log: list[str]) -> list[str]:
    expected = outcome.expected
    lines = [f"### {expected.name}, {_day(expected.wake_at)}: {_conditions(outcome)}", ""]
    if not outcome.finished:
        lines.append(f"- Still under way. It ends at {_time(expected.end_at)}.")
    if expected.kind == "stay":
        if outcome.slept_at is None:
            lines.append("- It stayed awake throughout: a lane started in every minute.")
        else:
            lines.append(f"- It fell asleep: no lane started at {_time(outcome.slept_at)}.")
    else:
        if outcome.slept_at is None:
            lines.append("- It never fell asleep before the wake time, so this test says nothing.")
        else:
            lines.append(f"- Asleep from {_time(outcome.slept_at)}.")
            if outcome.starts_while_asleep:
                lines.append(
                    f"- It woke on its own before the wake time: {_minutes(outcome.starts_while_asleep)} "
                    "had a start."
                )
        if outcome.woke_at is None:
            lines.append(f"- It did not wake: no lane started from {_time(expected.wake_at)} to the end.")
        else:
            late = int((outcome.woke_at - expected.wake_at.replace(second=0, microsecond=0)) / MINUTE)
            when = "the first minute" if late <= 1 else f"{late} minutes late"
            lines.append(
                f"- It woke: a lane started at {_time(outcome.woke_at)}, {when}. "
                f"{outcome.lanes_at_wake} of {len(LANES)} lanes started in the minute after."
            )
            if outcome.awake_to_the_end:
                lines.append(f"- It stayed awake for the {_minutes(outcome.awake_minutes)} to the end.")
            else:
                lines.append(f"- It stayed awake for {_minutes(outcome.awake_minutes)}, then slept again.")
            if expected.hold_minutes:
                lines.append(
                    "- The first start after the wake ran caffeinate."
                    if outcome.held
                    else "- No start ran caffeinate, so the hold was not tried."
                )
    lines += _found_differently(outcome)
    lines += ["", "```", _marks(outcome), *log, "```", ""]
    return lines


def build(
    cron: Cron | None,
    outcomes: list[tuple[Outcome, list[str]]],
    home: str,
    power_settings: str,
    wake_schedule: str,
    now: datetime,
) -> str:
    lines = [
        "# J1: the laptop check",
        "",
        f"Written {_day(now)} at {_time(now)}. Times are this Mac's own.",
        "",
        "## Cron",
        "",
        *_cron_lines(cron, home),
        "",
        "## Sleeping and waking",
        "",
    ]
    if not outcomes:
        lines += ["No sleep test has been run yet.", ""]
    for outcome, log in outcomes:
        lines += _outcome_lines(outcome, log)
    lines += ["## This Mac's power settings", "", "```", power_settings or "(not read)", "```", ""]
    lines += ["## Scheduled wakes", "", "```", wake_schedule or "(none)", "```", ""]
    return "\n".join(lines)
