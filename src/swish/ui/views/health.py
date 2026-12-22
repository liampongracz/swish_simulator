"""The Health page (build step U1): what ran, what failed, and what waits for a person.

It only shows. A problem is put right with a command or a line in a file, and the page says which. The
lanes, the credits and the waits for the database come from the system's own files, so they are here
when the database can't be opened. The open alerts are read from their file then.
"""

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

import pandas as pd
import streamlit as st

from swish.db import SLOW_VISIT_SECONDS
from swish.ui import chrome, data, format, queries
from swish.ui.disk import Alert, DiskHealth, read_disk_health
from swish.ui.queries import HealthPage, JobRun, OpenAlert

# How a job run can end that means its work wasn't done.
_JOB_FAILED = ("failed", "timed_out", "partial")
# How a pull can end that means its data wasn't fetched.
_PULL_FAILED = ("failed", "missed")
# The order a source's pulls are counted in.
_PULL_STATUSES = ("done", "unchanged", "pending", "missed", "failed", "unavailable")
_LEVEL = {"now": "sent to the phone", "morning": "for the morning message", "log": "only logged"}
_LEVEL_COLOR = {"now": "red", "morning": "orange", "log": "gray"}
_NAMES_FILE = "database/seeds/ref.player_names.csv"


def _table(rows: Iterable[dict[str, Any]], status: str | None = None) -> None:
    """A table with its text in full. The ``status`` column has its words in their colors."""
    frame = pd.DataFrame(list(rows))
    shown = frame if status is None else frame.style.apply(format.status_style, subset=[status])
    st.table(shown, hide_index=True, border="horizontal")


def _nothing(text: str) -> None:
    st.caption(text)


def summary(page: HealthPage) -> None:
    st.subheader("Summary")
    if not page.checks:
        _nothing("No health summary has been made yet. The morning chain makes one each day.")
        return
    day, made = page.checks[0].check_date, page.checks[0].computed_at
    late = "" if day == chrome.picked_day() else " The morning chain hasn't made a newer one."
    st.caption(f"Of {format.long_day(day)}, made {format.day_and_clock(made)} ET.{late}")
    _table(
        (
            {"Item": format.words(one.item), "Status": one.status, "Says": one.message or ""}
            for one in page.checks
        ),
        status="Status",
    )


def alerts(disk: DiskHealth, page: HealthPage | None, now: datetime) -> None:
    """The open alerts by the database's copy, or by the file it is made from where the database can't be
    opened."""
    st.subheader("Open alerts")
    found: Sequence[OpenAlert | Alert] | None = disk.alerts if page is None else page.alerts
    if found is None:
        _nothing("The alerts file can't be read.")
        return
    if not found:
        _nothing("Nothing is open.")
    for alert in found:
        with st.container(border=True):
            st.badge(_LEVEL.get(alert.level, alert.level), color=_LEVEL_COLOR.get(alert.level, "gray"))  # type: ignore[arg-type]
            st.write(alert.message)
            sent = f" The phone got it {format.ago(alert.sent_at, now)}." if alert.sent_at else ""
            st.caption(f"Open since {format.day_and_clock(alert.opened_at)} ET.{sent}")


def _took(run: JobRun, now: datetime) -> str:
    return format.span((run.finished_at or now) - run.started_at)


def _by_job(runs: Sequence[JobRun], now: datetime) -> list[dict[str, Any]]:
    """One row for each job, those with a run that went wrong first. The runs come newest first."""
    jobs: dict[str, list[JobRun]] = {}
    for run in runs:
        jobs.setdefault(run.job_name, []).append(run)
    rows = []
    for name, found in jobs.items():
        last = found[0]
        longest = max(found, key=lambda run: (run.finished_at or now) - run.started_at)
        rows.append(
            {
                "Job": format.words(name),
                "Lane": last.lane,
                "Last run": format.clock(last.started_at),
                "Status": last.status,
                "Took": _took(last, now),
                "Runs": len(found),
                "Went wrong": sum(run.status in _JOB_FAILED for run in found),
                "Longest": _took(longest, now),
                "Says": last.message or "",
            }
        )
    return sorted(rows, key=lambda row: not row["Went wrong"])


def lanes(disk: DiskHealth, page: HealthPage | None, now: datetime) -> None:
    st.subheader("Lanes and jobs")
    # The jobs come newest first. A run left behind as running by a crash gives way to a newer one.
    working = {run.lane: run for run in reversed(page.jobs if page else []) if run.status == "running"}
    rows = []
    for one in disk.lanes:
        beat, run = one.heartbeat, working.get(one.lane)
        status = "not being started" if one.silent(now) else "paused" if one.paused else "alive"
        rows.append(
            {
                "Lane": one.lane,
                "Status": status,
                "Last start": "never"
                if beat is None
                else f"{format.day_and_clock(beat.at)} ({format.ago(beat.at, now)})",
                "Found": "" if beat is None else format.words(beat.state),
                "Running": "" if run is None else f"{format.words(run.job_name)}, {_took(run, now)}",
                "Commit": "" if beat is None or beat.commit is None else beat.commit[:7],
            }
        )
    _table(rows, status="Status")
    if page is None:
        return
    if not page.jobs:
        _nothing(f"No job has run on {format.long_day(chrome.picked_day())}.")
        return
    _table(_by_job(page.jobs, now), status="Status")
    with st.expander(f"Every run ({len(page.jobs):,})"):
        frame = pd.DataFrame(
            {
                "Started": format.clock(run.started_at, seconds=True),
                "Job": format.words(run.job_name),
                "For": run.target or "",
                "Status": run.status,
                "Took": _took(run, now),
                "Try": run.attempt,
                "Trigger": format.words(run.trigger),
                "Rows": run.rows_written,
                "Commit": (run.code_commit or "")[:7],
                "Says": run.message or "",
            }
            for run in page.jobs
        )
        st.dataframe(frame, hide_index=True)


