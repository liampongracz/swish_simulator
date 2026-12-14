"""The loop: games played chance by chance, held to rates planted so that what must come out is
known by hand."""

from dataclasses import replace

import numpy as np
import pytest

from swish.simulator import loop, output, seeds
from swish.simulator.checks import all_passed, check
from swish.simulator.errors import SimulatorError
from swish.simulator.loop import END_TYPES, NOBODY, Trace
from swish.simulator.output import Simulations, join
from swish.simulator.rates import LeagueRates, at_league_rates, stand_in
from swish.simulator.rotation import AWAY, HOME, made_up, roster_of
from tests.simulator.helpers import SEED, matchup, played


def plain(**changed: object) -> LeagueRates:
    """A league with nothing in it but shots at the rim, half of which go in and all of whose
    misses the defense rebounds. Every chance takes 24 seconds, so a quarter holds 30 of them and
    is cut by the horn with the thirty-first under way. A test changes what it is about."""
    lengths = np.zeros(241)
    lengths[240] = 1.0
    league = LeagueRates(
        lengths=tuple(lengths.tolist()),
        chances_per_quarter=30.0,
        leftover=1.0,
        team_turnover=0.0,
        lost=0.0,
        turnover=0.0,
        live=0.0,
        offensive_foul=0.0,
        trip=0.0,
        trip_shots=(0.0, 1.0, 0.0),
        trip_keeps=0.0,
        zones=(1.0, 0.0, 0.0, 0.0, 0.0),
        shooting_foul=(0.0,) * 5,
        make=(0.5,) * 5,
        assisted=(0.0,) * 5,
        blocked=(0.0,) * 5,
        make_fouled=(0.0, 0.0),
        free_throw=0.75,
        rebounds=((0.0, 1.0, 0.0, 0.0, 0.0, 0.0),) * 6,
        other_fouls=0.0,
        technicals=0.0,
        technical_made=0.0,
    )
    return replace(league, **changed)  # type: ignore[arg-type]


def play(league: LeagueRates, games: int = 200, **how: bool | int) -> Simulations:
    return played(games, rates=at_league_rates(league, 10), **how)  # type: ignore[arg-type]


def total(sims: Simulations, name: str) -> np.ndarray:
    """One statistic summed over each game's players, by game and team."""
    return sims.stat(name).astype(np.int64).sum(axis=2)


def regulation(sims: Simulations) -> np.ndarray:
    return np.asarray(sims.overtimes == 0)


def test_every_rule_holds_in_games_at_the_leagues_rates() -> None:
    sims = played(400)
    assert all_passed(check(sims)), check(sims)
    # About the league's game: 115 to 125 points a team, and one game in forty or so to overtime.
    assert 115 < sims.points.mean() < 125 and 0.005 < (sims.overtimes > 0).mean() < 0.08
    assert sims.lines.shape == (400, 2, 10, len(output.LOOP_STATS)) and sims.stage == 2


def test_the_same_seed_gives_the_same_games_and_another_seed_others() -> None:
    first = played(150)
    assert first.digest() == played(150).digest()
    assert first.digest() != played(150, seed=SEED + 1).digest()
    assert first.digest() != played(150, block=1).digest()


def test_a_short_run_is_the_first_block_of_a_long_one() -> None:
    blocks = [played(120, block=block) for block in range(3)]
    whole = join(blocks)
    assert whole.games == 360 and all_passed(check(whole))
    assert (whole.lines[:120] == blocks[0].lines).all() and (whole.points[120:240] == blocks[1].points).all()
    first = join(blocks[:1])
    assert first.digest() == blocks[0].digest()
    # A period only one block reached is there for all of them, and empty where it wasn't played.
    assert whole.periods is not None and whole.periods.shape[2] == 4 + int(whole.overtimes.max())


def test_a_quarter_holds_the_leagues_count_of_chances() -> None:
    league = stand_in()
    sims = played(300, traced=300)
    trace = sims.trace
    assert isinstance(trace, Trace)
    counted = (trace.column("end_type") != END_TYPES.index("period_end")) & (trace.column("period") <= 4)
    assert counted.sum() / (4 * 300) == pytest.approx(league.chances_per_quarter, abs=0.25)
    # The horn cuts a chance in the league's share of periods.
    cut = (trace.column("end_type") == END_TYPES.index("period_end")).sum()
    periods = 4 * 300 + int(sims.overtimes.sum())
    assert cut / periods == pytest.approx(league.leftover, abs=0.03)


