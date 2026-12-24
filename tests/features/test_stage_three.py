"""Stage 3's features, fitted on made-up games with the answer planted in them: the start type and
the shot clock (H6), second-chance shots (E8), the end of a period (H7), the penalty (H3), late-game
tactics (E7), defensive assignments (D8), the size mismatch (F6) and familiarity (F7). With them,
that adding stage 3 leaves every stage 2 value as it was, and that a stage 3 context is the same
each time it is built."""

import math
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from swish.common import FeaturesSettings, Paths
from swish.db import visit
from swish.features import Context, build_context, queries, read_registry
from swish.features.familiarity import Familiarity, familiarity
from swish.features.fits import chance_of
from swish.features.flow import (
    ASSISTED,
    TURNOVER,
    EndOfPeriod,
    FlowRows,
    SecondChances,
    StartShifts,
    fit_shifts,
    own_rates,
    shift_rows,
)
from swish.features.late_game import LateGame
from swish.features.matchups import Assignments, assignments, defender_shares, pooled, week_of
from swish.features.penalty import Penalty, penalty_table, stretches, to_give
from swish.features.player_profile import Position
from swish.parsers import game_state
from tests.features.helpers import (
    CELTICS,
    LAKERS,
    NUGGETS,
    add_chance,
    add_foul,
    add_game,
    add_matchup,
    add_player,
    add_roster_spell,
    add_stint,
    batch,
    database,
    eastern,
    repo_registry,
)
from tests.features.test_team_strength import BARELY, settings

# Tuesday 20 January 2026: the Lakers at Denver. The fits are as of Monday the 19th.
GAME, GAME_DAY = "0022500615", date(2026, 1, 20)
AFTERNOON = eastern(GAME_DAY, 17)
FIVES = {
    LAKERS: (11, 12, 13, 14, 15),
    NUGGETS: (21, 22, 23, 24, 25),
    CELTICS: (31, 32, 33, 34, 35),
}
STAGE_3 = ("D8", "E7", "E8", "F6", "F7", "H3", "H6", "H7")
ALIKE = {"half_life_games": None, "offseason_games": 0}


class Played:
    """One finished game with a five of each team on the floor, and a counter for its possessions."""

    def __init__(self, paths: Paths, game_id: str, day: date, away: int, home: int) -> None:
        self.paths, self.game_id, self.seq = paths, game_id, 0
        season = day.year if day.month >= 10 else day.year - 1
        add_game(paths, game_id, day, away, home, possessions=(100, 100), season=season)
        add_stint(paths, game_id, 1, FIVES[home], FIVES[away])
        self.other = {home: away, away: home}

    def add(self, team: int, many: int = 1, *, player: int | None = -1, **how: object) -> int:
        """``many`` chances of one team, each its own possession, ended by the team's first player
        unless told otherwise; missed shots unless told otherwise. Gives the last one's number."""
        for _ in range(many):
            self.seq += 1
            add_chance(
                self.paths, self.game_id, self.seq, team, self.other[team],
                FIVES[team][0] if player == -1 else player, **how,  # type: ignore[arg-type]
            )  # fmt: skip
        return self.seq


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    return paths


def build(
    paths: Paths,
    *,
    stage: int = 3,
    cutoff: datetime = AFTERNOON,
    registry: FeaturesSettings | None = None,
    **changes: Mapping[str, object],
) -> Context:
    """The game's context, with the registry's numbers changed as the test says."""
    with visit(paths) as db:
        return build_context(
            db, paths, read_registry(registry or settings(**changes)), GAME, cutoff, stage=stage, cached=False
        )


# H6: pace and transition by start type.

# What is planted: the league's seconds to the end of a chance after a made shot and after a
# defensive rebound, and each team's effect on offense and on defense, the same for both starts.
AFTER_A_MAKE, AFTER_A_STOP = 16.0, 11.0
OFFENSE = {LAKERS: -1.0, NUGGETS: 0.0, CELTICS: 1.0}
DEFENSE = {LAKERS: 0.5, NUGGETS: -0.5, CELTICS: 0.0}


def paced_round_robin(paths: Paths) -> None:
    """Each of three teams at each of the others in January. Each team has four chances a game after
    a made shot and four after a defensive rebound, half of those within 8 seconds, all as long as
    what is planted says."""
    pairs = ((LAKERS, NUGGETS), (NUGGETS, CELTICS), (CELTICS, LAKERS))
    for place, (away, home) in enumerate(pairs):
        game = Played(paths, f"00225005{place:02d}", date(2026, 1, 6 + 2 * place), away, home)
        for team, opponent in ((away, home), (home, away)):
            effect = OFFENSE[team] + DEFENSE[opponent]
            game.add(team, 4, seconds=AFTER_A_MAKE + effect, start_type="made_shot")
            stop = AFTER_A_STOP + effect
            game.add(team, 2, seconds=6.0, start_type="defensive_rebound")
            game.add(team, 2, seconds=2 * stop - 6.0, start_type="defensive_rebound")


def test_pace_by_start_finds_each_starts_seconds_and_each_teams(paths: Paths) -> None:
    paced_round_robin(paths)
    context = build(paths, H6=ALIKE | {"k": BARELY})
    assert context.number("H6", "league_seconds_made_shot") == pytest.approx(AFTER_A_MAKE, abs=1e-3)
    assert context.number("H6", "league_seconds_defensive_rebound") == pytest.approx(AFTER_A_STOP, abs=1e-3)
    for team in (LAKERS, NUGGETS):
        for start, league in (("made_shot", AFTER_A_MAKE), ("defensive_rebound", AFTER_A_STOP)):
            offense = context.number("H6", f"offense_seconds_{start}", team_id=team)
            defense = context.number("H6", f"defense_seconds_{start}", team_id=team)
            assert offense == pytest.approx(league + OFFENSE[team], abs=1e-3)
            assert defense == pytest.approx(league + DEFENSE[team], abs=1e-3)
    # Half of every team's chances after a stop ended within 8 seconds.
    assert context.number("H6", "league_transition_share_defensive_rebound") == pytest.approx(0.5, abs=1e-3)
    assert context.number("H6", "offense_transition_share_defensive_rebound", team_id=LAKERS) == (
        pytest.approx(0.5, abs=1e-3)
    )
    # Nobody has started a chance after a live-ball turnover, so there is nothing to say of one.
    assert context.number("H6", "league_seconds_live_turnover") is None
    assert context.number("H6", "offense_seconds_live_turnover", team_id=LAKERS) is None
    # Pace (E1) has every start together, as it had at stage 2.
    assert context.number("E1", "league_seconds") is not None


