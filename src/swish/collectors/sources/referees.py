"""The referees collector: the NBA's referee assignments page.

The page shows the current day only. The day's assignments appear at about 9 AM Eastern and are
sometimes changed, and the time they were posted can't be recovered afterwards. So the page is asked
for every ten minutes from 8:45 AM until it shows the day's crews, and then once an hour until the first
tip. A copy is saved only when the page has changed.

At 8:45 AM the page already has the day's date over a table with no rows, and it did on 41 of the 341
copies saved up to the end of 2026. So the check wants all three: the NBA's own section, under its
heading, the day's date in it, and at least one official. It reads the page as text and not by its
markup, so a page that is laid out anew is still saved. The parser is the strict one.
"""

import html
import re
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from itertools import zip_longest

from swish.collectors.errors import CollectorError
from swish.collectors.fetcher import Check, Job
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import nba
from swish.collectors.sources.schedule import Game
from swish.common import EASTERN, TimedSettings

ENDPOINT = "referee_assignments"
# The name a plan file gives this collector.
COLLECTOR = "referees"

_MONTHS = (
    ("January", "Jan"),
    ("February", "Feb"),
    ("March", "Mar"),
    ("April", "Apr"),
    ("May", "May"),
    ("June", "Jun"),
    ("July", "Jul"),
    ("August", "Aug"),
    ("September", "Sep"),
    ("October", "Oct"),
    ("November", "Nov"),
    ("December", "Dec"),
)


# The heading of the NBA's section, and those of other leagues, which end in the same two words.
_HEADING = re.compile(r"\b(nba|g league|wnba|summer league) referee assignments\b")
_NBA_HEADING = "nba"
# An official as the page names one: Scott Foster (#48).
_OFFICIAL = re.compile(r"\(# ?\d+\)")
# What of a page is not text: its scripts and styles whole, and every tag.
_NOT_TEXT = re.compile(r"<(script|style)\b.*?</\1\s*>|<[^>]*>", re.DOTALL)


def ways_to_write(day: date) -> list[str]:
    """The ways a page might write a date, in lower case: november 18, 2026, 11/18/2026 and so on."""
    month, short = (name.lower() for name in _MONTHS[day.month - 1])
    year, short_year = f"{day.year}", f"{day.year % 100:02d}"
    ways = [day.isoformat()]
    for number in {f"{day.day}", f"{day.day:02d}"}:
        for name in {month, short, f"{short}.", "sept" if short == "sep" else short}:
            ways += [f"{name} {number}, {year}", f"{name} {number} {year}", f"{number} {name} {year}"]
        for month_number in {f"{day.month}", f"{day.month:02d}"}:
            ways += [f"{month_number}/{number}/{year}", f"{month_number}/{number}/{short_year}"]
    return ways


def _nba_sections(content: bytes) -> Iterator[str]:
    """The text from each place the page names the NBA's assignments to the next league's. The first can
    be a link in a menu, with nothing after it."""
    page = html.unescape(_NOT_TEXT.sub(" ", content.decode("utf-8", errors="replace").lower()))
    page = " ".join(page.split())
    headings = list(_HEADING.finditer(page))
    for heading, following in zip_longest(headings, headings[1:]):
        if heading.group(1) == _NBA_HEADING:
            yield page[heading.end() : following.start() if following is not None else len(page)]


def check(day: date) -> Check:
    """The NBA's section shows the day's date and at least one official."""
    # A date stands by itself, so 1/2/2026 isn't found in 11/2/2026.
    dated = re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, ways_to_write(day)))})(?!\w)")

    def passes(content: bytes) -> str | None:
        if not content.strip():
            return "it is empty"
        sections = list(_nba_sections(content))
        if not sections:
            return "it has no section of NBA referee assignments"
        of_the_day = [section for section in sections if dated.search(section)]
        if not of_the_day:
            return f"it doesn't show {day:%B} {day.day}, {day.year}, so the day's assignments aren't posted"
        if not any(_OFFICIAL.search(section) for section in of_the_day):
            return f"it lists no officials for {day:%B} {day.day}, {day.year} yet"
        return None

    return passes


def poll_times(day: date, games: Sequence[Game], rules: TimedSettings) -> list[datetime]:
    """When the page is polled on a game day: from the morning, once an hour, until the first tip."""
    tips = sorted(game.tip_at for game in games if game.tip_at is not None)
    if not tips:
        return []
    times: list[datetime] = []
    poll = datetime.combine(day, time.fromisoformat(rules.referees_from), EASTERN).astimezone(tips[0].tzinfo)
    while poll < tips[0]:
        times.append(poll)
        poll += timedelta(minutes=rules.referees_every_minutes)
    return times


def planned(day: date, games: Sequence[Game], rules: TimedSettings, season: str) -> list[PlannedPull]:
    """One pull for each hourly poll of the page. ``games`` are the games played on ``day``.

    A poll that finds the day not posted yet is asked for again after the retry wait, until the next
    poll is due.
    """
    times = poll_times(day, games, rules)
    first_tip = min((game.tip_at for game in games if game.tip_at is not None), default=None)
    ends = [*times[1:], first_tip]
    return [
        PlannedPull(
            collector=COLLECTOR,
            source=nba.OFFICIALS_SOURCE,
            endpoint=ENDPOINT,
            season=season,
            game_date=day,
            slot_at=poll,
            reason="scheduled",
            due_at=poll,
            expires_at=end,
            not_before=poll,
            timed=True,
            retry_turned_down_seconds=rules.referees_retry_seconds,
        )
        for poll, end in zip(times, ends, strict=False)
    ]


def job_for_pull(pull: PlannedPull) -> Job:
    """The job that carries out one planned poll of the referee page."""
    if pull.game_date is None:
        raise CollectorError(f"The planned pull {pull.key} doesn't name the day of a referee page.")
    request = nba.referee_page_request()
    return Job(
        pull=replace(pull.archive_pull(), url=request.url),
        request=request,
        check=check(pull.game_date),
        extension="html",
        only_if_changed=True,
        retry=False,
    )