def run_queue(page: HealthPage) -> None:
    st.subheader("Run queue")
    ended: dict[str, int] = {}
    for one in page.queue:
        ended[one.status] = ended.get(one.status, 0) + 1
    if not ended:
        _nothing(f"Nothing waits, and no run was asked for on {format.long_day(chrome.picked_day())}.")
        return
    st.caption(", ".join(f"{number:,} {format.words(status)}" for status, number in ended.items()) + ".")
    shown = [one for one in page.queue if one.status != "done"]
    if shown:
        _table(
            (
                {
                    "Game": one.game or one.game_id,
                    "Tip": format.day_and_clock(one.tip_at),
                    "Run": format.words(one.kind),
                    "Because": format.words(one.reason),
                    "Asked by": one.requested_by,
                    "Due": format.day_and_clock(one.due_at),
                    "Status": one.status,
                    "Says": one.message or "",
                }
                for one in shown
            ),
            status="Status",
        )


def held_games(page: HealthPage) -> None:
    st.subheader("Held games")
    if not page.held:
        _nothing("No game is held.")
        return
    st.caption(
        f"{format.count(len(page.held), 'game has', 'games have')} a load that stopped at a check. A line in "
        "`database/corrections.toml` lets one through, and `swish parse games` then loads it again."
    )
    for game in page.held:
        with st.expander(
            f"{game.game or game.game_id}, {game.game_date or 'no date'}: held at {format.words(game.step)}"
        ):
            st.write(game.message or "The load kept no message.")
            for name, detail in game.failed_checks:
                st.markdown(f"**{format.words(name)}**")
                if isinstance(detail, dict | list):
                    st.json(detail)
                else:
                    st.write(str(detail) if detail is not None else "It didn't pass.")
            st.caption(f"Game {game.game_id}, last tried {format.day_and_clock(game.started_at)} ET.")


def seed_line(name: str, player_id: int | None) -> str:
    """The line of ``ref.player_names.csv`` that matches a name, for every source. With no player it
    ends after the comma, for the ID to be filled in."""
    quoted = f'"{name.replace(chr(34), chr(34) * 2)}"' if any(one in name for one in ',"') else name
    return f"all,{quoted},{'' if player_id is None else player_id}"


def names_to_match(page: HealthPage) -> None:
    st.subheader("Names to match")
    if not page.names:
        _nothing("Every name has a player.")
        return
    _table(
        {
            "Printed": one.printed,
            "Source": format.words(one.source),
            "Nearest player": "nobody near it"
            if one.suggested_id is None
            else f"{one.suggested_name} ({one.suggested_id})",
        }
        for one in page.names
    )
    st.caption(
        f"Check each player, then add its line to `{_NAMES_FILE}` in the working clone and deploy it. A "
        "line with no suggestion needs the player's NBA ID at its end."
    )
    lines = dict.fromkeys(seed_line(one.name, one.suggested_id) for one in page.names)
    st.code("\n".join(lines), language=None)


def pulls_and_credits(disk: DiskHealth, page: HealthPage | None, now: datetime) -> None:
    st.subheader("Pulls and credits")
    if disk.credits is not None:
        st.metric(
            "Odds API credits left",
            f"{disk.credits.remaining:,}",
            help="By the header of the last odds response.",
        )
        st.caption(f"{disk.credits.used:,} used, as of {format.ago(disk.credits.at, now)}.")
    else:
        _nothing("No odds response has said how many credits are left.")
    if page is None:
        return
    if not page.pulls:
        _nothing(f"No pull was planned for {format.long_day(chrome.picked_day())}.")
        return
    sources: dict[str, dict[str, Any]] = {}
    for one in page.pulls:
        row = sources.setdefault(
            one.source,
            {
                "Source": format.words(one.source),
                **dict.fromkeys(map(str.capitalize, _PULL_STATUSES), 0),
                "Credits used": 0,
                "Last error": "",
            },
        )
        row[one.status.capitalize()] = one.pulls
        row["Credits used"] += one.credits_used
        if one.status in _PULL_FAILED and one.last_error:
            row["Last error"] = one.last_error
    _table(sources.values())


def database_waits(disk: DiskHealth) -> None:
    st.subheader("Waits for the database")
    if not disk.waits and not disk.slow_visits:
        _nothing("Nobody waited a second for it, and nobody kept it for long.")
        return
    if disk.waits:
        longest = disk.waits[0]
        st.write(
            f"{format.count(len(disk.waits), 'wait')} of a second or more. The longest was "
            f"{longest.waited_seconds:.1f} s, by `{longest.command}`, waiting for "
            f"`{longest.waited_for or 'a program that did not say'}`."
        )
    if disk.slow_visits:
        slowest = disk.slow_visits[0]
        st.write(
            f"{format.count(len(disk.slow_visits), 'visit')} over {SLOW_VISIT_SECONDS:g} seconds. The "
            f"slowest was {slowest.held_seconds:.1f} s, by `{slowest.command}`."
        )


def render() -> None:
    now, day = data.now(), chrome.picked_day()
    st.title("Health")
    st.caption(format.long_day(day))
    disk = read_disk_health(data.runtime().paths, now, day)
    page = chrome.ask(queries.health_page, day, *format.eastern_day(day))
    if page is not None:
        summary(page)
    alerts(disk, page, now)
    lanes(disk, page, now)
    if page is not None:
        run_queue(page)
        held_games(page)
        names_to_match(page)
    pulls_and_credits(disk, page, now)
    database_waits(disk)


if __name__ == "__main__":
    render()
