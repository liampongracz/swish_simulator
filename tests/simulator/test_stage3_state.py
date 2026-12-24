"""The team fouls the loop keeps at stage 3 and what a game's state does with them: the penalty, fouls
on purpose, the clock late in a game and two-for-ones. The rare states are set up by hand."""

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from typing import Any

import numpy as np
import pytest

from swish.features import Value
from swish.features import penalty as features
from swish.features.tables import Given
from swish.features.tables import given as table_given
from swish.models.penalty import Standings
from swish.simulator import loop, output, seeds, stage2
from swish.simulator.checks import all_passed, check
from swish.simulator.loop import END_TYPES, Trace
from swish.simulator.output import Simulations
from swish.simulator.rates import START_TYPES, LeagueRates, at_league_rates
from swish.simulator.record import (
    END_OF_PERIOD,
    FLOW,
    LATE_GAME,
    PENALTY,
    SECOND_CHANCES,
    STAGE3_LAYERS,
    RunSettings,
)
from swish.simulator.rotation import AWAY, HOME
from swish.simulator.run import simulate
from swish.simulator.stage3 import Stage3, stage3_of
from tests.features.helpers import LAKERS, NUGGETS
from tests.models.test_other_fouls import values as other_fouls
from tests.simulator.helpers import (
    CONFIG,
    PENALTY_VALUES,
    SEED,
    STAGE_3_VALUES,
    by_start,
    matchup,
    played,
    stage_2_context,
    stretched,
    the_penalty,
)
from tests.simulator.test_stage2 import SMALL

TEAMS = (NUGGETS, LAKERS)
# One of the loop's own functions, and a test's in its place.
Loop = Callable[..., Any]
Watch = Callable[..., Any]
FREE_THROWS, TURNOVER = END_TYPES.index("free_throws"), END_TYPES.index("turnover")
DEAD_BALL, MADE, BOARD = (START_TYPES.index(one) for one in ("dead_ball", "made_shot", "defensive_rebound"))
EVERY = (FLOW, SECOND_CHANCES, END_OF_PERIOD, PENALTY, LATE_GAME)


def only(*layers: str) -> Stage3:
    """What the made-up context says of these layers of stage 3 and no others."""
    off = [one for one in EVERY if one not in layers]
    return stage3_of(stage_2_context(*STAGE_3_VALUES), TEAMS, by_start(), off)


def put(
    later: Stage3,
    *,
    period: int,
    left: float,
    margin: int = 0,
    games: int = 4000,
    fouls: tuple[int, int] = (0, 0),
    began: int = MADE,
    league: LeagueRates | None = None,
) -> tuple[loop._Block, np.ndarray]:
    """A block of games in the same spot, as Denver's possession starts with ``left`` seconds left in
    the period, ``margin`` points ahead. ``fouls`` are the Lakers' in the period and those of them
    in its last two minutes."""
    roster, plan, _ = matchup()
    rates = at_league_rates(league or by_start(), roster.places)
    tip, floor, stage3 = (seeds.stream(SEED, 0, name) for name in (seeds.TIP, seeds.FLOOR, seeds.STAGE3))
    block = loop._Block(rates, roster, plan, games, tip, floor, 0, True, later=later, stage3=stage3)
    every = np.arange(games)
    for _ in range(period):
        block.start_period(every, np.zeros(games, dtype=int))
    block.lineup[:, :] = np.arange(5)
    block.starts[:] = block.horn - left
    block.began[:] = began
    block.score[:, HOME] = 100 + margin
    block.score[:, AWAY] = 100
    block.team_fouls[:, AWAY], block.late_fouls[:, AWAY] = fouls
    return block, every


def columns(sims: Simulations, *names: str) -> tuple[np.ndarray, ...]:
    assert isinstance(sims.trace, Trace)
    return tuple(sims.trace.column(name) for name in names)


# The penalty.


