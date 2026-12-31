"""The what-if run: a live run made again with some draft overrides, for somebody who waits for it on the Game
page."""

import logging
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any

import numpy as np
import pytest

from swish.common import Runtime, SwishError
from swish.db import visit
from swish.features import Context, Value
from swish.overrides import OverrideInput, ask_what_if, drop_drafts, promote_drafts
from swish.pricer.model import Model
from swish.pricer.price import price_run
from swish.scheduler import projection_runs, queue
from swish.scheduler.crew import Crew
from swish.simulator import RunSettings, Simulations, files, simulate
from swish.simulator.rates import stand_in
from tests.pricer.helpers import MARKETS, US_BOOKS, two_sided, write_snapshot
from tests.scheduler.run_helpers import EARLY, LATE, StandIns, at
from tests.scheduler.test_projection_runs import OneAtATime, ask, work, work_with
from tests.scheduler.test_shadow_runs import GUARD, STAR, Ticking, enter, records, runtime
from tests.simulator.helpers import stage_2_context

__all__ = ["runtime"]


def change(player_id: int = STAR, kind: str = "availability", value: float = 0.0) -> OverrideInput:
    return OverrideInput(kind, "What-if.", "own_read", player_id=player_id, game_id=EARLY, value=value)


def try_out(runtime: Runtime, base: str, cutoff: datetime, now: datetime, *entries: OverrideInput) -> int:
    """Ask for a what-if run as the page does. Gives its request."""
    with visit(runtime.paths) as db:
        return ask_what_if(db, EARLY, base, cutoff, entries or (change(),), now).request_id


def request_of(runtime: Runtime, request_id: int) -> queue.Request:
    with visit(runtime.paths) as db:
        request = queue.read(db, request_id)
    assert request is not None
    return request


@pytest.fixture
def made(runtime: Runtime) -> tuple[Runtime, StandIns, Ticking]:
    """The early game's morning run, made with a cap on the guard's minutes in force and with its shadow."""
    clock = Ticking(at(10, 0, 20))
    pieces = StandIns(clock)
    enter(runtime, 8, "minutes_cap", 24, player_id=GUARD)
    enter(runtime, 8, "availability", 0.5)
    ask(runtime, EARLY, "morning", at(10))
    assert work(runtime, clock, pieces).message == "1 made"
    return runtime, pieces, clock


def test_a_what_if_run_is_its_base_made_again_with_the_drafts(
    made: tuple[Runtime, StandIns, Ticking],
) -> None:
    runtime, pieces, clock = made
    base, _shadow = records(runtime)
    # News since the base run: an override that was saved at 11. The what-if run doesn't see it.
    enter(runtime, 11, "starter", 1.0, player_id=GUARD)
    asked = try_out(
        runtime, base.run_id, base.cutoff_at, at(12), change(), change(GUARD, "minutes_target", 20)
    )
    clock.time = at(12, 0, 30)

    done = work(runtime, clock, pieces)

    assert done.lines == [f"The what-if run of game {EARLY}: made."]
    look, whole = records(runtime)[2:]
    drafts = request_of(runtime, asked).override_ids
    for run in (look, whole):
        assert (run.run_type, run.base_run_id, run.cutoff_label) == ("what_if", base.run_id, None)
        assert (run.cutoff_at, run.seed, run.stage) == (base.cutoff_at, base.seed, base.stage)
        # The cap the base run had, and the star's draft in place of what was saved of him.
        assert run.override_ids == (1, *drafts)
        assert (run.request_id, run.stale_inputs) == (asked, None)
    assert (look.checks["preliminary"], whole.checks["preliminary"]) == (True, False)
    assert "preliminary" not in base.checks

    (first, how), (second, _) = pieces.given[2:]
    assert (how.sims, how.seed, how.stage) == (min(2000, base.n_sims), base.seed, base.stage_number)
    assert first == second and first.cutoff == base.cutoff_at
    by_hand = {(value.feature, value.name, value.player_id): value.number for value in first.values}
    assert by_hand[("A6", "chance", STAR)] == 0.0
    assert by_hand[("B12", "minutes_cap", GUARD)] == 24.0
    assert by_hand[("B12", "minutes_target", GUARD)] == 20.0
    assert ("A6", "starts", GUARD) not in by_hand
    assert first.without_overrides() == pieces.given[0][0].without_overrides()

    ended = request_of(runtime, asked)
    assert (ended.status, ended.run_id, ended.message) == (queue.DONE, whole.run_id, None)
    # It is never the game's projection, and neither run is a shadow's base.
    with visit(runtime.paths) as db:
        assert db.execute("SELECT run_id FROM api.latest_runs").fetchall() == [(base.run_id,)]
        rows = dict(db.execute("SELECT run_id, count(*) FROM output.projections GROUP BY run_id").fetchall())
    assert rows[look.run_id] == rows[whole.run_id] == rows[base.run_id] > 0


