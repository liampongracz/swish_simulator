"""Stage 3 with its layers off is stage 2, number for number, and with substitutions held until the
ball is dead (step S6) every second and every rare case still adds up."""

from dataclasses import fields, replace
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from swish.features import Value
from swish.features.context import make_value
from swish.models.benching import Benching
from swish.models.closing import Closing
from swish.models.foul_trouble import Trouble
from swish.simulator import files, loop, seeds, stage2
from swish.simulator.checks import all_passed, check
from swish.simulator.loop import LONGEST_WAIT, Trace
from swish.simulator.output import Simulations
from swish.simulator.rates import DEFENSIVE, OFFENSIVE, stand_in
from swish.simulator.record import (
    ACTUAL_ROTATION,
    ANCHOR,
    FEATURE_SWITCHES,
    HELD_SUBS,
    PLAYERS,
    RECONCILIATION,
    STAGE2_SWITCHES,
    STAGE3_LAYERS,
    SWITCHES,
    RunSettings,
)
from swish.simulator.rotation import (
    AWAY,
    HOME,
    ON_THE_FLOOR,
    QUARTER_STEPS,
    REGULATION_STEPS,
    STEP_SECONDS,
    Stint,
)
from swish.simulator.run import Actual, simulate
from tests.features.helpers import LAKERS
from tests.helpers import repo_paths
from tests.simulator.helpers import (
    AWAY_PLAYERS,
    CONFIG,
    HOME_PLAYERS,
    SEED,
    STAGE_3_VALUES,
    matchup,
    stage_2_context,
)
from tests.simulator.test_run import ACTUAL
from tests.simulator.test_stage2 import GAME_STATE_VALUES, GARBAGE_TIME_VALUES, SMALL, nights, played

SMALLER = SMALL.model_copy(update={"sims": 200})
# A real rotation that changes in the middle of a quarter: halfway through the first, and again two and
# a half minutes later.
MID_QUARTER = Actual(
    (
        Stint(0.0, 360.0, HOME_PLAYERS[:5], AWAY_PLAYERS[:5]),
        Stint(360.0, 510.0, HOME_PLAYERS[1:6], AWAY_PLAYERS[2:7]),
        Stint(510.0, 2880.0, HOME_PLAYERS[5:], AWAY_PLAYERS[5:]),
    )
)
# Everything of stage 2 that moves a game: its state, garbage time, early exits, a minutes cap, a
# player in doubt and each kind of night.
BUSY: tuple[Value, ...] = (
    *GAME_STATE_VALUES,
    *GARBAGE_TIME_VALUES[1:],
    make_value("B14", "per_minute", number=0.004, sample=800_000.0),
    Value("B12", "cap", team_id=LAKERS, player_id=1, number=20.0),
    Value("A2", "chance", team_id=LAKERS, player_id=7, number=0.5),
)
# And everything stage 3 reads, for its layers to be switched off with something in them.
LATER = (*BUSY, *STAGE_3_VALUES)
NIGHTLY = SMALLER.model_copy(
    update={
        "team_night_spread": 3.0,
        "game_pace_spread": 0.03,
        "game_night_spread": 4.85,
        "usage_night_spread": 0.1,
        "rebounding_night_spread": 0.1,
    }
)


def same_games(one: Simulations, other: Simulations) -> None:
    """Every array of two runs is the same to the last bit, whatever stage each says it is."""
    for part in fields(Simulations):
        if part.name in ("stage", "trace"):
            continue
        mine, its = getattr(one, part.name), getattr(other, part.name)
        if isinstance(mine, np.ndarray):
            assert its is not None and mine.dtype == its.dtype, part.name
            assert np.array_equal(mine, its), part.name
        elif part.name == "roster":
            assert np.array_equal(mine.player_ids, its.player_ids)
        else:
            assert mine == its, part.name


# With its layers off.