def test_a_foul_gives_free_throws_by_the_fouls_before_it() -> None:
    sims = played(
        3000, traced=3000, rates=at_league_rates(by_start(), matchup()[0].places), later=only(PENALTY)
    )
    assert all_passed(check(sims))
    game, period, offense, start, end, kind, shooting, others, fta = columns(
        sims, "game", "period", "offense", "start_seconds", "end_seconds", "end_type", "is_shooting_foul",
        "other_fouls", "fta",
    )  # fmt: skip
    order = np.lexsort((end, start, period, game))
    seen: dict[tuple[bool, bool, int, int], list[int]] = {}
    fouls = {HOME: [0, 0], AWAY: [0, 0]}
    at = (-1, -1)
    for row in order:
        if (game[row], period[row]) != at:
            at = (int(game[row]), int(period[row]))
            fouls = {HOME: [0, 0], AWAY: [0, 0]}
        overtime, horn = at[1] > 4, 300.0 if at[1] > 4 else 720.0
        mine = fouls[1 - int(offense[row])]
        late = bool(horn - start[row] <= 120)
        give = features.to_give(overtime, late, *mine)
        sent = kind[row] == FREE_THROWS and not shooting[row]
        spot = seen.setdefault((overtime, late, min(mine[0], 6), min(mine[1], 2)), [0, 0])
        spot[0] += int(sent)
        spot[1] += int(others[row])
        # In the made-up league a foul not on a shot gives free throws in the penalty and never out of
        # it, so the loop's own count of the fouls has to be this one on every chance.
        assert not (sent and give > 0) and not (others[row] and give == 0)
        if sent:
            assert fta[row] in (1, 2, 3)
        charged = int(sent) + int(shooting[row]) + int(others[row])
        mine[0] += charged
        mine[1] += charged * bool(horn - end[row] <= 120)
    # The fifth foul of a quarter is the first that does, and the fourth of an overtime, and the second
    # of the last two minutes of either, however few there were before.
    for spot_of, gives in (
        ((False, False, 3, 0), False), ((False, False, 4, 0), True),
        ((True, False, 2, 0), False), ((True, False, 3, 0), True),
        ((False, True, 1, 0), False), ((False, True, 2, 1), True),
        ((True, True, 0, 0), False), ((True, True, 1, 1), True),
    ):  # fmt: skip
        sent_there, others_there = seen[spot_of]
        assert (sent_there > 0) == gives and (others_there > 0) != gives, spot_of


def test_a_defense_in_the_penalty_fouls_as_the_league_does_there() -> None:
    """One and a half times as often as with a foul to give, in the made-up league."""
    league = by_start()
    share = {}
    for give, fouls in ((True, (0, 0)), (False, (4, 0))):
        block, every = put(only(PENALTY), period=2, left=400.0, games=40_000, fouls=fouls)
        block.begin(every)
        chance = block._at_league_rates(every, block.ball, block.floor.random((every.size, 28)))
        assert not (chance.trip.any() if give else chance.another.any())
        share[give] = float((chance.trip | chance.another).mean())
    trips = (1 - league.team_turnover - league.lost) * (1 - league.turnover) * league.trip
    usual = league.other_fouls + trips
    table = the_penalty()
    for give, side in ((True, table.out_of_penalty), (False, table.in_penalty)):
        odds = usual / (1 - usual) * side.relative
        assert share[give] == pytest.approx(odds / (1 + odds), abs=0.006), give


def with_the_clock(by_clock: Mapping[tuple[int, int], tuple[float, float]]) -> list[Value | Given]:
    """What the made-up context says of stage 3, with fouls that go by the clock."""
    rest = [one for one in STAGE_3_VALUES if one not in PENALTY_VALUES]
    return [*rest, table_given("H3", the_penalty(by_clock=by_clock))]


def test_a_defense_fouls_less_as_a_game_begins() -> None:
    """By what the league's clock says, on a shot and off it, and in no other stretch."""
    context = stage_2_context(*with_the_clock({(1, 0): (-1.0, -1.0)}))
    later = stage3_of(context, TEAMS, by_start(), [one for one in EVERY if one != PENALTY])
    share = {}
    for left in (700.0, 400.0):
        block, every = put(later, period=1, left=left, games=40_000)
        block.begin(every)
        chance = block._at_league_rates(every, block.ball, block.floor.random((every.size, 28)))
        share[left] = [float(one.mean()) for one in (chance.fouled, chance.trip | chance.another)]
    for early, after in zip(share[700.0], share[400.0], strict=True):
        assert early / (1 - early) == pytest.approx(np.exp(-1.0) * after / (1 - after), rel=0.12)


