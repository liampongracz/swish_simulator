"""What each lane last said of itself, read from the small files it leaves.

Cron starts every lane each minute, and each start writes a heartbeat (``swish.scheduler.lanes``). The
scheduler's own checks read it, and so does the UI, which may not import the scheduler: a laptop that
sleeps starts no lane, and every page says so. Nothing here opens the database.
"""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta

from swish.common.paths import Paths
from swish.common.settings import Lane

# A lane that hasn't started for this long, on a laptop that is awake, has stopped being started.
LANE_SILENT_AFTER = timedelta(minutes=5)


@dataclass(frozen=True)
class Heartbeat:
    """The last time cron started a lane, and what that start found."""

    lane: Lane
    at: datetime
    state: str
    pid: int | None
    commit: str | None


def read_heartbeat(paths: Paths, lane: Lane) -> Heartbeat | None:
    """The lane's last heartbeat, or None if it has never started here."""
    try:
        record = json.loads(paths.lane_heartbeat_file(lane).read_text(encoding="utf-8"))
        found = Heartbeat(
            lane=lane,
            at=datetime.fromisoformat(record["at"]),
            state=str(record["state"]),
            pid=record.get("pid"),
            commit=record.get("commit"),
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None  # It isn't there, or doesn't hold a whole heartbeat.
    return found if found.at.tzinfo is not None else None


def is_paused(paths: Paths, lane: Lane) -> bool:
    """Whether the lane has a pause file, with which a start does no work."""
    return paths.lane_pause_file(lane).exists()