@pytest.mark.parametrize("off", [(), (ANCHOR, RECONCILIATION), (PLAYERS,)], ids=["held", "loose", "league"])
def test_stage_3_with_its_layers_off_is_stage_2_bit_for_bit(off: tuple[str, ...]) -> None:
    # Each stage plays from a context of its own: stage 2's hasn't what only stage 3 reads.
    second, third = (
        simulate(
            context, RunSettings(stage=context.stage, layers_off=layers_off, traced=20), NIGHTLY,
            league=stand_in(),
        )
        for context, layers_off in (
            (stage_2_context(*BUSY), off),
            (replace(stage_2_context(*LATER), stage=3), (*off, *STAGE3_LAYERS)),
        )
    )  # fmt: skip
    assert second.simulations.stage == 2 and third.simulations.stage == 3
    same_games(second.simulations, third.simulations)
    assert second.record.checks == third.record.checks
    one, other = (run.simulations.trace for run in (second, third))
    assert isinstance(one, Trace) and isinstance(other, Trace)
    assert np.array_equal(one.fives, other.fives)
    for name in one.columns:
        assert np.array_equal(one.column(name), other.column(name)), name


def test_stage_2_leaves_what_only_stage_3_reads() -> None:
    without, given = (
        simulate(stage_2_context(*values), RunSettings(stage=2), SMALLER, league=stand_in()).simulations
        for values in (BUSY, LATER)
    )
    same_games(without, given)


@pytest.mark.parametrize("actual", [ACTUAL, MID_QUARTER], ids=["at the half", "mid-quarter"])
def test_a_replay_is_the_same_at_stage_3_with_nothing_of_its_own_to_draw(actual: Actual) -> None:
    # A real game's rotation has each change where it was made, so nothing in it is held.
    second, third, off, on = (
        simulate(
            context, RunSettings(stage=stage, roster_mode=ACTUAL_ROTATION, layers_off=layers), SMALLER,
            league=stand_in(), actual=actual,
        ).simulations
        for context, stage, layers in (
            (stage_2_context(), 2, ()),
            (stage_2_context(), 3, ()),
            (stage_2_context(*STAGE_3_VALUES), 3, STAGE3_LAYERS),
            (stage_2_context(*STAGE_3_VALUES), 3, ()),
        )
    )  # fmt: skip
    same_games(second, third)
    same_games(second, off)
    assert not np.array_equal(second.points, on.points)


def test_the_layers_of_stage_3_are_switched_by_name_and_stage_2_has_none_of_them() -> None:
    assert set(SWITCHES) == {*STAGE2_SWITCHES, *FEATURE_SWITCHES, *STAGE3_LAYERS}
    assert HELD_SUBS in STAGE3_LAYERS and len(set(SWITCHES)) == len(SWITCHES)
    context = stage_2_context()
    assert not stage2.prepare(context, CONFIG, stand_in()).held_subs
    assert stage2.prepare(context, CONFIG, stand_in(), stage=3).held_subs
    assert not stage2.prepare(context, CONFIG, stand_in(), stage=3, off=(HELD_SUBS,)).held_subs
    # A layer whose numbers the context hasn't, or that isn't built yet, moves nothing.
    whole, without = (
        simulate(context, RunSettings(stage=3, layers_off=off), SMALLER, league=stand_in()).simulations
        for off in ((), STAGE3_LAYERS[1:])
    )
    same_games(whole, without)


def test_stage_3s_draws_come_last_and_from_a_stream_of_their_own() -> None:
    assert seeds.STREAMS[-1] == seeds.STAGE3
    # Holding a change draws nothing: the stream is as it was, whatever the seed it was given.
    drawn = seeds.stream(SEED, 0, seeds.STAGE3)
    before = drawn.bit_generator.state
    held = played(nights(50), 50, held_subs=True, stage3=drawn)
    assert drawn.bit_generator.state == before
    same_games(held, played(nights(50), 50, held_subs=True))


