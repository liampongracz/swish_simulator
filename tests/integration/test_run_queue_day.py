"""Scheduler step J7: a game day replayed minute by minute through the real react and run lanes.

Cron's part is played by a loop that starts the react lane and then the run lane once a minute,
through each stretch of the day in which something happens, from before the morning cutoff to the
last tip. The lanes, the queue, request_runs, the projection job and the pricer are the real ones.
The feature builder and the simulator are stood in for, so the day takes seconds: the stand-in
builder reads the game's injury listings, lineups, referees and tip time from the database as known
at the cutoff, so a game is changed exactly when one of them is.

What it shows is the step's exit check: every scored run starts within five minutes of its cutoff,
a game that hasn't changed is skipped, five changes in a minute make one run, a scored run the
laptop slept through is missed with a news run in its place, and new odds price the stored run in
under a second and never cause a run.
"""

import time
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from swish.common import Runtime, runs
from swish.db import visit
from swish.pricer import cli as pricer_cli
from swish.pricer.model import Model
from swish.scheduler import cli as scheduler_cli
from swish.scheduler import lanes, projection_runs, queue, run_log, watch
from swish.scheduler.alerts import Book
from tests.features.helpers import add_injury_row, add_lineup_row, add_referee
from tests.helpers import FakeClock
from tests.pricer.helpers import write_snapshot
from tests.pricer.test_price import game_lines
from tests.scheduler.helpers import jobs_of, minute, runtime_with
from tests.scheduler.run_helpers import DAY, EARLY, EARLY_TEAMS, LATE, LATE_TEAMS, StandIns, at, game_day

MINUTE = timedelta(minutes=1)
KNICKS, CELTICS = EARLY_TEAMS
LAKERS, NUGGETS = LATE_TEAMS
TIPS = {EARLY: at(19, 30), LATE: at(22, 30)}

# The react lane as the jobs file has it for this step: the pricer, then the requests. The parsers'
# part is played by the test, which writes their rows.
JOBS = jobs_of(
    {
        "price_odds": minute("react", "pricer", "update"),
        "request_runs": minute("react", "request-runs"),
        "projection_runs": minute("run", "run-projections"),
    }
)


@pytest.fixture
def day(home: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Runtime, FakeClock, StandIns]:
    """The game day at 9:50 AM Eastern, with one clock for the lanes, the jobs and the stand-ins."""
    game_day(home)
    runtime = runtime_with(home, JOBS)
    clock = FakeClock(at(9, 50))
    pieces = StandIns(clock, seconds=5.0)
    work = projection_runs.run_projections

    def with_stand_ins(runtime: Runtime, clock: FakeClock) -> projection_runs.Worked:
        return work(runtime, clock, build=pieces.build, rates=pieces.rates, simulator=pieces.simulate)

    monkeypatch.setattr(scheduler_cli, "new_clock", lambda: clock)
    monkeypatch.setattr(pricer_cli, "_now", lambda: clock.now())
    monkeypatch.setattr(projection_runs, "run_projections", with_stand_ins)
    return runtime, clock, pieces


def replay(
    runtime: Runtime,
    clock: FakeClock,
    start: datetime,
    end: datetime,
    events: dict[datetime, Callable[[], None]] | None = None,
) -> dict[datetime, float]:
    """Start the react lane and then the run lane once a minute from ``start`` to ``end``. An event
    happens just before its minute's start. Returns how long each react start really took."""
    took: dict[datetime, float] = {}
    moment = start
    while moment <= end:
        clock.time = moment
        if events and moment in events:
            events[moment]()
        began = time.perf_counter()
        assert lanes.run_lane(runtime, clock, "react").state == "worked"
        took[moment] = time.perf_counter() - began
        assert lanes.run_lane(runtime, clock, "run").state == "worked"
        moment += MINUTE
    return took


def requests_of(runtime: Runtime) -> list[tuple[str, str, str | None, str]]:
    """Every request: its game, kind, reason and status, in the order they were made."""
    with visit(runtime.paths) as db:
        found = db.execute(
            "SELECT game_id, kind, reason, status FROM ops.run_requests ORDER BY request_id"
        ).fetchall()
    return [(str(game), str(kind), reason, str(status)) for game, kind, reason, status in found]


