"""The reference backfill: past seasons' rosters, season totals and combines, and the two files that
cover every player.

The live collectors keep the current season's rosters from the day they start. This fetches what came
before, once:

- **The files.** The player index and the draft history, one call each. The season totals and the 30
  team rosters of every finished season from the first one in config/collectors.toml, and the draft
  combine of every season from its own first one.
- **The archive is the record.** A file is done when the archive holds a good copy of it, however it
  got there, so the backfill keeps no plan files. It can be stopped at any moment and run again.
- **Player details come last.** A past season's roster lists the players a team had when the season
  ended, so a player who was waived is on none, and a roster is the only one of these files with a
  birth date. Once every roster and every season's totals are saved, the players who played and are
  on no saved roster are known, and each is asked for with one call. A run for some seasons only
  doesn't ask for them: with rosters missing it would ask for far too many.
- **Failures.** The fetcher tries a request again after the host's waits, and leaves a host alone once
  it has failed several in a row. What was fetched is saved, and the next run carries on.

Nothing here prints. ``swish collect backfill reference`` does that.
"""

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from swish.archive import Companion, read_content, saved_in_season, seasons
from swish.collectors.alone import one_at_a_time
from swish.collectors.fetcher import Fetcher, Job, Outcome, Retry
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import nba, reference
from swish.common import Clock, Paths, ReferenceSettings


class Where(StrEnum):
    """Where one file stands."""

    TO_FETCH = "to fetch"
    SAVED = "saved"


@dataclass(frozen=True)
class Ask:
    """One file, and where it stands."""

    pull: PlannedPull
    where: Where


@dataclass
class Report:
    """What one run of the backfill found and did."""

    # The season that is under way or about to start. The seasons before it are finished.
    current: str
    # Every file as it stood before the run, in the order they are fetched.
    files: list[Ask]
    # The players to ask for one by one, or None while they can't be counted: a roster or a season's
    # totals is still missing, or the run is for some seasons only.
    details: list[Ask] | None = None
    # How each request ended, in the order they ended.
    ended: list[tuple[PlannedPull, Outcome]] = field(default_factory=list)

    @property
    def to_fetch(self) -> list[Ask]:
        return [ask for ask in [*self.files, *(self.details or [])] if ask.where is Where.TO_FETCH]


def _saved(paths: Paths, endpoint: str, season: str | None) -> list[Companion]:
    return saved_in_season(paths, nba.STATS_SOURCE, endpoint, season)


def _held(paths: Paths, pull: PlannedPull, rosters: dict[str, set[str]]) -> bool:
    """Whether the archive holds a good copy of a file."""
    if pull.endpoint == reference.ROSTER:
        assert pull.season is not None
        if pull.season not in rosters:
            found = _saved(paths, reference.ROSTER, pull.season)
            rosters[pull.season] = {str(each.params.get("TeamID")) for each in found}
        return pull.item in rosters[pull.season]
    if pull.endpoint == reference.PLAYERS:
        # The index covers every player whichever season it is asked for, so any copy will do.
        folders = seasons(paths, nba.STATS_SOURCE, reference.PLAYERS)
        return any(_saved(paths, reference.PLAYERS, season) for season in folders)
    return bool(_saved(paths, pull.endpoint, pull.season))


def survey(
    paths: Paths, rules: ReferenceSettings, current: str, now: datetime, only: Sequence[str] | None = None
) -> list[Ask]:
    """Every file of the backfill with where it stands. ``only`` keeps the seasons named."""
    rosters: dict[str, set[str]] = {}
    return [
        Ask(pull, Where.SAVED if _held(paths, pull, rosters) else Where.TO_FETCH)
        for pull in reference.past(rules, current, now, only)
    ]


def _newest(found: Iterable[Companion], by: str) -> list[Companion]:
    """The newest of the files that share a parameter, such as each team's newest roster."""
    last: dict[str, Companion] = {}
    for each in found:
        # They come oldest first, so the last one seen of each is the newest.
        last[str(each.params.get(by))] = each
    return list(last.values())


