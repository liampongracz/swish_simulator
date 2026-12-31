"""The shadow run: a scored run made once more with what the user entered by hand left out, so that the
two can be scored side by side."""

import logging
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from swish.common import Runtime, SwishError
from swish.db import visit
from swish.features import Context, Value
from swish.overrides import OverrideInput, for_game, save_override, withdraw_override
from swish.pricer.checks import PricingCheck
from swish.pricer.model import Model
from swish.pricer.price import price_run, update
from swish.pricer.store import read_run
from swish.scheduler import projection_runs, queue
from swish.simulator import files
from swish.simulator.rates import stand_in
from swish.simulator.record import RunRecord
from tests.features.helpers import (
    add_lineup_row,
    add_override,
    add_player,
    add_roster_spell,
    batch,
    eastern,
)
from tests.helpers import FakeClock
from tests.pricer.helpers import MARKETS, US_BOOKS, two_sided, write_snapshot
from tests.scheduler.run_helpers import EARLY, EARLY_TEAMS, StandIns, at, game_day, requests
from tests.scheduler.test_projection_runs import Killed, ask, work
from tests.simulator.helpers import stage_2_context

KNICKS, CELTICS = EARLY_TEAMS
STAR, GUARD = 11, 12


@pytest.fixture
def runtime(home: Path) -> Runtime:
    runtime = game_day(home)
    with batch(runtime.paths):
        for player_id in (STAR, GUARD):
            add_player(runtime.paths, player_id)
            add_roster_spell(runtime.paths, player_id, CELTICS, eastern(at(0).date().replace(month=10), 12))
    return runtime


class Ticking(FakeClock):
    """A clock that moves on a second each time it is read, as a real one has by a run's end."""

    def now(self) -> datetime:
        self.advance(1)
        return super().now()


def enter(
    runtime: Runtime, hour: int, kind: str = "availability", value: float | None = 0.0, **more: Any
) -> int:
    """Save an override for tonight's early game, without the news run it would ask for."""
    entry = OverrideInput(kind, "He is in a boot.", "own_read", value=value, **more)
    if entry.team_id is None and entry.player_id is None:
        entry = replace(entry, player_id=STAR)
    with visit(runtime.paths) as db:
        saved = save_override(db, replace(entry, game_id=EARLY), at(hour), enqueue_rerun=False)
    return saved.override.override_id


def records(runtime: Runtime) -> list[RunRecord]:
    """Every run in the database, in the order they were made."""
    with visit(runtime.paths) as db:
        found = db.execute("SELECT run_id FROM output.projection_runs ORDER BY run_at, run_id").fetchall()
        read = [read_run(db, str(run_id)) for (run_id,) in found]
    return [record for record in read if record is not None]


@pytest.mark.parametrize(
    ("label", "hour", "minute"), [("morning", 10, 0), ("afternoon", 17, 0), ("pre_tip", 19, 15)]
)
def test_a_scored_run_with_an_override_is_made_again_without_it(
    runtime: Runtime, label: str, hour: int, minute: int
) -> None:
    clock = FakeClock(at(hour, minute, 20))
    pieces = StandIns(clock)
    chance = enter(runtime, 8)
    cap = enter(runtime, 9, "minutes_cap", 24, player_id=GUARD)
    ask(runtime, EARLY, label, at(hour, minute))

    done = work(runtime, clock, pieces)

    assert done.message == "1 made"
    assert done.lines == [
        f"The {label.replace('_', '-')} run of game {EARLY}: made, and once more without its overrides."
    ]
    live, shadow = records(runtime)
    assert (live.run_type, live.override_ids, live.base_run_id) == ("live", (chance, cap), None)
    assert (shadow.run_type, shadow.override_ids, shadow.base_run_id) == ("shadow", (), live.run_id)
    for name in ("game_id", "cutoff_at", "cutoff_label", "seed", "stage", "n_sims", "feature_set_id",
                 "request_id", "model_versions", "stale_inputs", "code_commit"):  # fmt: skip
        assert getattr(shadow, name) == getattr(live, name), name
    assert shadow.cutoff_label == label and shadow.context_hash != live.context_hash

    # It was given what the live run was, less the user's own word.
    (given, _), (without, how) = pieces.given
    assert how.seed == live.seed
    left_out = [value for value in given.values if value not in without.values]
    assert {(value.feature, value.name, value.player_id, value.number) for value in left_out} == {
        ("A6", "chance", STAR, 0.0), ("B12", "minutes_cap", GUARD, 24.0),
    }  # fmt: skip
    assert replace(given, values=without.values) == without

    # Its folder is kept, its projections are written, and it is no newest run of the game's.
    assert files.read_record(runtime.paths.run_folder(EARLY, shadow.run_id)).base_run_id == live.run_id
    with visit(runtime.paths) as db:
        rows = dict(db.execute("SELECT run_id, count(*) FROM output.projections GROUP BY run_id").fetchall())
        newest = db.execute("SELECT run_id FROM api.latest_runs").fetchall()
        slate = db.execute("SELECT run_id FROM api.slate_games WHERE game_id = ?", [EARLY]).fetchall()
        request = queue.read(db, 1)
    assert rows[shadow.run_id] == rows[live.run_id] > 0
    assert newest == slate == [(live.run_id,)]
    assert request is not None
    assert (request.status, request.run_id, request.message) == (queue.DONE, live.run_id, None)


