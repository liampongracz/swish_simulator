"""Watches the NBA's lineups file through one game day, to find when each version appears.

The file is polled until the last tip, and every copy that differs from the one before is kept with
its fetch time. Expected lineups are overwritten when they are confirmed, so this can only be measured
on the day.
"""

import gzip
import hashlib
import json
import os
import shutil
import statistics
import subprocess
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from scripts.probe_c1 import analysis
from scripts.probe_c1.fetch import STATS_HOST, Fetcher, FetchFailedError
from scripts.probe_c1.sections import LINEUPS, read_json

# Minutes between polls: in the hour before a tip, when starters are confirmed, and the rest of the day.
BEFORE_A_TIP = 2
REST_OF_DAY = 10
NAME = "%Y%m%dT%H%M%SZ"


def copies_folder(folder: Path, day: date) -> Path:
    return folder / "lineups_watch" / day.isoformat()


def keep_awake() -> None:
    """Ask macOS not to sleep while this program runs. It still sleeps when the lid is closed."""
    caffeinate = shutil.which("caffeinate")
    if caffeinate:
        subprocess.Popen([caffeinate, "-i", "-w", str(os.getpid())])


def watch(fetcher: Fetcher, folder: Path, day: date, tips: list[datetime]) -> None:
    """Poll the lineups file for ``day`` until five minutes after the last of ``tips``."""
    copies = copies_folder(folder, day)
    copies.mkdir(parents=True, exist_ok=True)
    log = copies / "polls.jsonl"
    end = max(tips) + timedelta(minutes=5)
    last_hash = ""
    if log.is_file() and (lines := log.read_text().splitlines()):
        last_hash = json.loads(lines[-1]).get("sha", "")
    keep_awake()
    print(f"Watching the lineups file for {day} until {end.astimezone(analysis.EASTERN):%I:%M %p} Eastern.")
    print(
        "Leave this running, with the Mac on power and its lid open. Ctrl-C stops it and keeps what it has."
    )
    while (now := datetime.now(UTC)) <= end:
        poll: dict[str, Any] = {"at": now.isoformat(timespec="seconds")}
        try:
            reply = fetcher.get(LINEUPS.format(day), reuse=False)
        except FetchFailedError as error:
            poll["failed"] = str(error)
            fetcher.forgive(STATS_HOST)
        else:
            sha = hashlib.sha256(reply.body).hexdigest()
            poll |= {
                "status": reply.status,
                "changed": reply.ok and sha != last_hash,
                "sha": sha if reply.ok else last_hash,
                "last_modified": reply.headers.get("last-modified", ""),
            }
            if poll["changed"]:
                last_hash = sha
                (copies / f"{now.strftime(NAME)}.json.gz").write_bytes(gzip.compress(reply.body))
                teams = analysis.team_states(analysis.lineup_entries(read_json(reply.body))).values()
                print(
                    f"  {now.astimezone(analysis.EASTERN):%I:%M %p}  new copy: "
                    f"{sum(team['expected'] >= 5 for team in teams)} teams expected, "
                    f"{sum(team['confirmed'] >= 5 for team in teams)} confirmed, of {len(teams)}"
                )
        with log.open("a") as file:
            file.write(json.dumps(poll) + "\n")
        time.sleep(max(0.0, (next_poll(now, tips) - datetime.now(UTC)).total_seconds()))


def next_poll(now: datetime, tips: list[datetime]) -> datetime:
    """When to poll next: sooner inside the hour before any tip, and never past the start of one."""
    hours = [(tip - timedelta(hours=1), tip) for tip in tips]
    busy = any(start <= now <= tip for start, tip in hours)
    due = now + timedelta(minutes=BEFORE_A_TIP if busy else REST_OF_DAY)
    return min([due, *(start for start, _ in hours if now < start < due)])


def summarize(folder: Path, day: date, tips: dict[str, datetime]) -> dict[str, Any]:
    """Read the kept copies and work out, for each team, when its lineup was first expected and confirmed."""
    copies = copies_folder(folder, day)
    snapshots = []
    for file in sorted(copies.glob("*.json.gz")):
        fetched_at = datetime.strptime(file.name.removesuffix(".json.gz"), NAME).replace(tzinfo=UTC)
        snapshots.append((fetched_at, analysis.lineup_entries(read_json(gzip.decompress(file.read_bytes())))))
    log = copies / "polls.jsonl"
    polls = [json.loads(line) for line in log.read_text().splitlines()] if log.is_file() else []

    teams = []
    expected_before: list[float] = []
    confirmed_before: list[float] = []
    stamps: list[tuple[str, datetime]] = []
    for name, seen in sorted(analysis.first_seen(snapshots).items()):
        tip = tips.get(name.split()[0])
        row: dict[str, Any] = {"team": name, "tip": _eastern(tip), "confirmed_stamp": seen["confirmed_stamp"]}
        for what, minutes in (("expected", expected_before), ("confirmed", confirmed_before)):
            at = seen[f"{what}_at"]
            row[f"{what}_first_seen"] = _eastern(at)
            row[f"{what}_minutes_before_tip"] = None
            if at and tip:
                row[f"{what}_minutes_before_tip"] = round((tip - at).total_seconds() / 60)
                minutes.append(row[f"{what}_minutes_before_tip"])
        if seen["confirmed_at"] and seen["confirmed_stamp"]:
            stamps.append((seen["confirmed_stamp"], seen["confirmed_at"]))
        teams.append(row)
    return {
        "day": day.isoformat(),
        "polls": len(polls),
        "first_poll": _eastern(_time(polls[0]["at"])) if polls else "",
        "last_poll": _eastern(_time(polls[-1]["at"])) if polls else "",
        "failed_polls": sum("failed" in poll for poll in polls),
        "copies": len(snapshots),
        "file_first_served": _eastern(
            next((_time(poll["at"]) for poll in polls if poll.get("status") == 200), None)
        ),
        "expected_minutes_before_tip": _spread(expected_before),
        "confirmed_minutes_before_tip": _spread(confirmed_before),
        # A second reading of the time zone: a confirmed stamp can't be later than the copy that showed it.
        "time_zone_from_fetch_times": analysis.stamp_zone(stamps, before="the copy that first showed it"),
        "teams": teams,
    }


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _eastern(moment: datetime | None) -> str:
    return f"{moment.astimezone(analysis.EASTERN):%Y-%m-%d %I:%M %p}" if moment else ""


def _spread(minutes: list[float]) -> dict[str, float] | None:
    if not minutes:
        return None
    return {
        "least": min(minutes),
        "median": statistics.median(minutes),
        "most": max(minutes),
        "teams": len(minutes),
    }
