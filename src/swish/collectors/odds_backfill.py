"""The odds backfill: past seasons' game lines and player props, bought from The Odds API's historical
endpoints, where a call costs ten times a live one.

A past game day is planned by the same code as a live one, so a backtest sees the market history a
live run would have seen: game lines every 15 minutes from the morning to the last tip, 15 minutes
before each tip, and one minute before the start the books gave each game, which is the closing line.
Props are bought one game at a time, at the snapshots a step names.

- **Steps.** The purchase is a list of steps in config/collectors.toml, bought in order: the game lines
  first, then the prop groups, the most useful first. A step is bought for every season before the next
  one starts, so the purchase can stop after any step.
- **The archive is the record.** A call is done when the archive holds its answer, so the backfill keeps
  no plan files. It can be stopped at any moment and run again: nothing is bought twice.
- **Charged once.** An answer that fails its check is kept under ``_rejected``. If it was charged, it
  is not asked for again. An ask The Odds API says it has nothing for is written to a small log beside
  the host state files, and is not asked for again either.
- **The books' start times.** A day's closing snapshots and its prop calls need what the day's game-line
  snapshots say of each game: when the books had it start, and its ID at The Odds API. The last
  snapshot before the game started decides, so a start the books moved during the day is the one the
  closing snapshot is planned around. So a day's game lines are bought in two rounds, and its props
  only once its game lines are in. A game the books never listed has no line to close and no props to
  ask for.
- **Days the live collectors had.** What a live pull saved counts like a past snapshot of the same
  time, so on such a day only what is missing is bought: a step the live collectors didn't have yet, or
  the snapshots from before the day's first live one. A day that isn't over, or whose missed snapshots
  the daily run may still be buying back, is left alone.
- **Credits.** Every answer says how many credits remain. The backfill stops before a step the
  remainder doesn't cover, before a day or a round of it that would leave fewer than ``keep_credits``,
  and at any answer after which the next call could. Before the first call of a copy nobody knows what
  remains, so the checks begin with its answer.
- **Failures.** A call that gets no usable answer, such as one refused for coming too fast, is tried
  again after the host's waits, and the next call waits a few seconds. The run ends at the first call
  that fails every try, and after three answers in a row that fail their check.

Nothing here prints. ``swish collect backfill odds`` does that.
"""

import json
import os
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum

from swish.archive import Companion, saved_on
from swish.collectors import planner, plans
from swish.collectors.fetcher import Fetcher, Job, Outcome, Result, Retry
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import odds
from swish.collectors.sources.odds import Catalog, Credits, Listed
from swish.collectors.sources.schedule import Game, Schedule
from swish.common import BackfillStepSettings, Clock, DailySettings, OddsSettings, Paths, PropsSettings

# On a day the live collectors had, a snapshot from this long before a tip, or later, is near enough to
# know what the books said of the game. It reaches the pre-tip snapshot of the days when that was taken
# 30 minutes before the tip.
_NEAR_A_TIP = timedelta(minutes=30)
# With every game taken to be listed by the books, a day can be priced before any of it is bought.
_FAR_AHEAD = datetime.max.replace(tzinfo=UTC)
# A day's game lines take two rounds: the snapshots around each start are known after the first.
_MOST_ROUNDS = 4
# The run ends after this many answers in a row that fail their check, since most of them are charged.
_MOST_TURNED_DOWN = 3
# After a call that got no usable answer, such as one refused for coming too fast, the next call waits
# this long. The failed call itself is tried again after the host's own waits.
_AFTER_A_FAILURE_SECONDS = 5.0
_NO_PROPS = PropsSettings(afternoon=[], pre_tip=[], closing=[])

# What makes an ask itself: its endpoint, its game, its time and its markets.
_Key = tuple[str, str | None, datetime | None, str]


class Where(StrEnum):
    """Where one ask stands."""

    TO_BUY = "to buy"
    SAVED = "saved"
    # The answer failed its check and was charged, so it is not asked for again.
    TURNED_DOWN = "turned down"
    # The Odds API said it has nothing for it.
    NOT_THERE = "not there"


@dataclass(frozen=True)
class Step:
    """One step of the purchase, with its place in the order."""

    number: int
    rule: BackfillStepSettings

    @property
    def name(self) -> str:
        return self.rule.name