def test_only_a_scored_run_with_an_override_that_changes_the_model_has_a_shadow(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    ask(runtime, EARLY, "morning", at(10))
    assert work(runtime, clock, pieces).message == "1 made"
    assert [record.run_type for record in records(runtime)] == ["live"]

    # A note is on the game and in no run's record, and saving it makes nothing be run again.
    enter(runtime, 11, "note", None, value_text="A rest night?", player_id=None, team_id=CELTICS)
    clock.time = at(11, 1)
    ask(runtime, EARLY, queue.NEWS, at(11, 1), queue.OVERRIDE)
    assert work(runtime, clock, pieces).message == "1 unchanged"
    clock.time = at(17, 1)
    ask(runtime, EARLY, "afternoon", at(17))
    work(runtime, clock, pieces)
    assert [(record.run_type, record.override_ids) for record in records(runtime)] == [("live", ())] * 2

    # A news run reads the override, and is never scored, so it has no shadow.
    entered = enter(runtime, 18)
    clock.time = at(18, 1)
    ask(runtime, EARLY, queue.NEWS, at(18, 1), queue.OVERRIDE)
    assert work(runtime, clock, pieces).message == "1 made"
    newest = records(runtime)[-1]
    assert (newest.run_type, newest.cutoff_label, newest.override_ids) == ("live", None, (entered,))
    assert len(records(runtime)) == 3


def test_a_starter_override_has_a_shadow_until_the_team_confirms_its_five(runtime: Runtime) -> None:
    clock = FakeClock(at(17, 1))
    pieces = StandIns(clock)
    entered = enter(runtime, 12, "starter", 1.0)
    ask(runtime, EARLY, "afternoon", at(17))
    assert work(runtime, clock, pieces).message == "1 made"
    assert [(one.run_type, one.override_ids) for one in records(runtime)] == [
        ("live", (entered,)), ("shadow", ()),
    ]  # fmt: skip
    # The five has the guard in it and not the star. The pre-tip run goes by it, with nothing of the
    # user's left to be made without.
    with batch(runtime.paths):
        add_lineup_row(runtime.paths, at(19, 8), EARLY, CELTICS, GUARD, "confirmed")
        add_lineup_row(runtime.paths, at(19, 8), EARLY, CELTICS, STAR, "confirmed", starter=False)
    clock.time = at(19, 16)
    ask(runtime, EARLY, "pre_tip", at(19, 15))
    assert work(runtime, clock, pieces).message == "1 made"
    assert [(one.run_type, one.override_ids) for one in records(runtime)][2:] == [("live", ())]


def test_an_override_of_a_type_no_model_reads_is_in_no_runs_record_and_makes_no_shadow(
    runtime: Runtime,
) -> None:
    """``save_override`` refuses one, so this is a row put in the table by hand. It would change nothing
    in the run, and a shadow of the same run would be scored as if the override had been tried."""
    clock = FakeClock(at(17, 1))
    pieces = StandIns(clock)
    add_override(
        runtime.paths, at(9), STAR, -15.0, game_id=EARLY, team_id=CELTICS, kind="usage_shift",
        expires_at=at(19, 30),
    )  # fmt: skip
    with visit(runtime.paths) as db:
        assert [one.override_type for one in for_game(db, EARLY, at(17))] == ["usage_shift"]
    ask(runtime, EARLY, "afternoon", at(17))
    assert work(runtime, clock, pieces).message == "1 made"
    assert [(record.run_type, record.override_ids) for record in records(runtime)] == [("live", ())]


def test_an_override_the_lineups_file_has_overtaken_is_in_no_runs_record_and_makes_no_shadow(
    runtime: Runtime,
) -> None:
    """The common evening: a player is ruled out by hand in the morning, and by the pre-tip run his team
    has posted its own list. The features leave the override out, so a shadow would be the same run."""
    clock = FakeClock(at(17, 1))
    pieces = StandIns(clock)
    chance = enter(runtime, 9)
    ask(runtime, EARLY, "afternoon", at(17))
    work(runtime, clock, pieces)
    assert [record.override_ids for record in records(runtime)] == [(chance,), ()]

    add_lineup_row(runtime.paths, at(18, 45), EARLY, CELTICS, STAR, active=False)
    clock.time = at(19, 15, 20)
    ask(runtime, EARLY, "pre_tip", at(19, 15))
    done = work(runtime, clock, pieces)
    assert done.lines == [f"The pre-tip run of game {EARLY}: made."]
    newest = records(runtime)[-1]
    assert len(records(runtime)) == 3
    assert (newest.run_type, newest.cutoff_label, newest.override_ids) == ("live", "pre_tip", ())


def test_a_run_with_one_override_overtaken_and_another_not_has_its_shadow_for_the_other(
    runtime: Runtime,
) -> None:
    clock = FakeClock(at(19, 15, 20))
    pieces = StandIns(clock)
    enter(runtime, 8)
    cap = enter(runtime, 9, "minutes_cap", 24, player_id=GUARD)
    add_lineup_row(runtime.paths, at(18, 45), EARLY, CELTICS, STAR, active=False)
    ask(runtime, EARLY, "pre_tip", at(19, 15))
    work(runtime, clock, pieces)
    live, shadow = records(runtime)
    assert (live.override_ids, shadow.run_type, shadow.base_run_id) == ((cap,), "shadow", live.run_id)


def test_an_override_withdrawn_before_the_cutoff_leaves_no_shadow(runtime: Runtime) -> None:
    clock = FakeClock(at(17, 1))
    pieces = StandIns(clock)
    entered = enter(runtime, 9)
    with visit(runtime.paths) as db:
        withdraw_override(db, entered, at(16), enqueue_rerun=False)
    ask(runtime, EARLY, "afternoon", at(17))
    work(runtime, clock, pieces)
    assert [(record.run_type, record.override_ids) for record in records(runtime)] == [("live", ())]


def test_saving_an_override_runs_the_game_it_covers_and_no_other(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    entry = OverrideInput("availability", "Ruled out.", "team", player_id=STAR, game_id=EARLY, value=0.0)
    with visit(runtime.paths) as db:
        save_override(db, entry, at(10, 1))
    assert requests(runtime.paths) == [(EARLY, "news", "waiting")]
    assert work(runtime, clock, pieces).message == "1 made"
    [record] = records(runtime)
    assert (record.game_id, record.override_ids) == (EARLY, (1,))


@pytest.mark.parametrize("fault", [SwishError("The team has no rotation."), ValueError("a wrong shape")])
def test_a_shadow_run_that_cannot_be_made_is_said_so_and_fails_nothing(
    runtime: Runtime, fault: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    pieces.shadow_stops_on = fault
    enter(runtime, 9)
    ask(runtime, EARLY, "morning", at(10))
    with caplog.at_level(logging.WARNING):
        done = work(runtime, clock, pieces)
    assert (done.message, done.failed) == ("1 made", 0)
    [line] = done.lines
    assert "made, but the run without its overrides couldn't be made" in line and str(fault) in line
    [live] = records(runtime)
    with visit(runtime.paths) as db:
        request = queue.read(db, 1)
    assert request is not None and (request.status, request.run_id) == (queue.DONE, live.run_id)
    assert request.message is not None and str(fault) in request.message
    assert str(fault) in caplog.text


def test_a_shadow_run_that_cannot_be_priced_leaves_no_row_and_the_request_is_closed(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    enter(runtime, 9)
    ask(runtime, EARLY, "morning", at(10))

    def pricing(db: Any, paths: Any, config: Any, sims: Any, record: RunRecord, *more: Any) -> Any:
        if record.run_type == "shadow":
            raise SwishError("The markets are gone.")
        return price_run(db, paths, config, sims, record, *more)

    monkeypatch.setattr("swish.scheduler.projection_runs.price_run", pricing)
    assert work(runtime, clock, pieces).message == "1 made"
    assert [record.run_type for record in records(runtime)] == ["live"]
    with visit(runtime.paths) as db:
        request = queue.read(db, 1)
    assert request is not None and request.status == queue.DONE
    assert request.message == "The run without its overrides couldn't be made: The markets are gone."


def test_a_shadow_run_that_fails_the_pricing_checks_leaves_no_row(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock(at(10, 1))
    enter(runtime, 9)
    ask(runtime, EARLY, "morning", at(10))
    checked: list[object] = []

    def broken(*_: object) -> list[PricingCheck]:
        """The second pricing, which is the shadow run's, fails."""
        checked.append(None)
        return [PricingCheck("made up", ("broken",) if len(checked) == 2 else ())]

    monkeypatch.setattr("swish.pricer.price.check_projections", broken)
    assert work(runtime, clock, StandIns(clock)).message == "1 made"
    [live] = records(runtime)
    with visit(runtime.paths) as db:
        request = queue.read(db, 1)
    assert live.run_type == "live" and request is not None
    assert (request.status, request.run_id) == (queue.DONE, live.run_id)
    assert request.message is not None and "fails the pricing checks: made up" in request.message


def test_a_scored_run_stands_though_the_lane_stops_before_its_shadow(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At its time limit the lane ends with a word to nobody. The next start called the run missed, sent
    an alert and made a news run in its place, or made it a second time."""
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    enter(runtime, 9)
    ask(runtime, EARLY, "morning", at(10))

    def killed(*_: object) -> None:
        # The request has the run it was asked for while the shadow run is still to come.
        with visit(runtime.paths) as db:
            request = queue.read(db, 1)
        assert request is not None and request.status == queue.RUNNING
        assert request.run_id == records(runtime)[0].run_id
        raise Killed

    with monkeypatch.context() as patched, pytest.raises(Killed):
        patched.setattr(projection_runs._Shift, "_play_shadow", killed)
        work(runtime, clock, pieces)
    [live] = records(runtime)

    clock.time = at(10, 21)
    done = work(runtime, clock, pieces)
    assert done.message == "1 made"
    assert [record.run_id for record in records(runtime)] == [live.run_id] and len(pieces.simulated) == 1
    assert requests(runtime.paths) == [(EARLY, "morning", "done")]
    with visit(runtime.paths) as db:
        request = queue.read(db, 1)
    assert request is not None and request.run_id == live.run_id
    assert request.message == "The run without its overrides couldn't be made: the run lane stopped first."


@pytest.mark.parametrize("why", ["it is held", "it has worked long enough"])
def test_a_job_that_may_start_no_more_gives_up_the_shadow_runs_it_owes(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    enter(runtime, 9)
    ask(runtime, EARLY, "morning", at(10))
    simulate = pieces.simulate

    def until_then(*what: Any, **more: Any) -> Any:
        """While the scored run is played, a deploy asks for the live copy, or the time runs out."""
        if why == "it is held":
            monkeypatch.setattr(projection_runs, "held", lambda _: True)
        else:
            monkeypatch.setattr(projection_runs, "_seconds", lambda: float("inf"))
        return simulate(*what, **more)

    pieces.simulate = until_then  # type: ignore[method-assign]
    done = work(runtime, clock, pieces)

    [live] = records(runtime)
    assert live.run_type == "live" and len(pieces.simulated) == 1 and done.message == "1 made"
    with visit(runtime.paths) as db:
        request = queue.read(db, 1)
    assert request is not None and (request.status, request.run_id) == (queue.DONE, live.run_id)
    assert request.message == f"{queue.NO_SHADOW}: the run lane had to stop first."
    summary = queue.read_summary(runtime.paths)
    assert summary is not None and summary["open"] == []


def test_a_scored_run_that_fails_its_checks_has_no_shadow(runtime: Runtime) -> None:
    clock = FakeClock(at(10, 1))
    pieces = StandIns(clock)
    pieces.failing.add(EARLY)
    enter(runtime, 9)
    ask(runtime, EARLY, "morning", at(10))
    assert work(runtime, clock, pieces).message == "1 failed"
    assert [record.run_type for record in records(runtime)] == ["live"]


def test_both_runs_are_priced_by_the_pull_that_decides_the_scored_runs_flags(runtime: Runtime) -> None:
    """The pull is made 15 minutes after a morning run's cutoff, when both runs have been kept."""
    clock = FakeClock(at(10, 0, 20))
    pieces = StandIns(clock)
    enter(runtime, 9)
    ask(runtime, EARLY, "morning", at(10))
    work(runtime, clock, pieces)
    live, shadow = records(runtime)
    model = Model(pieces.simulations)
    total = model.fair(MARKETS["totals"])
    prices = two_sided("totals", total, -110, -110, US_BOOKS[:4])
    with visit(runtime.paths) as db:
        for snapshot_id, minutes in ((1, 15), (2, 75)):
            write_snapshot(
                db, snapshot_id, [replace(one, snapshot_id=snapshot_id) for one in prices],
                at(10) + timedelta(minutes=minutes), label="morning" if minutes == 15 else "interval",
                game_id=EARLY,
            )  # fmt: skip
        update(db, runtime.paths, runtime.settings.pricer, at(0), at(11, 16))
        edges = db.execute(
            "SELECT run_id, snapshot_id, count(*) FROM output.market_edges GROUP BY ALL ORDER BY ALL"
        ).fetchall()
    # The scored run is the game's newest too, so the later pull is set beside it and not its shadow.
    assert {(run_id, snapshot_id) for run_id, snapshot_id, _ in edges} == {
        (live.run_id, 1), (live.run_id, 2), (shadow.run_id, 1),
    }  # fmt: skip


def test_the_real_simulator_gives_a_shadow_the_run_it_would_have_been(runtime: Runtime) -> None:
    """With the simulator itself: the shadow run of a game with a player ruled out is, draw for draw, the
    run of the game had nothing been entered, and the two differ by the override alone."""
    context = stage_2_context()
    quick = runtime.settings.simulator.model_copy(update={"sims": 60})
    runtime = replace(runtime, settings=runtime.settings.model_copy(update={"simulator": quick}))
    chances = [value for value in context.of("B1") if value.player_id is not None]
    team_id, player_id = chances[0].team_id, chances[0].player_id
    enter(runtime, 9)

    def build(db: Any, paths: Any, registry: Any, game_id: str, cutoff: Any, **_how: Any) -> Context:
        entered = [Value("A6", "chance", team_id, player_id, 0.0)] if cutoff >= at(9) else []
        return replace(
            context, game=replace(context.game, game_id=game_id), cutoff=cutoff,
            values=(*context.values, *entered),
        )  # fmt: skip

    def means(record: RunRecord) -> list[tuple[Any, ...]]:
        with visit(runtime.paths) as db:
            return db.execute(
                "SELECT entity_type, entity_id, stat_name, period, mean, p50 FROM output.projections"
                " WHERE run_id = ? ORDER BY ALL",
                [record.run_id],
            ).fetchall()

    for hour in (8, 10):
        ask(runtime, EARLY, "morning" if hour == 10 else queue.NEWS, at(hour))
        projection_runs.run_projections(
            runtime,
            Ticking(at(hour)),
            build=build,
            rates=lambda db, paths, season, *, afresh=False: stand_in(),
        )
    before, live, shadow = records(runtime)
    assert (before.override_ids, live.override_ids, shadow.run_type) == ((), (1,), "shadow")
    assert means(shadow) == means(before) != means(live)