def runs_of(runtime: Runtime) -> list[tuple[str, str | None, datetime, datetime]]:
    """Every run: its game, its label, its cutoff and when it ran, in the order they ran."""
    with visit(runtime.paths) as db:
        return db.execute(
            "SELECT game_id, cutoff_label, cutoff_at, run_at FROM output.projection_runs"
            " ORDER BY run_at, run_id"
        ).fetchall()


def test_a_game_day_through_the_react_and_run_lanes(day: tuple[Runtime, FakeClock, StandIns]) -> None:
    runtime, clock, pieces = day
    paths = runtime.paths
    lines = game_lines(Model(pieces.simulations))

    def odds(snapshot_id: int, game_id: str, slot: datetime, label: str) -> Callable[[], None]:
        def write() -> None:
            prices = [replace(one, snapshot_id=snapshot_id) for one in lines]
            with visit(paths) as db:
                write_snapshot(
                    db, snapshot_id, prices, slot, label=label, game_id=game_id, taken_after=-MINUTE
                )

        return write

    def report(printed: datetime, status: str, category: str = "injury") -> Callable[[], None]:
        return lambda: add_injury_row(
            paths, printed, EARLY, KNICKS, "Brunson, Jalen", status, reason_category=category
        )

    def five_lineup_changes() -> None:
        # The lineups file changes five times in one minute, and the react lane looks after each.
        for step in range(5):
            clock.time = at(13, 30, 5 * step)
            add_lineup_row(paths, clock.now(), LATE, LAKERS, 2000 + step)
            lanes.run_lane(runtime, clock, "react")
        clock.time = at(13, 30, 30)

    def referees() -> None:
        add_referee(paths, at(14), EARLY, 3001)
        add_referee(paths, at(14), LATE, 3002)

    report(at(9, 30), "questionable")()
    events: dict[datetime, Callable[[], None]] = {
        # New odds, a quarter of an hour after each cutoff, as the pricer waits for.
        at(10, 16): odds(1, EARLY, at(10, 15), "morning"),
        # The same report printed again, with nothing changed.
        at(11, 16): report(at(11, 15), "questionable"),
        # His status changes.
        at(13, 1): report(at(13), "out"),
        at(13, 30): five_lineup_changes,
        at(14, 1): referees,
        # A report that differs only in what the model doesn't read: the reason's category.
        at(15, 1): report(at(15), "out", category="rest"),
        at(17, 16): odds(2, EARLY, at(17, 15), "afternoon"),
        # A lineup posted after the tip is no news.
        at(19, 31): lambda: add_lineup_row(paths, at(19, 31), EARLY, KNICKS, 2100),
    }

    # The stretches of the day in which something happens. The hours between are left out, as if
    # the laptop slept through them, to keep the test short: nothing is due in them.
    stretches = (
        (at(9, 51), at(10, 20)),
        (at(11, 14), at(11, 18)),
        (at(12, 59), at(13, 3)),
        (at(13, 29), at(13, 33)),
        (at(13, 59), at(14, 3)),
        (at(14, 59), at(15, 3)),
        (at(16, 58), at(17, 20)),
        (at(19, 13), at(19, 33)),
        (at(22, 13), at(22, 17)),
    )
    took: dict[datetime, float] = {}
    for start, end in stretches:
        took |= replay(runtime, clock, start, end, events)
    assert set(events) <= set(took)

    # Every game has its three scored runs, each at the backtests' cutoff and started within five
    # minutes of it.
    made = runs_of(runtime)
    scored = {(game, label): (cutoff, run_at) for game, label, cutoff, run_at in made if label}
    assert sorted(scored) == sorted((game, label) for game in (EARLY, LATE) for label in runs.RUNS)
    for (game, label), (cutoff, run_at) in scored.items():
        assert cutoff == runs.cutoff_of(label, DAY, TIPS[game]), (game, label)
        assert timedelta(0) <= run_at - cutoff <= timedelta(minutes=5), (game, label)

    # The news: one run for his changed status, one for the five lineup changes, one a game for the
    # referees, and none for the report that changed nothing the model reads.
    news = [(game, reason, status) for game, kind, reason, status in requests_of(runtime) if kind == "news"]
    assert news == [
        (EARLY, "injury_report", "done"),
        *[(LATE, "lineups", "replaced")] * 4,
        (LATE, "lineups", "done"),
        (EARLY, "referees", "done"),
        (LATE, "referees", "done"),
        (EARLY, "injury_report", "skipped"),
    ]
    assert Counter(status for _, _, _, status in requests_of(runtime)) == {
        "done": 10,
        "replaced": 4,
        "skipped": 1,
    }
    assert len(made) == 10 and len(pieces.simulated) == 10
    # The skipped request built the game's features, found them unchanged and simulated nothing.
    with visit(paths) as db:
        skipped = db.execute("SELECT message FROM ops.run_requests WHERE status = 'skipped'").fetchall()
    assert len(skipped) == 1
    message = str(skipped[0][0])
    assert message.startswith("Nothing the game depends on has changed since run")
    assert len(pieces.built) == 11
    # A news run's cutoff is the minute it was taken, and it ran in that minute.
    for news_game, _, taken_at, ran_at in (run for run in made if run[1] is None):
        assert timedelta(0) <= ran_at - taken_at < MINUTE, news_game

    # New odds caused no run. The stored run was priced against them in under a second.
    with visit(paths) as db:
        priced = db.execute(
            """
            SELECT runs.cutoff_label, edges.snapshot_id, count(*) > 0
            FROM output.market_edges AS edges
            JOIN output.projection_runs AS runs USING (run_id)
            GROUP BY ALL ORDER BY ALL
            """
        ).fetchall()
    # Each scored run against the snapshot made for its pricing time, and the two news runs of the
    # early game against the newest snapshot there was at their cutoffs.
    assert priced == [("afternoon", 2, True), ("morning", 1, True), (None, 1, True)]
    assert took[at(10, 16)] < 1.0 and took[at(17, 16)] < 1.0
    pricer_runs = [run for run in run_log.read(paths) if run.job_name == "price_odds"]
    assert [(run.status, run.message) for run in pricer_runs] == [
        ("success", "1 snapshot read, 1 run priced"),
        ("success", "1 snapshot read, 1 run priced"),
    ]

    # Nothing went wrong, nothing waits, and the watch job has nothing to tell.
    summary = queue.read_summary(paths)
    assert summary is not None and summary["open"] == [] and summary["gone_wrong"] == []
    book = Book(watched_at=at(22, 35))
    assert watch.run_went_wrong(runtime, at(22, 36), book) == []
    assert watch.queue_waiting(runtime, at(22, 36), book) == []
    # The run lane wrote down only the minutes in which it had a request.
    worked = [run for run in run_log.read(paths) if run.job_name == "projection_runs"]
    assert len(worked) == 8 and all(run.status == "success" for run in worked)


