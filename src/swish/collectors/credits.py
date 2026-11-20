"""The credit count: what a day's odds calls were planned to cost, what they were charged, and how
close each game's closing snapshot came to its start.

Everything here is read from the day's plan file, its attempts file and the saved game-line responses.
Nothing is fetched and nothing is written.
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

from swish.collectors import planner, plans
from swish.collectors.fetcher import Result
from swish.collectors.planner import Status
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import odds, schedule
from swish.collectors.sources.schedule import Game
from swish.common import DailySettings, Paths

# The kinds of odds call, by their endpoint, in the order a report lists them.
KINDS = {odds.GAME_LINES: "game odds", odds.PROPS: "player props", odds.BOUGHT_BACK: "odds buy-backs"}


@dataclass
class KindCount:
    """One kind of odds call on one day."""

    kind: str
    calls: int = 0
    # The most the calls can cost. A props call is charged only for the markets that come back.
    planned: int = 0
    charged: int = 0
    # The same, for the calls that are finished with: fetched, or past their time.
    planned_so_far: int = 0
    statuses: Counter[Status] = field(default_factory=Counter)


@dataclass(frozen=True)
class Closing:
    """One game's last snapshots before its start."""

    game: Game
    # When the game starts: the books' time if a saved response lists the game, else the NBA's.
    starts_at: datetime
    from_books: bool
    # When the last game-line snapshot before the start was saved, and the last props snapshot.
    lines_at: datetime | None
    props_at: datetime | None


@dataclass(frozen=True)
class DayCredits:
    """One day's odds calls, added up."""

    day: date
    kinds: tuple[KindCount, ...]
    closings: tuple[Closing, ...]

    @property
    def planned(self) -> int:
        return sum(each.planned for each in self.kinds)

    @property
    def charged(self) -> int:
        return sum(each.charged for each in self.kinds)


def cost_of(pulls: Sequence[PlannedPull]) -> dict[str, KindCount]:
    """How many calls of each kind a list of pulls holds, and the most they can cost."""
    counts: dict[str, KindCount] = {}
    for pull in pulls:
        if pull.source != odds.SOURCE:
            continue
        kind = KINDS.get(pull.endpoint, pull.endpoint)
        count = counts.setdefault(kind, KindCount(kind))
        count.calls += 1
        count.planned += odds.cost(pull)
    return counts


def day_credits(paths: Paths, day: date, rules: DailySettings, now: datetime) -> DayCredits | None:
    """Add up a day's odds calls. None if the day has no plan."""
    plan = plans.read_plan(paths, day)
    if plan is None:
        return None
    attempts = plans.read_attempts(paths, day)
    where = planner.standings(paths, plan, rules, now)
    pulls = [pull for pull in plan.pulls if pull.source == odds.SOURCE]
    counts = cost_of(pulls)
    saved: dict[tuple[str, str | None], list[datetime]] = {}
    for pull in pulls:
        count = counts[KINDS.get(pull.endpoint, pull.endpoint)]
        count.statuses[where[pull.key].status] += 1
        count.charged += where[pull.key].credits or 0
        if where[pull.key].status.final:
            count.planned_so_far += odds.cost(pull)
        for attempt in attempts.get(pull.pull_id, []):
            if attempt.result == Result.SAVED:
                saved.setdefault((pull.endpoint, pull.game_id), []).append(attempt.at)

    schedules = schedule.load_all(paths)
    playing = [
        game for each in schedules for game in each.games if game.day == day and game.tip_at is not None
    ]
    listed = odds.listings(paths, schedule.season_of(day, schedules), day, playing) if pulls else {}
    closings = []
    for game in sorted(playing, key=lambda game: (game.tip_at, game.game_id)):
        assert game.tip_at is not None
        books = listed.get(game.game_id)
        starts_at = books.starts_at if books is not None else game.tip_at
        lines = [at for at in saved.get((odds.GAME_LINES, None), []) if at < starts_at]
        props = [at for at in saved.get((odds.PROPS, game.game_id), []) if at < starts_at]
        closings.append(
            Closing(game, starts_at, books is not None, max(lines, default=None), max(props, default=None))
        )
    order = [*KINDS.values(), *sorted(set(counts) - set(KINDS.values()))]
    kinds = tuple(counts[kind] for kind in order if kind in counts)
    return DayCredits(day=day, kinds=kinds, closings=tuple(closings) if pulls else ())
