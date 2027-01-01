"""The injury report collector: the reports the NBA publishes through the day.

The NBA reissues its injury report every 15 minutes, around the clock, as a PDF whose name carries the
report's date and time. A report is posted within half a minute of its time, and the files stay on the
NBA's server, so a report that was missed can be fetched later. Until December 22, 2025 there was one
report an hour, named by the hour alone.

Only the reports between two times of day are collected, from the settings. Teams file through the
day, and what little is filed overnight is in the morning's first report.

A time at which no report was issued is answered with status 403, which is also how the host answers
for a report that isn't up yet. So a report is asked for a minute after its time, and again a few times
after that. Still not there at the last try, it is marked unavailable.
"""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

from swish.collectors.errors import CollectorError
from swish.collectors.fetcher import Job
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import nba, schedule
from swish.collectors.sources.schedule import Schedule
from swish.common import EASTERN, TimedSettings

ENDPOINT = "injury_report"
# The name a plan file gives this collector.
COLLECTOR = "injuries"

# A real report is 60 to 100 kilobytes. An error page or an empty file is far smaller.
SMALLEST_REPORT_BYTES = 4096
# The host answers 403 for a report it doesn't have, and may one day answer 404.
_ABSENT = frozenset({403, 404})
# The mark a PDF ends in, and how near its end a reader looks for it. One cut short on the way has none.
_PDF_ENDS_IN, _NEAR_THE_END = b"%%EOF", 1024
# Until this time the NBA issued one report an hour and named it by the hour, such as 05PM. From it on
# a report comes at each step of the settings and its name carries the minutes, such as 05_15PM.
BY_THE_HOUR_UNTIL = datetime(2025, 12, 22, 9, 0, tzinfo=EASTERN)
_HOUR = timedelta(hours=1)


def check(content: bytes) -> str | None:
    """A PDF of more than a few kilobytes that is there to its end."""
    if not content.startswith(b"%PDF"):
        return "it is not a PDF"
    if len(content) <= SMALLEST_REPORT_BYTES:
        return f"it is only {len(content):,} bytes, too small to be a report"
    if _PDF_ENDS_IN not in content[-_NEAR_THE_END:]:
        return "it stops before the end of the PDF"
    return None


def stamp(slot: datetime) -> str:
    """A report's time as its file name has it, such as 05_15PM, or 05PM for a report from the time
    when there was one an hour. The time is Eastern."""
    local = slot.astimezone(EASTERN)
    return f"{local:%I%p}" if slot < BY_THE_HOUR_UNTIL else f"{local:%I_%M%p}"


def collected(slot: datetime, rules: TimedSettings) -> bool:
    """Whether a report's time of day is one the settings say to collect."""
    clock = slot.astimezone(EASTERN).time()
    return time.fromisoformat(rules.injury_from) <= clock <= time.fromisoformat(rules.injury_to)


def _first_slot(start: datetime, step: timedelta) -> datetime:
    """The first report time at or after ``start``, in UTC. Report times fall on the hour and each step
    after it, on the Eastern clock.

    Stepping on from it is done in UTC, so a night on which the clocks change gets a report time for
    every quarter of an hour that really passes: none for the hour that is skipped in spring, and two
    with the same name for the hour that comes twice in autumn.
    """
    local = start.astimezone(EASTERN)
    hour = local.replace(minute=0, second=0, microsecond=0)
    steps = -((hour - local) // step)
    return hour.astimezone(UTC) + steps * step


def planned(
    start: datetime, end: datetime, rules: TimedSettings, schedules: Sequence[Schedule]
) -> list[PlannedPull]:
    """One pull for each report time to collect in the collecting day that runs from ``start`` to
    ``end``."""
    waits = [timedelta(seconds=seconds) for seconds in rules.injury_try_after_seconds]
    step = timedelta(minutes=rules.injury_every_minutes)
    pulls: list[PlannedPull] = []
    slot = _first_slot(start, step)
    while slot < end:
        if not collected(slot, rules):
            slot += step
            continue
        day = slot.astimezone(EASTERN).date()
        name = stamp(slot)
        pulls.append(
            PlannedPull(
                collector=COLLECTOR,
                source=nba.INJURY_SOURCE,
                endpoint=ENDPOINT,
                params={"report": name},
                season=schedule.season_of(day, schedules),
                game_date=day,
                label=f"report-{name.replace('_', '')}",
                slot_at=slot,
                reason="scheduled",
                due_at=slot + waits[0],
                timed=True,
                retry_at=tuple(slot + wait for wait in waits[1:]),
            )
        )
        slot += step
    return pulls


def past(day: date, rules: TimedSettings, season: str) -> list[PlannedPull]:
    """One pull for each report time to collect on a past day, for the backfill. The day is an Eastern
    date. Before the NBA went to a report every 15 minutes, that is one an hour."""
    step = timedelta(minutes=rules.injury_every_minutes)
    start = datetime.combine(day, time.fromisoformat(rules.injury_from), EASTERN)
    end = datetime.combine(day, time.fromisoformat(rules.injury_to), EASTERN)
    pulls: list[PlannedPull] = []
    slot = _first_slot(start, _HOUR if start < BY_THE_HOUR_UNTIL else step)
    while slot <= end:
        name = stamp(slot)
        pulls.append(
            PlannedPull(
                collector=COLLECTOR,
                source=nba.INJURY_SOURCE,
                endpoint=ENDPOINT,
                params={"report": name},
                season=season,
                game_date=day,
                label=f"report-{name.replace('_', '')}",
                slot_at=slot,
                reason="backfill",
                due_at=slot,
            )
        )
        slot += _HOUR if slot < BY_THE_HOUR_UNTIL else step
    return pulls


def job_for_pull(pull: PlannedPull) -> Job:
    """The job that fetches one planned report."""
    name = pull.params.get("report")
    if pull.game_date is None or not isinstance(name, str):
        raise CollectorError(f"The planned pull {pull.key} doesn't name an injury report.")
    request = nba.injury_report_request(pull.game_date, name)
    return Job(
        # A report fetched long after the fact: its fetch time says nothing of when it was known.
        pull=replace(pull.archive_pull(), url=request.url, is_backfill=pull.reason == "backfill"),
        request=request,
        check=check,
        extension="pdf",
        absent_statuses=_ABSENT,
        retry=False,
    )
