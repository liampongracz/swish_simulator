"""The watch on game files: asking again for one that is missing or incomplete, and listing it as a gap
when asking doesn't help.

A game's files are pulled the morning after it and again a day later. Most of what is wrong on the
first morning is right by the second: a hustle box score the NBA hadn't charted yet, a tracking file
that wasn't out. A few files stay wrong. The NBA never has a matchup box score for some games, and now
and then it measures half a game and answers as if that were all of it. This module deals with those
without a person:

1. **Finding them.** The audit reads every finished game of the season. A file is open when the archive
   holds no good copy of it, or holds one the audit finds something wrong with, and the list of known
   gaps has no row for it. A game the archive holds nothing of was never collected, and is left to
   ``swish collect games``: the watch mends what was collected and doesn't backfill.
2. **Asking again.** Each day's plan gets a pull for every open file the day doesn't already ask for, up
   to a limit, oldest game first. The pull is tried once, on that day. When a game's rotation comes back
   changed, or first comes, after its box scores have had their last pull, those are asked for again too:
   the NBA has corrected who was on the floor, and the minutes in the old box scores no longer agree
   with it.
3. **Listing.** A file that has been answered on enough different days and is still open is added to
   swish's own part of the list of known gaps, with the days it was asked for. From then on it is read
   as missing and no longer asked for. When more files are open at once than a day's limit of asking
   again, none is listed: that many at once is a change at the NBA or a mistake in a check, and a
   person should look before the list grows by that much.
4. **Asking once more, much later.** A file listed as unavailable is asked for again every few months.
   If the NBA has repaired it, the audit says the row no longer holds: one swish listed is taken off
   again here, and one a person listed is named in the morning message. A file that came after all with
   something wrong in it is listed for that instead.
5. **Fetching the stand-in.** A file that is listed needs the other file that has what it lacks, such as
   the live box score for a summary with no duration. The morning's plan asks for it on the days a
   game's own files are pulled. For a file listed later than that, it is asked for here.

Everything is worked out from files that are there already: a file's answers are its copies in the archive,
good or turned down, and the tries in the days' records at which the NBA said it has no such file. So
nothing is remembered between runs but the list itself. Only the environment that keeps the
archive of record asks again or lists. In dev nothing here does anything.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from swish.archive import Companion, game_label, saved_copy, saved_on
from swish.collectors import audit, gaps, plans
from swish.collectors.gaps import Gap, Kind
from swish.collectors.plans import Attempt, PlannedPull
from swish.collectors.sources import games, schedule
from swish.collectors.sources.games import GameFile
from swish.collectors.sources.schedule import Game, Schedule
from swish.common import EASTERN, GapSettings, Paths

# Why a plan holds a pull that asks again: for an open file, and for one listed as unavailable.
RECHECK = "recheck"
REASK = "reask"
ASKS_AGAIN = (RECHECK, REASK)
# A season's files are still read this many days after its last game, so that a file of the Finals
# gets its days of asking.
_AFTER_A_SEASON_DAYS = 30
# A day of asking starts at 6 AM Eastern, as the collecting day does, so a run that goes on past midnight
# asks on one day and not on two.
_DAY_STARTS = timedelta(hours=6)
# A rotation that came within this long of a box score came with it: a run asks for a game's files one
# after the other.
_TOGETHER = timedelta(hours=1)
# A pull that asks again is tried once on its day. An answer that is turned down is not asked for again
# until the next day's pull.
_ONCE_A_DAY_SECONDS = 86400.0

_FILES = {(file.source, file.endpoint): file for file in games.FILES}
_ROTATION = _FILES["nba_stats", "gamerotation"]
# The files that give each player's minutes, which the NBA corrects along with the rotation.
_WITH_MINUTES = tuple(
    _FILES["nba_stats", endpoint]
    for endpoint in ("boxscoretraditionalv3", "boxscoreplayertrackv3", "boxscorehustlev2")
)


@dataclass(frozen=True)
class Open:
    """A file of a finished game that is missing or incomplete, with no row in the list of known gaps."""

    game: Game
    file: GameFile
    # What the audit found wrong with the saved copy. None when the archive holds no good copy.
    problem: str | None
    # The days on which the NBA answered for it: with a copy that was saved or turned down, or by saying
    # that it has no such file.
    asked_on: tuple[date, ...]
    # Why the newest answer without a good copy was turned down. None when there was none.
    turned_down: str | None

    @property
    def kind(self) -> Kind:
        return Kind.UNAVAILABLE if self.problem is None else audit.kind_of(self.problem)


@dataclass(frozen=True)
class Repaired:
    """A row that says a file is unavailable, once the archive holds a copy of it that passed its check."""

    gap: Gap
    # What the audit finds wrong with the copy. None when it is whole.
    problem: str | None

    @property
    def why(self) -> str:
        return audit.came_after_all(self.problem)


@dataclass
class Settled:
    """What a run added to swish's own part of the list of known gaps, and what it took off."""

    listed: list[Gap] = field(default_factory=list)
    withdrawn: list[Gap] = field(default_factory=list)
    # Files that were listed as unavailable and came with something wrong, as they are listed now.
    replaced: list[Gap] = field(default_factory=list)
    # How many files had had their days of asking and were not listed, because too many were open.
    held_back: int = 0


