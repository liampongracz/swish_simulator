"""How a possession began, second chances and the end of a period in the loop, at stage 3."""

from dataclasses import replace
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.db import visit
from swish.features import Value, queries
from swish.features import flow as features
from swish.features.flow import START_TYPES as FLOW_STARTS
from swish.features.known import Known
from swish.features.late_game import QUICK_SECONDS
from swish.features.offense import ShotMix
from swish.features.tables import Given, given
from swish.models import flow
from swish.simulator import loop, output, seeds, stage2
from swish.simulator.checks import all_passed, broken, check
from swish.simulator.errors import SimulatorError
from swish.simulator.league import count_rates
from swish.simulator.loop import END_TYPES, NOBODY, Trace
from swish.simulator.output import Simulations
from swish.simulator.rates import START_TYPES, ZONES, LeagueRates, at_league_rates, length_scale, stand_in
from swish.simulator.record import END_OF_PERIOD, FLOW, SECOND_CHANCES, RunSettings
from swish.simulator.rotation import AWAY, HOME
from swish.simulator.run import simulate
from swish.simulator.stage3 import (
    IN_FLOW,
    WON_IN_PLAY,
    Stage3,
    early_of,
    halves_of,
    of_the_league,
    scale_with,
    stage3_of,
)
from tests.features.helpers import LAKERS, NUGGETS, database, eastern
from tests.simulator.helpers import (
    CONFIG,
    END_VALUES,
    FLOW_VALUES,
    SEASON,
    STAGE_3_VALUES,
    by_start,
    end_of_period,
    matchup,
    played,
    stage_2_context,
    start_shifts,
    stretched,
    write_possessions,
    write_season,
)
from tests.simulator.test_stage2 import SMALL

TEAMS = (NUGGETS, LAKERS)
MADE, BOARD, STEAL, SECOND = (
    START_TYPES.index(one) for one in ("made_shot", "defensive_rebound", "live_turnover", "offensive_rebound")
)
RIM, HEAVES_FROM = ZONES.index("restricted_area"), ZONES.index("above_break_three")
MADE_FG, MISSED_FG, TURNOVER, PERIOD_END = (
    END_TYPES.index(one) for one in ("made_fg", "missed_fg", "turnover", "period_end")
)


def read(*off: str) -> Stage3:
    """What the made-up context says of stage 3, but the layers named."""
    return stage3_of(stage_2_context(*STAGE_3_VALUES), TEAMS, by_start(), off)


def traced(later: Stage3 | None, games: int = 400, league: LeagueRates | None = None) -> Simulations:
    rates = at_league_rates(league or by_start(), matchup()[0].places)
    sims = played(games, traced=games, rates=rates, later=later)
    assert all_passed(check(sims))
    return sims


def columns(sims: Simulations, *names: str) -> tuple[np.ndarray, ...]:
    assert isinstance(sims.trace, Trace)
    return tuple(sims.trace.column(name) for name in names)


def left_of(sims: Simulations) -> np.ndarray:
    """The seconds left in the period as each chance traced began."""
    period, start = columns(sims, "period", "start_seconds")
    left: np.ndarray = np.where(period <= 4, 720.0, 300.0) - start
    return left


# Reading the context.


def test_a_context_is_read_by_team_and_by_the_loops_starts() -> None:
    later = read()
    assert later.flow is not None and later.second is not None and later.ends is not None
    assert [FLOW_STARTS[place] for place in IN_FLOW] == list(START_TYPES)
    assert later.flow.league[[MADE, BOARD, STEAL]].tolist() == [16.0, 12.0, 10.0]
    # Denver is at home: a second quicker after a rebound and slower after a made shot.
    assert later.flow.added[HOME, [MADE, BOARD, STEAL]] == pytest.approx([1.0, -1.0, 0.0])
    assert not later.flow.added[AWAY].any()
    assert later.flow.runs[HOME, [MADE, BOARD, STEAL]] == pytest.approx([0.0, 0.4, 0.5])
    assert later.flow.runs[AWAY, BOARD] == pytest.approx(0.3)
    assert later.second.shots[HOME] == pytest.approx([0.0, 0.4])
    assert later.second.makes == pytest.approx([0.2, 0.0])


