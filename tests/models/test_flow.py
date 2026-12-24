"""How a possession flows: how it began, how much of the shot clock it used, and the period's end."""

from dataclasses import replace

import numpy as np
import pytest

from swish.features import Context, Value, tables
from swish.features.context import make_value
from swish.features.flow import (
    ASSISTED,
    BANDS,
    MAKE,
    RIM,
    START_TYPES,
    THREE,
    TURNOVER,
    ZONES,
    EndOfPeriod,
    PeriodEnd,
    StartShifts,
    changed,
)
from swish.features.offense import ZONES as MIX_ZONES
from swish.features.offense import ShotMix
from swish.features.tables import Table
from swish.models import flow
from swish.models.errors import ModelError
from tests.features.helpers import CELTICS, LAKERS, NUGGETS, context_of, eastern
from tests.models.test_baseline import GAME

MADE, BOARD, STEAL, DEAD, TIP, SECOND = (
    START_TYPES.index(one)
    for one in (
        "made_shot", "defensive_rebound", "live_turnover", "dead_ball", "period_start", "offensive_rebound",
    )
)  # fmt: skip
EARLY, MIDDLE, LATE = range(len(BANDS))
FEATURE_OF: dict[type[Table], str] = {StartShifts: "H6", ShotMix: "C2", EndOfPeriod: "H7"}
LEAGUE = (
    make_value("H6", "league_seconds_made_shot", number=16.0),
    make_value("H6", "league_seconds_live_turnover", number=10.0),
    make_value("H6", "league_transition_share_live_turnover", number=0.5),
    make_value("H6", "league_transition_share_defensive_rebound", number=0.25),
)


def team(team_id: int, feature_id: str, name: str, number: float) -> Value:
    return make_value(feature_id, name, team_id, None, number)


def context(*held: Value, laid: tuple[Table, ...] = ()) -> Context:
    found = context_of(GAME, eastern(GAME.game_date, 17), held, stage=3)
    return replace(found, tables=tuple(tables.given(FEATURE_OF[type(one)], one) for one in laid))


def start_shifts() -> StartShifts:
    """Shifts told apart by their numbers: the start's place in tenths, and the band's in hundredths."""
    outcomes = (TURNOVER, THREE, RIM, MAKE, ASSISTED)
    return StartShifts(
        starts=START_TYPES,
        bands=BANDS,
        early_share=1 / 3,
        late_share=5 / 6,
        by_start={one: tuple(0.1 * place for place in range(len(START_TYPES))) for one in outcomes},
        by_band={one: {24: (0.03, 0.0, -0.05), 14: (0.01, 0.0, -0.02)} for one in outcomes},
        trials={one: (100.0,) * len(START_TYPES) for one in outcomes},
        transition={TURNOVER: -0.4, THREE: 0.7, RIM: 0.9},
        transition_by_zone={
            MAKE: dict.fromkeys(ZONES, 0.2) | {ZONES[0]: 0.5},
            ASSISTED: dict.fromkeys(ZONES, -0.3),
        },
        team_turnovers={one: (0.001 * place, 0.004, 0.02) for place, one in enumerate(START_TYPES)},
        # A fifth of the league's chances are won in play and end early.
        chances={
            one: (100, 100, 50) if one in ("defensive_rebound", "live_turnover") else (50, 100, 37)
            for one in START_TYPES[:4]
        }
        | {"period_start": (0, 20, 6), "offensive_rebound": (50, 100, 0)},
    )


def test_the_zones_and_starts_are_the_ones_the_rest_of_the_model_has() -> None:
    from swish.simulator import rates

    assert ZONES == MIX_ZONES == rates.ZONES
    assert set(START_TYPES) == set(rates.START_TYPES)


# How long a chance takes, and transition.


