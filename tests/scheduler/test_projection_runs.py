"""The run lane's projection job: each request taken in order, a changed game simulated, kept and
priced, and an unchanged one skipped."""

import fcntl
from collections.abc import Callable, Collection
from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest

from swish.common import Runtime
from swish.db import refresh_working_copy, visit
from swish.features import read_registry
from swish.pricer.checks import PricingCheck
from swish.pricer.store import read_run
from swish.scheduler import projection_runs, queue, refit, request_runs
from swish.scheduler.crew import Crew, Playing, Task
from swish.simulator import Run, files
from swish.simulator.rates import stand_in
from tests.features.helpers import add_game, add_injury_row, add_override, add_roster_spell
from tests.helpers import FakeClock
from tests.scheduler.helpers import daily, jobs_of, minute, runtime_with
from tests.scheduler.run_helpers import (
    DAY,
    EARLY,
    EARLY_TEAMS,
    JOBS,
    LATE,
    LATE_TEAMS,
    StandIns,
    at,
    game_day,
    requests,
)
from tests.scheduler.test_request_runs import update_ran
from tests.simulator.helpers import STAGE_3_VALUES, stage_2_context

KNICKS, CELTICS = EARLY_TEAMS


@pytest.fixture
def runtime(home: Path) -> Runtime:
    return game_day(home)


def work(runtime: Runtime, clock: FakeClock, pieces: StandIns) -> projection_runs.Worked:
    return projection_runs.run_projections(
        runtime, clock, build=pieces.build, rates=pieces.rates, simulator=pieces.simulate
    )


def ask(runtime: Runtime, game_id: str, kind: str, moment: datetime, reason: str = queue.LINEUPS) -> None:
    with visit(runtime.paths) as db:
        if kind == queue.NEWS:
            queue.enqueue_news(db, game_id, reason, moment)
        else:
            queue.enqueue_scored(db, game_id, kind, moment, moment, moment)


class OneAtATime(Crew):
    """A crew that ends its games one at a time, the first begun first, each time the job waits for
    one. So a test sees which games were under way together."""

    def __init__(self, size: int, pieces: StandIns) -> None:
        super().__init__(size, pieces.simulate)
        # Each game begun, with the kind of run and how many were under way with it.
        self.begun: list[tuple[str, str, int]] = []
        self.under_way: list[Playing] = []
        # Called each time the job waits, before a game ends.
        self.meanwhile: Callable[[], None] = lambda: None

    def play(self, task: Task) -> Playing:
        one = Playing(task, Future())
        self.under_way.append(one)
        self.begun.append((task.context.game.game_id, task.how.run_type, len(self.under_way)))
        return one

    def wait(self, playing: Collection[Playing], seconds: float) -> None:
        self.meanwhile()
        one = self.under_way.pop(0)
        assert one in playing
        one.run.set_result(super().play(one.task).run.result())


def work_with(
    runtime: Runtime, clock: FakeClock, pieces: StandIns, crew: Crew, **rules: object
) -> projection_runs.Worked:
    """The job with a crew of the test's own, and some of the settings under [runs]."""
    settings = runtime.settings
    runs = settings.jobs.runs.model_copy(update=rules)
    jobs = settings.jobs.model_copy(update={"runs": runs})
    return projection_runs.run_projections(
        replace(runtime, settings=settings.model_copy(update={"jobs": jobs})),
        clock, build=pieces.build, rates=pieces.rates, crew=crew,
    )  # fmt: skip


def run_of(db: duckdb.DuckDBPyConnection, request_id: int) -> str:
    request = queue.read(db, request_id)
    assert request is not None and request.run_id is not None
    return request.run_id


def runs_of(runtime: Runtime) -> list[tuple[str, str | None, int | None]]:
    """Every run in the database: its game, its label and its request."""
    with visit(runtime.paths) as db:
        found = db.execute(
            "SELECT game_id, cutoff_label, request_id FROM output.projection_runs ORDER BY run_at, run_id"
        ).fetchall()
    return [(str(game), label, request) for game, label, request in found]