def test_with_only_shots_at_the_rim_every_chance_is_one_and_changes_hands() -> None:
    sims = play(plain())
    assert all_passed(check(sims))
    played_in_regulation = regulation(sims)
    # Thirty chances a quarter, every one a shot.
    assert (total(sims, "fga").sum(axis=1)[played_in_regulation] == 120).all()
    for nothing in ("fg3a", "fta", "tov", "oreb", "ast", "blk", "stl", "pf"):
        assert total(sims, nothing).sum() == 0
    # Each miss is the other team's defensive rebound, and a make is worth two.
    misses = total(sims, "fga") - total(sims, "fgm")
    assert (total(sims, "dreb") == misses[:, ::-1]).all() and (sims.points == 2 * total(sims, "fgm")).all()
    assert total(sims, "fgm").sum() / total(sims, "fga").sum() == pytest.approx(0.5, abs=0.02)
    # The ball changes hands with every chance: 31 possessions a quarter with the one the horn cut.
    assert sims.possessions is not None
    assert (sims.possessions[:, :, :4].sum(axis=1) == 31).all()
    assert (np.abs(sims.possessions[:, HOME] - sims.possessions[:, AWAY]) <= 1).all()


def test_a_period_that_ends_on_a_play_has_no_possession_after_it() -> None:
    sims = play(plain(leftover=0.0))
    assert sims.possessions is not None and (sims.possessions[:, :, :4].sum(axis=1) == 30).all()


def test_every_player_ends_his_teams_chances_as_often_at_league_rates() -> None:
    sims = play(plain(), 400)
    # A starter is on the floor for two thirds of the game and a reserve for a third, so a starter
    # takes two shots for each of a reserve's.
    shots = sims.stat("fga").astype(np.int64).sum(axis=(0, 1))
    assert shots[:5].sum() / shots[5:].sum() == pytest.approx(2.0, abs=0.06)
    assert shots.max() / shots[:5].min() < 1.06


def test_threes_are_worth_three() -> None:
    sims = play(plain(zones=(0.0, 0.0, 0.0, 0.0, 1.0)))
    assert (sims.stat("fg3a") == sims.stat("fga")).all() and (sims.stat("fg3m") == sims.stat("fgm")).all()
    assert (sims.points == 3 * total(sims, "fgm")).all() and all_passed(check(sims))


def test_assists_and_blocks_go_to_another_player_at_the_zones_rate() -> None:
    sims = play(plain(assisted=(1.0,) * 5, blocked=(1.0,) * 5))
    assert all_passed(check(sims))
    # Every make is assisted by a teammate, and every miss blocked by a defender.
    assert (total(sims, "ast") == total(sims, "fgm")).all()
    misses = total(sims, "fga") - total(sims, "fgm")
    assert (total(sims, "blk") == misses[:, ::-1]).all()
    made = sims.stat("fgm").astype(np.int64)
    assert (sims.stat("ast") <= made.sum(axis=2, keepdims=True) - made).all()
    half = play(plain(assisted=(0.5,) * 5))
    assert total(half, "ast").sum() / total(half, "fgm").sum() == pytest.approx(0.5, abs=0.02)


def test_an_offensive_rebound_keeps_the_possession() -> None:
    sims = play(plain(rebounds=((1.0, 0.0, 0.0, 0.0, 0.0, 0.0),) * 6))
    assert all_passed(check(sims))
    misses = total(sims, "fga") - total(sims, "fgm")
    assert (total(sims, "oreb") == misses).all() and total(sims, "dreb").sum() == 0
    # Only a make gives the ball up: a quarter's possessions are its start and one after each make,
    # the one a make at the horn started included.
    assert sims.periods is not None and sims.possessions is not None
    makes = sims.periods.astype(np.int64).sum(axis=1) // 2
    assert (sims.possessions.sum(axis=1)[:, :4] == 1 + makes[:, :4]).all()


def test_a_rebound_credited_to_the_team_is_no_players() -> None:
    sims = play(plain(rebounds=((0.0, 0.0, 0.5, 0.5, 0.0, 0.0),) * 6))
    assert all_passed(check(sims)) and total(sims, "oreb").sum() == 0 and total(sims, "dreb").sum() == 0
    misses = total(sims, "fga") - total(sims, "fgm")
    credited = sims.team_stat(output.TEAM_OREB) + sims.team_stat(output.TEAM_DREB)[:, ::-1]
    assert (credited == misses).all() and (sims.team_stat(output.MISSES_IN_PLAY) == misses).all()
    dead = play(plain(rebounds=((0.0, 0.0, 0.0, 0.0, 0.5, 0.5),) * 6))
    assert all_passed(check(dead)) and dead.team_stat(output.MISSES_IN_PLAY).sum() == 0