def test_a_chance_takes_the_leagues_seconds_for_its_start_and_what_each_team_adds_to_them() -> None:
    given = flow.flow(
        context(
            *LEAGUE,
            team(LAKERS, "H6", "offense_seconds_live_turnover", 9.0),
            team(NUGGETS, "H6", "defense_seconds_live_turnover", 10.4),
            team(LAKERS, "H6", "offense_seconds_made_shot", 17.0),
        )
    )
    assert given is not None
    assert flow.first_chance_seconds(given, LAKERS, NUGGETS, "live_turnover") == pytest.approx(9.4)
    assert flow.length_scale(given, LAKERS, NUGGETS, "live_turnover") == pytest.approx(0.94)
    # A team's pace after a steal says nothing of its pace after a made shot.
    assert flow.first_chance_seconds(given, LAKERS, NUGGETS, "made_shot") == pytest.approx(17.0)
    assert flow.first_chance_seconds(given, NUGGETS, LAKERS, "made_shot") == pytest.approx(16.0)
    assert flow.length_scale(given, CELTICS, CELTICS, "live_turnover") == 1.0
    # What the five on offense add comes on top of the two teams.
    assert flow.first_chance_seconds(given, LAKERS, NUGGETS, "live_turnover", 0.6) == pytest.approx(10.0)
    league = flow.of_the_league(given)
    assert flow.first_chance_seconds(league, LAKERS, NUGGETS, "live_turnover") == 10.0
    # The league has no number for a start it hasn't had yet, and its chances keep their length.
    assert flow.first_chance_seconds(given, LAKERS, NUGGETS, "dead_ball") is None
    assert flow.length_scale(given, LAKERS, NUGGETS, "dead_ball") == 1.0


def test_no_pair_of_teams_is_taken_to_be_out_of_all_measure() -> None:
    given = flow.flow(
        context(
            *LEAGUE,
            team(LAKERS, "H6", "offense_seconds_live_turnover", 1.0),
            team(LAKERS, "H6", "offense_transition_share_live_turnover", 1.4),
            team(NUGGETS, "H6", "defense_transition_share_live_turnover", 0.9),
        )
    )
    assert given is not None
    assert flow.length_scale(given, LAKERS, CELTICS, "live_turnover") == pytest.approx(0.5)
    assert flow.length_scale(given, CELTICS, CELTICS, "live_turnover", 90.0) == pytest.approx(1.5)
    assert flow.runs(given, LAKERS, NUGGETS, "live_turnover") == pytest.approx(0.99)


def test_a_possession_won_in_play_runs_by_how_it_was_won() -> None:
    given = flow.flow(
        context(
            *LEAGUE,
            team(LAKERS, "H6", "offense_transition_share_live_turnover", 0.6),
            team(NUGGETS, "H6", "defense_transition_share_live_turnover", 0.45),
        )
    )
    assert given is not None
    assert flow.runs(given, LAKERS, NUGGETS, "live_turnover") == pytest.approx(0.55)
    assert flow.runs(given, LAKERS, NUGGETS, "defensive_rebound") == pytest.approx(0.25)
    # A possession that began any other way is never in transition.
    assert flow.runs(given, LAKERS, NUGGETS, "made_shot") == 0.0


def test_a_context_from_before_stage_3_has_no_flow() -> None:
    bare = context()
    assert flow.flow(bare) is None
    assert flow.shifts_of(bare) is None
    assert flow.second_chance(bare) is None
    assert flow.ends_of(bare) is None


# What the start and the shot clock do.


def test_the_band_of_the_shot_clock_is_by_the_clock_the_start_gave() -> None:
    given = flow.shifts_of(context(laid=(start_shifts(),)))
    assert given is not None
    start = np.array([MADE, MADE, MADE, MADE, BOARD, STEAL, BOARD, SECOND, SECOND, SECOND])
    seconds = np.array([7.9, 8.0, 19.9, 20.0, 8.0, 8.1, 2.0, 4.0, 5.0, 12.0])
    # As the shifts were counted, a chance of 8 seconds to the tenth is in the middle band, whether it
    # is in transition, as one won in play is, or not.
    assert flow.bands_of(given, start, seconds).tolist() == [
        EARLY, MIDDLE, MIDDLE, LATE, MIDDLE, MIDDLE, EARLY, EARLY, MIDDLE, LATE,
    ]  # fmt: skip