def test_the_first_look_is_shown_while_the_rest_is_played(made: tuple[Runtime, StandIns, Ticking]) -> None:
    runtime, pieces, clock = made
    base = records(runtime)[0]
    asked = try_out(runtime, base.run_id, base.cutoff_at, at(12))
    ask(runtime, LATE, queue.NEWS, at(12))
    clock.time = at(12, 1)
    crew = OneAtATime(1, pieces)
    seen: list[tuple[str, bool | None]] = []

    def look() -> None:
        request = request_of(runtime, asked)
        newest = {run.run_id: run for run in records(runtime)}.get(request.run_id or "")
        seen.append((request.status, None if newest is None else newest.checks["preliminary"]))

    crew.meanwhile = look
    work_with(runtime, clock, pieces, crew)
    # It goes before the news run, and its first look is there while the rest is played.
    assert [(game, kind) for game, kind, _ in crew.begun] == [
        (EARLY, "what_if"), (EARLY, "what_if"), (LATE, "live"),
    ]  # fmt: skip
    assert seen == [(queue.RUNNING, None), (queue.RUNNING, True), (queue.DONE, False)]


def test_a_what_if_run_does_not_wait_for_another_run_of_its_game(
    made: tuple[Runtime, StandIns, Ticking],
) -> None:
    runtime, pieces, clock = made
    base = records(runtime)[0]
    clock.time = at(12)
    crew = OneAtATime(2, pieces)
    enter(runtime, 11, "starter", 1.0, player_id=GUARD)
    ask(runtime, EARLY, queue.NEWS, at(12))
    crew.meanwhile = lambda: (
        None if len(crew.begun) > 1 else (try_out(runtime, base.run_id, base.cutoff_at, at(12)), None)[1]
    )
    work_with(runtime, clock, pieces, crew)
    assert [kind for _, kind, _ in crew.begun] == ["live", "what_if", "what_if"]
    news = next(run for run in records(runtime) if run.run_type == "live" and run.cutoff_label is None)
    assert news.override_ids == (1, 2, 3)


def test_a_what_if_run_that_has_nothing_to_try_or_to_compare_with_is_closed(
    made: tuple[Runtime, StandIns, Ticking],
) -> None:
    runtime, pieces, clock = made
    base, shadow = records(runtime)
    gone = try_out(runtime, "run_that_was_deleted", base.cutoff_at, at(12))
    of_a_shadow = try_out(runtime, shadow.run_id, base.cutoff_at, at(12))
    dropped = try_out(runtime, base.run_id, base.cutoff_at, at(12))
    saved = try_out(runtime, base.run_id, base.cutoff_at, at(12))
    with visit(runtime.paths) as db:
        drop_drafts(db, request_of_db(db, dropped), at(12, 1))
        promote_drafts(db, request_of_db(db, saved), at(12, 1), news_days=0)
        db.execute("DELETE FROM ops.run_requests WHERE kind = 'news'")
    clock.time = at(12, 2)
    done = work(runtime, clock, pieces)
    assert done.message == "2 unchanged, 2 failed"
    ends = [request_of(runtime, one) for one in (gone, of_a_shadow, dropped, saved)]
    assert [one.status for one in ends] == [queue.FAILED, queue.FAILED, queue.SKIPPED, queue.SKIPPED]
    assert "no live run run_that_was_deleted" in (ends[0].message or "")
    assert {one.message for one in ends[2:]} == {"Its changes were saved or dropped before it was run."}
    assert len(records(runtime)) == 2