def watched_run(
    monkeypatch: pytest.MonkeyPatch,
    sims: int,
    name: str,
    watch: Watch,
    values: Sequence[Value | Given] = STAGE_3_VALUES,
) -> Simulations:
    """A run from the players' own rates, with ``watch`` called around the loop's function ``name``."""
    usual = getattr(loop._Block, name)
    monkeypatch.setattr(loop._Block, name, lambda self, *given: watch(self, usual, *given))
    # With the fouls not on a shot, which the made-up context leaves out.
    context = stage_2_context(*values, *other_fouls())
    settings = SMALL.model_copy(update={"sims": sims})
    run = simulate(context, RunSettings(stage=3), settings, league=by_start())
    assert run.record.checks_passed
    return run.simulations


def test_only_the_fouls_the_penalty_counts_are_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    offenses, defenses = [], []

    def watch(
        block: loop._Block, count: Loop, rule: Standings, games: np.ndarray, chance: loop._Chance
    ) -> None:
        before = block.team_fouls[games]
        count(block, rule, games, chance)
        added, each = block.team_fouls[games] - before, np.arange(games.size)
        offenses.append(np.column_stack([chance.own, chance.turned, added[each, chance.offense]]))
        defenses.append(np.column_stack([chance.whistled, chance.another, added[each, chance.defense]]))

    watched_run(monkeypatch, 100, "_count_fouls", watch)
    own, turned, added = np.concatenate(offenses).T
    # The offense's loose-ball foul is one toward the penalty, and its charge is a turnover instead.
    assert (own * turned).sum() > 50 and (own * (1 - turned)).sum() > 50
    assert np.array_equal(added, own * (1 - turned))
    shooting, another, added = np.concatenate(defenses).T
    assert np.array_equal(added, shooting + another)