def test_a_shot_is_moved_by_its_start_and_its_band_and_not_by_transition() -> None:
    given = flow.shifts_of(context(laid=(start_shifts(),)))
    assert given is not None
    start, band = np.array([STEAL, MADE, SECOND]), np.array([EARLY, LATE, LATE])
    more = flow.more_shots(given, start, band)
    assert more[:, 0] == pytest.approx([0.1 * STEAL + 0.03, 0.1 * MADE - 0.05, 0.1 * SECOND - 0.02])
    assert more[:, 1] == pytest.approx(more[:, 0])


def test_what_transition_does_leaves_the_average_chance_where_it_was() -> None:
    table = start_shifts()
    given = flow.shifts_of(context(laid=(table,)))
    assert given is not None
    total = sum(sum(counted) for counted in table.chances.values())
    share = 200 / total
    # The gap between a chance in transition and one that isn't is the feature's own.
    slow, ran = given.running
    assert ran - slow == pytest.approx(-0.4)
    assert (1 - share) * slow + share * ran == pytest.approx(0.0)
    both = np.array([False, True])
    start, band = np.array([STEAL, STEAL]), np.array([EARLY, EARLY])
    lost = flow.more_turnovers(given, start, band, both)
    assert lost == pytest.approx(0.1 * STEAL + 0.03 + given.running)
    makes = flow.more_makes(given, start, band, both)
    assert makes.shape == (2, len(ZONES))
    assert makes[1] - makes[0] == pytest.approx([0.5, 0.2, 0.2, 0.2, 0.2])
    assert (1 - share) * given.running_makes[0] + share * given.running_makes[1] == pytest.approx(0.0)
    helped = flow.more_assisted(given, start, band, both)
    assert helped[1] - helped[0] == pytest.approx([-0.3] * len(ZONES))


def test_a_zone_shot_more_in_transition_has_more_of_its_attempts_there() -> None:
    table = start_shifts()
    mix = ShotMix(
        half_court=dict(zip(ZONES, (0.2, 0.2, 0.2, 0.1, 0.3), strict=True)),
        transition=dict(zip(ZONES, (0.5, 0.1, 0.0, 0.1, 0.3), strict=True)),
        attempts=(800, 200),
    )
    given = flow.shifts_of(context(laid=(table, mix)))
    assert given is not None
    share = 200 / sum(sum(counted) for counted in table.chances.values())
    rim = share * 0.5 / (share * 0.5 + (1 - share) * 0.2)
    assert given.running_makes[:, 0] == pytest.approx([-rim * 0.5, (1 - rim) * 0.5])
    # No attempt from the mid-range is in transition, so the ones that aren't are the average.
    assert given.running_makes[:, 2] == pytest.approx([0.0, 0.2])


def test_the_leagues_share_in_transition_counts_those_that_took_eight_seconds() -> None:
    # The early band has 100 of the 250 chances after a defensive rebound. The league runs on half.
    half = Value("H6", "league_transition_share_defensive_rebound", number=0.5)
    seconds = Value("H6", "league_seconds_defensive_rebound", number=11.0)
    table = start_shifts()
    given = flow.shifts_of(context(half, seconds, laid=(table,)))
    assert given is not None
    share = (125 + 100) / sum(sum(counted) for counted in table.chances.values())
    assert given.running == pytest.approx([share * 0.4, -(1 - share) * 0.4])


def test_a_loop_with_one_mix_has_the_same_share_of_every_zone_in_transition() -> None:
    mix = ShotMix(
        half_court=dict(zip(ZONES, (0.2, 0.2, 0.2, 0.1, 0.3), strict=True)),
        transition=dict(zip(ZONES, (0.5, 0.1, 0.0, 0.1, 0.3), strict=True)),
        attempts=(800, 200),
    )
    with_it, without = (context(laid=(start_shifts(), mix)), context(laid=(start_shifts(),)))
    usual, one_mix, bare = (
        flow.shifts_of(with_it), flow.shifts_of(with_it, by_zone=False), flow.shifts_of(without),
    )  # fmt: skip
    assert usual is not None and one_mix is not None and bare is not None
    assert np.array_equal(one_mix.running_makes, bare.running_makes)
    assert not np.array_equal(one_mix.running_makes, usual.running_makes)
    # Asked for again, each is still its own.
    assert flow.shifts_of(with_it) is usual