def test_each_layer_is_left_out_by_name_or_where_the_context_hasnt_got_it() -> None:
    assert (
        read(FLOW).flow is None and read(SECOND_CHANCES).second is None and read(END_OF_PERIOD).ends is None
    )
    assert read(FLOW).second is not None and read(FLOW).ends is not None
    assert not stage3_of(stage_2_context(), TEAMS, by_start()).draws
    prepared = stage2.prepare(stage_2_context(*STAGE_3_VALUES), CONFIG, by_start(), stage=3, off=(FLOW,))
    assert prepared.later.flow is None and prepared.later.second is not None
    assert not stage2.prepare(stage_2_context(*STAGE_3_VALUES), CONFIG, by_start()).later.draws


def test_the_league_has_no_team_in_it() -> None:
    later = of_the_league(stage_2_context(*STAGE_3_VALUES), by_start())
    assert later.flow is not None and later.second is None and later.ends is not None
    assert not later.flow.added.any()
    assert later.flow.runs[HOME, BOARD] == later.flow.runs[AWAY, BOARD] == pytest.approx(0.3)


def test_stage_3_has_a_stream_to_draw_from() -> None:
    roster, plan, rates = matchup()
    with pytest.raises(SimulatorError, match="stream of their own"):
        loop.play(
            "x", rates, roster, plan, 2, seeds.stream(1, 0, seeds.TIP), seeds.stream(1, 0, seeds.FLOOR),
            later=read(),
        )  # fmt: skip


# How long a chance takes, and transition.


def test_the_leagues_lengths_are_split_at_eight_seconds() -> None:
    rates = at_league_rates(stretched(), matchup()[0].places)
    assert rates.scale == pytest.approx(1.09, abs=0.005)
    halves = halves_of(rates)
    whole = halves.within * halves.quick + (1 - halves.within) * halves.slow
    assert whole == pytest.approx(halves.whole)
    assert (halves.quick < 8.0).all() and (halves.slow > 8.0).all()
    # The league's own eight seconds, not the loop's, which are longer.
    assert (halves.last == 80).all()
    lengths = np.asarray(stretched().lengths_by_start)
    assert halves.whole == pytest.approx(lengths @ np.arange(lengths.shape[1]) / 10)
    # Without the lengths by start every start has the league's.
    alone = halves_of(replace(rates, lengths_below_by_start=None))
    assert alone.whole == pytest.approx(alone.whole[0]) and halves.whole[STEAL] < halves.whole[BOARD]


def test_a_chance_is_as_long_as_its_start_and_the_two_teams_have_it() -> None:
    later = read(END_OF_PERIOD, SECOND_CHANCES)
    sims = traced(later, 1500, stretched())
    assert later.flow is not None
    rates = at_league_rates(stretched(), matchup()[0].places)
    halves = halves_of(rates)
    start, end, began, offense, kind = columns(
        sims, "start_seconds", "end_seconds", "start_type", "offense", "end_type"
    )
    # Away from the horn, where a long chance is cut.
    whole = (left_of(sims) > 60) & (kind != PERIOD_END)
    for side in (HOME, AWAY):
        for place in range(len(START_TYPES)):
            rows = whole & (began == place) & (offense == side)
            if rows.sum() < 3000:
                continue
            # In the league's own seconds.
            lengths = (end - start)[rows] / rates.scale
            scale = 1 + later.flow.added[side, place] / later.flow.league[place]
            error = lengths.std() / np.sqrt(rows.sum())
            assert abs(lengths.mean() - scale * halves.whole[place]) < 4 * error, (side, place)
            if WON_IN_PLAY[place]:
                quick = (lengths <= 8.0 + 1e-9).mean()
                assert quick == pytest.approx(later.flow.runs[side, place], abs=0.02)