def test_a_team_with_its_own_pace_for_one_start_keeps_it_by_start_k(paths: Paths) -> None:
    paced_round_robin(paths)
    # In one more game the Lakers take 4 seconds longer after a defensive rebound than their pace
    # says, and Denver what its pace says.
    game = Played(paths, "0022500510", date(2026, 1, 13), NUGGETS, LAKERS)
    for team, extra in ((LAKERS, 4.0), (NUGGETS, 0.0)):
        effect = OFFENSE[team] + DEFENSE[game.other[team]]
        game.add(team, 40, seconds=AFTER_A_STOP + effect + extra, start_type="defensive_rebound")
    gaps = {}
    for start_k in (BARELY, 1e9):
        context = build(paths, H6=ALIKE | {"k": BARELY, "start_k": start_k})
        numbers = [
            context.number("H6", name, team_id=team)
            for name, team in (
                ("offense_seconds_defensive_rebound", LAKERS),
                ("offense_seconds_made_shot", LAKERS),
                ("league_seconds_defensive_rebound", None),
                ("league_seconds_made_shot", None),
            )
        ]
        assert all(number is not None for number in numbers)
        stop, make, league_stop, league_make = (float(number or 0.0) for number in numbers)
        # How much longer the Lakers take after a stop than after a make, beyond the league.
        gaps[start_k] = (stop - make) - (league_stop - league_make)
    # Held, a team's effect is the same for every start. Free, the Lakers keep a part of the 4 seconds
    # for themselves after a stop: the rest goes to their effect over every start, and to Denver's.
    assert gaps[1e9] == pytest.approx(0.0, abs=1e-3)
    assert gaps[BARELY] > 1.0