# Held substitutions.


def seconds_add_up(sims: Simulations) -> None:
    """Each team's players have five players' seconds for every second its game lasted, exactly."""
    assert all_passed(check(sims))
    seconds = sims.stat("seconds")
    expected = 14_400 + 1_500 * sims.overtimes.astype(int)
    assert np.array_equal(seconds.sum(axis=2), np.stack([expected, expected], axis=1))
    assert (seconds <= (expected // 5)[:, None, None]).all() and (seconds >= 0).all()


def test_a_stage_3_run_repeats_and_its_seconds_add_up() -> None:
    context = stage_2_context(*BUSY)
    made = simulate(context, RunSettings(stage=3), NIGHTLY, league=stand_in())
    assert made.record.checks_passed, made.record.checks
    sims = made.simulations
    assert sims.stage == 3 and sims.overtimes.max() > 0
    seconds_add_up(sims)
    assert (sims.started.sum(axis=2) == ON_THE_FLOOR).all()
    # A change is made at a whistle, not on the half minute.
    assert (sims.stat("seconds") % STEP_SECONDS != 0).mean() > 0.5
    again = simulate(context, RunSettings(stage=3), NIGHTLY, league=stand_in()).simulations
    same_games(sims, again)
    second = simulate(context, RunSettings(stage=2), NIGHTLY, league=stand_in()).simulations
    assert not np.array_equal(sims.stat("seconds"), second.stat("seconds"))


def test_a_kept_game_of_stage_3_reads_back(home: Path) -> None:
    made = simulate(stage_2_context(), RunSettings(stage=3, sims=100), SMALL, league=stand_in())
    folder = files.keep(repo_paths(home), made.simulations, made.record)
    back = files.read_simulations(folder)
    assert files.read_record(folder).stage == made.record.stage
    assert back.stage == 3 and back.digest() == made.simulations.digest()


def test_a_player_who_fouls_out_is_off_at_the_second_of_his_sixth_foul() -> None:
    sims = played(nights(600), 600, held_subs=True)
    seconds_add_up(sims)
    assert sims.fouled_out_at is not None and sims.short_handed is not None
    out_at = np.asarray(sims.fouled_out_at)
    out = out_at >= 0
    assert out.sum() > 20 and not sims.short_handed.any()
    assert np.array_equal(out, sims.stat("pf") == 6)
    assert np.array_equal(sims.stat("seconds")[out], out_at[out])
    assert (out_at[out] % STEP_SECONDS != 0).any()


def test_a_minutes_cap_is_never_passed_with_changes_held() -> None:
    caps = np.full((2, 10), np.inf)
    caps[HOME, 0], caps[AWAY, 1], caps[HOME, 2] = 600.0, 1200.0, 615.0
    sims = played(nights(300, caps=caps), 300, held_subs=True, fouls_out=False)
    seconds_add_up(sims)
    seconds = sims.stat("seconds")
    for team, place in ((HOME, 0), (AWAY, 1), (HOME, 2)):
        his = seconds[:, team, place]
        # He is stopped at the last half minute he can play out in full.
        assert his.max() <= caps[team, place] and his.min() > caps[team, place] - STEP_SECONDS


def test_a_player_sat_for_a_foul_and_an_emptied_bench_still_add_up() -> None:
    always = np.zeros((7, REGULATION_STEPS))
    always[2:6] = 1.0
    back = np.array([QUARTER_STEPS * (step // QUARTER_STEPS + 1) for step in range(REGULATION_STEPS)])
    chances = np.zeros((2, 1, REGULATION_STEPS))
    chances[:, :, 60:] = 0.2
    exits = np.random.default_rng(5).exponential(2400.0, (300, 2, 10))
    exits[:, :, 5:] = np.inf
    busy = nights(
        300, trouble=Trouble(always, back), benching=Benching(chances, np.array([0]), 8.0), exits=exits
    )
    sims = played(busy, 300, held_subs=True)
    seconds_add_up(sims)
    assert sims.emptied_at is not None and (np.asarray(sims.emptied_at) >= 60).any()
    # A foul sits a player at its own whistle, so fewer minutes go to those who foul early.
    calm = played(nights(300), 300, held_subs=True)
    gap = calm.stat("seconds")[:, :, :5].mean() - sims.stat("seconds")[:, :, :5].mean()
    assert gap > 60


class Watched(loop._Block):
    """A block that writes down each change of a five that wasn't at a period's start: its game and
    team, the second it was made, how long it had waited, and whether it came at a whistle."""

    changes: list[tuple[int, int, int, int, bool]]
    whistled: bool

    def __init__(self, *args: Any, **how: Any) -> None:
        super().__init__(*args, **how)
        self.changes, self.whistled = [], False

    def _whistle(self, games: np.ndarray) -> None:
        self.whistled = True
        super()._whistle(games)
        self.whistled = False

    def _change(self, games: np.ndarray, team: int, now: int | np.ndarray) -> None:
        waiting = self.waiting[games, team]
        for game, began, at in zip(games, waiting, np.broadcast_to(now, games.shape), strict=True):
            if began >= 0:
                self.changes.append((int(game), team, int(at), int(at - began), self.whistled))
        super()._change(games, team, now)


def test_a_change_waits_for_a_dead_ball_and_never_past_a_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    blocks: list[Watched] = []

    def watched(*args: Any, **how: Any) -> Watched:
        blocks.append(Watched(*args, **how))
        return blocks[-1]

    monkeypatch.setattr(loop, "_Block", watched)
    roster, _, rates = matchup()
    # No technical fouls, which the trace doesn't have a column for.
    rates = replace(rates, league=replace(rates.league, technicals=0.0))
    games = 100
    sims = loop.play(
        "made_up", rates, roster, nights(games), games,
        seeds.stream(SEED, 0, seeds.TIP), seeds.stream(SEED, 0, seeds.FLOOR),
        traced=games, held_subs=True, fouls_out=False,
    )  # fmt: skip
    changes = blocks[0].changes
    waited = np.array([change[3] for change in changes])
    at_whistle = np.array([change[4] for change in changes])
    assert (waited >= 0).all() and waited.max() <= LONGEST_WAIT
    # What no whistle came for in a minute is made on the half minute, and only then.
    assert (waited[~at_whistle] == LONGEST_WAIT).all()
    assert at_whistle.mean() > 0.5 and (~at_whistle).any()
    trace = sims.trace
    assert isinstance(trace, Trace)
    column = trace.column
    game, period, end = column("game"), column("period"), column("end_seconds")
    rebound = column("rebound")
    live = (
        (column("other_fouls") == 0)
        & ~column("is_shooting_foul").astype(bool)
        & (
            column("is_made").astype(bool)
            | column("is_live_turnover").astype(bool)
            | (((rebound == OFFENSIVE) | (rebound == DEFENSIVE)) & (column("fta") == 0))
        )
    )
    forced = {(change[0], change[1], change[2]) for change in changes if not change[4]}
    after_live = 0
    for one in range(games):
        rows = np.flatnonzero(game == one)
        for first, then in pairwise(rows):
            if period[first] != period[then] or not live[first]:
                continue
            for team, name in ((HOME, "home_five"), (AWAY, "away_five")):
                fives = column(name)
                if set(fives[first]) == set(fives[then]):
                    continue
                # The ball was live as the first chance ended, so the coach called time in the second.
                after_live += 1
                called = range(int(np.ceil(end[first] / 30)) * 30, int(end[then]) + 1, STEP_SECONDS)
                assert any((one, team, at) in forced for at in called)
    assert after_live > 0


def by_hand(games: int = 1, **how: Any) -> tuple[loop._Block, np.ndarray]:
    """A block of the made-up nights with changes held, for a test to step through itself."""
    roster, _, rates = matchup()
    tip, floor = seeds.stream(1, 0, seeds.TIP), seeds.stream(1, 0, seeds.FLOOR)
    block = loop._Block(
        rates, roster, nights(games, **how), games, tip, floor, traced=0, fouls_out=True, held_subs=True
    )
    return block, np.arange(games)


def first_change(block: loop._Block, alive: np.ndarray) -> int:
    """The first step of the first quarter the made-up plan wants another five at."""
    fives = [set(block._planned(alive, HOME, step)[0].tolist()) for step in range(QUARTER_STEPS)]
    return next(step for step in range(1, QUARTER_STEPS) if fives[step] != fives[0])


def test_a_minute_of_live_play_forces_a_change_and_every_second_is_counted_once() -> None:
    block, alive = by_hand()
    change = first_change(block, alive)
    for step in range(change + 2):
        block._want(alive, step, step * STEP_SECONDS, opens=step == 0)
        assert set(block.lineup[0, HOME].tolist()) == {0, 1, 2, 3, 4}, step
    assert block.waiting[0, HOME] == change * STEP_SECONDS
    # A minute after the change was wanted, with no whistle since.
    now = change * STEP_SECONDS + LONGEST_WAIT
    block._want(alive, change + 2, now, opens=False)
    assert set(block.lineup[0, HOME].tolist()) == set(block.wanted[0, HOME].tolist()) != {0, 1, 2, 3, 4}
    assert block.waiting[0, HOME] == loop._NOT_WAITING
    seconds = block.box[0, HOME, :, loop._SEC]
    assert seconds.tolist() == [now] * 5 + [0] * 5


def test_a_spell_the_rotation_has_is_played_where_no_whistle_came_in_time() -> None:
    block, alive = by_hand()
    block._want(alive, 0, 0, opens=True)
    first = set(block.lineup[0, HOME].tolist())
    change = first_change(block, alive)
    block._want(alive, change, change * STEP_SECONDS, opens=False)
    second = set(block.wanted[0, HOME].tolist())
    assert block.waiting[0, HOME] >= 0 and set(block.lineup[0, HOME].tolist()) == first != second
    # The rotation has the first five back on before the ball was dead: the second plays a half minute,
    # and only then does the change back wait.
    block._want(alive, 0, (change + 1) * STEP_SECONDS, opens=False)
    assert set(block.lineup[0, HOME].tolist()) == second
    assert block.waiting[0, HOME] == loop._NOT_WAITING
    block._want(alive, 0, (change + 2) * STEP_SECONDS, opens=False)
    assert set(block.lineup[0, HOME].tolist()) == second
    assert block.waiting[0, HOME] == (change + 2) * STEP_SECONDS
    # The time is the five's that had the floor.
    seconds = block.box[0, HOME, :, loop._SEC]
    assert seconds.sum() == 5 * (change + 2) * STEP_SECONDS
    assert all(seconds[one] == STEP_SECONDS for one in second - first)


def test_a_change_back_with_one_of_its_five_done_since_is_no_spell_to_play() -> None:
    block, alive = by_hand()
    block._want(alive, 0, 0, opens=True)
    first = set(block.lineup[0, HOME].tolist())
    change = first_change(block, alive)
    block._want(alive, change, change * STEP_SECONDS, opens=False)
    [comes_on] = sorted(set(block.wanted[0, HOME].tolist()) - first)[:1]
    block.done[0, HOME, comes_on] = True
    block._want(alive, 0, (change + 1) * STEP_SECONDS, opens=False)
    assert set(block.lineup[0, HOME].tolist()) == first
    assert block.waiting[0, HOME] == loop._NOT_WAITING


# A sub who waits gives way to what the end of a period and the game's events call for. The fourth
# quarter's steps begin at 72. The made-up plan sends place 9 on for place 4 at step 76, and place 4 back
# on at step 84.


def test_a_sub_who_waits_gives_way_to_the_five_of_the_last_half_minute() -> None:
    last = (QUARTER_STEPS - 1) * STEP_SECONDS
    # The rotation has the first five back on, or a five that is neither.
    for step, five in ((72, {0, 1, 2, 3, 4}), (84, {0, 1, 4, 7, 8})):
        block, alive = by_hand()
        block.period = 4
        block._want(alive, 72, 0, opens=True)
        block._want(alive, 76, last - STEP_SECONDS, opens=False)
        assert set(block.wanted[0, HOME].tolist()) == {0, 1, 2, 3, 9} and block.waiting[0, HOME] >= 0
        block._want(alive, step, last, opens=False)
        assert set(block.lineup[0, HOME].tolist()) == set(block.wanted[0, HOME].tolist()) == five
        assert block.waiting[0, HOME] == loop._NOT_WAITING


@pytest.mark.parametrize("holds", [True, False], ids=["holds", "plays on"])
def test_a_sub_who_waits_gives_way_to_the_closing_five(holds: bool) -> None:
    late = np.array([0, 1, 2, 5, 6])
    block, alive = by_hand(closing=late, rule=Closing((), late[None], np.ones(1), 5.0, 77), holds=holds)
    block.period = 4
    block._want(alive, 72, 0, opens=True)
    block._want(alive, 76, 120, opens=False)
    assert set(block.wanted[0, HOME].tolist()) == {0, 1, 2, 3, 9} and block.waiting[0, HOME] == 120
    # The finish is close from the next half minute on. A team that plays on has its rotation's five
    # there still, and its sub goes on waiting.
    block._want(alive, 77, 150, opens=False)
    assert block.closing[0, HOME]
    assert set(block.lineup[0, HOME].tolist()) == {0, 1, 2, 3, 4}
    five = set(late.tolist()) if holds else {0, 1, 2, 3, 9}
    assert set(block.wanted[0, HOME].tolist()) == five
    # The team has waited since the first change was wanted, and stops for the five it wants now.
    assert block.waiting[0, HOME] == 120
    block._want(alive, 78, 180, opens=False)
    assert set(block.lineup[0, HOME].tolist()) == five


def emptying(first_step: int) -> Benching:
    """A bench that is emptied for certain from a step on, at a margin of ten or more, and whose
    regulars are back under eight."""
    chances = np.zeros((2, 1, REGULATION_STEPS))
    chances[:, :, first_step:] = 1.0
    return Benching(chances, np.array([10]), 8.0)


def test_a_sub_who_waits_gives_way_to_an_emptied_bench() -> None:
    block, alive = by_hand(benching=emptying(85))
    block.period = 4
    block.score[:, HOME] = 20
    block._want(alive, 83, 0, opens=True)
    before = {0, 1, 7, 8, 9}
    assert set(block.lineup[0, HOME].tolist()) == before
    block._want(alive, 84, 30, opens=False)
    assert set(block.wanted[0, HOME].tolist()) == {0, 1, 4, 7, 8} and block.waiting[0, HOME] == 30
    block._want(alive, 85, 60, opens=False)
    assert block.emptied[0, HOME]
    assert set(block.lineup[0, HOME].tolist()) == before
    assert set(block.wanted[0, HOME].tolist()) == {5, 6, 7, 8, 9} and block.waiting[0, HOME] == 30
    block._want(alive, 86, 90, opens=False)
    assert set(block.lineup[0, HOME].tolist()) == {5, 6, 7, 8, 9}


def test_an_emptied_bench_that_waits_gives_way_to_the_regulars() -> None:
    block, alive = by_hand(benching=emptying(77))
    block.period = 4
    block.score[:, HOME] = 20
    block._want(alive, 76, 0, opens=True)
    regulars = {0, 1, 2, 3, 9}
    assert set(block.lineup[0, HOME].tolist()) == regulars
    block._want(alive, 77, 30, opens=False)
    assert set(block.wanted[0, HOME].tolist()) == {5, 6, 7, 8, 9} and block.waiting[0, HOME] == 30
    # The other team is back in it before the ball was dead: the bench has no spell to play.
    block.score[:, HOME] = 5
    block._want(alive, 78, 60, opens=False)
    assert not block.emptied[0, HOME]
    assert set(block.lineup[0, HOME].tolist()) == set(block.wanted[0, HOME].tolist()) == regulars
    assert block.waiting[0, HOME] == loop._NOT_WAITING


def test_the_second_a_chance_ends_at_is_never_before_the_last_count_or_past_the_horn() -> None:
    block, alive = by_hand(3)
    block.period = 4
    block._want(alive, 72, 0, opens=True)
    block._count(alive, AWAY, 100)
    block.ends[:] = 98.7, 300.4, 733.0
    assert block._now(alive).tolist() == [100, 300, 720]
    assert block._now(alive[1:]).tolist() == [300, 720]
    block._count(alive, HOME, block._now(alive))
    assert block.box[:, HOME, :, loop._SEC].sum(axis=1).tolist() == [500, 1500, 3600]
    # An overtime is five minutes.
    block.period, block.counted_to[:] = 5, 0
    assert block._now(alive).tolist() == [99, 300, 300]


def test_a_change_for_the_last_half_minute_of_a_period_is_made_at_once() -> None:
    block, alive = by_hand()
    block.period = 1
    block._want(alive, 0, 0, opens=True)
    change = first_change(block, alive)
    last = (QUARTER_STEPS - 1) * STEP_SECONDS
    block._want(alive, change, last, opens=False)
    assert set(block.lineup[0, HOME].tolist()) == set(block.wanted[0, HOME].tolist())
    assert block.waiting[0, HOME] == loop._NOT_WAITING
    assert block.box[0, HOME, :, loop._SEC].sum() == 5 * last


def test_a_period_break_makes_the_change_that_waits() -> None:
    block, alive = by_hand()
    block._want(alive, 0, 0, opens=True)
    change = first_change(block, alive)
    block._want(alive, change, change * STEP_SECONDS, opens=False)
    assert block.waiting[0, HOME] == change * STEP_SECONDS
    block.end_period(alive, 720.0)
    assert (block.waiting == loop._NOT_WAITING).all() and not block.counted_to.any()
    assert (block.box[0, :, :, loop._SEC].sum(axis=1) == 5 * 720).all()
    block._want(alive, QUARTER_STEPS, 0, opens=True)
    opening = block._planned(alive, HOME, QUARTER_STEPS)
    assert np.array_equal(block.lineup[:, HOME], opening)
    assert (block.waiting == loop._NOT_WAITING).all()


def test_a_sixth_foul_sends_him_off_at_its_whistle_and_makes_the_change_that_waits() -> None:
    block, alive = by_hand(2)
    block._want(alive, 0, 0, opens=True)
    change = first_change(block, alive)
    began = change * STEP_SECONDS
    block._want(alive, change, began, opens=False)
    wanted = set(block.wanted[0, HOME].tolist())
    stays = min(wanted & {0, 1, 2, 3, 4})
    block.at = change
    block.box[0, HOME, stays, loop._PF] = 5
    block.ends[:] = began + 7.4
    block._foul(np.array([0]), np.array([HOME]), np.array([stays]), None)
    block._whistle(np.array([0]))
    assert block.fouled_out_at[0, HOME, stays] == began + 7 == block.box[0, HOME, stays, loop._SEC]
    five = set(block.lineup[0, HOME].tolist())
    assert stays not in five and len(five) == ON_THE_FLOOR and wanted - {stays} < five
    # The other game had no whistle, and its change still waits.
    assert set(block.lineup[1, HOME].tolist()) == {0, 1, 2, 3, 4}
    assert block.waiting[1, HOME] == began