@pytest.mark.parametrize("off", [(), (END_OF_PERIOD,)], ids=["to the horn", "without the horn"])
def test_transition_the_length_and_the_band_of_the_shot_clock_always_agree(
    monkeypatch: pytest.MonkeyPatch, off: tuple[str, ...]
) -> None:
    seen = []
    league, later = stretched(), stage3_of(stage_2_context(*STAGE_3_VALUES), TEAMS, stretched(), off)
    scale = later.scale or length_scale(league)
    assert scale > 1.08
    chance = loop._Block._chance

    def watched(self: loop._Block, games: np.ndarray) -> None:
        # A foul on purpose (E7) cuts a chance off before any of the three. In the league's own seconds,
        # to the horn too, before the quarter's pace (E7) stretches them.
        one = games[~self.on_purpose[games]]
        pace = self._game_pace(one)
        assert pace is not None
        length = np.round((self.ends[one] - self.starts[one]) / (scale * pace), 6)
        seen.append(np.column_stack([self.began[one], self.running[one], self.band[one], length]))
        chance(self, games)

    monkeypatch.setattr(loop._Block, "_chance", watched)
    traced(later, 200, league)
    began, running, band, length = np.concatenate(seen).T
    won = WON_IN_PLAY[began.astype(int)]
    assert 0.2 < running[won].mean() < 0.6 and not running[~won].any()
    assert np.array_equal(running[won].astype(bool), length[won] <= 8.0)
    assert (band[running == 1] < 2).all() and (band[won & (running == 0)] > 0).all()
    clock = np.where(began == SECOND, 14, 24)
    assert np.array_equal(band == 0, length < clock / 3) and np.array_equal(
        band == 2, length >= clock * 5 / 6
    )
    # A chance of 19 seconds isn't late, though it takes the loop more than 20 of a quarter's.
    assert ((length == 19) & (band == 1)).any() and ((length == 20) & (band == 2)).any()


# What the start and the shot clock do.


def test_a_shift_moves_the_chances_of_its_start_and_no_others() -> None:
    more = tuple(1.0 if start == "live_turnover" else 0.0 for start in FLOW_STARTS)
    table = start_shifts(by_start={features.TURNOVER: more, features.MAKE: more, features.THREE: more})
    values = [one for one in FLOW_VALUES if one.feature == "H6" and not hasattr(one, "table")]
    moved, usual = (
        traced(
            stage3_of(stage_2_context(*values, given("H6", one)), TEAMS, by_start(), (END_OF_PERIOD,)), 800
        )
        for one in (table, start_shifts())
    )

    def share(sims: Simulations, place: int, what: str) -> float:
        began, kind, player, zone, fouled = columns(
            sims, "start_type", "end_type", "player", "zone", "is_shooting_foul"
        )
        mine = (began == place) & (player != NOBODY)
        shot = mine & np.isin(kind, (MADE_FG, MISSED_FG)) & ~fouled.astype(bool)
        if what == "turnover":
            return float((kind[mine] == TURNOVER).mean())
        return float((kind[shot] == MADE_FG).mean() if what == "make" else (zone[shot] >= 3).mean())

    for what in ("turnover", "make", "three"):
        assert share(moved, STEAL, what) > share(usual, STEAL, what) + 0.08, what
        assert share(moved, MADE, what) == pytest.approx(share(usual, MADE, what), abs=0.015), what


def test_a_late_chance_is_more_often_the_teams_turnover() -> None:
    sims = traced(read(END_OF_PERIOD), 800)
    start, end, began, kind, player = columns(
        sims, "start_seconds", "end_seconds", "start_type", "end_type", "player"
    )
    by_team = (kind == TURNOVER) & (player == NOBODY)
    first = (began == MADE) & (kind != PERIOD_END)
    late = first & (end - start >= 20.0)
    assert by_team[late].mean() == pytest.approx(0.03, abs=0.006)
    assert by_team[first & (end - start > 8.1) & (end - start < 19.9)].mean() == pytest.approx(
        0.004, abs=0.002
    )