def test_the_players_fouls_go_by_the_standing_and_by_purpose(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []

    def watch(
        block: loop._Block, draw: Loop, players: object, games: np.ndarray, *more: np.ndarray
    ) -> loop._Chance:
        chance: loop._Chance = draw(block, players, games, *more)
        left, defense = block.horn - block.starts[games], chance.defense
        give = [
            features.to_give(block.period > 4, bool(one <= 120), int(fouls), int(late))
            for one, fouls, late in zip(
                left, block.team_fouls[games, defense], block.late_fouls[games, defense], strict=True
            )
        ]
        seen.append(
            np.column_stack(
                [give, block.on_purpose[games], chance.trip, chance.another, chance.stopped, chance.shots,
                 chance.shot, chance.kept]
            )
        )  # fmt: skip
        return chance

    watched_run(monkeypatch, 400, "_of_the_players", watch)
    give, purpose, trip, another, stopped, shots, shot, kept = np.concatenate(seen).T
    # In this league a foul gives free throws in the penalty alone, on purpose or not.
    assert np.array_equal(trip, another * (give == 0)) and (trip > 0).any()
    assert np.array_equal(stopped, purpose * (give > 0)) and stopped.sum() > 20
    on_purpose = purpose == 1
    assert (another[on_purpose] == 1).all() and not shot[on_purpose].any()
    assert (shots[on_purpose & (give == 0)] == 2).all() and (kept[stopped == 1] == 1).all()
    # The league has 0.1 of such a foul over every standing, and here half as many again in the penalty.
    usual = ~on_purpose & (shots >= 0)
    rate = [another[usual & into].mean() for into in (give == 0, give > 0)]
    assert rate[0] / rate[1] > 1.2


def test_the_players_shooting_fouls_go_by_the_clock_too(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []

    def watch(
        block: loop._Block, draw: Loop, players: object, games: np.ndarray, *more: np.ndarray
    ) -> loop._Chance:
        chance: loop._Chance = draw(block, players, games, *more)
        seen.append(np.column_stack([np.full(games.size, block.period), chance.shot, chance.fouled]))
        return chance

    # In the first quarter a try has a seventh of the odds of a foul on it, and after it the usual.
    clock = with_the_clock({(1, one): (-2.0, 0.0) for one in range(3)})
    watched_run(monkeypatch, 200, "_of_the_players", watch, clock)
    period, shot, fouled = np.concatenate(seen).T
    share = [fouled[(shot == 1) & which].mean() for which in (period == 1, period > 1)]
    odds = [one / (1 - one) for one in share]
    assert odds[0] == pytest.approx(np.exp(-2.0) * odds[1], rel=0.25)


# Fouls on purpose.


def test_a_team_down_three_with_half_a_minute_left_fouls_on_purpose() -> None:
    block, every = put(only(LATE_GAME), period=4, left=30.0, margin=3)
    block.begin(every)
    fouled = block.on_purpose[every]
    # The Lakers' coach has the league's habit: 0.6 of such chances, after two seconds on average.
    assert fouled.mean() == pytest.approx(0.6, abs=0.03)
    took = (block.ends - block.starts)[fouled]
    assert took.mean() == pytest.approx(2.0, abs=0.12) and took.max() <= 6.0
    for spot in (
        {"period": 4, "left": 30.0, "margin": -3},
        {"period": 4, "left": 90.0, "margin": 3},
        {"period": 4, "left": 30.0, "margin": 20},
        {"period": 3, "left": 30.0, "margin": 3},
    ):
        block, every = put(only(LATE_GAME), games=500, **spot)  # type: ignore[arg-type]
        block.begin(every)
        assert not block.on_purpose.any(), spot
    # An overtime is as a fourth quarter.
    block, every = put(only(LATE_GAME), period=5, left=30.0, margin=3)
    block.begin(every)
    assert block.on_purpose.mean() == pytest.approx(0.6, abs=0.03)


def test_nobody_fouls_on_purpose_or_milks_the_clock_with_both_benches_in() -> None:
    for garbage in (False, True):
        block, every = put(only(LATE_GAME), period=4, left=30.0, margin=3, games=500)
        block.emptied[:] = garbage
        block.begin(every)
        assert block.on_purpose.any() != garbage
        block, every = put(only(LATE_GAME), period=4, left=200.0, margin=3, games=500)
        block.emptied[:] = garbage
        pace = block._game_pace(every)
        assert pace is not None and np.allclose(pace, 1.0 if garbage else 1.15)


def test_a_foul_on_purpose_in_the_penalty_is_two_free_throws() -> None:
    block, every = put(only(LATE_GAME), period=4, left=30.0, margin=3, fouls=(2, 1))
    block.begin(every)
    fouled = every[block.on_purpose]
    block._chance(fouled)
    shots = block.box[fouled, HOME, :, loop._FTA].sum(axis=1)
    assert np.isin(shots, (2, 3)).all() and (shots == 2).mean() > 0.95  # A technical foul adds one.
    assert (block.box[fouled, AWAY, :, loop._PF].sum(axis=1) == 1).all()
    assert not block.goes_on.any() and not block.box[fouled, :, :, loop._FGA].any()
    # The Lakers have the ball next, but for the offensive rebounds of a missed second shot.
    assert 0.9 < (block.ball[fouled] == AWAY).mean() < 1.0


def test_a_foul_on_purpose_with_one_to_give_keeps_the_ball_and_comes_again() -> None:
    block, every = put(only(LATE_GAME), period=4, left=30.0, margin=3, fouls=(2, 0), began=BOARD)
    block.begin(every)
    fouled = every[block.on_purpose]
    possessions = block.possessions.copy()
    block._chance(fouled)
    lines = block.box[fouled].sum(axis=(1, 2))
    assert (lines[:, loop._PF] == 1).all() and not lines[:, [loop._FGA, loop._TOV]].any()
    assert (block.ball[fouled] == HOME).all() and not block.fresh[fouled].any()
    assert (block.began[fouled] == DEAD_BALL).all() and block.goes_on[fouled].all()
    assert np.array_equal(block.possessions, possessions)
    # It was the one to give, so the next gives free throws, and the defense that needs the ball back
    # commits it as often as the league's do.
    assert (block.late_fouls[fouled, AWAY] == 1).all()
    block.starts[fouled] = block.ends[fouled]
    block.begin(fouled)
    assert not block.goes_on.any()
    assert block.on_purpose[fouled].mean() == pytest.approx(0.7, abs=0.03)
    again = fouled[block.on_purpose[fouled]]
    block._chance(again)
    assert (block.box[again, HOME, :, loop._FTA].sum(axis=1) >= 2).all()


def test_the_other_chances_of_such_a_spot_have_the_leagues_later_fouls() -> None:
    share = {}
    for margin in (3, -3):
        block, every = put(only(PENALTY, LATE_GAME), period=4, left=30.0, margin=margin, games=40_000)
        block.begin(every)
        others = every[~block.on_purpose]
        chance = block._at_league_rates(others, block.ball[others], block.floor.random((others.size, 28)))
        share[margin] = float((chance.trip | chance.another).mean())
    # Two in ten where the defense is behind. With the ball a team behind isn't chased, and its chances
    # have what they do in the rest of a period with a foul to give.
    assert share[3] == pytest.approx(0.2, abs=0.01)
    assert share[-3] < 0.12


def test_a_chance_that_goes_on_is_one_chance_of_the_trace() -> None:
    later = Stage3(late=only(LATE_GAME).late, rule=only(LATE_GAME).rule, ends=only(END_OF_PERIOD).ends)
    sims = played(1500, traced=1500, later=later)
    assert all_passed(check(sims))
    game, period, offense, start, end, fresh, others = columns(
        sims, "game", "period", "offense", "start_seconds", "end_seconds", "starts_possession", "other_fouls"
    )
    counted = np.zeros((1500, 2), dtype=int)
    np.add.at(counted, (game.astype(int), offense.astype(int)), fresh.astype(int))
    assert sims.possessions is not None
    assert np.array_equal(sims.possessions.sum(axis=2), counted)
    # The chances lie end to end, and some hold more than one of the fouls.
    order = np.lexsort((end, start, period, game))
    same = (np.diff(game[order]) == 0) & (np.diff(period[order]) == 0)
    assert np.allclose(start[order][1:][same], end[order][:-1][same])
    assert (others >= 2).any()


# The clock.


def test_a_team_ahead_takes_longer_late_and_one_behind_less() -> None:
    for layers in ((LATE_GAME,), (FLOW, LATE_GAME)):
        took = {}
        for name, margin, left in (("ahead", 5, 200.0), ("behind", -5, 200.0), ("before", 5, 500.0)):
            block, every = put(only(*layers), period=4, left=left, margin=margin, games=20_000)
            block.begin(every)
            took[name] = float((block.ends - block.starts).mean())
        assert took["ahead"] / took["before"] == pytest.approx(1.15, abs=0.02), layers
        assert took["behind"] / took["before"] == pytest.approx(0.9, abs=0.02), layers


def test_each_quarters_first_chances_take_what_the_league_has_them_take() -> None:
    for layers in ((LATE_GAME,), (FLOW, LATE_GAME)):
        given = only(*layers)
        assert given.late is not None
        slower = replace(
            given.late, quarter_pace=np.array([0.9, 1.0, 1.1]), fourth_pace=np.array([1.0, 1.1, 1.2])
        )
        given = replace(given, late=slower)

        def took(period: int, margin: int, *, fresh: bool = True, given: Stage3 = given) -> float:
            block, every = put(given, period=period, left=500.0, margin=margin, games=20_000)
            block.fresh[:] = fresh
            block.begin(every)
            return float((block.ends - block.starts).mean())

        usual = took(2, 0)
        # The margin matters in the fourth quarter alone, and a chance after the first is the league's.
        for period, margin, times in ((1, 5, 0.9), (3, -5, 1.1), (4, -5, 1.0), (4, 0, 1.1), (4, 25, 1.2)):
            assert took(period, margin) / usual == pytest.approx(times, abs=0.02), (layers, period, margin)
        assert took(1, 0, fresh=False) / usual == pytest.approx(1.0, abs=0.02), layers


def test_a_quarters_pace_leaves_transition_and_the_shot_clock_as_they_were() -> None:
    given = only(FLOW, LATE_GAME)
    assert given.late is not None
    for period, margin in ((1, 0), (4, 5)):
        found = []
        for times in (0.9, 1.0, 1.2):
            late = replace(given.late, quarter_pace=np.full(3, times), fourth_pace=np.full(3, times))
            block, every = put(replace(given, late=late), period=period, left=500.0, margin=margin)
            block.began[:] = BOARD
            block.running[:] = every % 2 == 0
            block.begin(every)
            found.append(((block.ends - block.starts) / times, block.band.copy(), block.running.copy()))
        for seconds, band, running in found:
            assert np.allclose(seconds, found[1][0])
            assert np.array_equal(band, found[1][1]) and np.array_equal(running, found[1][2])
        assert np.unique(found[1][1]).size > 1


def test_quarters_of_their_own_pace_leave_a_game_as_many_possessions() -> None:
    given = only(LATE_GAME)
    assert given.late is not None
    even = replace(
        given.late, fouled=np.zeros_like(given.late.fouled), pace=np.ones(3), milk=np.ones(2),
        two_for_one=np.full_like(given.late.two_for_one, 0.5), twos=np.ones(2),
    )  # fmt: skip
    slower = replace(
        even, quarter_pace=np.array([0.95, 0.98, 1.0]), fourth_pace=np.full(3, 1.07), pace=np.full(3, 1.07)
    )
    held = []
    for late in (even, slower):
        sims = played(1500, later=replace(given, late=late))
        assert sims.possessions is not None
        held.append(sims.possessions.sum(axis=1).mean(axis=0)[:4])
    before, after = held
    assert (np.diff(after) < 0).all() and after[3] / before[3] == pytest.approx(1 / 1.06, abs=0.015)
    assert after.sum() / before.sum() == pytest.approx(1.0, abs=0.006)


@pytest.mark.parametrize("began", [MADE, BOARD], ids=["made shot", "rebound"])
@pytest.mark.parametrize("layers", [(LATE_GAME,), (FLOW, LATE_GAME)], ids=["pace", "flow"])
@pytest.mark.parametrize("league", [by_start(), stretched()], ids=["", "stretched"])
def test_a_quarters_last_two_for_one_is_taken_as_often_as_the_coach_does(
    league: LeagueRates, layers: Collection[str], began: int
) -> None:
    def in_time(period: int, left: float) -> float:
        block, every = put(only(*layers), period=period, left=left, games=20_000, began=began, league=league)
        if FLOW in layers and began == BOARD:
            block.running[:] = block.stage3.random(every.size) < 0.4  # type: ignore[union-attr]
        block.begin(every)
        if FLOW in layers:
            length = (block.ends - block.starts) / block.rates.scale
            assert np.array_equal(block.running, (length <= 8.0 + 1e-9) & (began == BOARD))
        return float((block.horn - block.ends >= 26.0).mean())

    # Half of the league's go for two with 32 seconds left, and Denver 1.4 times as many. In the fourth
    # quarter nobody thinks of it, and with 50 seconds left there is no hurry.
    assert in_time(1, 32.0) == pytest.approx(0.7, abs=0.015)
    assert in_time(3, 32.0) == pytest.approx(0.7, abs=0.015)
    assert in_time(4, 32.0) < 0.5
    assert in_time(3, 50.0) == pytest.approx(in_time(4, 50.0), abs=0.015)


def test_a_games_last_chances_end_by_the_margin() -> None:
    cut = {}
    for layers in ((END_OF_PERIOD,), (END_OF_PERIOD, LATE_GAME)):
        for margin in (-5, 0, 12):
            block, every = put(only(*layers), period=4, left=10.0, margin=margin, games=10_000)
            block.begin(every)
            cut[len(layers), margin] = float((block.ends > block.horn).mean())
    # With the late game off the score says nothing, and with it on a team ahead runs the clock out.
    assert [cut[1, margin] for margin in (-5, 0, 12)] == pytest.approx([0.2] * 3, abs=0.015)
    assert [cut[2, margin] for margin in (-5, 0, 12)] == pytest.approx([0.0, 0.2, 0.6], abs=0.015)


# Whole runs.


def test_the_two_layers_are_left_out_by_name() -> None:
    context = stage_2_context(*STAGE_3_VALUES)
    both = stage3_of(context, TEAMS, by_start())
    assert both.penalty is not None and both.penalty is both.rule and both.late is not None
    without = stage3_of(context, TEAMS, by_start(), (PENALTY,))
    # A foul on purpose still needs the rule.
    assert without.penalty is None and without.late is not None and without.rule is not None
    neither = stage3_of(context, TEAMS, by_start(), (PENALTY, LATE_GAME))
    assert neither.penalty is None and neither.late is None and neither.rule is None
    assert not stage2.prepare(context, CONFIG, by_start(), stage=3, off=STAGE3_LAYERS).later.draws


@pytest.mark.parametrize("off", [(), (FLOW,), (PENALTY,), (LATE_GAME,), (END_OF_PERIOD, "anchor")])
def test_a_run_passes_its_checks_with_any_layer_left_out(off: tuple[str, ...]) -> None:
    context = stage_2_context(*STAGE_3_VALUES, *other_fouls())
    settings = SMALL.model_copy(update={"sims": 300})
    run = simulate(context, RunSettings(stage=3, layers_off=off), settings, league=by_start())
    assert run.record.checks_passed
    assert run.simulations.stat(output.FTA).sum() > 0
