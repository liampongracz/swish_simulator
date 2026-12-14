"""The checks on every run: each rule catches the break planted for it, and only in the game it was
planted in."""

from dataclasses import replace

import numpy as np
import pytest

from swish.simulator import checks
from swish.simulator.checks import Check, all_passed, broken, check
from swish.simulator.output import Simulations
from swish.simulator.rotation import AWAY, HOME
from tests.simulator.helpers import played, with_stat


@pytest.fixture(scope="module")
def sims() -> Simulations:
    return played(40)


def only(found: Simulations, name: str, game: int) -> bool:
    """Whether one rule is broken in one game and no other."""
    return np.flatnonzero(broken(found, name)).tolist() == [game]


def held(sims: Simulations, name: str, game: int, team: int, place: int) -> int:
    return int(sims.stat(name)[game, team, place])


def test_games_the_loop_played_pass_every_rule(sims: Simulations) -> None:
    found = check(sims)
    assert [one.name for one in found] == list(checks.PLAYED) and all_passed(found)
    assert Check("minutes", 0).passed and not Check("minutes", 3).passed


def test_minutes_catches_a_team_that_didnt_play_five_at_every_step(sims: Simulations) -> None:
    longer = with_stat(sims, "seconds", 3, AWAY, 0, held(sims, "seconds", 3, AWAY, 0) + 30)
    assert only(longer, checks.MINUTES, 3)
    assert check(longer)[0] == Check("minutes", 1) and not all_passed(check(longer))


def test_scoring_catches_points_that_dont_add_up(sims: Simulations) -> None:
    # A point no shot made.
    extra = with_stat(sims, "points", 5, HOME, 2, held(sims, "points", 5, HOME, 2) + 1)
    assert only(extra, checks.SCORING, 5)
    # A team's score that isn't its players' points.
    points = sims.points.copy()
    points[7, AWAY] += 2
    assert only(replace(sims, points=points), checks.SCORING, 7)
    # A period's points that the game's score doesn't have.
    assert sims.periods is not None
    periods = sims.periods.copy()
    periods[9, HOME, 1] += 1
    assert only(replace(sims, periods=periods), checks.SCORING, 9)


def test_counts_catches_makes_assists_and_rebounds_there_was_nothing_for(sims: Simulations) -> None:
    more_made = with_stat(sims, "fgm", 2, HOME, 1, held(sims, "fga", 2, HOME, 1) + 1)
    assert broken(more_made, checks.COUNTS)[2]
    threes = with_stat(sims, "fg3a", 4, HOME, 1, held(sims, "fga", 4, HOME, 1) + 1)
    assert only(threes, checks.COUNTS, 4)
    free = with_stat(sims, "ftm", 6, AWAY, 3, held(sims, "fta", 6, AWAY, 3) + 1)
    assert broken(free, checks.COUNTS)[6]
    # More assists than his teammates made baskets.
    teammates = int(sims.stat("fgm")[8, HOME].sum()) - held(sims, "fgm", 8, HOME, 0)
    assert only(with_stat(sims, "ast", 8, HOME, 0, teammates + 1), checks.COUNTS, 8)
    # A rebound of a miss that never was.
    rebound = with_stat(sims, "oreb", 10, AWAY, 4, held(sims, "oreb", 10, AWAY, 4) + 1)
    assert only(rebound, checks.COUNTS, 10)
    assert only(with_stat(sims, "stl", 11, AWAY, 4, -1), checks.COUNTS, 11)


def test_possessions_catches_two_teams_more_than_one_apart_in_a_period(sims: Simulations) -> None:
    assert sims.possessions is not None
    possessions = sims.possessions.copy()
    possessions[12, HOME, 2] = possessions[12, AWAY, 2] + 2
    assert only(replace(sims, possessions=possessions), checks.POSSESSIONS, 12)


def test_players_catches_a_seventh_foul_an_idle_players_line_and_play_after_fouling_out(
    sims: Simulations,
) -> None:
    assert only(with_stat(sims, "pf", 13, HOME, 0, 7), checks.PLAYERS, 13)
    # A player who wasn't active has a line.
    active = sims.active.copy()
    active[14, AWAY, 0] = False
    assert only(replace(sims, active=active), checks.PLAYERS, 14)
    # A player who fouled out at the half has the whole game's seconds.
    assert sims.fouled_out_at is not None and sims.short_handed is not None
    clean = int(np.flatnonzero((sims.fouled_out_at < 0).all(axis=(1, 2)) & ~sims.short_handed.any(axis=1))[0])
    out = sims.fouled_out_at.copy()
    out[clean, HOME, 0] = 1440
    after = replace(sims, fouled_out_at=out)
    assert only(after, checks.PLAYERS, clean)
    # Unless his team had nobody left to send on, where the rule keeps him out there.
    short = sims.short_handed.copy()
    short[clean, HOME] = True
    assert not broken(replace(after, short_handed=short), checks.PLAYERS).any()
    # The other team being short lets nothing of his through.
    short = sims.short_handed.copy()
    short[clean, AWAY] = True
    assert only(replace(after, short_handed=short), checks.PLAYERS, clean)


def test_players_catches_a_player_past_his_minutes_cap(sims: Simulations) -> None:
    caps = np.full((2, sims.roster.places), np.inf)
    # A cap as long as the most he played in any game is met, not passed.
    caps[AWAY, 1] = sims.stat("seconds")[:, AWAY, 1].max()
    assert not broken(replace(sims, caps=caps), checks.PLAYERS).any()
    # A step more in one game passes it.
    longer = with_stat(sims, "seconds", 9, AWAY, 1, int(caps[AWAY, 1]) + 30)
    assert only(replace(longer, caps=caps), checks.PLAYERS, 9)
    # A team with nobody free to come on keeps him on: past the cap is no fault there, and still one
    # where only the other team was short.
    short = np.zeros((sims.games, 2), dtype=bool)
    short[9, AWAY] = True
    assert not broken(replace(longer, caps=caps, short_handed=short), checks.PLAYERS).any()
    short[9] = (True, False)
    assert only(replace(longer, caps=caps, short_handed=short), checks.PLAYERS, 9)


def test_result_catches_a_tie(sims: Simulations) -> None:
    points = sims.points.copy()
    points[15, HOME] = points[15, AWAY]
    assert only(replace(sims, points=points), checks.RESULT, 15)