def window(schedules: Sequence[Schedule], today: date) -> tuple[date, date] | None:
    """The game dates the watch reads: from the first game of the season that is being played, or that
    ended in the last few weeks, to yesterday. None when there is no such season."""
    starts = [
        each.games[0].day
        for each in schedules
        if each.games
        and each.games[0].day < today
        and each.games[-1].day >= today - timedelta(days=_AFTER_A_SEASON_DAYS)
    ]
    return (min(starts), today - timedelta(days=1)) if starts else None


def answers(
    paths: Paths, source: str, endpoint: str, season: str | None, day: date, game_id: str
) -> list[Companion]:
    """Every copy of one game's file the archive holds, good or turned down, oldest first."""
    found = [
        companion
        for rejected in (False, True)
        for companion in saved_on(paths, source, endpoint, season, day, rejected=rejected)
        if companion.game_id == game_id
    ]
    return sorted(found, key=lambda companion: (companion.fetched_at, companion.file_id))


def answered(paths: Paths, pull: PlannedPull) -> Companion | None:
    """The first answer the archive holds from the day of a pull that asks again, or None.

    Whichever pull fetched it counts. After a few days with the laptop shut, an earlier day's second
    pull and today's pull that asks again can be for the same file, and one fetch serves both.
    """
    if pull.game_id is None or pull.game_date is None:
        return None
    for copy in answers(paths, pull.source, pull.endpoint, pull.season, pull.game_date, pull.game_id):
        if pull.not_before is not None and copy.fetched_at < pull.not_before:
            continue
        if pull.expires_at is not None and copy.fetched_at >= pull.expires_at:
            continue
        return copy
    return None


def _day_of(at: datetime) -> date:
    return (at.astimezone(EASTERN) - _DAY_STARTS).date()


def _days(copies: Iterable[Companion]) -> set[date]:
    """The days on which the NBA gave these answers. A page that isn't even JSON is a fault of the moment
    at one of its machines and says nothing of the file, so its day doesn't count."""
    return {_day_of(copy.fetched_at) for copy in copies if copy.rejected != games.NOT_JSON}


_Absences = Mapping[tuple[str, str, str], Sequence[Attempt]]


def _absences(paths: Paths, since: date) -> _Absences:
    """The tries since a day at which the NBA said it has no such file, by game file, oldest first."""
    found: dict[tuple[str, str, str], list[Attempt]] = {}
    for pull, attempt in plans.said_absent(paths, since):
        if pull.game_id is not None:
            found.setdefault((pull.source, pull.endpoint, pull.game_id), []).append(attempt)
    return found


def _open(paths: Paths, game: Game, file: GameFile, problem: str | None, absences: _Absences) -> Open:
    copies = answers(paths, file.source, file.endpoint, game.season, game.day, game.game_id)
    absent = absences.get((file.source, file.endpoint, game.game_id), ())
    turned_down = [(copy.fetched_at, copy.rejected) for copy in copies if copy.rejected]
    turned_down += [(attempt.at, attempt.detail) for attempt in absent]
    asked_on = _days(copies) | {_day_of(attempt.at) for attempt in absent}
    return Open(game, file, problem, tuple(sorted(asked_on)), max(turned_down)[1] if turned_down else None)