def test_shifts_that_even_out_over_the_leagues_chances_leave_it_where_it_was() -> None:
    # Late in the clock far fewer go in, and as many more on the rest of the league's own chances as
    # make up for it. The loop has to put as many of its chances late as the league's.
    league = stretched()
    lengths = np.asarray(league.lengths_by_start)
    seconds = np.arange(lengths.shape[1]) / 10
    clock = np.array([features.clock_of(start) for start in START_TYPES])
    late = (lengths * (seconds >= clock[:, None] * 5 / 6)).sum(axis=1)
    more = {start: 0.5 * float(late[START_TYPES.index(start)]) for start in FLOW_STARTS}
    table = start_shifts(by_start={features.MAKE: tuple(more[start] for start in FLOW_STARTS)})
    table = replace(
        table,
        by_band={
            one: dict.fromkeys(features.CLOCKS, (0.0, 0.0, -0.5 if one == features.MAKE else 0.0))
            for one in features.OUTCOMES
        },
        team_turnovers=dict.fromkeys(FLOW_STARTS, (league.team_turnover,) * 3),
        transition=dict.fromkeys(table.transition, 0.0),
        # What transition does at the rim evens out too, where the zone is drawn from one mix.
        transition_by_zone={
            one: dict.fromkeys(ZONES, 0.0) | ({ZONES[0]: 0.4} if one == features.MAKE else {})
            for one in table.transition_by_zone
        },
    )
    mix = ShotMix(
        half_court=dict(zip(ZONES, (0.22, 0.2, 0.14, 0.08, 0.36), strict=True)),
        transition=dict(zip(ZONES, (0.5, 0.1, 0.03, 0.12, 0.25), strict=True)),
        attempts=(800, 200),
    )
    values = [one for one in FLOW_VALUES if isinstance(one, Value)]
    context = stage_2_context(*values, given("H6", table), given("C2", mix))
    later = of_the_league(context, league, (END_OF_PERIOD,))
    assert later.flow is not None
    usual, moved = (traced(one, 3000, league) for one in (Stage3(replace(later.flow, shifts=None)), later))
    makes = [float(one.stat(output.FGM).sum() / one.stat(output.FGA).sum()) for one in (usual, moved)]
    assert makes[1] == pytest.approx(makes[0], abs=0.003)


def test_transition_leaves_the_league_where_it_was() -> None:
    # A table with nothing in it but what transition does, which is centered on the average chance.
    table = replace(
        start_shifts(),
        by_band={one: dict.fromkeys(features.CLOCKS, (0.0, 0.0, 0.0)) for one in features.OUTCOMES},
        transition={features.TURNOVER: 0.8, features.THREE: 0.1, features.RIM: 0.8},
    )
    league = by_start()
    shifts = flow.shifts_of(stage_2_context(given("H6", table)))
    assert shifts is not None
    later = of_the_league(stage_2_context(*FLOW_VALUES), by_start(), (END_OF_PERIOD,))
    assert later.flow is not None
    # As many chances in transition as the table was counted over.
    sims = [traced(one, 1200, league) for one in (None, Stage3(replace(later.flow, shifts=shifts)))]
    lost, made = (
        [float(one.stat(name).sum() / one.stat(over).sum()) for one in sims]
        for name, over in ((output.TOV, output.FGA), (output.FGM, output.FGA))
    )
    assert made[1] == pytest.approx(made[0], abs=0.006)
    assert lost[1] == pytest.approx(lost[0], abs=0.012)


# Second chances.


def test_a_second_chance_moves_only_the_shots_after_an_offensive_rebound() -> None:
    context = stage_2_context(*STAGE_3_VALUES)
    settings = SMALL.model_copy(update={"sims": 1000, "block_size": 1000})
    with_it, without = (
        simulate(
            context, RunSettings(stage=3, traced=1000, layers_off=(END_OF_PERIOD, "anchor", *off)), settings,
            league=by_start(),
        ).simulations
        for off in ((), (SECOND_CHANCES,))
    )  # fmt: skip

    def at_the_rim(sims: Simulations, again: bool) -> float:
        began, offense, zone = columns(sims, "start_type", "offense", "zone")
        rows = (offense == HOME) & (zone >= 0) & (zone < 3) & ((began == SECOND) == again)
        return float((zone[rows] == RIM).mean())

    assert at_the_rim(with_it, True) > at_the_rim(without, True) + 0.04
    assert at_the_rim(with_it, False) == pytest.approx(at_the_rim(without, False), abs=0.02)


# The end of a period.