def test_a_team_loses_the_ball_by_the_start_and_the_band() -> None:
    given = flow.shifts_of(context(laid=(start_shifts(),)))
    assert given is not None
    found = flow.team_share(given, np.array([STEAL, MADE, TIP]), np.array([EARLY, LATE, MIDDLE]))
    assert found == pytest.approx([0.001 * STEAL, 0.02, 0.004])


def test_shifts_for_other_starts_than_the_models_are_refused() -> None:
    other = replace(start_shifts(), starts=START_TYPES[::-1])
    with pytest.raises(ModelError, match="other starts or bands"):
        flow.shifts_of(context(laid=(other,)))


# Second chances.


def test_both_teams_add_to_a_second_chance() -> None:
    given = flow.second_chance(
        context(
            team(LAKERS, "E8", "offense_three_shift", 0.2),
            team(NUGGETS, "E8", "defense_three_shift", -0.05),
            team(NUGGETS, "E8", "offense_three_shift", 9.0),
            team(LAKERS, "E8", "offense_make_shift", 0.1),
        )
    )
    assert given is not None
    assert flow.second_shots(given, LAKERS, NUGGETS) == pytest.approx((0.15, 0.0))
    assert flow.second_makes(given, LAKERS, NUGGETS) == pytest.approx(0.1)
    # As much of what they add to a make is used as the feature's weight says.
    for weight in (0.0, 0.5):
        less = flow.second_chance(
            context(team(LAKERS, "E8", "offense_make_shift", 0.1), Value("E8", "make_weight", number=weight))
        )
        assert less is not None
        assert flow.second_makes(less, LAKERS, NUGGETS) == pytest.approx(0.1 * weight)
    assert flow.second_shots(given, CELTICS, CELTICS) == (0.0, 0.0)


# The end of a period.


def ending(used: tuple[float, ...] = (), **numbers: float) -> PeriodEnd:
    usual = dict.fromkeys(
        ("horn", "heave", "shot", "turnover", "line", "heave_made", "shot_made", "seconds", "left", "points"),
        0.0,
    )
    return PeriodEnd(chances=100, used=used, **(usual | numbers))