def open_files(paths: Paths, report: audit.Report) -> list[Open]:
    """The open files among what an audit found, oldest game first."""
    missing = [each for each in report.missing if each.collected]
    first = min((each.game.day for each in missing), default=None)
    absences = _absences(paths, first) if first is not None else {}
    found = [_open(paths, each.game, each.file, None, absences) for each in missing]
    found += [_open(paths, each.game, each.file, each.problem, {}) for each in report.new]
    return sorted(found, key=lambda each: (each.game.day, each.game.game_id, each.file.endpoint))


def _came_at(copies: Sequence[Companion]) -> datetime | None:
    """When a file first came with the content it has now, from every copy of it, oldest first."""
    good = [copy for copy in copies if copy.rejected is None]
    if not good:
        return None
    others = [at for at, copy in enumerate(good) if copy.content_hash != good[-1].content_hash]
    return good[others[-1] + 1 if others else 0].fetched_at


def left_behind(paths: Paths, schedules: Sequence[Schedule], first: date, last: date) -> list[Open]:
    """The files with the players' minutes that are from before their game's rotation came as it is now,
    oldest first. The NBA corrected the rotation, or had it only days after the others.

    Such a game is held, because its box score has the minutes of before. One good copy settles it,
    whatever it says: a box score the NBA doesn't correct is asked for once more and not every day. An
    answer that is turned down doesn't, and the file is asked for again the next day. A file listed as
    unavailable is asked for once more as well, since the NBA has just worked on its game.
    """
    unavailable = {gap.file for gap in gaps.load(paths).rows if gap.kind is Kind.UNAVAILABLE}
    found = []
    for game in games.games_between(schedules, first, last):
        if not game.finished:
            continue
        came_at = _came_at(
            answers(paths, _ROTATION.source, _ROTATION.endpoint, game.season, game.day, game.game_id)
        )
        if came_at is None:
            continue
        for file in _WITH_MINUTES:
            key = (file.source, file.endpoint, game.game_id)
            copies = answers(paths, file.source, file.endpoint, game.season, game.day, game.game_id)
            since = [copy for copy in copies if copy.fetched_at >= came_at - _TOGETHER]
            if any(copy.rejected is None for copy in since):
                continue
            if all(copy.rejected is not None for copy in copies) and (
                # A file that never came is an open one, unless it is listed.
                key not in unavailable or since or key in _absences(paths, _day_of(came_at))
            ):
                continue
            problem = "it is from before the game's rotation came as it is now"
            found.append(Open(game, file, problem, tuple(sorted(_days(since))), None))
    return found


def _pull(
    file: GameFile,
    game_id: str,
    game_date: date,
    season: str,
    label: str,
    reason: str,
    start: datetime,
    end: datetime,
) -> PlannedPull:
    return PlannedPull(
        collector=games.COLLECTOR,
        source=file.source,
        endpoint=file.endpoint,
        params=dict(file.request(game_id).params),
        season=season,
        game_date=game_date,
        game_id=game_id,
        label=label,
        reason=reason,
        due_at=start,
        # It is this day's try. Tomorrow's plan asks again if the file is still open.
        expires_at=end,
        not_before=start,
        retry_turned_down_seconds=_ONCE_A_DAY_SECONDS,
    )


def _last_asked(paths: Paths, gap: Gap, season: str, absences: _Absences) -> date:
    copies = answers(paths, gap.source, gap.endpoint, season, gap.game_date, gap.game_id)
    absent = {_day_of(attempt.at) for attempt in absences.get(gap.file, ())}
    return max([gap.checked_on, *_days(copies), *absent])


def _stand_ins(
    paths: Paths,
    schedules: Sequence[Schedule],
    known: gaps.Gaps,
    span: tuple[date, date],
    asked_today: set[tuple[str, str, str]],
    start: datetime,
    end: datetime,
) -> list[PlannedPull]:
    """A pull of the stand-in for each listed file of the season that has one, while the archive holds
    no good copy of it. A file is often listed only after a week of asking, when the days that fetch its
    game's own files are long done."""
    played = {game.game_id: game for game in games.games_between(schedules, *span)}
    found = []
    for gap in known.rows:
        game, file = played.get(gap.game_id), games.STAND_INS.get((gap.source, gap.endpoint))
        if game is None or file is None or (file.source, file.endpoint, game.game_id) in asked_today:
            continue
        if saved_copy(paths, games.job_for(game, file).pull) is not None:
            continue
        label = game_label(game.away, game.home, game.game_id)
        found.append(_pull(file, game.game_id, game.day, game.season, label, RECHECK, start, end))
    return found


