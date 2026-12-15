"""Stage 3's features, fitted on made-up games with the answer planted in them: the start type and
the shot clock (H6), second-chance shots (E8), the end of a period (H7), the penalty (H3), late-game
tactics (E7), defensive assignments (D8), the size mismatch (F6) and familiarity (F7). With them,
that adding stage 3 leaves every stage 2 value as it was, and that a stage 3 context is the same
each time it is built."""

import math
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path

import pytest

from swish.common import FeaturesSettings, Paths
from swish.db import visit
from swish.features import Context, build_context, queries, read_registry
from swish.features.familiarity import Familiarity, familiarity
from swish.features.flow import EndOfPeriod, SecondChances, StartShifts
from swish.features.late_game import LateGame
from swish.features.matchups import Assignments, assignments, defender_shares, week_of
from swish.features.penalty import Penalty, to_give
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
    # One team on offense and one defending: the league's shift is what moves, the teams' held by k.
    context = build(paths)
    three, rim = (context.number("E8", f"league_{outcome}_shift") for outcome in ("three", "rim"))
    assert three is not None and three < -1.0
    assert rim is not None and rim > 1.0
    # The Lakers' own effect on offense has the trials behind it as its sample.
    lakers = [v for v in context.of("E8") if v.name == "offense_rim_shift" and v.team_id == LAKERS]
    assert lakers and lakers[0].sample == 32.0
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
    assert context.number("H3", "in_penalty_relative") == pytest.approx(1.0, abs=1e-6)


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
    presence: dict[int, tuple[float, int] | None] = dict.fromkeys(scores, (35.0, 10))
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


def test_assignments_and_the_size_mismatch_on_a_game(paths: Paths) -> None:
    new_year = eastern(date(2026, 1, 1), 9)
    for player, team, height in ((1, LAKERS, 74), (2, LAKERS, 83), (21, NUGGETS, 75), (22, NUGGETS, 84)):
        add_roster_spell(paths, player, team, new_year)
        add_player(paths, player, height=height)
    add_game(paths, "0022500501", date(2026, 1, 6), NUGGETS, LAKERS)
    for defender, attacker, possessions in ((21, 1, 30.0), (22, 2, 30.0), (21, 2, 4.0), (22, 1, 6.0)):
        add_matchup(paths, "0022500501", attacker, defender, possessions)
    context = build(paths, D8={"meeting_k": 1e-9})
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
    for outcome in ("three", "rim", "rim_make", "other_make"):
        assert context.number("F6", f"{outcome}_per_inch") is not None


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


def test_familiarity_reads_this_seasons_stints_of_the_two_teams(paths: Paths) -> None:
    new_year = eastern(date(2026, 1, 1), 9)
    for player in FIVES[LAKERS]:
        add_roster_spell(paths, player, LAKERS, new_year)
    add_game(paths, "0022500501", date(2026, 1, 6), CELTICS, LAKERS)
    add_stint(paths, "0022500501", 1, FIVES[LAKERS], FIVES[CELTICS], home=(30, 33), away=(29, 30))
    # Last season's game isn't this season's.
    add_game(paths, "0022400501", date(2025, 1, 6), CELTICS, LAKERS, season=2024)
    add_stint(paths, "0022400501", 1, FIVES[LAKERS], FIVES[CELTICS])
    context = build(paths)
    assert context.number("F7", "possessions", team_id=LAKERS) == 59
    assert context.number("F7", "possessions", team_id=NUGGETS) == 0
    assert context.number("F7", "fives_played", team_id=LAKERS) == 1
    table = context.table("F7", Familiarity)
    assert table is not None and table.fives == {(LAKERS, *FIVES[LAKERS]): 59}
    assert len(table.pairs) == 10


# Stage 2 stays as it was, and stage 3 is the same each time.


def planted(paths: Paths) -> None:
    """A little of everything stage 2 and stage 3 read."""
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
    first, second = build(paths, registry=repo_registry()), build(paths, registry=repo_registry())
    assert {value.feature for value in first.values} >= {"D8", "F6", "F7", "H6", "H7"}
    assert {given.feature for given in first.tables} >= {"D8", "F7", "H6", "H7"}
    assert first.hash == second.hash
