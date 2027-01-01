"""The transactions collector: the NBA's transaction log, the file behind nba.com's transactions page.

One file lists every signing, waiver and trade since July 2015, newest first. A row holds the kind of
move, the day it was made with no time of day, the team, the player and a sentence such as "Utah Jazz
signed guard Cam Thomas to a Rest-of-Season Contract." A trade has a row for each player or pick a team
received, under that team, with the team that sent it. The probe of 30 November 2026 found 10,156 rows.

The rosters say who is on a team, and the log says when and how each player got there or left. It is
pulled twice on a game day:

- **with the rosters**, at the start of the collecting day, by the daily run;
- **again in the afternoon of a game day**, at the time set in config/collectors.toml, by the timed
  run, so that a move made during the day reaches the afternoon run. That pull is missed if it can't be
  made within 30 minutes, before the 5:00 PM cutoff. A day without games has no afternoon run, so it
  has no such pull and doesn't keep the laptop awake for one.

The file is overwritten as moves are made, and an old copy can't be fetched afterwards, so neither pull
is planned for a day that is over. The afternoon copy is saved only when it differs from the morning's.
"""

import json
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import Any

from swish.collectors.errors import CollectorError
from swish.collectors.fetcher import Job
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import nba
from swish.common import EASTERN, ReferenceSettings

ENDPOINT = "player_movement"
# The name a plan file gives this collector.
COLLECTOR = "transactions"

# The afternoon pull has this long to be made.
AGAIN_WITHIN = timedelta(minutes=30)
# The fewest rows a whole log can have. It held 10,156 in November 2026, and it only grows.
FEWEST_ROWS = 5000
# What every row has.
_NEEDED = ("Transaction_Type", "TRANSACTION_DATE", "TEAM_ID", "PLAYER_ID", "TRANSACTION_DESCRIPTION")


def rows_of(content: bytes) -> list[dict[str, Any]]:
    """The rows of a saved log. Raises ValueError, with the reason, when the content isn't one."""
    try:
        whole = json.loads(content)
    except ValueError:
        raise ValueError("it is not valid JSON") from None
    log = whole.get("NBA_Player_Movement") if isinstance(whole, dict) else None
    rows = log.get("rows") if isinstance(log, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("it has no list of transactions")
    return rows


def check(content: bytes) -> str | None:
    """A whole log: a list of transactions, each with its kind, its day, its team and its player."""
    try:
        rows = rows_of(content)
    except ValueError as error:
        return str(error)
    if len(rows) < FEWEST_ROWS:
        return f"it lists {len(rows):,} transactions, and a whole log has {FEWEST_ROWS:,} or more"
    for row in rows:
        missing = [name for name in _NEEDED if name not in row]
        if missing:
            return f"a transaction has no {missing[0]}"
    return None


def _pull(day: date, season: str, at: datetime, end: datetime, timed: bool) -> PlannedPull:
    return PlannedPull(
        collector=COLLECTOR,
        source=nba.TRANSACTIONS_SOURCE,
        endpoint=ENDPOINT,
        season=season,
        game_date=day,
        slot_at=at,
        reason="scheduled",
        due_at=at,
        expires_at=end,
        not_before=at if timed else None,
        timed=timed,
    )


def planned(
    day: date, start: datetime, end: datetime, rules: ReferenceSettings, season: str, again: bool
) -> list[PlannedPull]:
    """The log's pulls in the plan of the collecting day that runs from ``start`` to ``end``: one at its
    start, which may be made until it ends, and with ``again``, for a game day, one in the afternoon."""
    pulls = [_pull(day, season, start, end, timed=False)]
    if again:
        at = datetime.combine(day, time.fromisoformat(rules.transactions_again_at), EASTERN)
        pulls.append(_pull(day, season, at, at + AGAIN_WITHIN, timed=True))
    return pulls


def job_for_pull(pull: PlannedPull) -> Job:
    """The job that fetches the log for one planned pull."""
    if pull.game_date is None:
        raise CollectorError(f"The planned pull {pull.key} doesn't name the day it is for.")
    request = nba.transaction_log_request()
    return Job(
        pull=replace(pull.archive_pull(), url=request.url),
        request=request,
        check=check,
        only_if_changed=True,
        # A pull made at a set minute is tried again by the next timed run, not within this one.
        retry=not pull.timed,
    )