def test_turnovers_are_a_players_or_the_teams_and_a_steal_is_a_defenders() -> None:
    sims = play(plain(turnover=0.5, live=1.0))
    assert all_passed(check(sims))
    assert (total(sims, "stl") == total(sims, "tov")[:, ::-1]).all()
    in_regulation = regulation(sims)
    ended = total(sims, "tov") + total(sims, "fga")
    assert (ended.sum(axis=1)[in_regulation] == 120).all()
    assert total(sims, "tov").sum() / ended.sum() == pytest.approx(0.5, abs=0.02)
    # A dead-ball turnover is nobody's steal, and half of these are the player's own foul.
    dead = play(plain(turnover=0.5, offensive_foul=0.5))
    assert total(dead, "stl").sum() == 0
    assert total(dead, "pf").sum() / total(dead, "tov").sum() == pytest.approx(0.5, abs=0.03)
    # A turnover charged to the team, and a ball lost with nothing charged, are no player's.
    team = play(plain(team_turnover=0.3, lost=0.2))
    shots = total(team, "fga").sum(axis=1)[regulation(team)]
    assert total(team, "tov").sum() == 0 and shots.mean() == pytest.approx(60, abs=1.5)
    charged = team.team_stat(output.TEAM_TOV).astype(np.int64).sum(axis=1)[regulation(team)]
    assert charged.mean() == pytest.approx(36, abs=1.5)


def test_a_foul_on_a_shot_gives_free_throws_and_a_missed_one_is_no_attempt() -> None:
    sims = play(plain(shooting_foul=(1.0,) * 5), fouls_out=False)
    assert all_passed(check(sims))
    # Every chance is a fouled miss: two free throws and no field goal attempt.
    assert total(sims, "fga").sum() == 0 and (total(sims, "fta").sum(axis=1)[regulation(sims)] == 240).all()
    assert total(sims, "ftm").sum() / total(sims, "fta").sum() == pytest.approx(0.75, abs=0.01)
    assert (sims.points == total(sims, "ftm")).all()
    threes = play(plain(shooting_foul=(1.0,) * 5, zones=(0.0, 0.0, 0.0, 1.0, 0.0)), fouls_out=False)
    assert (total(threes, "fta").sum(axis=1)[regulation(threes)] == 360).all()
    # A fouled shot that goes in counts, with one free throw after it.
    and_one = play(plain(shooting_foul=(1.0,) * 5, make_fouled=(1.0, 1.0)), fouls_out=False)
    assert (total(and_one, "fga") == total(and_one, "fgm")).all()
    assert (total(and_one, "fta") == total(and_one, "fgm")).all() and all_passed(check(and_one))


def test_a_trip_for_a_foul_away_from_a_shot_gives_what_the_league_gives() -> None:
    sims = play(plain(trip=1.0, trip_shots=(0.25, 0.5, 0.25)), fouls_out=False)
    assert all_passed(check(sims)) and total(sims, "fga").sum() == 0
    trips = 120 * int(regulation(sims).sum())
    assert total(sims, "fta").sum(axis=1)[regulation(sims)].sum() / trips == pytest.approx(2.0, abs=0.03)
    # With the ball given back after the free throws, the offense never gives it up.
    kept = play(plain(trip=1.0, trip_keeps=1.0), fouls_out=False)
    assert kept.possessions is not None and (kept.possessions[:, :, :4].sum(axis=1) == 1).all()
    assert total(kept, "oreb").sum() == 0 and total(kept, "dreb").sum() == 0


def test_a_sixth_foul_puts_a_player_out_and_the_teammate_who_has_played_most_comes_on() -> None:
    # Half the chances are a foul on the shot: about seven a team each quarter.
    sims = play(plain(shooting_foul=(0.5,) * 5), 300)
    assert all_passed(check(sims)) and sims.fouled_out_at is not None and sims.short_handed is not None
    fouls, seconds = sims.stat("pf"), sims.stat("seconds")
    out = sims.fouled_out_at >= 0
    assert fouls.max() == 6 and (fouls[out] == 6).all() and (fouls[~out] < 6).all()
    assert out.any(axis=(1, 2)).mean() > 0.9
    # He plays the step he fouled out in to its end, and no more, unless nobody is left to send on.
    full = ~sims.short_handed[:, :, None]
    assert (seconds[out & full] == sims.fouled_out_at[out & full]).all()
    assert (sims.fouled_out_at[out] % 30 == 0).all()
    # Where one player of a team is out with time of the plan's left to play, a teammate has it.
    planned = made_up(10).seconds(10)
    one_out = (out.sum(axis=2) == 1) & regulation(sims)[:, None]
    cut_short = one_out[:, :, None] & out & (seconds < planned)
    assert cut_short.any()
    gained = (seconds > planned).any(axis=2)
    assert (
        gained[cut_short.any(axis=2)].all() and not gained[~out.any(axis=2) & regulation(sims)[:, None]].any()
    )