@dataclass(frozen=True)
class Ask:
    """One call to a historical endpoint, and where it stands."""

    pull: PlannedPull
    where: Where
    # The game's ID at The Odds API, for a props call. None while a day is only being priced.
    event_id: str | None = None
    # What its answer was charged, once it has one.
    charged: int | None = None

    @property
    def cost(self) -> int:
        """The most it can cost. A props call is charged only for the markets that come back."""
        return odds.cost(self.pull)


@dataclass(frozen=True)
class DayWork:
    """One step's asks for one game day."""

    step: Step
    season: str
    day: date
    asks: tuple[Ask, ...] = ()
    # Games the day's game-line snapshots never list, whose props can't be asked for.
    unlisted: int = 0
    # The step buys props and the day's game lines aren't all in, so the games' IDs aren't known. When
    # the day is only being priced it has its asks all the same, and none can be made yet.
    needs_lines: bool = False

    @property
    def to_buy(self) -> list[Ask]:
        return [ask for ask in self.asks if ask.where is Where.TO_BUY]

    @property
    def cost_to_buy(self) -> int:
        return sum(ask.cost for ask in self.to_buy)


@dataclass
class DayBought:
    """What buying one step of one day came to."""

    work: DayWork
    results: Counter[str] = field(default_factory=Counter)
    charged: int = 0
    # The most the calls that were made could have cost.
    planned: int = 0
    problem: str | None = None


class Ended(StrEnum):
    """Why a run ended before everything was bought."""

    FAILED = "failed"
    TURNED_DOWN = "turned_down"
    STEP_NOT_COVERED = "step_not_covered"
    DAY_NOT_COVERED = "day_not_covered"


@dataclass
class Report:
    """What one run of the backfill found and did."""

    # Every step's asks for every day, as they stood before the run, with each day priced in full.
    survey: list[DayWork]
    # Days left out because they aren't over, or because the daily run may still buy back what they miss.
    left_to_live: list[date] = field(default_factory=list)
    bought: list[DayBought] = field(default_factory=list)
    # Steps not bought because fewer credits remain than they ask for.
    held_back: list[Step] = field(default_factory=list)
    # Days whose props weren't bought because their game lines aren't all in.
    waiting: list[DayWork] = field(default_factory=list)
    ended: Ended | None = None
    # The step, and for a day that isn't covered the day, at which the run ended early.
    ended_at: DayWork | None = None
    # It ended with some of that day, or of that step, already bought.
    partway: bool = False
    problem: str | None = None
    credits: Credits | None = None

    @property
    def charged(self) -> int:
        return sum(each.charged for each in self.bought)


class _StopBuyingError(Exception):
    """Raised from inside a day to end the run: a call failed, answers keep failing their check, or too
    few credits are left for the rest of the day."""

    def __init__(self, why: Ended, problem: str) -> None:
        super().__init__(problem)
        self.why = why
        self.problem = problem
        # What the day had come to when the run ended.
        self.bought: DayBought | None = None


def _key(endpoint: str, game_id: str | None, slot_at: datetime | None, markets: object) -> _Key:
    # The same markets make the same ask in whatever order they are written, so a row moved in the seed
    # file doesn't buy everything again.
    named = ",".join(sorted(str(markets).split(",")))
    return (endpoint, game_id, slot_at.astimezone(UTC) if slot_at is not None else None, named)


def _key_of(pull: PlannedPull) -> _Key:
    return _key(pull.endpoint, pull.game_id, pull.slot_at, pull.params.get("markets", ""))