def test_a_morning_run_slept_through_is_missed_and_a_news_run_shows_what_is_current(
    day: tuple[Runtime, FakeClock, StandIns],
) -> None:
    runtime, clock, _ = day
    replay(runtime, clock, at(9, 51), at(9, 58))
    # The laptop sleeps for 22 minutes, past the morning cutoff, and the lanes start again at 10:20.
    replay(runtime, clock, at(10, 20), at(10, 25))

    assert requests_of(runtime) == [
        (EARLY, "morning", None, "missed"),
        (LATE, "morning", None, "missed"),
        (EARLY, "news", "late", "done"),
        (LATE, "news", "late", "done"),
    ]
    # No run is labeled the morning's, so live scoring has no morning run of these games.
    assert [(game, label, cutoff) for game, label, cutoff, _ in runs_of(runtime)] == [
        (EARLY, None, at(10, 20)),
        (LATE, None, at(10, 20, 5)),
    ]
    found = watch.run_went_wrong(runtime, at(10, 26), Book(watched_at=at(10, 25)))
    assert [(one.level, one.target) for one in found] == [("now", EARLY), ("now", LATE)]
    assert all("was missed" in one.message for one in found)

    # The afternoon's runs are made on time.
    replay(runtime, clock, at(16, 58), at(17, 2))
    assert [(game, label, cutoff) for game, label, cutoff, _ in runs_of(runtime)][2:] == [
        (EARLY, "afternoon", at(17)),
        (LATE, "afternoon", at(17)),
    ]