def planned(
    paths: Paths,
    day: date,
    schedules: Sequence[Schedule],
    rules: GapSettings,
    start: datetime,
    end: datetime,
    others: Sequence[PlannedPull],
    existing: Sequence[PlannedPull] = (),
) -> list[PlannedPull]:
    """The pulls that ask again, for the plan of the collecting day that runs from ``start`` to ``end``.

    ``others`` are the day's other pulls: a file one of them already asks for, such as a second pull,
    gets none here. ``existing`` are the pulls the day's plan file already holds, which count towards
    the day's limits, so that a second run on the same day doesn't add a second day's worth.
    """
    if not paths.keeps_the_record:
        return []
    asked_today = {
        (pull.source, pull.endpoint, pull.game_id) for pull in (*others, *existing) if pull.game_id
    }
    pulls: list[PlannedPull] = []

    room = rules.recheck_at_most - sum(1 for pull in existing if pull.reason == RECHECK)
    span = window(schedules, day)
    if span is not None and room > 0:
        for each in (*open_files(paths, audit.audit(paths, *span)), *left_behind(paths, schedules, *span)):
            file, game = each.file, each.game
            if (file.source, file.endpoint, game.game_id) in asked_today:
                continue
            asked_today.add((file.source, file.endpoint, game.game_id))
            if len(each.asked_on) >= rules.list_after_days:
                # It has had its days. The run lists it once it has fetched what it planned.
                continue
            label = game_label(game.away, game.home, game.game_id)
            pulls.append(_pull(file, game.game_id, game.day, game.season, label, RECHECK, start, end))
            if len(pulls) >= room:
                break

    known = gaps.load(paths)
    if span is not None:
        pulls.extend(_stand_ins(paths, schedules, known, span, asked_today, start, end))

    room = rules.reask_at_most - sum(1 for pull in existing if pull.reason == REASK)
    due: list[tuple[date, Gap, str]] = []
    absences = _absences(paths, day - timedelta(days=rules.reask_after_days))
    for gap in known.rows:
        if gap.kind is not Kind.UNAVAILABLE or (gap.source, gap.endpoint) not in _FILES:
            continue
        if gap.file in asked_today or " at " not in gap.game:
            continue
        season = schedule.season_of(gap.game_date, schedules)
        last = _last_asked(paths, gap, season, absences)
        if (day - last).days >= rules.reask_after_days:
            due.append((last, gap, season))
    for _, gap, season in sorted(due, key=lambda each: (each[0], each[1].game_date, each[1].game_id))[
        : max(room, 0)
    ]:
        away, _, home = gap.game.partition(" at ")
        label = game_label(away, home, gap.game_id)
        file = _FILES[gap.source, gap.endpoint]
        pulls.append(_pull(file, gap.game_id, gap.game_date, season, label, REASK, start, end))
    return pulls


def too_many(open_now: Sequence[Open], rules: GapSettings) -> bool:
    """Whether more files are open than swish deals with by itself: more than a day's asking again."""
    return len(open_now) > rules.recheck_at_most


def ready(open_now: Sequence[Open], rules: GapSettings) -> list[Open]:
    """The open files that have had their days of asking."""
    return [each for each in open_now if len(each.asked_on) >= rules.list_after_days]