class Shelf:
    """What the archive and the log hold for each day, read once and kept until the day is bought from."""

    def __init__(self, paths: Paths) -> None:
        self._paths = paths
        self._held: dict[tuple[str, date], dict[_Key, tuple[Where, int | None]]] = {}
        self._listed: dict[tuple[str, date], dict[str, Listed]] = {}
        self._settled: dict[tuple[str, date], bool] = {}
        # When each game-line snapshot of a day the live collectors had was for. Empty for other days.
        self._beside_live: dict[tuple[str, date], list[datetime]] = {}
        self._not_there = _read_log(paths)

    def where(self, season: str, day: date, pull: PlannedPull) -> tuple[Where, int | None]:
        """Where an ask stands, and what its answer was charged if it has one."""
        key = _key_of(pull)
        if key in self._not_there:
            return Where.NOT_THERE, None
        return self._day(season, day).get(key, (Where.TO_BUY, None))

    def listed(self, season: str, day: date, games: Sequence[Game]) -> dict[str, Listed]:
        """What the day's saved game-line snapshots say of each game."""
        if (season, day) not in self._listed:
            self._listed[season, day] = odds.past_listings(self._paths, season, day, games)
        return self._listed[season, day]

    def settled(
        self, season: str, day: date, tips: Iterable[datetime], grid: Callable[[], Iterable[PlannedPull]]
    ) -> bool:
        """Whether what the day's snapshots list is final, so its closing lines and props can be planned.

        It is once every game-line snapshot that doesn't depend on a start time is in. ``grid`` gives
        those snapshots when asked. A day the live collectors had may lack some of them for good, and the
        times they are taken at have changed since. There it is enough that one is in from shortly
        before each of the ``tips``.
        """
        if (season, day) not in self._settled:
            self._day(season, day)
            beside = self._beside_live[season, day]
            self._settled[season, day] = bool(
                beside and all(any(tip - _NEAR_A_TIP <= at <= tip for at in beside) for tip in tips)
            ) or all(self.where(season, day, pull)[0] is not Where.TO_BUY for pull in grid())
        return self._settled[season, day]

    def forget(self, season: str, day: date, lines: bool = True) -> None:
        """Read the day afresh next time, because something was just saved for it. What the day's
        snapshots list, and whether they are all in, change only when game lines were saved."""
        self._held.pop((season, day), None)
        if lines:
            self._listed.pop((season, day), None)
            self._settled.pop((season, day), None)

    def note_not_there(self, pull: PlannedPull, at: datetime, detail: str) -> None:
        """Write down that The Odds API has nothing for an ask, so no later run asks again."""
        self._not_there.add(_key_of(pull))
        line = {
            "endpoint": pull.endpoint,
            "game_id": pull.game_id,
            "slot_at": pull.slot_at.astimezone(UTC).isoformat() if pull.slot_at is not None else None,
            "markets": str(pull.params.get("markets", "")),
            "game_date": pull.game_date.isoformat() if pull.game_date is not None else None,
            "at": at.astimezone(UTC).isoformat(),
            "detail": detail,
        }
        file = self._paths.writable(self._paths.odds_backfill_log)
        handle = os.open(file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(handle, (json.dumps(line) + "\n").encode("utf-8"))
        finally:
            os.close(handle)

    def _day(self, season: str, day: date) -> dict[_Key, tuple[Where, int | None]]:
        if (season, day) not in self._held:
            held: dict[_Key, tuple[Where, int | None]] = {}
            lines: list[datetime] = []
            had_live = False
            for endpoint in sorted(odds.PAST):
                # A good copy counts before a turned-down one, whichever came first.
                for where, rejected in ((Where.TURNED_DOWN, True), (Where.SAVED, False)):
                    for companion in saved_on(self._paths, odds.SOURCE, endpoint, season, day, rejected):
                        charged = odds.charged(companion.headers)
                        # An answer that was turned down and cost nothing, such as an error page that
                        # isn't The Odds API's own, settles nothing. The ask is made again.
                        if where is Where.SAVED or charged:
                            held[_companion_key(companion, endpoint)] = (where, charged)
                            if endpoint == odds.BOUGHT_BACK and companion.slot_at is not None:
                                lines.append(companion.slot_at)
                # A live pull had the same prices at the same time. What it was charged says nothing of
                # what a past snapshot costs, and one that was turned down can still be bought.
                for companion in saved_on(self._paths, odds.SOURCE, odds.LIVE_OF[endpoint], season, day):
                    held[_companion_key(companion, endpoint)] = (Where.SAVED, None)
                    if endpoint == odds.BOUGHT_BACK and companion.slot_at is not None:
                        lines.append(companion.slot_at)
                        had_live = True
            self._held[season, day] = held
            self._beside_live[season, day] = lines if had_live else []
        return self._held[season, day]


def _companion_key(companion: Companion, endpoint: str) -> _Key:
    """The ask for a past snapshot, at ``endpoint``, that a saved answer settles."""
    return _key(endpoint, companion.game_id, companion.slot_at, companion.params.get("markets", ""))


def _read_log(paths: Paths) -> set[_Key]:
    found: set[_Key] = set()
    try:
        lines = paths.odds_backfill_log.read_text().splitlines()
    except FileNotFoundError:
        return found
    for line in lines:
        try:
            raw = json.loads(line)
            slot_at = datetime.fromisoformat(raw["slot_at"]) if raw["slot_at"] else None
            found.add(_key(str(raw["endpoint"]), raw["game_id"], slot_at, raw["markets"]))
        except (ValueError, KeyError, TypeError):
            # A line cut short by a crash. The ask it recorded is simply asked once more.
            continue
    return found


def steps_of(rules: OddsSettings) -> list[Step]:
    return [Step(number, rule) for number, rule in enumerate(rules.backfill.steps, start=1)]


def game_days(
    schedule: Schedule, first: date | None = None, last: date | None = None
) -> dict[date, list[Game]]:
    """A season's game days within a range of dates, oldest first, each with its games that have a tip
    time."""
    days: dict[date, list[Game]] = {}
    for game in schedule.games:
        if game.tip_at is None or (first is not None and game.day < first):
            continue
        if last is not None and game.day > last:
            continue
        days.setdefault(game.day, []).append(game)
    return dict(sorted(days.items()))


def left_to_live(paths: Paths, day: date, daily: DailySettings, rules: OddsSettings, now: datetime) -> bool:
    """Whether a day is still the live collectors': it isn't over yet, or its own plan holds odds pulls
    and the daily run may yet buy back the ones it missed."""
    if now < planner.day_start(day + timedelta(days=1), daily):
        return True
    if now >= planner.day_start(day + timedelta(days=1 + rules.buy_back_days), daily):
        return False
    plan = plans.read_plan(paths, day)
    return plan is not None and any(pull.source == odds.SOURCE for pull in plan.pulls)


def plan_day(
    shelf: Shelf,
    step: Step,
    season: str,
    day: date,
    games: Sequence[Game],
    rules: OddsSettings,
    books: Catalog,
    *,
    price: bool = False,
) -> DayWork:
    """One step's asks for one game day, each with where it stands.

    To buy, a day is planned around what its saved game-line snapshots say of each game. With ``price``,
    a day whose game lines aren't all in yet is planned as if the books listed every game at the NBA's
    time, so that the whole day can be priced before any of it is bought.
    """
    playing = [game for game in games if game.tip_at is not None]
    # The backfill buys one closing snapshot for each start, without the live one five minutes before.
    plain = rules.model_copy(update={"also_before_start_minutes": [], "props": _NO_PROPS})

    def grid() -> list[PlannedPull]:
        return [odds.past(pull) for pull in odds.planned(day, playing, plain, books, season, {})]

    tips = [game.tip_at for game in playing if game.tip_at is not None]
    settled = shelf.settled(season, day, tips, grid)
    listed = shelf.listed(season, day, playing)
    if step.rule.lines and not settled and not price:
        # Until the grid is in, the last snapshot before each start isn't known, so a start read from
        # part of the day could be one the books later moved. Only the grid is bought.
        listed = {}
    assumed = price and not settled
    if not step.rule.lines and not settled and not price:
        return DayWork(step, season, day, needs_lines=True)

    wanted = plain if step.rule.lines else plain.model_copy(update={"props": step.rule.props})
    pulls = odds.planned(day, playing, wanted, books, season, listed, _FAR_AHEAD if assumed else None)
    asks: list[Ask] = []
    for pull in pulls:
        is_lines = pull.endpoint == odds.GAME_LINES
        if is_lines != step.rule.lines:
            continue
        event = listed.get(pull.game_id or "")
        if not is_lines and event is None and not assumed:
            # The books never listed the game, so it has no ID to ask with.
            continue
        bought = odds.past(pull)
        where, charged = shelf.where(season, day, bought)
        asks.append(Ask(bought, where, event.event_id if event is not None else None, charged))
    unlisted = sum(1 for game in playing if game.game_id not in listed) if settled else 0
    asks.sort(key=lambda ask: (ask.pull.slot_at, ask.pull.game_id or ""))
    return DayWork(
        step,
        season,
        day,
        tuple(asks),
        unlisted=unlisted,
        needs_lines=not step.rule.lines and not settled,
    )


def _covers(left: Credits | None, cost: int, keep: int) -> bool:
    """Whether the credits that remain cover ``cost`` and leave ``keep``. True when nobody knows yet."""
    return left is None or left.remaining - cost >= keep


def _job_of(ask: Ask) -> Job:
    return odds.job_for_pull(ask.pull, ask.event_id)


def _buy_day(
    paths: Paths,
    shelf: Shelf,
    fetcher: Fetcher,
    clock: Clock,
    work: DayWork,
    games: Sequence[Game],
    rules: OddsSettings,
    books: Catalog,
    turned_down: list[int],
    on_retry: Callable[[Retry], None] | None = None,
) -> DayBought:
    """Buy one step of one day, in as many rounds as it takes. Raises _StopBuyingError to end the run."""
    bought = DayBought(work)
    keep = rules.backfill.keep_credits

    def stop(why: Ended, problem: str) -> _StopBuyingError:
        stopping = _StopBuyingError(why, problem)
        bought.problem = problem
        stopping.bought = bought
        return stopping

    for _ in range(_MOST_ROUNDS):
        asks = work.to_buy
        if not asks:
            break
        if not _covers(odds.read_credits(paths), work.cost_to_buy, keep):
            # The second round buys the closing lines, which the day's first count of it didn't have.
            raise stop(Ended.DAY_NOT_COVERED, "too few credits remain for the rest of the day")
        owner: dict[int, Ask] = {}
        jobs: list[Job] = []
        for ask in asks:
            job = _job_of(ask)
            owner[id(job)] = ask
            jobs.append(job)

        def ended(outcome: Outcome, owner: dict[int, Ask] = owner) -> None:
            ask = owner.pop(id(outcome.job))
            at = clock.now()
            left = odds.note_credits(paths, outcome.headers, at)
            bought.charged += odds.charged(outcome.headers) or 0
            if outcome.tries:
                bought.planned += ask.cost
            if outcome.done:
                bought.results[Where.SAVED] += 1
                turned_down[0] = 0
            elif outcome.result is Result.REJECTED:
                bought.results[Where.TURNED_DOWN] += 1
                turned_down[0] += 1
                if turned_down[0] >= _MOST_TURNED_DOWN:
                    raise stop(Ended.TURNED_DOWN, outcome.detail)
            elif outcome.absent:
                bought.results[Where.NOT_THERE] += 1
                shelf.note_not_there(ask.pull, at, outcome.detail)
            else:
                raise stop(Ended.FAILED, outcome.detail)
            # The credits are checked at every answer too. The live collectors spend them meanwhile, and
            # the first answer of a copy is the first to say how many there are.
            if owner and not _covers(left, max(each.cost for each in owner.values()), keep):
                raise stop(Ended.DAY_NOT_COVERED, "too few credits remain for the next call")

        def put_aside(retry: Retry) -> None:
            if on_retry is not None:
                on_retry(retry)
            clock.sleep(_AFTER_A_FAILURE_SECONDS)

        try:
            fetcher.run(jobs, ended, on_retry=put_aside)
        finally:
            shelf.forget(work.season, work.day, lines=work.step.rule.lines)
        work = plan_day(shelf, work.step, work.season, work.day, games, rules, books)
    bought.work = work
    return bought


def survey(
    paths: Paths,
    shelf: Shelf,
    steps: Sequence[Step],
    schedules: Sequence[Schedule],
    rules: OddsSettings,
    daily: DailySettings,
    books: Catalog,
    now: datetime,
    first: date | None = None,
    last: date | None = None,
) -> tuple[list[DayWork], list[date]]:
    """Every step's asks for every game day of the seasons, priced in full, in the order they are
    bought. Also the days left to the live collectors."""
    found: list[DayWork] = []
    skipped: list[date] = []
    days = [
        (each.season, day, games) for each in schedules for day, games in game_days(each, first, last).items()
    ]
    mine = []
    for season, day, games in days:
        if left_to_live(paths, day, daily, rules, now):
            skipped.append(day)
        else:
            mine.append((season, day, games))
    for step in steps:
        for season, day, games in mine:
            found.append(plan_day(shelf, step, season, day, games, rules, books, price=True))
    return found, skipped


def run(
    paths: Paths,
    rules: OddsSettings,
    daily: DailySettings,
    fetcher: Fetcher,
    clock: Clock,
    schedules: Sequence[Schedule],
    *,
    steps: Sequence[Step] | None = None,
    first: date | None = None,
    last: date | None = None,
    dry_run: bool = False,
    on_survey: Callable[[Report], None] | None = None,
    on_step: Callable[[Step, Sequence[DayWork]], None] | None = None,
    on_day: Callable[[DayBought], None] | None = None,
    on_retry: Callable[[Retry], None] | None = None,
) -> Report:
    """Buy what the steps ask for and the archive doesn't hold, and return what happened.

    ``schedules`` are the seasons to buy, in order. With ``dry_run`` nothing is fetched or written.
    ``on_survey`` hears what there is to do before anything is bought, ``on_step`` each step as it
    starts with its days, ``on_day`` each day as it ends, and ``on_retry`` each call put aside to be
    tried again.
    """
    books = odds.catalog(paths)
    chosen = list(steps) if steps is not None else steps_of(rules)
    for step in chosen:
        odds.check_groups(rules.model_copy(update={"props": step.rule.props}), books)
    shelf = Shelf(paths)
    now = clock.now()
    found, skipped = survey(paths, shelf, chosen, schedules, rules, daily, books, now, first, last)
    report = Report(survey=found, left_to_live=skipped, credits=odds.read_credits(paths))
    if on_survey is not None:
        on_survey(report)
    if dry_run:
        return report

    games_on = {
        (each.season, day): games for each in schedules for day, games in game_days(each, first, last).items()
    }
    keep = rules.backfill.keep_credits
    turned_down = [0]
    for step in chosen:
        # Each step is priced again from what is in by now: the steps before it have bought game lines,
        # which say what the books listed and when each game started.
        days = [
            plan_day(shelf, step, season, day, games, rules, books, price=True)
            for season, day, games in (
                (work.season, work.day, games_on[work.season, work.day])
                for work in found
                if work.step.number == step.number
            )
        ]
        days = [work for work in days if work.to_buy]
        if not days:
            continue
        left = odds.read_credits(paths)
        if step.rule.needs_credits and (left is None or left.remaining < step.rule.needs_credits):
            report.held_back.append(step)
            continue
        # A day whose game lines aren't in buys no props in this step, so it costs the step nothing.
        costs = [0 if work.needs_lines else work.cost_to_buy for work in days]
        if not _covers(left, sum(costs), keep):
            report.ended, report.ended_at = Ended.STEP_NOT_COVERED, days[0]
            break
        step_is_covered = left is not None
        if on_step is not None:
            on_step(step, days)
        for at, priced in enumerate(days):
            games = games_on[priced.season, priced.day]
            work = plan_day(shelf, step, priced.season, priced.day, games, rules, books)
            if work.needs_lines:
                report.waiting.append(work)
                if on_day is not None:
                    on_day(DayBought(work))
                continue
            left = odds.read_credits(paths)
            if left is not None and not step_is_covered:
                # Nobody knew what remained when the step began. Now the step can be held against it.
                step_is_covered = True
                if not _covers(left, sum(costs[at:]), keep):
                    report.ended, report.ended_at, report.partway = Ended.STEP_NOT_COVERED, work, True
                    break
            # The day's closing lines are only planned once its other game lines are in, so the day is
            # held against its full price.
            if not _covers(left, max(costs[at], work.cost_to_buy), keep):
                report.ended, report.ended_at = Ended.DAY_NOT_COVERED, work
                break
            try:
                bought = _buy_day(
                    paths, shelf, fetcher, clock, work, games, rules, books, turned_down, on_retry
                )
            except _StopBuyingError as stop:
                report.ended, report.ended_at, report.problem = stop.why, work, stop.problem
                if stop.bought is not None:
                    report.bought.append(stop.bought)
                    report.partway = bool(stop.bought.results)
                break
            report.bought.append(bought)
            if on_day is not None:
                on_day(bought)
        if report.ended is not None:
            break
    report.credits = odds.read_credits(paths)
    return report


def totals(works: Iterable[DayWork]) -> tuple[Counter[str], int, int, int]:
    """Of some days' asks: how many stand where, the most the ones to buy can cost, and for the ones
    already answered the most they could have cost and what they were charged."""
    where: Counter[str] = Counter()
    to_buy = planned = charged = 0
    for work in works:
        for ask in work.asks:
            where[ask.where] += 1
            if ask.where is Where.TO_BUY:
                to_buy += ask.cost
            elif ask.charged is not None:
                planned += ask.cost
                charged += ask.charged
    return where, to_buy, planned, charged