@pytest.mark.parametrize("after_change", [False, True], ids=["before", "after"])
def test_a_period_ends_as_the_league_has_it(after_change: bool) -> None:
    table = end_of_period(after_change=after_change)
    later = Stage3(ends=flow.ends_of(stage_2_context(given("H7", table))))
    sims = traced(later, 1500)
    assert not any(broken(sims, one.name).any() for one in check(sims))
    start, end, kind, heave, player, zone = columns(
        sims, "start_seconds", "end_seconds", "end_type", "is_heave", "player", "zone"
    )
    left, thrown = left_of(sims), heave.astype(bool)
    for near, one in (
        ((left < 4) & (left > 0), table.quarters[0]),
        ((left >= 4) & (left < 24), table.quarters[1]),
    ):
        assert (kind[near] == PERIOD_END).mean() == pytest.approx(one.horn, abs=0.02)
        assert thrown[near].mean() == pytest.approx(one.heave, abs=0.02)
        in_play = near & (kind != PERIOD_END) & ~thrown
        used = ((end - start) / np.where(left > 0, left, 1.0))[in_play]
        share = {2.0: 0.5, 14.0: 0.7}[one.left]
        assert abs(used.mean() - share) < 4 * used.std() / np.sqrt(used.size) and used.max() <= 1.0
        # After one in ten of them nothing begins, whatever was left.
        assert (used == 1.0).mean() == pytest.approx(0.1, abs=0.02)
    # A heave is a three at the horn itself, and goes in as often as the league's.
    assert (zone[thrown] == HEAVES_FROM).all() and (end[thrown] == start[thrown] + left[thrown]).all()
    made = kind[thrown] == MADE_FG
    assert made.mean() == pytest.approx(0.25, abs=0.03)
    # A miss is the shooter's before 2025-26, and nobody's after it. A make is his either way.
    assert (player[thrown][made] != NOBODY).all()
    assert ((player[thrown][~made] == NOBODY) == after_change).all()
    tried = np.isin(kind, (MADE_FG, MISSED_FG)) & (player != NOBODY)
    assert sims.stat(output.FGA).sum() == tried.sum()
    assert sims.stat(output.FG3A).sum() == (tried & (zone >= 3)).sum()


def test_a_quarter_holds_as_many_chances_as_the_leagues_however_it_ends() -> None:
    # The chances of the last shot clock are over in a moment, and the others are those of a league whose
    # chances take a little longer before it.
    lengths = stretched(1.0).lengths
    longer = tuple(np.roll(lengths, 10).tolist())
    league = replace(
        stand_in(), lengths=lengths, early_lengths=longer, early_lengths_by_start=(longer,) * len(START_TYPES)
    )
    ends = flow.ends_of(stage_2_context(*END_VALUES))
    assert ends is not None
    ends = replace(ends, used_below=np.ones_like(ends.used_below))
    early = early_of(league)

    def held(later: Stage3) -> tuple[float, float]:
        """How many chances a quarter has that end before or at the horn, and how surely."""
        period, kind = columns(traced(later, 2000, league), "period", "end_type")
        ended = int(((period <= 4) & (kind != PERIOD_END)).sum())
        return ended / 8000, np.sqrt(ended) / 8000

    # With the league's own scale there are other than its number of them. The scale that counts both
    # kinds gives that back.
    scale = scale_with(league, ends)
    other, _ = held(Stage3(ends=ends, early=early))
    right, near = held(Stage3(ends=ends, early=early, scale=scale))
    assert abs(other - league.chances_per_quarter) > 0.5
    assert abs(right - league.chances_per_quarter) < 3 * near
    # Drawn from every chance's lengths, the ones before it would be too short.
    assert scale < scale_with(replace(league, early_lengths=(), early_lengths_by_start=()), ends)
    later = stage3_of(stage_2_context(*END_VALUES), TEAMS, league)
    assert later.scale is not None and later.early is not None
    assert np.array_equal(later.early.below, np.cumsum(longer))
    without = stage3_of(stage_2_context(*END_VALUES), TEAMS, league, (END_OF_PERIOD,))
    assert without.scale is None and without.early is None and read().early is None
    with pytest.raises(SimulatorError, match="No scale from"):
        scale_with(replace(league, chances_per_quarter=90.0), ends)


@pytest.mark.parametrize("values", [END_VALUES, (*FLOW_VALUES, *END_VALUES)], ids=["alone", "with the start"])
def test_a_chance_before_the_last_shot_clock_takes_as_long_as_those_that_began_there(
    values: tuple[Value | Given, ...],
) -> None:
    # The league's chances take 10 seconds before a period's last shot clock, whatever they start with.
    ten = tuple((np.arange(len(by_start().lengths)) == 100).astype(float).tolist())
    league = replace(by_start(), early_lengths=ten, early_lengths_by_start=(ten,) * len(START_TYPES))
    later = of_the_league(stage_2_context(*values), league)
    sims = traced(later, 100, league)
    start, end = columns(sims, "start_seconds", "end_seconds")
    left = left_of(sims)
    assert later.scale is not None
    before = ((end - start) / later.scale)[left >= 24]
    if later.flow is None:
        assert before == pytest.approx(10.0)
    else:
        # One in transition ends at 8 seconds, as these have none that is over sooner, and those that
        # aren't take a little longer for it, by how they began.
        assert {8.0, 10.0} < set(np.round(before, 6)) and np.unique(np.round(before, 6)).size <= 4
    assert np.unique(np.round((end - start)[left < 24], 1)).size > 50