@pytest.mark.parametrize("end", [drop_drafts, partial(promote_drafts, news_days=0)])
def test_changes_saved_or_dropped_while_their_run_is_made_ready_are_not_played(
    made: tuple[Runtime, StandIns, Ticking], end: Callable[..., object]
) -> None:
    runtime, pieces, clock = made
    base = records(runtime)[0]
    asked = try_out(runtime, base.run_id, base.cutoff_at, at(12))
    clock.time = at(12, 1)
    build = pieces.build

    def building(*given: Any, **more: Any) -> Any:
        context = build(*given, **more)
        with visit(runtime.paths) as db:
            end(db, request_of_db(db, asked), clock.now())
            db.execute("DELETE FROM ops.run_requests WHERE kind = 'news'")
        return context

    pieces.build = building  # type: ignore[method-assign]
    assert work(runtime, clock, pieces).message == "1 unchanged"
    ended = request_of(runtime, asked)
    assert (ended.status, ended.message) == (
        queue.SKIPPED,
        "Its changes were saved or dropped before it was run.",
    )
    assert len(records(runtime)) == 2


def request_of_db(db: Any, request_id: int) -> tuple[int, ...]:
    request = queue.read(db, request_id)
    assert request is not None
    return request.override_ids


def test_a_first_look_that_cannot_be_shown_is_passed_over(
    made: tuple[Runtime, StandIns, Ticking], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    runtime, pieces, clock = made
    base = records(runtime)[0]
    asked = try_out(runtime, base.run_id, base.cutoff_at, at(12))
    clock.time = at(12, 1)
    price = price_run

    def pricing(db: Any, paths: Any, config: Any, sims: Any, record: Any, *more: Any) -> Any:
        if record.checks.get("preliminary"):
            raise SwishError("There are too few games.")
        return price(db, paths, config, sims, record, *more)

    monkeypatch.setattr(projection_runs, "price_run", pricing)
    with caplog.at_level(logging.WARNING):
        assert work(runtime, clock, pieces).message == "1 made"
    assert "has no first look: There are too few games." in caplog.text
    ended = request_of(runtime, asked)
    assert ended.status == queue.DONE and ended.run_id == records(runtime)[-1].run_id


def test_a_what_if_run_that_fails_its_checks_names_them_and_not_its_first_look(
    made: tuple[Runtime, StandIns, Ticking],
) -> None:
    runtime, pieces, clock = made
    base = records(runtime)[0]
    asked = try_out(runtime, base.run_id, base.cutoff_at, at(12))
    clock.time = at(12, 1)
    pieces.failing.add(EARLY)
    work(runtime, clock, pieces)
    ended = request_of(runtime, asked)
    assert ended.status == queue.FAILED
    assert (ended.message or "").endswith("fails the run checks: scoring")


def test_a_what_if_run_says_what_else_sets_it_apart_from_its_base(
    made: tuple[Runtime, StandIns, Ticking],
) -> None:
    runtime, pieces, clock = made
    base = records(runtime)[0]
    try_out(runtime, base.run_id, base.cutoff_at, at(12))
    clock.time = at(12, 1)
    moved = replace(runtime, checkout=replace(runtime.checkout, commit="0123456789abcdef"))
    work(moved, clock, pieces)
    whole = records(runtime)[-1]
    assert whole.stale_inputs is not None
    assert whole.stale_inputs["compared_with"].startswith("It was made with other code than the run")


def test_a_job_that_stands_by_wakes_for_a_what_if_request(made: tuple[Runtime, StandIns, Ticking]) -> None:
    runtime, pieces, _ = made
    base = records(runtime)[0]
    # The afternoon's cutoff is near, so the job stands by. The react lane writes the request down.
    clock = Ticking(at(16, 59, 10))
    slept: list[float] = []
    sleep = clock.sleep

    def sleeping(seconds: float) -> None:
        sleep(seconds)
        slept.append(seconds)
        if len(slept) == 2:
            try_out(runtime, base.run_id, base.cutoff_at, clock.now())
            with visit(runtime.paths) as db:
                queue.write_summary(runtime.paths, queue.summary(db, clock.now()))

    clock.sleep = sleeping  # type: ignore[method-assign]
    pieces.clock = clock
    work_with(runtime, clock, pieces, Crew(1, pieces.simulate), stand_by_seconds=50)
    assert [run.run_type for run in records(runtime)].count("what_if") == 2


def test_a_what_if_run_is_priced_against_the_prices_of_its_base(
    made: tuple[Runtime, StandIns, Ticking],
) -> None:
    runtime, pieces, clock = made
    total = Model(pieces.simulations).fair(MARKETS["totals"])
    prices = two_sided("totals", total, -110, -110, US_BOOKS[:4])
    with visit(runtime.paths) as db:
        for snapshot_id, hour in ((1, 11), (2, 13)):
            write_snapshot(
                db, snapshot_id, [replace(one, snapshot_id=snapshot_id) for one in prices], at(hour),
                game_id=EARLY,
            )  # fmt: skip
    ask(runtime, EARLY, queue.NEWS, at(12))
    enter(runtime, 11, "starter", 1.0, player_id=GUARD)
    clock.time = at(12)
    work(runtime, clock, pieces)
    base = records(runtime)[-1]
    assert (base.run_type, base.cutoff_label) == ("live", None)
    try_out(runtime, base.run_id, base.cutoff_at, at(14))
    clock.time = at(14)
    work(runtime, clock, pieces)
    with visit(runtime.paths) as db:
        edges = dict(
            db.execute(
                "SELECT run_id, list(DISTINCT snapshot_id ORDER BY snapshot_id) FROM output.market_edges"
                " GROUP BY run_id"
            ).fetchall()
        )
    look, whole = records(runtime)[-2:]
    assert edges[look.run_id] == edges[whole.run_id] == edges[base.run_id]


def same(one: Simulations, other: Simulations, games: int) -> None:
    """The first games of two sets of simulated games are the same games."""
    for name in ("lines", "active", "started", "points", "overtimes"):
        np.testing.assert_array_equal(getattr(one, name)[:games], getattr(other, name)[:games])


def test_the_real_simulator_gives_the_run_a_direct_simulation_would_have(runtime: Runtime) -> None:
    """With the simulator itself: a whole what-if run is, draw for draw, the game simulated directly with the
    drafts among its overrides, and the first look is the first block of it."""
    context = stage_2_context()
    quick = runtime.settings.simulator.model_copy(update={"sims": 90, "block_size": 30})
    settings = runtime.settings
    rules = settings.jobs.runs.model_copy(update={"stage": 2, "games_at_once": 1})
    settings = settings.model_copy(
        update={"simulator": quick, "jobs": settings.jobs.model_copy(update={"runs": rules})}
    )
    runtime = replace(runtime, settings=settings)
    first = next(value for value in context.of("B1") if value.player_id is not None)

    def build(
        db: Any, paths: Any, registry: Any, game_id: str, cutoff: Any, *, drafts: Sequence[int], **_how: Any
    ) -> Context:
        tried = [Value("A6", "chance", first.team_id, first.player_id, 0.0)] if drafts else []
        return replace(
            context, game=replace(context.game, game_id=game_id), cutoff=cutoff,
            values=(*context.values, *tried),
        )  # fmt: skip

    def run(now: datetime) -> None:
        projection_runs.run_projections(
            runtime, Ticking(now), build=build,
            rates=lambda db, paths, season, *, afresh=False: stand_in(), crew=Crew(1, simulate),
        )  # fmt: skip

    ask(runtime, EARLY, "morning", at(10))
    run(at(10))
    base = records(runtime)[0]
    try_out(runtime, base.run_id, base.cutoff_at, at(12))
    run(at(12) + timedelta(seconds=30))
    look, whole = records(runtime)[1:]
    assert (base.n_sims, look.n_sims, whole.n_sims) == (90, 30, 90)

    direct = simulate(
        build(None, None, None, EARLY, base.cutoff_at, drafts=[1]),
        RunSettings(stage=2, seed=base.seed),
        quick.at_stage(2),
        league=stand_in(),
    ).simulations
    kept = {
        run.run_id: files.read_simulations(runtime.paths.run_folder(EARLY, run.run_id))
        for run in (base, look, whole)
    }
    same(kept[whole.run_id], direct, 90)
    same(kept[whole.run_id], kept[look.run_id], 30)
    assert not np.array_equal(kept[whole.run_id].points, kept[base.run_id].points)
