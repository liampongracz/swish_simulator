"""The lineups collector: the NBA's daily lineups file.

The file lists each team's expected starters, and later its confirmed starters and inactive players.
It is overwritten as the day goes on, so every poll that finds it changed is saved, and a copy that was
missed can't be fetched afterwards. Expected lineups are lost for good once they are confirmed.

It is polled every five minutes from the morning to the last tip, and every minute in the stretch
before each tip in which starters are confirmed, which the settings give. A poll belongs to its minute:
once the next poll is due, an earlier one that didn't happen is not made up.
"""

import json
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta

from swish.collectors.errors import CollectorError
from swish.collectors.fetcher import Job
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import nba
from swish.collectors.sources.schedule import Game
from swish.common import EASTERN, TimedSettings

ENDPOINT = "daily_lineups"
# The name a plan file gives this collector.
COLLECTOR = "lineups"

# stats.nba.com answers for a file it doesn't have with a redirect, which is not followed.
_ABSENT = frozenset({301, 302, 303, 307, 308, 404})
_EVERY_GAME_HAS = frozenset({"gameId", "homeTeam", "awayTeam"})


def check(content: bytes) -> str | None:
    """Valid JSON with a list of games, each with its ID and its two teams."""
    try:
        whole = json.loads(content)
    except ValueError:
        return "it is not valid JSON"
    if not isinstance(whole, dict) or not isinstance(whole.get("games"), list):
        return "it has no list of games"
    if any(not isinstance(game, dict) or not set(game) >= _EVERY_GAME_HAS for game in whole["games"]):
        return f"it lists a game without {', '.join(sorted(_EVERY_GAME_HAS))}"
    return None


def poll_times(day: date, games: Sequence[Game], rules: TimedSettings) -> list[datetime]:
    """When the file is polled on a game day, in order. Empty when no game of the day has a tip time."""
    tips = sorted({game.tip_at for game in games if game.tip_at is not None})
    if not tips:
        return []
    times: set[datetime] = set()
    poll = datetime.combine(day, time.fromisoformat(rules.lineups_from), EASTERN).astimezone(tips[0].tzinfo)
    while poll <= tips[-1]:
        times.add(poll)
        poll += timedelta(minutes=rules.lineups_every_minutes)
    for tip in tips:
        for minutes in range(rules.lineups_every_minute_to, rules.lineups_every_minute_from + 1):
            times.add(tip - timedelta(minutes=minutes))
    return sorted(times)


def planned(day: date, games: Sequence[Game], rules: TimedSettings, season: str) -> list[PlannedPull]:
    """One pull for each poll of the day's file. ``games`` are the games played on ``day``."""
    times = poll_times(day, games, rules)
    # A poll gives way to the next one. The last has as long as the gap between two ordinary polls.
    ends = [*times[1:], *(last + timedelta(minutes=rules.lineups_every_minutes) for last in times[-1:])]
    return [
        PlannedPull(
            collector=COLLECTOR,
            source=nba.LINEUPS_SOURCE,
            endpoint=ENDPOINT,
            params={"date": f"{day:%Y%m%d}"},
            season=season,
            game_date=day,
            slot_at=poll,
            reason="scheduled",
            due_at=poll,
            expires_at=end,
            not_before=poll,
            timed=True,
        )
        for poll, end in zip(times, ends, strict=True)
    ]


def job_for_pull(pull: PlannedPull) -> Job:
    """The job that carries out one planned poll of the lineups file."""
    if pull.game_date is None:
        raise CollectorError(f"The planned pull {pull.key} doesn't name a day's lineups file.")
    request = nba.lineups_file_request(pull.game_date)
    return Job(
        pull=replace(pull.archive_pull(), url=request.url),
        request=request,
        check=check,
        only_if_changed=True,
        absent_statuses=_ABSENT,
        retry=False,
    )