def test_a_chance_late_in_its_shot_clock_turns_the_ball_over_more(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    # Forty chances in the middle of the clock, a tenth of them turnovers, and forty late in it, a
    # third of them turnovers.
    game.add(LAKERS, 36, seconds=12.0, zone="midrange")
    game.add(LAKERS, 4, seconds=12.0, end_type="turnover", turnover_type="dead")
    game.add(LAKERS, 26, seconds=21.0, zone="midrange")
    game.add(LAKERS, 14, seconds=21.0, end_type="turnover", turnover_type="dead")
    # Three shot clock violations, charged to the team and to no player, late in the clock.
    game.add(LAKERS, 3, player=None, seconds=23.5, end_type="turnover", turnover_type="dead")
    table = build(paths, H6={"shift_k": BARELY}).table("H6", StartShifts)
    assert table is not None
    early, middle, late = table.by_band["turnover"][24]
    # The late band's shift is the log odds of a third over those of a tenth. Nothing ended early.
    assert late == pytest.approx(math.log((14 / 26) / (4 / 36)), abs=1e-3)
    assert middle == 0.0 and early == 0.0
    # Pulled by shift_k trials, it is smaller and the same way.
    pulled = build(paths).table("H6", StartShifts)
    assert pulled is not None and 0.0 < pulled.by_band["turnover"][24][2] < late
    # The team's turnovers are all late, and none in the middle.
    shares = table.team_turnovers["made_shot"]
    assert shares[1] == 0.0 and shares[2] == pytest.approx(3 / 43, abs=1e-6)
    assert table.chances["made_shot"] == (0, 40, 43)


def test_transition_is_in_every_outcomes_own_rate_and_in_no_shift(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    # After a make, the Lakers' first player makes two in five from midrange. Off a defensive
    # rebound, in transition within 8 seconds, he makes seven in ten.
    game.add(LAKERS, 20, zone="midrange", end_type="made_fg")
    game.add(LAKERS, 30, zone="midrange")
    game.add(LAKERS, 14, seconds=5.0, zone="midrange", end_type="made_fg", start_type="defensive_rebound")
    game.add(LAKERS, 6, seconds=5.0, zone="midrange", start_type="defensive_rebound")
    table = build(paths, H6={"shift_k": BARELY}).table("H6", StartShifts)
    assert table is not None
    # His rate in transition is his own, so neither the start nor the early band has anything left
    # to say of his makes. What transition does is beside the shifts, for a starting point without it.
    stop = table.starts.index("defensive_rebound")
    assert table.by_start["make"][stop] == pytest.approx(0.0, abs=1e-4)
    assert table.by_band["make"][24][0] == pytest.approx(0.0, abs=1e-4)
    gap = math.log(0.7 / 0.3) - math.log(0.4 / 0.6)
    assert table.transition_by_zone["make"]["midrange"] == pytest.approx(gap, abs=1e-6)
    # And the same for his turnovers: none either way.
    assert table.transition["turnover"] == 0.0


def test_the_players_own_rates_come_to_what_the_league_did() -> None:
    # Five players make 200 shots after each start and are assisted on 3 in 10. A hundred make 10 and are
    # assisted on 8 in 10, and turn it over twice as often. The start does nothing.
    many = [(player, 200, 60, 40) for player in range(5)]
    few = [(100 + player, 10, 8, 4) for player in range(100)]
    starts = ("made_shot", "dead_ball")
    rows = FlowRows(
        tuple(
            (2025, player, start, 1, False, made * 2, turnovers)
            for player, made, _, turnovers in (*many, *few)
            for start in starts
        ),
        tuple(
            (2025, player, start, 1, False, "restricted_area", made * 2, made * 2, made, made, helped)
            for player, made, helped, _ in (*many, *few)
            for start in starts
        ),
    )
    rates = own_rates(rows)
    # Pulled toward the league's, the hundred's rates come down by far more than the five's go up. The
    # rates are moved back to the 1,100 assists on 2,000 makes there were after each start.
    given = sum(
        made * chance_of(rates.assisted[2025, player, "restricted_area", False])
        for player, made, _, _ in (*many, *few)
    )
    assert given == pytest.approx(1100, abs=1)
    grouped = shift_rows(rows, rates, 2025)
    for outcome in (TURNOVER, ASSISTED):
        shifts = fit_shifts(grouped[outcome], rates.league[outcome], 100)
        assert all(abs(shift) < 0.002 for shift in shifts.values()), outcome


def test_a_later_chance_after_a_dead_ball_is_in_no_count_by_start(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    # The Lakers kept the ball after free throws ten times: a dead ball, but the possession's second
    # chance. Ten first chances after a dead ball took 12 seconds.
    game.add(LAKERS, 10, seconds=3.0, zone="midrange", start_type="dead_ball", place=2)
    game.add(LAKERS, 10, seconds=12.0, zone="midrange", start_type="dead_ball")
    context = build(paths, H6=ALIKE | {"k": BARELY})
    assert context.number("H6", "league_seconds_dead_ball") == pytest.approx(12.0, abs=1e-3)
    table = context.table("H6", StartShifts)
    assert table is not None and sum(table.chances["dead_ball"]) == 10
    assert table.trials["make"][table.starts.index("dead_ball")] == 10.0


# E8: second-chance shots.


def test_a_second_chance_is_at_the_rim_more_and_from_three_less(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    # In the half court a third of the Lakers' first player's attempts are threes, and a third of his
    # twos are at the rim.
    game.add(LAKERS, 20, zone="above_break_three")
    game.add(LAKERS, 20, zone="midrange")
    game.add(LAKERS, 10, zone="restricted_area")
    # After an offensive rebound, nearly all of his attempts are at the rim, and most go in.
    game.add(LAKERS, 24, zone="restricted_area", end_type="made_fg", start_type="offensive_rebound", place=2)
    game.add(LAKERS, 8, zone="restricted_area", start_type="offensive_rebound", place=2)
    game.add(LAKERS, 2, zone="above_break_three", start_type="offensive_rebound", place=2)
    # The league's shift for a second chance is H6's: its start term with the band of the 14-second
    # clock the chances ended in, late at 15 seconds. E8 doesn't give it again.
    context = build(paths, H6={"shift_k": BARELY})
    shifts = context.table("H6", StartShifts)
    assert shifts is not None
    second = shifts.starts.index("offensive_rebound")
    three, rim = (
        shifts.by_start[outcome][second] + shifts.by_band[outcome][14][2] for outcome in ("three", "rim")
    )
    assert three < -1.0 and rim > 1.0
    assert not [value for value in context.of("E8") if value.name.startswith("league_")]
    # One team on offense and one defending: the league's own term takes the shift, and each team's
    # effect, held by k, is what it adds. The Lakers' has the trials behind it as its sample.
    lakers = [v for v in context.of("E8") if v.name == "offense_rim_shift" and v.team_id == LAKERS]
    assert lakers and lakers[0].sample == 32.0 and abs(lakers[0].number or 0.0) < 0.1
    table = context.table("E8", SecondChances)
    assert table is not None and table.second_attempts == 34 and table.first_attempts == 50
    rim_place = table.zones.index(queries.RIM)
    assert table.second_mix[rim_place] == pytest.approx(32 / 34, abs=1e-6)


# H7: the end of a period.


def end_of_quarters(paths: Paths, game_id: str, day: date, heaves: int) -> None:
    """Ten chances that begin with two seconds left in the first quarter: ``heaves`` end in a heave
    and the rest at the horn."""
    game = Played(paths, game_id, day, NUGGETS, LAKERS)
    game.add(LAKERS, heaves, start_seconds=718.0, seconds=2.0, zone="above_break_three", is_heave=True)
    game.add(LAKERS, 10 - heaves, player=None, start_seconds=718.0, seconds=2.0, end_type="period_end")


def test_the_heaves_after_the_change_of_2025_26_are_their_own_pulled_toward_the_old_times_the_change(
    paths: Paths,
) -> None:
    end_of_quarters(paths, "0022400501", date(2025, 1, 6), heaves=2)
    end_of_quarters(paths, "0022500501", date(2026, 1, 6), heaves=4)
    own = build(paths, H7={"k": BARELY})
    assert own.number("H7", "after_heave_change") == 1.0
    table = own.table("H7", EndOfPeriod)
    assert table is not None and table.after_change
    # Two seconds left is the band from 2 to 4. Its chances are of both seasons, and the share of
    # heaves among those the horn would end is this season's own.
    band = table.quarters[1]
    assert band.chances == 20
    assert band.heave == pytest.approx(0.4, abs=1e-4) and band.horn == pytest.approx(0.6, abs=1e-4)
    # Held hard to the seasons before the change, it is their share with its odds times the change.
    held = build(paths, H7={"k": 1e9, "heave_change": 1.9}).table("H7", EndOfPeriod)
    assert held is not None and held.quarters[1].heave == pytest.approx(0.38 / 1.18, abs=1e-4)
    # The fourth quarter has no chance to count.
    assert table.last[1].chances == 0


def test_a_fouled_heave_is_a_heave_and_not_a_trip_to_the_line(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    game.add(LAKERS, 2, start_seconds=718.0, seconds=2.0, zone="above_break_three", is_heave=True)
    game.add(LAKERS, start_seconds=718.0, seconds=2.0, end_type="free_throws", fta=3, is_heave=True)
    game.add(LAKERS, player=None, start_seconds=718.0, seconds=2.0, end_type="period_end")
    table = build(paths, H7={"k": BARELY}).table("H7", EndOfPeriod)
    assert table is not None
    band = table.quarters[1]
    # Every chance ends one way: the five endings add up to all of them.
    assert band.chances == 4 and band.line == 0.0
    assert band.heave + band.horn + band.shot + band.turnover + band.line == pytest.approx(1.0, abs=1e-6)
    assert band.heave == pytest.approx(0.75, abs=1e-6)


def test_the_seconds_left_are_used_up_to_the_start_of_the_next_chance(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    # Twenty seconds left in the first quarter: 12 to a miss, whose rebound is a second and a half later.
    game.add(LAKERS, start_seconds=700.0, seconds=12.0)
    # Six and a half left, 5 of them to a make, and the last second and a half has no shot in it.
    game.add(NUGGETS, start_seconds=713.5, seconds=5.0, end_type="made_fg")
    game.add(LAKERS, player=None, start_seconds=718.5, seconds=1.5, end_type="period_end")
    # In the second quarter nothing begins after a shot with 3 of 16 seconds left.
    game.add(LAKERS, start_seconds=1424.0, seconds=13.0, period=2)
    table = build(paths, H7={"k": BARELY}).table("H7", EndOfPeriod)
    assert table is not None
    under_2, _, _, from_6, _, from_13, from_18 = table.quarters
    # 13.5 of 20 seconds are 0.675 of them and 5 of 6.5 are 0.77, each in its twentieth.
    assert from_18.used.index(1.0) == 13 and from_6.used.index(1.0) == 15
    assert from_13.used[-1] == 1.0
    # The chance itself is the shorter one, and what the horn ends is in the horn's share alone.
    assert from_18.seconds == 12.0 and under_2.horn == 1.0 and under_2.used == ()
    assert all(len(one.used) in (0, 21) for one in (*table.quarters, *table.last))


def test_a_game_before_the_change_reads_its_heaves_from_the_seasons_before_it(paths: Paths) -> None:
    end_of_quarters(paths, "0022300501", date(2024, 1, 6), heaves=1)
    end_of_quarters(paths, "0022400501", date(2025, 1, 6), heaves=3)
    add_game(paths, "0022400615", date(2025, 1, 21), LAKERS, NUGGETS, status="scheduled", season=2024)
    with visit(paths) as db:
        context = build_context(
            db, paths, read_registry(settings(H7={"k": 1e9})), "0022400615", eastern(date(2025, 1, 21), 17),
            stage=3, cached=False,
        )  # fmt: skip
    assert context.number("H7", "after_heave_change") == 0.0
    table = context.table("H7", EndOfPeriod)
    assert table is not None and not table.after_change
    # However hard it is held, there is no regime to wait for: both seasons are its own.
    assert table.quarters[1].heave == pytest.approx(4 / 20, abs=1e-4)


def test_the_end_of_a_game_is_counted_by_the_margin_without_the_fouls_on_purpose(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    # With ten seconds left the Lakers let the clock run out up by five, and shoot down by five.
    late: dict[str, Any] = {"start_seconds": 2870.0, "period": 4}
    game.add(LAKERS, 30, player=None, seconds=10.0, end_type="period_end", start_margin=5, **late)
    game.add(LAKERS, 30, seconds=4.0, zone="midrange", start_margin=-5, **late)
    # Ten times more they are fouled on purpose up by five, which is E7's to count.
    for number in range(1, 11):
        chance = game.add(
            LAKERS, seconds=2.0, end_type="free_throws", fta=2, start_margin=5, other_fouls=(number,), **late
        )
        add_foul(paths, game.game_id, number, NUGGETS, FIVES[NUGGETS][0], 2872.0, possession=chance, stint=1)
    table = build(paths, H7={"k": BARELY}).table("H7", EndOfPeriod)
    assert table is not None
    place = table.edges.index(9.0)
    by_margin = {
        margin: table.by_margin[band][place]
        for band, (low, high) in enumerate(table.margins)
        for margin in (-5, 0, 5)
        if low <= margin <= high
    }
    ahead, behind = by_margin[5], by_margin[-5]
    # Each of its own chances and ten more that ended as all sixty did.
    assert (ahead.chances, behind.chances) == (30, 30)
    assert ahead.horn == pytest.approx((30 + 5) / 40, abs=1e-6) and ahead.line == 0.0
    assert behind.horn == pytest.approx(5 / 40, abs=1e-6)
    assert behind.shot == pytest.approx((30 + 5) / 40, abs=1e-6)
    # Every margin together keeps the fouls, for a game played without E7.
    assert table.last[place].chances == 70 and table.last[place].line == pytest.approx(1 / 7, abs=1e-6)
    # A margin with no chance of its own has everyone's.
    assert by_margin[0].chances == 0 and by_margin[0].horn == pytest.approx(0.5, abs=1e-6)


# H3: the penalty.


def test_the_penalty_counts_the_defenses_team_fouls_in_the_period(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    # Three chances with no team foul before them, the third with Denver's first foul in it.
    for start in (10.0, 20.0):
        game.add(LAKERS, start_seconds=start, seconds=8.0, zone="midrange")
    third = game.add(LAKERS, start_seconds=30.0, seconds=8.0, zone="midrange", other_fouls=(1,))
    add_foul(paths, game.game_id, 1, NUGGETS, 21, 33.0, possession=third, stint=1)
    # Seven with one foul before them.
    for start in range(50, 120, 10):
        game.add(LAKERS, start_seconds=float(start), seconds=8.0, zone="midrange")
    # Three more fouls away from any chance put Denver in the penalty.
    for number, second in ((2, 150.0), (3, 160.0), (4, 170.0)):
        add_foul(paths, game.game_id, number, NUGGETS, 22, second)
    # Ten chances in the penalty, one with a foul not on a shot that sent the Lakers to the line.
    fouled = game.add(
        LAKERS, start_seconds=200.0, seconds=4.0, end_type="free_throws", fta=2, ftm=1, in_bonus=True,
        other_fouls=(5,),
    )  # fmt: skip
    add_foul(paths, game.game_id, 5, NUGGETS, 23, 203.0, possession=fouled, stint=1)
    for start in range(210, 300, 10):
        game.add(LAKERS, start_seconds=float(start), seconds=8.0, zone="midrange", in_bonus=True)
    table = build(paths, H3={"k": BARELY}).table("H3", Penalty)
    assert table is not None
    assert (table.quarter_fouls, table.overtime_fouls, table.late_fouls) == (4, 3, 1)
    four, three, none = (table.cells[False, False, give] for give in (4, 3, 0))
    assert (four.chances, four.fouls) == (3, 1)
    assert (three.chances, three.fouls) == (7, 0)
    assert (none.chances, none.fouls, none.line_share, none.free_throws) == (10, 1, 1.0, 2.0)
    assert table.in_penalty.chances == 10 and table.out_of_penalty.chances == 10
    # The possession builder flagged the penalty where the count has it.
    assert table.flag_agrees == 1.0
    context = build(paths, H3={"k": BARELY})
    assert context.number("H3", "penalty_free_throws") == 2.0
    # Its sample is the one trip it is counted over.
    trips = [value for value in context.of("H3") if value.name == "penalty_free_throws"]
    assert trips[0].sample == 1
    assert context.number("H3", "in_penalty_relative") == pytest.approx(1.0, abs=1e-6)


def test_a_chances_own_shooting_foul_at_the_second_it_began_is_not_before_it(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    # Denver has three fouls away from any chance.
    for number, second in ((1, 50.0), (2, 60.0), (3, 70.0)):
        add_foul(paths, game.game_id, number, NUGGETS, 22, second)
    # Then a putback fouled the moment the chance began: its own shooting foul, at the same second.
    game.add(
        LAKERS, start_seconds=100.0, seconds=0.0, end_type="free_throws", fta=2, is_shooting_foul=True,
        fouler=21, start_type="offensive_rebound",
    )  # fmt: skip
    add_foul(paths, game.game_id, 4, NUGGETS, 21, 100.0, kind="shooting", possession=1, stint=1)
    # And a foul at the second the next chance began, which is before it.
    add_foul(paths, game.game_id, 5, NUGGETS, 23, 110.0)
    game.add(LAKERS, start_seconds=110.0, seconds=8.0, zone="midrange", in_bonus=True)
    table = build(paths, H3={"k": BARELY}).table("H3", Penalty)
    assert table is not None
    # Three fouls before the putback: one more to give. Five before the next: none.
    assert table.cells[False, False, 1].chances == 1 and table.cells[False, False, 0].chances == 1
    assert table.flag_agrees == 1.0


def test_a_foul_at_the_second_a_chance_with_no_fouler_on_file_began_is_before_it(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    # Denver's fourth foul comes at the second a putback begins, and the putback ends at once in a
    # shooting foul the feed names nobody for.
    for number, second in ((1, 50.0), (2, 60.0), (3, 70.0), (4, 100.0)):
        add_foul(paths, game.game_id, number, NUGGETS, 22, second)
    game.add(
        LAKERS, start_seconds=100.0, seconds=0.0, end_type="free_throws", fta=2, is_shooting_foul=True,
        start_type="offensive_rebound",
    )  # fmt: skip
    table = build(paths, H3={"k": BARELY}).table("H3", Penalty)
    # The fourth foul is before it, so Denver is in the penalty.
    assert table is not None and table.cells[False, False, 0].chances == 1


def test_a_cell_never_sends_the_offense_to_the_line_more_often_than_it_fouls() -> None:
    rows = [(False, False, True, 4, 0, False, 10, 1, 2, 4)]
    table = penalty_table(rows, BARELY)
    assert table is not None
    cell = table.cells[False, False, 0]
    assert cell.trips == 2 and cell.line_share == 1.0 and cell.free_throws == 2.0


def test_the_last_two_minutes_of_the_first_three_quarters_are_counted_by_themselves(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    # With 90 seconds left in the first quarter Denver doesn't foul, and in the fourth it does each time.
    game.add(LAKERS, 6, start_seconds=630.0, seconds=8.0, zone="midrange")
    for number in range(1, 5):
        fouled = game.add(
            LAKERS, start_seconds=2790.0, seconds=8.0, period=4, zone="midrange", other_fouls=(number,)
        )
        add_foul(paths, game.game_id, number, NUGGETS, 21, 2795.0, period=4, possession=fouled, stint=1)
    table = build(paths, H3={"k": BARELY}).table("H3", Penalty)
    assert table is not None
    both, first = table.cells[False, True, 1], table.quarter_ends[1]
    assert (both.chances, both.fouls) == (10, 4) and (first.chances, first.fouls) == (6, 0)
    # Each is over the league's rate over every chance.
    assert both.relative == pytest.approx(1.0, abs=1e-6) and first.relative == pytest.approx(0.0, abs=1e-6)
    assert set(table.quarter_ends) == {1}


def test_fouls_to_give_follow_the_rule() -> None:
    # A quarter: the fifth team foul gives free throws. An overtime: the fourth.
    assert [to_give(False, False, fouls, 0) for fouls in range(6)] == [4, 3, 2, 1, 0, 0]
    assert [to_give(True, False, fouls, 0) for fouls in range(5)] == [3, 2, 1, 0, 0]
    # In the last two minutes the second foul of them gives free throws, where fewer came before.
    assert to_give(False, True, 1, 0) == 1 and to_give(False, True, 1, 1) == 0
    assert to_give(False, True, 4, 0) == 0


def test_the_penalty_rule_is_the_parsers() -> None:
    assert set(queries.TEAM_FOULS) == set(game_state.TEAM_FOULS)
    assert (queries.QUARTER_FOULS, queries.OVERTIME_FOULS) == (
        game_state.QUARTER_FOULS,
        game_state.OVERTIME_FOULS,
    )
    assert (queries.LATE_SECONDS, queries.LATE_FOULS) == (game_state.LATE_SECONDS, game_state.LATE_FOULS)


def test_the_first_minutes_fouls_are_counted_against_the_fives_own(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    # Denver fouls no shot in the first four minutes of the first quarter and every other one after them.
    for start in range(0, 240, 10):
        game.add(LAKERS, start_seconds=float(start), seconds=8.0, zone="midrange")
    for start in range(240, 480, 20):
        game.add(LAKERS, start_seconds=float(start), seconds=8.0, zone="midrange")
        game.add(
            LAKERS, start_seconds=start + 10.0, seconds=8.0, end_type="free_throws", fta=2,
            is_shooting_foul=True, fouler=21,
        )  # fmt: skip
    # A foul not on a shot in overtime, before its last two minutes and in them.
    for number, second in ((1, 2900.0), (2, 3100.0)):
        fouled = game.add(
            LAKERS, start_seconds=second, seconds=8.0, period=5, zone="midrange", other_fouls=(number,)
        )
        add_foul(paths, game.game_id, number, NUGGETS, 22, second + 3.0, period=5, possession=fouled, stint=1)
    table = build(paths, H3={"k": BARELY}).table("H3", Penalty)
    assert table is not None
    assert set(table.by_clock) == {(1, 0), (1, 1), (5, 0)}
    first, after, overtime = (table.by_clock[at] for at in ((1, 0), (1, 1), (5, 0)))
    assert (first.tries, first.shooting, first.chances, first.others) == (24, 0, 24, 0)
    assert (after.tries, after.shooting, after.chances, after.others) == (24, 12, 24, 0)
    # Its last two minutes are in the shooting fouls' count and out of the others'.
    assert (overtime.tries, overtime.chances, overtime.others) == (2, 1, 1)
    # The same five played all of it, so half the fouls on shots are expected of each.
    assert first.shooting_expected == pytest.approx(after.shooting_expected)
    assert sum(one.shooting_expected for one in table.by_clock.values()) == pytest.approx(12, abs=1e-4)
    assert first.more_shooting < 0 < after.more_shooting
    # The one foul not on a shot is the standing's own rate, so the clock has nothing to add.
    assert overtime.others_expected == pytest.approx(1) and overtime.more_others == 0


def test_what_the_five_and_the_standing_give_is_no_part_of_the_clocks() -> None:
    rows = [
        (False, False, True, 0, 0, None, 1000, 50, 0, 0),
        (False, False, True, 4, 0, None, 1000, 100, 99, 198),
    ]
    table = penalty_table(rows, 0.0)
    assert table is not None
    rates = {1: (0.02, 0.01), 2: (0.04, 0.02)}
    calm, rough = (1,) * 5, (2,) * 5
    # The starters begin with no fouls and the bench ends in the penalty, each at its own rate exactly, and
    # with half as many again as the league has it over the whole quarter.
    share = 0.05 / 0.075, 0.1 / 0.075
    played = [
        (1, 0, False, 0, 0, calm, 100_000, 60_000, 9_000, round(7_500 * share[0])),
        (1, 1, False, 4, 0, rough, 100_000, 60_000, 18_000, round(15_000 * share[1])),
        # The last two minutes have the shooting fouls alone.
        (1, 2, True, 4, 0, rough, 100_000, 60_000, 18_000, 90_000),
    ]
    found = stretches(played, rates.__getitem__, table)
    for at in ((1, 0), (1, 1)):
        assert found[at].more_shooting == pytest.approx(0, abs=1e-3), at
        assert found[at].more_others == pytest.approx(0, abs=1e-3), at
    assert (found[1, 2].chances, found[1, 2].others, found[1, 2].more_others) == (0, 0, 0)
    assert found[1, 2].more_shooting == pytest.approx(0, abs=1e-3)
    # Half the fouls of the first stretch: less by the odds of half the chance, and more in the others.
    less = [(1, 0, False, 0, 0, calm, 100_000, 60_000, 4_500, 2_500), *played[1:]]
    found = stretches(less, rates.__getitem__, table)
    assert found[1, 0].more_shooting < -0.5 and found[1, 0].more_others < -0.5
    assert found[1, 1].more_shooting > 0 and found[1, 1].more_others > 0


# E7: late-game tactics.


def test_a_team_that_fouls_on_purpose_more_than_the_league_has_a_ratio_above_1(paths: Paths) -> None:
    number = 0
    for place, (away, home) in enumerate(((LAKERS, NUGGETS), (CELTICS, NUGGETS), (LAKERS, CELTICS))):
        game = Played(paths, f"00225005{place:02d}", date(2026, 1, 6 + 2 * place), away, home)
        for team in (away, home):
            defense = game.other[team]
            # Four chances with 90 seconds left in the fourth quarter, the offense up by five. Denver
            # fouls on purpose every time, and the others never.
            for _ in range(4):
                if defense == NUGGETS:
                    number += 1
                    chance = game.add(
                        team, start_seconds=2790.0, seconds=3.0, end_type="free_throws", fta=2,
                        start_margin=5, period=4, other_fouls=(number,),
                    )  # fmt: skip
                    add_foul(
                        paths,
                        game.game_id,
                        number,
                        defense,
                        FIVES[defense][0],
                        2792.0,
                        possession=chance,
                        stint=1,
                    )
                else:
                    game.add(
                        team, start_seconds=2790.0, seconds=14.0, start_margin=5, period=4, zone="midrange"
                    )
    context = build(paths, E7={"k": BARELY})
    table = context.table("E7", LateGame)
    assert table is not None
    # Up by four to six, with a minute or more and two minutes or fewer left.
    up_by_five, a_minute_and_a_half = 2, 2
    # Each team had four such chances on offense in each of its two games, and Denver fouled the
    # eight of its opponents'.
    assert table.fouled_chances[up_by_five][a_minute_and_a_half] == 24
    assert table.fouled[up_by_five][a_minute_and_a_half] == pytest.approx(8 / 24, abs=1e-6)
    nuggets = context.number("E7", "intentional_foul_ratio", team_id=NUGGETS)
    lakers = context.number("E7", "intentional_foul_ratio", team_id=LAKERS)
    assert nuggets == pytest.approx(3.0, abs=1e-4) and lakers == pytest.approx(0.0, abs=1e-4)


def test_a_foul_on_purpose_is_followed_and_a_later_one_is_counted_apart(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    number = 0

    def fouled(*after: float, end_type: str) -> None:
        """A chance with 50 seconds left, the Lakers up by five, with a foul after each of ``after``."""
        nonlocal number
        numbers = tuple(range(number + 1, number + 1 + len(after)))
        number += len(after)
        trip: dict[str, Any] = {"end_type": end_type, "fta": 2 if end_type == "free_throws" else 0}
        chance = game.add(
            LAKERS, start_seconds=2830.0, seconds=14.0, start_margin=5, period=4, other_fouls=numbers,
            zone=None if end_type == "free_throws" else "midrange", **trip,
        )  # fmt: skip
        for one, seconds in zip(numbers, after, strict=True):
            add_foul(
                paths, game.game_id, one, NUGGETS, FIVES[NUGGETS][0], 2830.0 + seconds, possession=chance,
                stint=1,
            )  # fmt: skip

    # Forty in the penalty after 2 seconds, thirty with a foul to give, fouled again, and ten not.
    for _ in range(40):
        fouled(2.0, end_type="free_throws")
    for _ in range(30):
        fouled(3.0, 5.0, end_type="free_throws")
    for _ in range(10):
        fouled(4.0, end_type="missed_fg")
    # Of forty more, ten are fouled once the ball has been chased for ten seconds.
    for _ in range(10):
        fouled(10.0, end_type="free_throws")
    for _ in range(30):
        fouled(end_type="missed_fg")
    table = build(paths, E7={"k": BARELY}).table("E7", LateGame)
    assert table is not None
    up_by_five, a_minute = 2, table.foul_left.index(24.0)
    assert table.fouled[up_by_five][a_minute] == pytest.approx(80 / 120, abs=1e-6)
    # With every foul in one band, what the band is pulled toward is itself.
    assert table.foul_after[a_minute] == pytest.approx((40 * 2 + 30 * 3 + 10 * 4) / 80, abs=1e-6)
    assert table.again[a_minute] == pytest.approx(30 / 40, abs=1e-6)
    assert table.later[up_by_five][a_minute] == pytest.approx(10 / 40, abs=1e-6)
    # The other bands of the seconds left have none of their own.
    assert table.foul_after[0] == table.foul_after[a_minute] and table.again[0] == table.again[a_minute]
    assert table.later[0][a_minute] == 0.0


def test_garbage_time_is_no_late_game_pace(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    # Up by 12 with four minutes left the Lakers take 20 seconds; up by 25, in garbage time, 8.
    game.add(LAKERS, 5, start_seconds=2640.0, seconds=20.0, start_margin=12, period=4, zone="midrange")
    game.add(LAKERS, 5, start_seconds=2640.0, seconds=8.0, start_margin=25, period=4, zone="midrange")
    # And the rest of the game's chances after a make take 14.
    game.add(LAKERS, 20, start_seconds=100.0, seconds=14.0, zone="midrange")
    table = build(paths, E7={"k": BARELY}).table("E7", LateGame)
    assert table is not None
    assert table.pace_margins[-1] == (9, 19) and table.pace_margins[0] == (-19, -9)
    widest = len(table.pace_margins) - 1
    assert table.pace_chances[widest] == 5
    # A chance usually takes what all thirty do, and the five of the close game are pulled toward that by
    # ten usual chances.
    usual = (5 * 20.0 + 5 * 8.0 + 20 * 14.0) / 30
    assert table.usual_seconds == {"made_shot": pytest.approx(usual, abs=1e-6)}
    expected = (5 * 20.0 + 10 * 14.0) / (5 * usual + 10 * 14.0)
    assert table.pace[widest] == pytest.approx(expected, abs=1e-6)


def test_every_quarters_pace_is_against_the_whole_games(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    # How many chances of each quarter, their seconds, and the seconds from the tip they began at.
    many = 200
    for period, start, seconds, margin in (
        (1, 100.0, 12.0, 5), (2, 800.0, 13.0, -5), (3, 1600.0, 14.0, 0), (4, 2200.0, 15.4, 30),
        (4, 2700.0, 17.0, 5),
    ):  # fmt: skip
        game.add(LAKERS, many, start_seconds=start, seconds=seconds, start_margin=margin, period=period,
                 zone="midrange")  # fmt: skip
    # One that began within a shot clock of the end of its quarter is in none of them.
    game.add(LAKERS, many, start_seconds=700.0, seconds=3.0, zone="midrange")
    table = build(paths, E7={"k": BARELY}).table("E7", LateGame)
    assert table is not None
    usual = (12.0 + 13.0 + 14.0 + 15.4 + 17.0) / 5
    assert table.usual_seconds["made_shot"] == pytest.approx(usual, abs=1e-6)

    def pulled(seconds: float) -> float:
        return (many * seconds + 10 * 14.0) / (many * usual + 10 * 14.0)

    assert table.quarter_pace == pytest.approx([pulled(one) for one in (12.0, 13.0, 14.0)], abs=1e-6)
    assert table.quarter_chances == (many,) * 3
    # Up by thirty with eleven minutes left is no garbage time yet, and the band past the last is for it.
    assert table.fourth_margins == ((-20, -20), *table.pace_margins, (20, 20))
    assert table.fourth_pace[-1] == pytest.approx(pulled(15.4), abs=1e-6)
    assert table.fourth_chances == (0,) * 8 + (many,)
    assert table.pace[table.pace_margins.index((4, 8))] == pytest.approx(pulled(17.0), abs=1e-6)
    # Between them they leave the game as long as it was, but for the pull.
    paces = [*table.quarter_pace, table.fourth_pace[-1], table.pace[table.pace_margins.index((4, 8))]]
    assert sum(paces) / 5 == pytest.approx(1.0, abs=1e-3)


def test_a_team_that_shoots_early_with_40_seconds_left_goes_for_two(paths: Paths) -> None:
    game = Played(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    # With 38 seconds left in the first quarter the Lakers shoot after 6 seconds, and Denver after 16.
    for _ in range(5):
        game.add(LAKERS, start_seconds=682.0, seconds=6.0, zone="midrange")
        game.add(NUGGETS, start_seconds=682.0, seconds=16.0, zone="midrange")
    context = build(paths, E7={"k": BARELY})
    table = context.table("E7", LateGame)
    assert table is not None
    band = table.two_for_one_left.index(36.0)
    assert table.two_for_one[band] == 0.5 and table.two_for_one_chances[band] == 10
    assert context.number("E7", "two_for_one_ratio", team_id=LAKERS) == pytest.approx(2.0, abs=1e-4)
    assert context.number("E7", "two_for_one_ratio", team_id=NUGGETS) == pytest.approx(0.0, abs=1e-4)


# D8 and F6: defensive assignments and the size mismatch.

GUARD = Position(0.9, 0.1, 0.0, 1000.0)
BIG = Position(0.0, 0.1, 0.9, 1000.0)


def test_a_defender_who_guards_guards_is_expected_on_the_guards() -> None:
    scores = {1: GUARD, 2: BIG, 21: GUARD, 22: BIG}
    # Last season and this one, each defender of either team guarded his own kind 30 possessions a
    # game and the other kind 5.
    rows = [
        (season, defender, attacker, 30.0 if scores[defender] is scores[attacker] else 5.0)
        for season in (2024, 2025)
        for defender, attacker in ((21, 1), (21, 2), (22, 1), (22, 2), (1, 21), (1, 22), (2, 21), (2, 22))
    ]
    week = week_of(rows, scores, 2025)
    # Guards guard guards.
    assert week.league[0][0] > week.league[0][2] and week.league[2][2] > week.league[2][0]
    shares = {player: defender_shares(week, scores, player, 1.0) for player in scores}
    assert shares[21][0][0] > 0.7 and shares[22][0][2] > 0.7
    # Last season's possessions count for half.
    assert shares[21][1] == pytest.approx(1.5 * 35.0)
    teams = {1: LAKERS, 2: LAKERS, 21: NUGGETS, 22: NUGGETS}
    presence: dict[int, tuple[float, float] | None] = dict.fromkeys(scores, (35.0, 10.0))
    found = assignments(teams, {p: s for p, (s, _) in shares.items()}, presence, week.guarded, scores, BARELY)
    # With barely any weight on the two teams' meetings, their roles say who guards whom.
    assert found[1][0][0] == 21 and found[2][0][0] == 22
    assert found[1][0][1] > 0.7
    # Their meetings say the same, and held to them the chances are the meetings' shares.
    held = assignments(teams, {p: s for p, (s, _) in shares.items()}, presence, week.guarded, scores, 1e-9)
    met = dict(held[1])
    assert met[21] == pytest.approx(45 / 52.5, abs=1e-4)
    # A defender who has guarded nobody isn't expected on anybody.
    presence[22] = None
    alone = assignments(teams, {p: s for p, (s, _) in shares.items()}, presence, week.guarded, scores, BARELY)
    assert [defender for defender, _ in alone[2]] == [21]


def test_one_game_of_a_new_season_moves_a_defenders_possessions_by_its_share() -> None:
    # Forty possessions a game in ten games last season, and eight in the first of this one.
    found = pooled({2024: [40.0] * 10, 2025: [8.0]}, 2025)
    assert found is not None and found[0] == pytest.approx((200 + 8) / 6, abs=1e-6) and found[1] == 6.0
    assert pooled({2024: [40.0] * 10}, 2025) == (40.0, 5.0)
    assert pooled({}, 2025) is None


def test_the_usual_edge_reads_last_season_for_half(paths: Paths) -> None:
    new_year = eastern(date(2025, 1, 1), 9)
    for player, team, height in ((1, LAKERS, 74), (21, NUGGETS, 75), (22, NUGGETS, 84)):
        add_roster_spell(paths, player, team, new_year)
        add_player(paths, player, height=height)
    # Last season the big guarded him in ten games, and this season the guard in one.
    for place in range(10):
        add_game(paths, f"00224005{place:02d}", date(2025, 1, 6 + place), NUGGETS, LAKERS, season=2024)
        add_matchup(paths, f"00224005{place:02d}", 1, 22, 30.0)
    add_game(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    add_matchup(paths, "0022500501", 1, 21, 30.0)
    context = build(paths, F6={})
    usual = [v for v in context.of("F6") if v.name == "usual_height_edge" and v.player_id == 1]
    # Ten games of -10 inches at half weight and one of -1: not -1 after one game.
    assert usual[0].number == pytest.approx((150 * -10 + 30 * -1) / 180, abs=1e-4)
    assert usual[0].sample == 180.0


def test_assignments_and_the_size_mismatch_on_a_game(paths: Paths) -> None:
    new_year = eastern(date(2026, 1, 1), 9)
    for player, team, height in ((1, LAKERS, 74), (2, LAKERS, 83), (21, NUGGETS, 75), (22, NUGGETS, 84)):
        add_roster_spell(paths, player, team, new_year)
        add_player(paths, player, height=height)
    add_game(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    for defender, attacker, possessions in ((21, 1, 30.0), (22, 2, 30.0), (21, 2, 4.0), (22, 1, 6.0)):
        add_matchup(paths, "0022500501", attacker, defender, possessions)
    context = build(paths, D8={"meeting_k": 1e-9}, F6={})
    table = context.table("D8", Assignments)
    assert table is not None
    guarded_by = dict(table.guarded_by[1])
    assert guarded_by[21] == pytest.approx(30 / 36, abs=1e-4) and guarded_by[22] == pytest.approx(
        6 / 36, abs=1e-4
    )
    assert table.guarded_by[1][0][0] == 21
    assert context.number("D8", "guarded_per_game", team_id=NUGGETS, player_id=21) == 34.0
    # Nobody has a position score, so every defender's shares are the league's.
    shares = [
        context.number("D8", f"guards_{role}_share", team_id=NUGGETS, player_id=21)
        for role in ("guard", "wing", "big")
    ]
    assert sum(share for share in shares if share is not None) == pytest.approx(1.0, abs=1e-5)
    # The Lakers' guard is an inch shorter than the defender expected on him most, and an inch and a
    # half by the chances of both.
    assert context.number("F6", "primary_height_edge", team_id=LAKERS, player_id=1) == -1.0
    assert context.number("F6", "height_edge", team_id=LAKERS, player_id=1) == pytest.approx(
        74 - (75 * 30 + 84 * 6) / 36, abs=1e-4
    )
    assert context.number("F6", "usual_height_edge", team_id=LAKERS, player_id=1) == pytest.approx(
        74 - (75 * 30 + 84 * 6) / 36, abs=1e-4
    )
    for outcome in ("three", "rim_make", "other_make"):
        assert context.number("F6", f"{outcome}_per_inch") is not None
    assert context.number("F6", "rim_per_inch") is None


# F7: familiarity.


def test_familiarity_counts_the_possessions_of_each_five_and_pair_on_tonights_roster() -> None:
    first, second, gone = (1, 2, 3, 4, 5), (1, 2, 3, 4, 6), (1, 2, 3, 4, 9)
    stints: list[tuple[int, tuple[int, ...], int]] = [
        (LAKERS, first, 20), (LAKERS, second, 10), (LAKERS, first, 6), (LAKERS, gone, 4),
    ]  # fmt: skip
    totals, table = familiarity(stints, {LAKERS: frozenset(range(1, 9))})
    assert totals == {LAKERS: 40}
    assert table.fives == {(LAKERS, *first): 26, (LAKERS, *second): 10}
    # A pair counts every stint they shared, a five with a player who has left among them.
    assert table.pairs[LAKERS, 1, 2] == 40
    assert table.pairs[LAKERS, 1, 5] == 26 and (LAKERS, 5, 6) not in table.pairs
    assert (LAKERS, 1, 9) not in table.pairs
    # A five comes in any order and is kept from the lowest id up.
    _, shuffled = familiarity([(LAKERS, (5, 3, 1, 4, 2), 7)], {LAKERS: frozenset(range(1, 9))})
    assert shuffled.fives == {(LAKERS, 1, 2, 3, 4, 5): 7} and (LAKERS, 1, 5) in shuffled.pairs


def test_familiarity_gives_no_table_before_a_team_has_played(paths: Paths) -> None:
    context = build(paths, F7={})
    assert context.number("F7", "possessions", team_id=LAKERS) == 0
    assert context.table("F7", Familiarity) is None


def test_familiarity_reads_this_seasons_stints_of_the_two_teams(paths: Paths) -> None:
    new_year = eastern(date(2026, 1, 1), 9)
    for player in FIVES[LAKERS]:
        add_roster_spell(paths, player, LAKERS, new_year)
    add_game(paths, "0022500501", date(2026, 1, 6), CELTICS, LAKERS)
    add_stint(paths, "0022500501", 1, FIVES[LAKERS], FIVES[CELTICS], home=(30, 33), away=(29, 30))
    # Last season's game isn't this season's.
    add_game(paths, "0022400501", date(2025, 1, 6), CELTICS, LAKERS, season=2024)
    add_stint(paths, "0022400501", 1, FIVES[LAKERS], FIVES[CELTICS])
    context = build(paths, F7={})
    assert context.number("F7", "possessions", team_id=LAKERS) == 59
    assert context.number("F7", "possessions", team_id=NUGGETS) == 0
    assert context.number("F7", "fives_played", team_id=LAKERS) == 1
    table = context.table("F7", Familiarity)
    assert table is not None and table.fives == {(LAKERS, *FIVES[LAKERS]): 59}
    assert len(table.pairs) == 10


# Stage 2 stays as it was, and stage 3 is the same each time.


def planted(paths: Paths) -> None:
    """A little of everything stage 2 and stage 3 read."""
    with batch(paths):
        paced_round_robin(paths)
        end_of_quarters(paths, "0022500520", date(2026, 1, 13), heaves=3)
        new_year = eastern(date(2026, 1, 1), 9)
        for team in (LAKERS, NUGGETS):
            for player in FIVES[team]:
                add_roster_spell(paths, player, team, new_year)
                add_player(paths, player, height=78 + player % 10)
        for defender, attacker in zip(FIVES[NUGGETS], FIVES[LAKERS], strict=True):
            add_matchup(paths, "0022500500", attacker, defender, 20.0)
            add_matchup(paths, "0022500500", defender, attacker, 18.0)


def test_stage_3_leaves_every_stage_2_value_and_table_as_it_was(paths: Paths) -> None:
    planted(paths)
    kept = repo_registry().features
    without = FeaturesSettings(
        description="Stage 2 alone.",
        features={
            feature_id: entry.model_copy(update={"status": "dropped"}) if feature_id in STAGE_3 else entry
            for feature_id, entry in kept.items()
        },
    )
    assert {feature_id for feature_id, entry in kept.items() if entry.stage == 3} == set(STAGE_3)
    before, after = build(paths, stage=2, registry=without), build(paths, stage=2, registry=repo_registry())
    assert len(before.values) > 100
    assert before.values == after.values
    assert [(given.feature, given.name, given.digest) for given in before.tables] == [
        (given.feature, given.name, given.digest) for given in after.tables
    ]
    # Only the feature set's ID tells them apart, as it does for any feature added.
    assert before.feature_set_id != after.feature_set_id


def test_a_stage_3_context_is_the_same_each_time_it_is_built(paths: Paths) -> None:
    planted(paths)
    # The size mismatch (F6) and familiarity (F7) are dropped, and what the registry builds of stage 3 is
    # the rest.
    first, second = build(paths, registry=repo_registry()), build(paths, registry=repo_registry())
    assert {value.feature for value in first.values} >= {"D8", "H6", "H7"}
    assert {given.feature for given in first.tables} >= {"D8", "H6", "H7"}
    assert not {"F6", "F7"} & {value.feature for value in first.values}
    assert first.hash == second.hash