def test_a_season_counted_and_replayed_ends_its_periods_as_it_was_played(home: Path) -> None:
    # A league that holds for the last shot in most periods, so that what is left after it is too little
    # for a heave, which most chances that begin with 2 to 6 seconds left end in.
    held, both = np.zeros(21), (2, 3)
    held[[2, 19, 20]] = 0.2, 0.7, 0.1
    planted = flow.Ends(
        edges=np.array([0.0, 2.0, 6.0]),
        window=24.0,
        after_change=True,
        horn=np.broadcast_to([0.9, 0.3, 0.05], both),
        heave=np.broadcast_to([0.05, 0.6, 0.0], both),
        heave_made=np.full(both, 0.03),
        used_below=np.broadcast_to(np.cumsum(held), (*both, 21)),
        margins=np.zeros((0, 2)),
    )
    roster, plan, _ = matchup()
    league = at_league_rates(by_start(), roster.places)
    truth = played(500, traced=500, fouls_out=False, rates=league, later=Stage3(ends=planted))
    paths = database(home)
    write_season(paths, truth, plan)
    write_possessions(paths, truth)
    with visit(paths) as db:
        # The rates and the table are counted from the season as the real ones are, and nothing else is
        # told of how it was played.
        rates, bare = count_rates(db, SEASON), count_rates(db, SEASON, heaves=False)
        with Known(db, eastern(date(2026, 6, 30), 12)) as known:
            asked = [SEASON, SEASON, date(2026, 6, 30), 24.0, QUICK_SECONDS]
            rows = known.rows(queries.PERIOD_ENDINGS, asked)
    table = features.end_of_period_table(rows, SEASON, 1.9, 200)
    assert table is not None
    later = stage3_of(stage_2_context(given("H7", table)), TEAMS, rates)
    again = played(1500, traced=1500, rates=at_league_rates(bare, roster.places), later=later)

    def a_period(sims: Simulations) -> dict[str, float]:
        kind, heave = columns(sims, "end_type", "is_heave")
        periods, cut = 4 * sims.games + int(sims.overtimes.sum()), kind == PERIOD_END
        return {
            "cut by the horn": cut.sum() / periods,
            "heaves": heave.sum() / periods,
            "played": (~cut & ~heave.astype(bool)).sum() / periods,
        }

    was, now = a_period(truth), a_period(again)
    # 2,000 periods played and 6,000 replayed. Had a chance taken its share of the seconds left around the
    # average alone, more would leave a few seconds to the next and it would throw four times the heaves.
    assert now["heaves"] == pytest.approx(was["heaves"], rel=0.25)
    assert now["cut by the horn"] == pytest.approx(was["cut by the horn"], rel=0.05)
    assert now["played"] == pytest.approx(was["played"], rel=0.005)


def test_no_possession_starts_at_the_horn() -> None:
    ends = flow.ends_of(stage_2_context(*END_VALUES))
    assert ends is not None
    always = replace(ends, horn=np.zeros_like(ends.horn), heave=np.ones_like(ends.heave))
    sims = traced(Stage3(ends=always), 300)
    kind, fresh, offense, game = columns(sims, "end_type", "starts_possession", "offense", "game")
    # Every chance that begins within the shot clock is a heave, so the horn cuts only those that began
    # before it and ran long, and nothing follows a heave.
    left = left_of(sims)
    assert (left > 0).all() and (left[kind == PERIOD_END] >= 24).all()
    counted = np.zeros((300, 2), dtype=int)
    np.add.at(counted, (game.astype(int), offense.astype(int)), fresh.astype(int))
    assert sims.possessions is not None
    assert np.array_equal(sims.possessions.sum(axis=2), counted)


def test_a_whole_run_of_stage_3_passes_its_checks_and_repeats() -> None:
    context = stage_2_context(*STAGE_3_VALUES)
    settings = SMALL.model_copy(update={"sims": 400})
    one, again = (simulate(context, RunSettings(stage=3), settings, league=by_start()) for _ in range(2))
    assert one.record.checks_passed
    assert one.simulations.digest() == again.simulations.digest()