def test_a_scored_run_is_simulated_kept_priced_and_its_request_closed(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    ask(runtime, EARLY, "morning", at(10))

    done = work(runtime, clock, pieces)

    assert done.message == "1 made" and done.runs == 1 and done.failed == 0
    assert pieces.simulated == [(EARLY, at(10), "morning")]
    with visit(runtime.paths) as db:
        request = queue.read(db, 1)
        assert request is not None and request.status == queue.DONE and request.run_id is not None
        record = read_run(db, request.run_id)
        projections = db.execute("SELECT count(*) FROM output.projections WHERE run_id = ?", [request.run_id])
        assert (projections.fetchone() or (0,))[0] > 0
    assert record is not None
    assert (record.run_type, record.cutoff_label, record.cutoff_at) == ("live", "morning", at(10))
    assert record.request_id == 1 and record.sims_path is not None
    assert record.checks[projection_runs.INPUTS] and "pricer" in record.model_versions
    kept = files.read_record(runtime.paths.run_folder(EARLY, record.run_id))
    assert kept.request_id == 1 and kept.cutoff_label == "morning"
    # The queue's file is brought up to date.
    summary = queue.read_summary(runtime.paths)
    assert summary is not None and summary["open"] == [] and summary["today"] == {"done": 1}


def test_the_database_is_free_while_a_games_features_are_built(runtime: Runtime) -> None:
    """On the first day of several games at once a build took 42 seconds on a busy laptop, and held the
    database for all of them."""
    clock = FakeClock(at(11))
    pieces = StandIns(clock)
    build = pieces.build

    def while_another_writes(db: duckdb.DuckDBPyConnection, *what: Any, **more: Any) -> Any:
        # A report that is read during the build, by a program that won't wait for it.
        with visit(runtime.paths, timeout=0) as other:
            other.execute("UPDATE core.games SET season = season WHERE game_id = ?", [EARLY])
        return build(db, *what, **more)

    pieces.build = while_another_writes  # type: ignore[method-assign]
    ask(runtime, EARLY, queue.NEWS, at(11))
    assert work(runtime, clock, pieces).message == "1 made"
    assert not list(runtime.paths.db.glob("swish.snapshot.*"))


def test_every_kind_of_game_reads_the_regular_season_before_it_from_the_working_copy(
    runtime: Runtime,
) -> None:
    """Stage 2 is run with the last regular season's rates, as the backtests run it, whatever kind
    of game it is: a preseason game has no preseason before it with play-by-play, and the playoffs'
    are a few dozen games. They are counted once for each start, from the working copy, so the
    live database is never held while they are."""
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    with visit(runtime.paths) as db:
        db.execute("UPDATE core.games SET season_type = 'playoffs' WHERE game_id = ?", [EARLY])
        db.execute("UPDATE core.games SET season_type = 'preseason' WHERE game_id = ?", [LATE])
    ask(runtime, EARLY, "morning", at(10))
    ask(runtime, LATE, "morning", at(10))

    # With no working copy yet, they are counted on a visit of their own.
    assert work(runtime, clock, pieces).message == "2 made"
    assert pieces.counted == [(2025, "regular", False, str(runtime.paths.database_file))]

    refresh_working_copy(runtime.paths)
    pieces.counted.clear()
    clock.time = at(17, 1)
    ask(runtime, EARLY, "afternoon", at(17))
    assert work(runtime, clock, pieces).message == "1 made"
    assert pieces.counted == [(2025, "regular", False, str(runtime.paths.database_working_file))]


def test_requests_are_taken_until_none_waits(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    # News from before the cutoff, which the morning run reads, and from after it, which it doesn't.
    ask(runtime, EARLY, queue.NEWS, at(9, 59))
    ask(runtime, LATE, queue.NEWS, at(10, 1))
    ask(runtime, EARLY, "morning", at(10))
    ask(runtime, LATE, "morning", at(10))

    done = work(runtime, clock, pieces)

    assert done.message == "2 made, 1 unchanged"
    # The scored runs first, and the news run last: by then the game's morning run has said it all.
    assert [(game, label) for game, _, label in pieces.simulated] == [(EARLY, "morning"), (LATE, "morning")]
    assert requests(runtime.paths) == [
        (EARLY, "news", "replaced"),
        (LATE, "news", "skipped"),
        (EARLY, "morning", "done"),
        (LATE, "morning", "done"),
    ]
    # The replaced request was never built.
    assert [game for game, _ in pieces.built] == [EARLY, LATE, LATE]
    assert work(runtime, clock, pieces).message is None


def test_a_news_run_of_an_unchanged_game_is_skipped_and_says_so(runtime: Runtime) -> None:
    clock = FakeClock(at(11))
    pieces = StandIns(clock)
    add_injury_row(runtime.paths, at(10, 30), EARLY, KNICKS, "Brunson, Jalen", "questionable")
    ask(runtime, EARLY, queue.NEWS, at(11))
    assert work(runtime, clock, pieces).message == "1 made"

    # An hour on, a request with nothing new behind it: the report is an hour older and no more.
    clock.advance(3600)
    ask(runtime, EARLY, queue.NEWS, clock.now(), queue.INJURY_REPORT)
    again = work(runtime, clock, pieces)

    assert again.message == "1 unchanged" and len(pieces.simulated) == 1 and len(pieces.built) == 2
    with visit(runtime.paths) as db:
        skipped = queue.read(db, 2)
    assert skipped is not None and skipped.status == queue.SKIPPED and skipped.run_id is None
    assert skipped.message is not None and skipped.message.startswith(
        "Nothing the game depends on has changed"
    )

    # His status changes, and the game is run again.
    clock.advance(600)
    add_injury_row(runtime.paths, clock.now(), EARLY, KNICKS, "Brunson, Jalen", "out")
    ask(runtime, EARLY, queue.NEWS, clock.now(), queue.INJURY_REPORT)
    assert work(runtime, clock, pieces).message == "1 made"
    assert [label for _, label, _ in runs_of(runtime)] == [None, None]


def test_a_news_runs_cutoff_is_the_moment_it_is_taken(runtime: Runtime) -> None:
    clock = FakeClock(at(11, 7))
    pieces = StandIns(clock)
    ask(runtime, EARLY, queue.NEWS, at(11))
    work(runtime, clock, pieces)
    assert pieces.simulated == [(EARLY, at(11, 7), None)]


def test_a_scored_run_is_made_even_if_nothing_changed(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    ask(runtime, EARLY, "morning", at(10))
    work(runtime, clock, pieces)
    clock.time = at(17, 1)
    ask(runtime, EARLY, "afternoon", at(17))
    assert work(runtime, clock, pieces).message == "1 made"
    assert [label for _, label, _ in runs_of(runtime)] == ["morning", "afternoon"]


def test_a_game_whose_features_cant_be_built_fails_alone(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    pieces.unbuildable = {EARLY}
    ask(runtime, EARLY, "morning", at(10))
    ask(runtime, LATE, "morning", at(10))

    done = work(runtime, clock, pieces)

    assert done.message == "1 made, 1 failed" and done.failed == 1
    with visit(runtime.paths) as db:
        failed = queue.read(db, 1)
    assert failed is not None and failed.status == queue.FAILED
    assert failed.message == f"Its features couldn't be built: Game {EARLY} has no roster."
    assert requests(runtime.paths)[1] == (LATE, "morning", "done")


def test_a_run_that_fails_its_checks_is_kept_and_its_request_fails(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    pieces.failing = {EARLY}
    ask(runtime, EARLY, "morning", at(10))

    done = work(runtime, clock, pieces)

    assert done.failed == 1
    with visit(runtime.paths) as db:
        failed = queue.read(db, 1)
        assert failed is not None and failed.status == queue.FAILED and failed.run_id is not None
        assert failed.message == f"Run {failed.run_id} fails the run checks: scoring"
        record = read_run(db, failed.run_id)
        priced = db.execute("SELECT count(*) FROM output.projections").fetchone()
    # Its row and its folder are there to look at, and nothing was priced.
    assert record is not None and not record.checks_passed and priced == (0,)
    assert runtime.paths.run_folder(EARLY, failed.run_id).is_dir()


def test_a_run_that_nobody_can_price_is_not_its_games_newest(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its row said that it passed, so the pages showed a run with no numbers, and news that changed
    nothing since was skipped."""
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    ask(runtime, EARLY, "morning", at(10))
    work(runtime, clock, pieces)
    ask(runtime, EARLY, "afternoon", at(17))
    clock.time = at(17, 1)
    with monkeypatch.context() as patched:
        patched.setattr(
            "swish.pricer.price.check_projections", lambda *_: [PricingCheck("made up", ("broken",))]
        )
        assert work(runtime, clock, pieces).message == "1 failed"

    assert runs_of(runtime) == [(EARLY, "morning", 1)]
    with visit(runtime.paths) as db:
        newest = db.execute("SELECT run_id FROM api.latest_runs WHERE is_newest").fetchall()
        assert newest == [(run_of(db, 1),)]
        failed = queue.read(db, 2)
    assert failed is not None and (failed.status, failed.run_id) == (queue.FAILED, None)
    # The message names the run, whose folder is kept for whoever looks into it.
    assert failed.message is not None and "fails the pricing checks: made up" in failed.message
    run_id = failed.message.split()[1]
    assert files.read_record(runtime.paths.run_folder(EARLY, run_id)).request_id == 2


def test_a_simulator_that_breaks_fails_the_request_and_the_queue_moves_on(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    ask(runtime, EARLY, "morning", at(10))
    ask(runtime, LATE, "morning", at(10))
    real = pieces.simulate

    def breaks_once(context, settings, config, **how):  # type: ignore[no-untyped-def]
        if context.game.game_id == EARLY:
            raise ZeroDivisionError("division by zero")
        return real(context, settings, config, **how)

    done = projection_runs.run_projections(
        runtime, clock, build=pieces.build, rates=pieces.rates, simulator=breaks_once
    )

    assert done.message == "1 made, 1 failed"
    with visit(runtime.paths) as db:
        failed = queue.read(db, 1)
    assert failed is not None and failed.message == "It broke: ZeroDivisionError: division by zero"


def test_a_what_if_request_that_names_no_run_fails_and_says_so(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    with visit(runtime.paths) as db:
        db.execute(
            "INSERT INTO ops.run_requests VALUES (1, ?, 'what_if', NULL, ?, ?, ?, 'ui', [7], NULL, 'waiting',"
            " NULL, NULL, NULL)",
            [EARLY, at(10), at(10), at(10)],
        )
    done = work(runtime, clock, StandIns(clock))
    assert done.failed == 1
    with visit(runtime.paths) as db:
        failed = queue.read(db, 1)
    assert failed is not None and failed.message is not None and "There is no live run" in failed.message


def test_a_scored_run_found_too_late_is_missed_and_the_news_run_is_made(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock, seconds=1200.0)
    ask(runtime, EARLY, "morning", at(10))
    ask(runtime, LATE, "morning", at(10))

    # The first run takes 20 minutes, so the second game's morning run is 21 minutes late.
    done = work(runtime, clock, pieces)

    assert done.message == "2 made"
    assert requests(runtime.paths) == [
        (EARLY, "morning", "done"),
        (LATE, "morning", "missed"),
        (LATE, "news", "done"),
    ]
    assert [(game, label) for game, label, _ in runs_of(runtime)] == [(EARLY, "morning"), (LATE, None)]


def test_it_stops_taking_requests_once_it_has_worked_as_long_as_it_may(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    ask(runtime, EARLY, "morning", at(10))
    ask(runtime, LATE, "morning", at(10))
    # The job's own clock: each look at it is ten minutes on, and it may work for fifteen.
    ticks = iter(range(0, 100_000, 600))
    monkeypatch.setattr(projection_runs, "_seconds", lambda: float(next(ticks)))

    assert work(runtime, clock, pieces).message == "1 made"
    assert requests(runtime.paths) == [(EARLY, "morning", "done"), (LATE, "morning", "waiting")]


def test_a_request_the_lane_was_stopped_on_is_taken_up_again(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    ask(runtime, EARLY, "morning", at(10))
    with visit(runtime.paths) as db:
        assert queue.claim_next(db, at(10, 1)) is not None
    # The run lane is stopped at its time limit here. The next start finds the request running.
    done = work(runtime, clock, pieces)
    assert done.message == "1 made" and done.lines[0].startswith("Taking up the morning run of game")
    assert requests(runtime.paths) == [(EARLY, "morning", "done")]


class Killed(BaseException):
    """Stands in for the run lane's program being ended where it stands, as at its time limit."""


@pytest.mark.parametrize("kind", ["morning", queue.NEWS])
def test_a_run_that_was_priced_before_the_lane_stopped_is_not_made_again(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    ask(runtime, EARLY, kind, at(10))

    def killed(*_: object) -> None:
        raise Killed

    with monkeypatch.context() as patched, pytest.raises(Killed):
        patched.setattr(projection_runs._Shift, "_close", killed)
        work(runtime, clock, pieces)
    assert requests(runtime.paths) == [(EARLY, kind, "running")]
    [run] = runs_of(runtime)

    # Long enough for a scored run that hadn't been made to be called missed.
    clock.time = at(10, 21)
    done = work(runtime, clock, pieces)
    assert done.message == "1 made" and "made before the run lane stopped." in done.lines[0]
    assert requests(runtime.paths) == [(EARLY, kind, "done")]
    assert runs_of(runtime) == [run] and len(pieces.simulated) == 1
    summary = queue.read_summary(runtime.paths)
    assert summary is not None and (summary["open"], summary["gone_wrong"]) == ([], [])


def slate(runtime: Runtime, games: int, day: date = DAY, first: int = 501) -> list[str]:
    """More games of a day, all tipping at 7:30 in the evening."""
    ids = [f"0022600{number}" for number in range(first, first + games)]
    for game_id in ids:
        add_game(runtime.paths, game_id, day, *LATE_TEAMS, status="scheduled", score=None, season=2026)
    return ids


def test_several_games_are_played_at_once_and_each_is_priced_and_closed(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    games = slate(runtime, 5)
    for game_id in games:
        ask(runtime, game_id, "morning", at(10))
    crew = OneAtATime(3, pieces)

    done = work_with(runtime, clock, pieces, crew)

    assert done.message == "5 made" and len(done.lines) == 5
    # Each build is told of the games that wait at the same cutoff, so that one reader does for all.
    assert pieces.alongside == [games[1:], games[2:], games[3:], games[4:], []]
    # Three begin at once, and the next as soon as one of them has ended.
    assert crew.begun == [(game, "live", n) for game, n in zip(games, (1, 2, 3, 3, 3), strict=True)]
    assert requests(runtime.paths) == [(game, "morning", "done") for game in games]
    # Each request has its own game's run, and each run its projections.
    assert runs_of(runtime) == [(game, "morning", number) for number, game in enumerate(games, start=1)]
    with visit(runtime.paths) as db:
        priced = db.execute("SELECT count(DISTINCT run_id) FROM output.projections").fetchone()
    assert priced == (5,)


def test_a_game_with_a_run_under_way_is_not_taken_again_until_it_has_ended(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    ask(runtime, EARLY, "morning", at(10))
    # News from after the cutoff, which the morning run doesn't read, and that changes nothing.
    ask(runtime, EARLY, queue.NEWS, at(10, 1))
    ask(runtime, LATE, queue.NEWS, at(10, 1))
    crew = OneAtATime(3, pieces)

    done = work_with(runtime, clock, pieces, crew)

    # The other game's news run goes ahead, and this one's is held against the run that was under way.
    assert [(game, n) for game, _, n in crew.begun] == [(EARLY, 1), (LATE, 2)]
    assert done.message == "2 made, 1 unchanged"


def test_news_that_comes_while_games_are_played_is_taken_by_a_free_place(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    ask(runtime, EARLY, "morning", at(10))
    crew = OneAtATime(2, pieces)

    def news() -> None:
        crew.meanwhile = lambda: None
        ask(runtime, LATE, queue.NEWS, at(10, 1))

    crew.meanwhile = news
    assert work_with(runtime, clock, pieces, crew).message == "2 made"


def test_a_shadow_run_waits_until_every_scored_run_has_started(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    add_roster_spell(runtime.paths, 1628973, KNICKS, at(6))
    add_override(runtime.paths, at(9), 1628973, 0.0, game_id=EARLY)
    games = slate(runtime, 2)
    ask(runtime, EARLY, "morning", at(10))
    for game_id in games:
        ask(runtime, game_id, "morning", at(10))
    ask(runtime, LATE, queue.NEWS, at(10, 1))

    crew = OneAtATime(1, pieces)
    done = work_with(runtime, clock, pieces, crew)

    # After the scored runs and before the news.
    assert [(game, kind) for game, kind, _ in crew.begun] == [
        (EARLY, "live"), *((game, "live") for game in games), (EARLY, "shadow"), (LATE, "live"),
    ]  # fmt: skip
    assert done.message == "4 made" and {status for _, _, status in requests(runtime.paths)} == {"done"}
    assert f"The morning run of game {EARLY}: made, and once more without its overrides." in done.lines


def test_games_under_way_are_finished_when_the_job_may_take_no_more(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    games = slate(runtime, 4)
    for game_id in games:
        ask(runtime, game_id, "morning", at(10))
    # Seven minutes between its looks at its own clock, and it may work for fifteen: two are taken.
    ticks = iter(range(0, 100_000, 420))
    monkeypatch.setattr(projection_runs, "_seconds", lambda: float(next(ticks)))

    assert work_with(runtime, clock, pieces, OneAtATime(4, pieces)).message == "2 made"
    assert [status for _, _, status in requests(runtime.paths)] == ["done", "done", "waiting", "waiting"]


def test_a_game_lost_with_its_process_makes_one_run(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    ask(runtime, EARLY, "morning", at(10))
    ask(runtime, LATE, "morning", at(10))

    class Unlucky(OneAtATime):
        def wait(self, playing: Collection[Playing], seconds: float) -> None:
            if len(self.begun) == 2:
                for one in self.under_way:
                    one.run.set_exception(BrokenProcessPool("It was stopped."))
                self.under_way.clear()
            else:
                super().wait(playing, seconds)

        def run_of(self, one: Playing) -> Run | None:
            again = one.again
            run = super().run_of(one)
            if one.again and not again:
                # It is the job's own Playing that is waited for, and not the second go's.
                self.under_way[-1] = one
            return run

    crew = Unlucky(2, pieces)
    assert work_with(runtime, clock, pieces, crew).message == "2 made"
    assert [game for game, _, _ in crew.begun] == [EARLY, LATE, EARLY, LATE]
    assert runs_of(runtime) == [(EARLY, "morning", 1), (LATE, "morning", 2)]


def test_tomorrows_news_waits_while_a_cutoffs_runs_are_still_to_be_asked_for(runtime: Runtime) -> None:
    clock = FakeClock(at(9, 59, 30))
    pieces = StandIns(clock)
    (tomorrow,) = slate(runtime, 1, DAY + timedelta(days=1))
    ask(runtime, tomorrow, queue.NEWS, at(9, 58))
    ask(runtime, LATE, queue.NEWS, at(9, 58))

    # Half a minute before the cutoff today's news is made, and tomorrow's would be in the way.
    assert work(runtime, clock, pieces).message == "1 made"
    assert requests(runtime.paths) == [(tomorrow, "news", "waiting"), (LATE, "news", "done")]
    # Once the cutoff's runs are in the queue they go first, and then it may.
    clock.time = at(10, 2)
    ask(runtime, EARLY, "morning", at(10))
    ask(runtime, LATE, "morning", at(10))
    assert work(runtime, clock, pieces).message == "3 made"
    assert [game for game, _, _ in pieces.simulated] == [LATE, EARLY, LATE, tomorrow]
    # A news run's cutoff is its own, so nothing is built alongside it.
    assert pieces.alongside == [[], [LATE], [], []]


def test_an_idle_job_by_a_cutoff_stands_by_for_its_runs(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock(at(10, 2))
    pieces = StandIns(clock)
    asleep = FakeClock.sleep

    def react(self: FakeClock, seconds: float) -> None:
        """The react lane asks for the runs seven seconds into the minute."""
        asleep(self, seconds)
        if len(self.slept) == 4:
            for game_id in (EARLY, LATE):
                ask(runtime, game_id, "morning", at(10))
            with visit(runtime.paths) as db:
                queue.write_summary(runtime.paths, queue.summary(db, self.now()))

    monkeypatch.setattr(FakeClock, "sleep", react)
    crew = OneAtATime(2, pieces)
    assert work_with(runtime, clock, pieces, crew, stand_by_seconds=50).message == "2 made"
    with visit(runtime.paths) as db:
        (first,) = db.execute("SELECT min(run_at) FROM output.projection_runs").fetchone() or (None,)
    assert first is not None and first <= at(10, 2, 30)

    # With every run of the cutoff asked for there is nothing to stand by for.
    clock.slept.clear()
    assert work_with(runtime, clock, pieces, crew, stand_by_seconds=50).message is None
    assert clock.slept == []


def test_a_job_that_stands_by_after_its_work_leaves_the_database_alone(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The queue's file still had the run it made as waiting, which sent it to the database every two
    seconds."""
    clock = FakeClock(at(10, 2))
    pieces = StandIns(clock)
    ask(runtime, EARLY, "morning", at(10))
    with visit(runtime.paths) as db:
        queue.write_summary(runtime.paths, queue.summary(db, at(10, 1)))
    looks, claim = [], queue.claim_next

    def looked(*given: Any, **more: Any) -> queue.Request | None:
        looks.append(clock.now())
        return claim(*given, **more)

    monkeypatch.setattr(queue, "claim_next", looked)
    # The late game's run is still to be asked for, so the job stands by for it.
    crew = OneAtATime(2, pieces)
    assert work_with(runtime, clock, pieces, crew, stand_by_seconds=50).message == "1 made"
    assert clock.now() == at(10, 2, 50) and len(looks) <= 3
    summary = queue.read_summary(runtime.paths)
    assert summary is not None and summary["open"] == [] and summary["today"] == {"done": 1}


def test_a_job_stands_by_no_longer_than_it_may(runtime: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeClock(at(10, 2))
    pieces = StandIns(clock)
    crew = OneAtATime(2, pieces)
    # Tomorrow's news waits meanwhile, and isn't looked for again and again.
    (tomorrow,) = slate(runtime, 1, DAY + timedelta(days=1))
    ask(runtime, tomorrow, queue.NEWS, at(10, 1))
    with visit(runtime.paths) as db:
        queue.write_summary(runtime.paths, queue.summary(db, at(10, 1)))
    looks, claim = [], queue.claim_next

    def looked(*given: Any, **more: Any) -> queue.Request | None:
        looks.append(clock.now())
        return claim(*given, **more)

    monkeypatch.setattr(queue, "claim_next", looked)
    assert work_with(runtime, clock, pieces, crew, stand_by_seconds=50).message is None
    assert clock.now() == at(10, 2, 50) and looks == [at(10, 2)]
    with visit(runtime.paths) as db:
        queue.drop_for_game(db, tomorrow, "It is out of this test's way.", at(10, 3))
    # Nor away from a cutoff, nor long after one whose runs were never asked for.
    for moment in (at(12), at(10, 7)):
        clock.time = moment
        assert work_with(runtime, clock, pieces, crew, stand_by_seconds=50).message is None
        assert clock.now() == moment


def test_two_programs_never_work_through_the_queue_at_once(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    ask(runtime, EARLY, "morning", at(10))
    lock = runtime.paths.run_queue_lock_file
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        done = work(runtime, clock, pieces)
    assert done.busy and pieces.simulated == []
    assert requests(runtime.paths) == [(EARLY, "morning", "waiting")]


def test_a_run_records_the_overrides_in_force(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    add_roster_spell(runtime.paths, 1628973, KNICKS, at(6))
    applies = add_override(runtime.paths, at(9), 1628973, 0.0, game_id=EARLY)
    add_override(runtime.paths, at(9), 203999, 0.0, game_id=LATE)
    add_override(runtime.paths, at(10, 30), 1628973, 1.0, game_id=EARLY)
    ask(runtime, EARLY, "morning", at(10))
    work(runtime, clock, pieces)
    with visit(runtime.paths) as db:
        kept = db.execute(
            "SELECT override_ids FROM output.projection_runs WHERE run_type = 'live'"
        ).fetchall()
    assert kept == [([applies],)]

    # A new override changes what the game is given, so its news run is made.
    clock.time = at(10, 31)
    ask(runtime, EARLY, queue.NEWS, at(10, 31), "override")
    assert work(runtime, clock, pieces).message == "1 made"


def test_a_run_says_which_of_its_inputs_were_out_of_date(home: Path) -> None:
    game_day(home)
    jobs = jobs_of(
        {
            **JOBS.model_dump()["jobs"],
            "morning_chain.update": daily("bulk", "06:00", "features", "update", "{date}"),
            "monday_chain.refit": {**daily("bulk", "06:00", "refit", "{date}"), "on": "monday"},
            "load_logs": minute("react", "load-logs"),
        }
    )
    runtime = runtime_with(home, jobs)
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    ask(runtime, EARLY, "morning", at(10))
    work(runtime, clock, pieces)
    with visit(runtime.paths) as db:
        first = read_run(db, run_of(db, 1))
    assert first is not None and first.stale_inputs == {
        "features": "The morning update of 2026-12-18 hadn't finished.",
        "fitted_features": (
            "The fits of the week of 2026-12-14 haven't passed the Monday check. The last that did are none."
        ),
    }

    # Asked for again while nothing has changed, the game keeps the run it has.
    clock.time = at(10, 2)
    ask(runtime, EARLY, queue.NEWS, at(10, 2))
    assert work(runtime, clock, pieces).message == "1 unchanged"

    # The update finishes and the week's fits pass their check.
    update_ran(runtime, (10, 2), (10, 5))
    feature_set = read_registry(runtime.settings.features).feature_set_id
    with visit(runtime.paths) as db:
        db.execute(
            "INSERT INTO model.model_versions (model_version_id, component, status, fitted_at)"
            " VALUES (?, 'fitted_features', 'active', ?)",
            [refit.version_of(feature_set, date(2026, 12, 14)), at(10, 5)],
        )
    # The features come out the same, as the first run had the week's new fits already. The run is made
    # again all the same, so that the game's newest run doesn't go on saying what is no longer so.
    clock.time = at(10, 6)
    ask(runtime, EARLY, queue.NEWS, at(10, 6), queue.MODEL_VERSION)
    assert work(runtime, clock, pieces).message == "1 made"
    with visit(runtime.paths) as db:
        second = read_run(db, run_of(db, 3))
    assert second is not None and second.stale_inputs is None
    assert second.model_versions["fitted_features"].startswith("ff_")
    assert request_runs.UPDATE_JOB in runtime.settings.jobs.jobs


def at_stage(runtime: Runtime, stage: int, **simulator: object) -> Runtime:
    """The same runtime with its live runs made at a stage, and some of the simulator's settings."""
    settings = runtime.settings
    runs = settings.jobs.runs.model_copy(update={"stage": stage})
    return replace(
        runtime,
        settings=settings.model_copy(
            update={
                "jobs": settings.jobs.model_copy(update={"runs": runs}),
                "simulator": settings.simulator.model_copy(update=simulator),
            }
        ),
    )


@pytest.mark.parametrize("stage", [2, 3])
def test_a_live_run_is_played_with_its_stages_own_settings(runtime: Runtime, stage: int) -> None:
    # Going back to stage 2 is the one setting, and brings back the numbers it was signed off with.
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    ask(runtime, EARLY, "morning", at(10))
    work(at_stage(runtime, stage), clock, pieces)

    [(_, how)], [config] = pieces.given, pieces.played_with
    assert how.stage == stage and config == runtime.settings.simulator.at_stage(stage)
    assert (config.rate_weight, config.game_night_spread) == {2: (0.7, 4.85), 3: (0.8, 5.25)}[stage]


@pytest.mark.parametrize(("stage", "name"), [(2, "stint"), (3, "possession")])
def test_the_real_builder_seams_fit_the_real_simulator(runtime: Runtime, stage: int, name: str) -> None:
    """One run with the simulator itself, on the simulator tests' own context, so the stand-ins of
    the other tests can't hide a call the real pieces wouldn't take."""
    clock = FakeClock(at(10, 1))
    context = replace(stage_2_context(*(STAGE_3_VALUES if stage == 3 else ())), stage=stage)
    runtime = at_stage(runtime, stage, sims=100)
    ask(runtime, EARLY, "morning", at(10))

    def build(db, paths, registry, game_id, cutoff, *, stage, alongside, drafts):  # type: ignore[no-untyped-def]
        assert stage == context.stage and drafts == ()
        return replace(context, game=replace(context.game, game_id=game_id), cutoff=cutoff)

    done = projection_runs.run_projections(
        runtime, clock, build=build, rates=lambda db, paths, season, *, afresh=False: stand_in()
    )

    assert done.message == "1 made"
    with visit(runtime.paths) as db:
        request = queue.read(db, 1)
        assert request is not None and request.run_id is not None
        record = read_run(db, request.run_id)
    assert record is not None and record.n_sims == 100 and record.checks_passed and record.stage == name