def in_parts(**shares: float) -> tuple[float, ...]:
    """The share of chances that take each twentieth of the seconds left, named by where it begins in
    hundredths, and all of them."""
    found = [0.0] * 21
    for name, share in shares.items():
        found[20 if name == "whole" else int(name[1:]) // 5] = share
    return tuple(found)


def end_of_period() -> EndOfPeriod:
    return EndOfPeriod(
        edges=(0.0, 4.0, 18.0),
        window=24.0,
        after_change=False,
        quarters=(
            ending(horn=0.7, heave=0.3, heave_made=0.02, seconds=1.5, left=1.5),
            ending(in_parts(_20=0.5, _80=0.3, whole=0.2), horn=0.2, heave=0.2, heave_made=0.04, left=12.0),
            ending(in_parts(_95=1.0), horn=0.1, left=21.0),
        ),
        last=(ending(horn=1.0), ending(in_parts(_00=1.0), horn=0.5, left=12.0), ending(left=21.0)),
        margins=((-20, -1), (0, 0), (1, 20)),
        by_margin=tuple((ending(horn=share), ending(), ending()) for share in (0.1, 0.2, 0.9)),
    )


def test_the_end_of_a_period_is_laid_out_by_the_period_and_the_seconds_left() -> None:
    given = flow.ends_of(context(laid=(end_of_period(),)))
    assert given is not None
    assert flow.band_of_left(given, np.array([0.0, 3.9, 4.0, 17.9, 18.0, 23.9])).tolist() == [
        0,
        0,
        1,
        1,
        2,
        2,
    ]
    assert given.horn[:2].tolist() == [[0.7, 0.2, 0.1], [1.0, 0.5, 0.0]]
    # With fouls on purpose apart, the end of a game goes by the margin, the widest band beyond them all.
    margins = flow.kind_of(given, np.array([-45, -20, -1, 0, 1, 20, 45]))
    assert given.horn[margins, 0].tolist() == [0.1, 0.1, 0.1, 0.2, 0.9, 0.9, 0.9]
    assert given.heave[0].tolist() == [0.3, 0.2, 0.0]
    assert given.heave_made[0].tolist() == [0.02, 0.04, 0.0]
    assert given.window == 24.0 and not given.after_change


def test_the_seconds_drawn_are_spread_as_the_leagues_are() -> None:
    given = flow.ends_of(context(laid=(end_of_period(),)))
    assert given is not None
    drawn = (np.arange(100_000) + 0.5) / 100_000

    def used(last: int, band: int, left: float) -> np.ndarray:
        return flow.seconds_used(given, last, np.full(drawn.size, band), np.full(drawn.size, left), drawn)

    # From 12 seconds half take a fifth to a quarter of them, 3 in 10 take 0.8 to 0.85 and 2 in 10 all 12.
    found = used(0, 1, 12.0) / 12
    assert ((found >= 0.2) & (found < 0.25)).mean() == pytest.approx(0.5, abs=1e-4)
    assert ((found >= 0.8) & (found < 0.85)).mean() == pytest.approx(0.3, abs=1e-4)
    assert (found == 1.0).mean() == pytest.approx(0.2, abs=1e-4)
    assert given.share_used[0, 1] == pytest.approx(found.mean(), abs=1e-4)
    # Evenly within a part.
    assert found[found < 0.5].mean() == pytest.approx(0.225, abs=1e-4)
    # Those that all take nearly all of them still leave some.
    assert used(0, 2, 21.0).min() >= 0.95 * 21 and used(0, 2, 21.0).max() < 21
    assert used(1, 1, 12.0).min() >= 0 and used(1, 1, 12.0).max() <= 0.6 + 1e-9
    # Where the league had none in play, one takes all there is.
    assert given.share_used[0, 0] == 1.0 and (used(0, 0, 3.0) == 3.0).all()
    assert given.share_used[1, 2] == 1.0


def test_how_often_a_chance_is_held_is_read_off_the_same_spread() -> None:
    given = flow.ends_of(context(laid=(end_of_period(),)))
    assert given is not None
    drawn = (np.arange(100_000) + 0.5) / 100_000
    for last, band in ((0, 0), (0, 1), (0, 2), (1, 1), (1, 2)):
        used = flow.seconds_used(given, last, np.full(drawn.size, band), np.ones(drawn.size), drawn)
        for part in (0.02, 0.21, 0.8, 0.83, 0.97):
            past = flow.share_past(given, np.array([last]), np.array([band]), part)
            assert past[0] == pytest.approx((used > part).mean(), abs=1e-3), (last, band, part)


def test_the_chances_that_dont_run_take_what_is_left_of_the_average() -> None:
    quick, slow = np.array([5.0]), np.array([14.0])
    # Half run and take 5 seconds, and the league's others 14, for 9.5 on average.
    assert flow.beyond_scale(np.array([9.5]), np.array([0.5]), quick, slow) == pytest.approx([1.0])
    # A team as quick to run whose chances take a second longer spends it on the others.
    [more] = flow.beyond_scale(np.array([10.5]), np.array([0.5]), quick, slow)
    assert 0.5 * 5.0 + 0.5 * (8 + more * 6.0) == pytest.approx(10.5)
    # And no chance goes back below 8 seconds or out of all measure.
    assert flow.beyond_scale(np.array([1.0]), np.array([0.5]), quick, slow) == pytest.approx([0.25])
    assert flow.beyond_scale(np.array([90.0]), np.array([0.5]), quick, slow) == pytest.approx([1.75])


def test_many_chances_are_scaled_as_one_is() -> None:
    given = flow.flow(context(*LEAGUE, team(LAKERS, "H6", "offense_seconds_live_turnover", 9.0)))
    assert given is not None
    added = flow.added_seconds(given, LAKERS, CELTICS, "live_turnover")
    more = np.array([-20.0, -0.5, 0.0, 0.6, 20.0])
    each = [flow.length_scale(given, LAKERS, CELTICS, "live_turnover", float(one)) for one in more]
    assert flow.scales(np.full(more.size, 10.0), added + more) == pytest.approx(each)
    assert flow.added_seconds(given, LAKERS, CELTICS, "dead_ball") == 0.0


def test_more_heaves_after_the_change_leave_a_share_a_share() -> None:
    assert changed(0.2, 2.0) == pytest.approx(1 / 3)