def details(paths: Paths, rules: ReferenceSettings, current: str, now: datetime) -> list[Ask]:
    """One ask for each player who played in a past season the backfill covers and is on no saved roster.

    Who played comes from the newest saved totals of each season, and who is on a roster from each
    team's newest roster of every season the archive has, the current one among them. The current
    season's totals are left out: its rosters still change, and it is counted once it is over.
    """
    played: set[str] = set()
    for season in reference.seasons_between(rules.history_from, reference.before(current)):
        for each in _saved(paths, reference.TOTALS, season)[-1:]:
            played |= reference.players_in(reference.TOTALS, read_content(paths, each))
    listed: set[str] = set()
    for season in seasons(paths, nba.STATS_SOURCE, reference.ROSTER):
        for each in _newest(_saved(paths, reference.ROSTER, season), "TeamID"):
            listed |= reference.players_in(reference.ROSTER, read_content(paths, each))
    have = {str(each.params.get("PlayerID")) for each in _saved(paths, reference.DETAILS, None)}
    return [
        Ask(
            reference.pull(reference.DETAILS, item=player, reason="backfill", due_at=now),
            Where.SAVED if player in have else Where.TO_FETCH,
        )
        for player in sorted(played - listed, key=lambda player: (len(player), player))
    ]


def _complete(files: Iterable[Ask]) -> bool:
    """Whether every roster and every season's totals is saved, so that the players without a roster
    can be counted."""
    needed = (reference.ROSTER, reference.TOTALS)
    return all(ask.where is Where.SAVED for ask in files if ask.pull.endpoint in needed)


@one_at_a_time("reference")
def run(
    paths: Paths,
    rules: ReferenceSettings,
    fetcher: Fetcher,
    clock: Clock,
    current: str,
    *,
    only: Sequence[str] | None = None,
    dry_run: bool = False,
    on_survey: Callable[[Report], None] | None = None,
    on_details: Callable[[Report], None] | None = None,
    on_end: Callable[[PlannedPull, Outcome], None] | None = None,
    on_retry: Callable[[Retry], None] | None = None,
) -> Report:
    """Fetch the reference files the archive doesn't hold, and return what happened.

    ``current`` is the season that is under way or about to start, and ``only`` keeps the files of the
    seasons named. With ``dry_run`` nothing is fetched. ``on_survey`` hears what there is to do before
    anything is fetched, ``on_details`` hears once the players without a roster have been counted
    during the run, and ``on_end`` hears of each request as it ends.
    """
    now = clock.now()
    report = Report(current=current, files=survey(paths, rules, current, now, only))
    counted = only is None and _complete(report.files)
    if counted:
        report.details = details(paths, rules, current, now)
    if on_survey is not None:
        on_survey(report)
    if dry_run:
        return report

    def fetch(asks: Iterable[Ask]) -> None:
        # One job for each ask, found again by the job the fetcher hands back.
        owner: dict[int, PlannedPull] = {}
        jobs: list[Job] = []
        for ask in asks:
            if ask.where is Where.TO_FETCH:
                job = reference.job_for_pull(ask.pull)
                owner[id(job)] = ask.pull
                jobs.append(job)

        def ended(outcome: Outcome) -> None:
            pull = owner[id(outcome.job)]
            report.ended.append((pull, outcome))
            if on_end is not None:
                on_end(pull, outcome)

        fetcher.run(jobs, ended, on_retry=on_retry)

    fetch(report.files)
    if only is None and not counted:
        # Counted now if this run brought in the last roster and the last season's totals.
        now = clock.now()
        if _complete(survey(paths, rules, current, now)):
            report.details = details(paths, rules, current, now)
            if on_details is not None:
                on_details(report)
    fetch(report.details or [])
    return report


def totals(asks: Iterable[Ask]) -> dict[str, Counter[Where]]:
    """How many files of each kind stand where, by the kind's endpoint."""
    found: dict[str, Counter[Where]] = {}
    for ask in asks:
        found.setdefault(ask.pull.endpoint, Counter())[ask.where] += 1
    return found