def repaired(paths: Paths, schedules: Sequence[Schedule]) -> list[Repaired]:
    """The rows listed as unavailable whose file the archive now holds a copy of that passed its check,
    in any season, each with what the audit finds wrong with that copy.

    The audit finds these for the season it reads. A file of an older season is only ever fetched by
    the pull that asks again after a long while, and this is where its answer is noticed. The check of a
    file can't see that little of the game was measured, so the audit looks at the copy before the row
    goes: without the row its zeros would be read as real.
    """
    listed = {game.game_id: game for season in schedules for game in season.games}
    found = []
    for gap in gaps.load(paths).rows:
        if gap.kind is not Kind.UNAVAILABLE or (gap.source, gap.endpoint) not in _FILES:
            continue
        season = schedule.season_of(gap.game_date, schedules)
        good = saved_on(paths, gap.source, gap.endpoint, season, gap.game_date)
        if any(copy.game_id == gap.game_id for copy in good):
            game = listed.get(gap.game_id)
            if game is None:
                away, _, home = gap.game.partition(" at ")
                game = Game(gap.game_id, season, gap.game_date, away, home, schedule.FINISHED)
            file = _FILES[gap.source, gap.endpoint]
            found.append(Repaired(gap, audit.problem_in(paths, game, file)))
    return found


def _sentence(words: str) -> str:
    return words[:1].upper() + words[1:]


def _reason(each: Open) -> str:
    """Why an open file is listed, with how often it was asked for."""
    days = f"the {len(each.asked_on)} days it was asked for, from {each.asked_on[0]} to {each.asked_on[-1]}"
    if each.problem is None:
        why = f": {each.turned_down}" if each.turned_down else ""
        return f"The NBA's answer was turned down on each of {days}{why}. Listed by swish."
    return f"{_sentence(each.problem)}. The newest copy still reads so, after {days}. Listed by swish."


def _gap(each: Open, today: date) -> Gap:
    game = each.game
    return Gap(
        source=each.file.source,
        endpoint=each.file.endpoint,
        game_id=game.game_id,
        game_date=game.day,
        game=f"{game.away} at {game.home}",
        kind=each.kind,
        reason=_reason(each),
        checked_on=today,
        automatic=True,
    )


def _instead(paths: Paths, each: Repaired, season: str, today: date) -> tuple[Gap, tuple[date, ...]]:
    """The row for a file that came after all with something wrong in it, in place of the one that says
    it is unavailable, and the days it was asked for."""
    assert each.problem is not None
    gap = each.gap
    copies = answers(paths, gap.source, gap.endpoint, season, gap.game_date, gap.game_id)
    asked_on = tuple(sorted(_days(copies)))
    reason = (
        f"{_sentence(each.problem)}. It was listed as unavailable until the NBA answered with this copy, on "
        f"{asked_on[-1]}. Listed by swish."
    )
    return replace(gap, kind=audit.kind_of(each.problem), reason=reason, checked_on=today), asked_on


def settle(
    paths: Paths, schedules: Sequence[Schedule], today: date, rules: GapSettings, now: datetime
) -> Settled:
    """Bring swish's own part of the list of known gaps up to date, once a run has fetched its pulls.

    A row of it that no longer holds is taken off. One that said a file is unavailable, which then came
    with something wrong in it, is replaced by a row that says what is wrong. An open file that has been
    answered on enough different days is added, unless too many are open at once. A row a person listed
    is never touched.
    """
    settled = Settled()
    if not paths.keeps_the_record:
        return settled
    span = window(schedules, today)
    report = audit.audit(paths, *span) if span is not None else None
    dealt_with: set[tuple[str, str, str]] = set()
    for each in repaired(paths, schedules):
        if not each.gap.automatic:
            continue
        dealt_with.add(each.gap.file)
        if each.problem is None:
            gaps.withdraw(paths, each.gap, each.why, now)
            settled.withdrawn.append(each.gap)
        else:
            season = schedule.season_of(each.gap.game_date, schedules)
            gap, asked_on = _instead(paths, each, season, today)
            settled.replaced.append(gaps.list_automatically(paths, gap, asked_on, now))
    for stale in report.stale if report is not None else ():
        if stale.gap.automatic and stale.gap.file not in dealt_with:
            gaps.withdraw(paths, stale.gap, stale.why, now)
            settled.withdrawn.append(stale.gap)
    if report is None:
        return settled
    open_now = open_files(paths, report)
    if too_many(open_now, rules):
        settled.held_back = len(ready(open_now, rules))
        return settled
    for waited in ready(open_now, rules):
        settled.listed.append(gaps.list_automatically(paths, _gap(waited, today), waited.asked_on, now))
    return settled