def test_the_teammate_off_the_floor_who_has_played_the_most_takes_the_place() -> None:
    roster, plan, rates = matchup()
    tip, floor = seeds.stream(1, 0, seeds.TIP), seeds.stream(1, 0, seeds.FLOOR)
    block = loop._Block(rates, roster, plan, 2, tip, floor, traced=0, fouls_out=True)
    alive = np.arange(2)
    block.lineup[:, HOME] = [0, 1, 2, 3, 4]
    # Off the floor, the player at place 7 has played the most, then the one at 5.
    block.box[:, HOME, 5:, 0] = [600, 0, 900, 300, 300]
    # In the first game the players at places 1 and 3 are out. In the second nobody is.
    block.done[0, HOME, [1, 3]] = True
    block._replace(alive, HOME, 0)
    assert block.lineup[0, HOME].tolist() == [0, 7, 2, 5, 4] and block.lineup[1, HOME].tolist() == [
        0,
        1,
        2,
        3,
        4,
    ]
    assert not block.short_handed.any()
    # With everybody off the floor out too, he stays and the game is marked.
    block.lineup[0, HOME] = [0, 1, 2, 3, 4]
    block.done[0, HOME, 5:] = True
    block._replace(alive, HOME, 0)
    assert block.lineup[0, HOME].tolist() == [0, 1, 2, 3, 4]
    assert block.short_handed.tolist() == [[True, False], [False, False]]


def test_a_team_with_nobody_left_to_send_on_plays_on_short_handed() -> None:
    sims = play(plain(shooting_foul=(1.0,) * 5), 60)
    assert all_passed(check(sims)) and sims.short_handed is not None and sims.fouled_out_at is not None
    # Sixty fouls a team each half: all ten of a team are out before the end, and the fouls stop.
    assert sims.short_handed.all() and sims.stat("pf").max() == 6
    assert (sims.fouled_out_at >= 0).all(axis=2).any(axis=1).all()


def test_a_replay_keeps_the_plan_and_charges_nobody_a_sixth_foul() -> None:
    sims = play(plain(shooting_foul=(0.5,) * 5), 200, fouls_out=False)
    assert all_passed(check(sims)) and sims.fouled_out_at is not None and sims.short_handed is not None
    assert sims.stat("pf").max() == 5 and (sims.fouled_out_at == -1).all() and not sims.short_handed.any()
    in_regulation = regulation(sims)
    assert (sims.stat("seconds")[in_regulation] == made_up(10).seconds(10)).all()
    assert sims.on_floor is not None and sims.on_floor.shape[:2] == (2, 10)
    assert sims.on_floor[:, :, :96].sum(axis=1) == pytest.approx(5.0)
    assert set(np.unique(sims.on_floor[:, :, :96]).tolist()) == {0.0, 1.0}


def test_a_technical_free_throw_is_either_teams() -> None:
    sims = play(plain(technicals=1.0, technical_made=1.0))
    assert all_passed(check(sims))
    # One for each chance, to either team with even odds, and every one made.
    shot = total(sims, "fta")
    assert (shot.sum(axis=1)[regulation(sims)] == 120).all() and (total(sims, "ftm") == shot).all()
    assert shot[:, HOME].sum() / shot.sum() == pytest.approx(0.5, abs=0.02)
    assert (sims.points == 2 * total(sims, "fgm") + shot).all()


def test_only_games_tied_after_four_quarters_play_on_and_none_ends_tied() -> None:
    sims = play(plain(), 600)
    assert sims.periods is not None and sims.periods.shape[2] > 4
    after_four = sims.periods[:, :, :4].astype(np.int64).sum(axis=2)
    tied = after_four[:, HOME] == after_four[:, AWAY]
    assert tied.any() and ((sims.overtimes > 0) == tied).all()
    assert (sims.points[:, HOME] != sims.points[:, AWAY]).all()
    assert (sims.periods[~tied][:, :, 4:] == 0).all()
    # An overtime is five minutes for five players a team.
    owed = (2880 + 300 * sims.overtimes.astype(np.int64)) * 5
    assert (total(sims, "seconds") == owed[:, None]).all()


def test_the_tip_decides_who_starts_each_quarter() -> None:
    sims = play(plain(), 40, traced=40)
    trace = sims.trace
    assert isinstance(trace, Trace) and len(trace) > 40 * 120
    game, period, offense = (trace.column(name).astype(np.int64) for name in ("game", "period", "offense"))
    first: dict[tuple[int, int], int] = {}
    for row in range(len(game)):
        first.setdefault((int(game[row]), int(period[row])), int(offense[row]))
    starts = np.array([[first[one, quarter] for quarter in (1, 2, 3, 4)] for one in range(40)])
    # The winner of the tip has the first and fourth quarters, and the other team the two between.
    assert (starts[:, 0] == starts[:, 3]).all() and (starts[:, 1] == starts[:, 2]).all()
    assert (starts[:, 0] != starts[:, 1]).all() and 0.2 < starts[:, 0].mean() < 0.8


def test_the_trace_adds_up_to_the_box_score() -> None:
    sims = play(replace(stand_in(), technicals=0.0), 50, traced=20)
    trace = sims.trace
    assert isinstance(trace, Trace) and set(trace.column("game").tolist()) == set(range(20))
    game, offense = trace.column("game").astype(np.intp), trace.column("offense").astype(np.intp)
    points = trace.column("is_made") * trace.column("shot_value") + trace.column("ftm")
    scored = np.zeros((20, 2), dtype=np.int64)
    np.add.at(scored, (game, offense), points.astype(np.int64))
    assert (scored == sims.points[:20]).all()
    # A chance nobody ended names nobody, and only a shot has a zone.
    nobody = trace.column("player") == NOBODY
    assert (trace.column("zone")[nobody] == NOBODY).all() and (trace.column("fta")[nobody] == 0).all()
    assert (trace.column("end_seconds") >= trace.column("start_seconds")).all()
    assert trace.column("home_five").shape == (len(trace), 5)
    # An untraced block has no trace, and its games are the same games.
    assert play(replace(stand_in(), technicals=0.0), 50).digest() == sims.digest()


def test_rates_under_which_no_game_ends_are_stopped() -> None:
    with pytest.raises(SimulatorError, match="still tied after 20 overtimes"):
        play(plain(turnover=1.0), 5)


def test_a_block_needs_a_game_and_rates_and_a_plan_that_fit_the_roster() -> None:
    roster, plan, rates = matchup()
    tip, floor = seeds.stream(1, 0, seeds.TIP), seeds.stream(1, 0, seeds.FLOOR)
    with pytest.raises(SimulatorError, match="at least one game"):
        loop.play("g", rates, roster, plan, 0, tip, floor)
    with pytest.raises(SimulatorError, match="different number of places"):
        loop.play("g", at_league_rates(stand_in(), 12), roster, plan, 5, tip, floor)
    short = roster_of(1, 2, range(101, 108), range(201, 211))
    with pytest.raises(SimulatorError, match="a place of team 1 on the floor that nobody has"):
        loop.play("g", rates, short, plan, 5, tip, floor)
    assert AWAY == 1


def test_a_chance_takes_one_of_the_leagues_lengths_for_how_it_started() -> None:
    # After a make a chance takes 20 seconds, after a defensive rebound 5, and otherwise 24.
    pooled = np.zeros(241)
    pooled[240] = 1.0
    made, rebounded = np.zeros(241), np.zeros(241)
    made[200], rebounded[50] = 1.0, 1.0
    by_start = [pooled, made, rebounded, pooled, pooled, pooled]
    league = plain(lengths_by_start=tuple(tuple(one.tolist()) for one in by_start))
    sims = play(league, 20, traced=20)
    assert all_passed(check(sims)) and sims.trace is not None
    column = sims.trace.column  # type: ignore[attr-defined]
    taken = column("end_seconds") - column("start_seconds")
    whole = column("end_type") != 5
    start = column("start_type")
    # Each times the scale that fits the league's count of chances, here a hair under 1.
    assert np.allclose(taken[whole & (start == 1)], 20.0, rtol=1e-3)
    assert np.allclose(taken[whole & (start == 2)], 5.0, rtol=1e-3)
    assert np.allclose(taken[whole & (start == 0)], 24.0, rtol=1e-3)
    # Half the shots miss and the defense has every rebound: about 12.5 seconds a chance, where 24
    # gives each team 60 possessions a game.
    assert sims.possessions is not None and (sims.possessions.sum(axis=2) > 90).all()
