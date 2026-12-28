"""Who starts: the rule for a team's five, and each player's chance of starting, checked by hand."""

import math
from collections.abc import Sequence
from dataclasses import replace
from datetime import date
from typing import Any

import pytest

from swish.features import Context, Game, Value
from swish.features.minutes import starts_without
from swish.models import (
    Candidate,
    PlayerStart,
    projected_starters,
    settled_fives,
    start_chances,
    starting_five,
)
from tests.features.helpers import LAKERS, NUGGETS, eastern

GUARD, BIG = (0.8, 0.2, 0.0), (0.0, 0.2, 0.8)
# Five usual starters, the last a big, and three reserves: a guard who plays 24 minutes, a big who
# plays 18 and a guard who plays 10.
ONE, TWO, THREE, FOUR, CENTER = 1, 2, 3, 4, 5
SIXTH, BACKUP_BIG, DEEP = 6, 7, 8
TEAM = [
    Candidate(ONE, share=1.0, minutes=36.0, position=GUARD),
    Candidate(TWO, share=1.0, minutes=34.0, position=GUARD),
    Candidate(THREE, share=0.9, minutes=32.0, position=GUARD),
    Candidate(FOUR, share=0.8, minutes=30.0, position=GUARD),
    Candidate(CENTER, share=0.7, minutes=28.0, position=BIG),
    Candidate(SIXTH, share=0.1, minutes=24.0, position=GUARD),
    Candidate(BACKUP_BIG, share=0.0, minutes=18.0, position=BIG),
    Candidate(DEEP, share=0.0, minutes=10.0, position=GUARD),
]
EVERYONE = {one.player_id for one in TEAM}


def changed(player_id: int, team: Sequence[Candidate] = TEAM, **change: Any) -> list[Candidate]:
    """The team with one player's numbers changed."""
    return [replace(one, **change) if one.player_id == player_id else one for one in team]


def test_the_usual_starters_who_can_play_start() -> None:
    assert starting_five(TEAM, EVERYONE) == (ONE, TWO, THREE, FOUR, CENTER)


def test_an_absent_starter_is_replaced_by_whoever_has_started_in_his_absence() -> None:
    # The deep reserve started twice when the second guard was out, and the sixth man never.
    team = changed(DEEP, stood_in={TWO: 2.0})
    assert starting_five(team, EVERYONE - {TWO}) == (ONE, THREE, FOUR, CENTER, DEEP)
    # He has stood in for the second guard and for nobody else.
    assert starting_five(team, EVERYONE - {ONE}) == (TWO, THREE, FOUR, CENTER, SIXTH)


def test_with_no_such_history_it_is_the_teammate_with_the_most_minutes_at_his_positions() -> None:
    # The sixth man overlaps a guard wholly, 24 minutes. The backup big overlaps one by 0.2, 3.6.
    assert starting_five(TEAM, EVERYONE - {TWO}) == (ONE, THREE, FOUR, CENTER, SIXTH)
    # For the center the backup big counts whole, 18 minutes, and the sixth man by 0.2, 4.8.
    assert starting_five(TEAM, EVERYONE - {CENTER}) == (ONE, TWO, THREE, FOUR, BACKUP_BIG)
    # With both out, each is replaced in turn.
    assert starting_five(TEAM, EVERYONE - {TWO, CENTER}) == (ONE, THREE, FOUR, SIXTH, BACKUP_BIG)


def test_a_sixth_usual_starter_takes_the_place_before_anyone_stands_in() -> None:
    # The sixth man has been starting for weeks, and the backup big once stood in for the center.
    team = changed(SIXTH, share=0.6)
    team = changed(BACKUP_BIG, team, stood_in={CENTER: 1.0})
    assert starting_five(team, EVERYONE) == (ONE, TWO, THREE, FOUR, CENTER)
    assert starting_five(team, EVERYONE - {CENTER}) == (ONE, TWO, THREE, FOUR, SIXTH)


def test_a_returning_starter_who_comes_off_the_bench_is_replaced_like_one_who_is_out() -> None:
    team = changed(DEEP, stood_in={TWO: 3.0})
    assert starting_five(team, EVERYONE, benched={TWO}) == (ONE, THREE, FOUR, CENTER, DEEP)
    # With nobody else to start, he starts after all.
    assert starting_five(team, {ONE, TWO, THREE, FOUR, CENTER}, benched={TWO}) == (
        ONE,
        THREE,
        FOUR,
        CENTER,
        TWO,
    )


def test_a_team_with_no_usual_starters_starts_whoever_has_started_and_played_most() -> None:
    team = [Candidate(player_id, share=0.0, minutes=30.0 - player_id) for player_id in range(1, 8)]
    team[5] = Candidate(6, share=0.4, minutes=5.0)
    assert starting_five(team, set(range(1, 8))) == (6, 1, 2, 3, 4)
    # Fewer than five can play, and they all start.
    assert starting_five(team, {2, 7}) == (2, 7)


def test_a_chance_of_starting_is_over_the_ways_the_open_questions_can_come_out() -> None:
    # The second guard is questionable, at 0.6. Everyone else is sure to play.
    chances = start_chances(changed(TWO, available=0.6))
    # A usual starter starts whenever he plays. The sixth man starts when the second guard doesn't.
    assert chances[TWO] == 1.0 and chances[ONE] == 1.0
    assert chances[SIXTH] == pytest.approx(0.4)
    assert chances[BACKUP_BIG] == 0.0


def test_two_open_questions_are_taken_as_independent() -> None:
    team = changed(TWO, available=0.6)
    team = changed(SIXTH, team, available=0.5)
    chances = start_chances(team)
    # If he plays, the sixth man starts when the second guard is out: 0.4.
    assert chances[SIXTH] == pytest.approx(0.4)
    # The deep reserve, a guard, starts when the second guard and the sixth man are both out.
    assert chances[DEEP] == pytest.approx(0.4 * 0.5)
    # The backup big's 18 minutes count by 0.2 for a guard's place, less than the deep reserve's 10.
    assert chances[BACKUP_BIG] == 0.0


def test_a_returning_starter_starts_by_the_share_of_such_players_who_did() -> None:
    team = changed(TWO, returns=0.7)
    chances = start_chances(team)
    assert chances[TWO] == pytest.approx(0.7)
    assert chances[SIXTH] == pytest.approx(0.3)
    # A reserve's return says nothing of who starts.
    assert start_chances(changed(SIXTH, returns=0.7))[SIXTH] == 0.0


def test_a_chance_near_nothing_or_near_certain_is_settled() -> None:
    chances = start_chances(changed(TWO, available=0.97))
    assert chances[TWO] == 1.0 and chances[SIXTH] == 0.0
    # One who is all but out is still given what he would do if he played, with the rest as they are
    # likeliest to be.
    chances = start_chances(changed(TWO, available=0.02))
    assert chances[TWO] == 1.0 and chances[SIXTH] == 1.0
    chances = start_chances(changed(TWO, available=0.02, returns=0.7))
    assert chances[TWO] == pytest.approx(0.7)


def test_only_the_questions_about_the_players_who_play_most_are_left_open() -> None:
    # Ten players are each at 0.5 to play. The two who play least are given their likelier answer,
    # which at one half is that they play.
    team = [
        Candidate(player_id, share=float(player_id <= 5), minutes=40.0 - player_id, available=0.5)
        for player_id in range(1, 11)
    ]
    chances = start_chances(team)
    assert chances[1] == 1.0
    # The ninth starts if he plays unless five of the eight ahead of him play, and the tenth, who is
    # behind the ninth as well, when four or fewer of the nine ahead do. The ninth is taken to play.
    at_most_four_of_eight = sum(math.comb(8, count) for count in range(5)) / 2**8
    at_most_three_of_eight = sum(math.comb(8, count) for count in range(4)) / 2**8
    assert chances[9] == pytest.approx(at_most_four_of_eight, abs=1e-6)
    assert chances[10] == pytest.approx(at_most_three_of_eight, abs=1e-6)


GAME = Game(
    "0022500615",
    2025,
    "regular",
    date(2026, 1, 20),
    eastern(date(2026, 1, 20), 21),
    NUGGETS,
    LAKERS,
    1,
    False,
)


def test_the_projected_five_are_read_from_a_games_context() -> None:
    values = []
    for one in TEAM:
        values.append(Value("B2", "started_share", team_id=LAKERS, player_id=one.player_id, number=one.share))
        values.append(Value("B1", "minutes", team_id=LAKERS, player_id=one.player_id, number=one.minutes))
        for name, score in zip(("guard", "wing", "big"), one.position, strict=True):
            values.append(Value("P3", name, team_id=LAKERS, player_id=one.player_id, number=score))
    # The center is doubtful, and the deep reserve has started in his place before.
    values.append(Value("A2", "chance", team_id=LAKERS, player_id=CENTER, number=0.25))
    values.append(Value("B2", starts_without(CENTER), team_id=LAKERS, player_id=DEEP, number=1.0, sample=2.0))
    # A Nugget with no game yet is a candidate with nothing behind him.
    values.append(Value("B2", "started_share", team_id=NUGGETS, player_id=21, number=None))
    context = Context(GAME, eastern(date(2026, 1, 20), 17), "fs_test", 1, tuple(values))
    found = {player.player_id: player for player in projected_starters(context)}
    assert found[CENTER] == PlayerStart(LAKERS, CENTER, 1.0, 0.25, False)
    assert found[DEEP] == PlayerStart(LAKERS, DEEP, 0.75, 1.0, True)
    assert found[DEEP].starts == 0.75 and found[CENTER].starts == 0.25
    lakers = {
        player_id for player_id, player in found.items() if player.projected and player.team_id == LAKERS
    }
    assert lakers == {ONE, TWO, THREE, FOUR, DEEP}
    # The lone Nugget starts if he plays, there being nobody else.
    assert found[21] == PlayerStart(NUGGETS, 21, 1.0, 1.0, True)


def test_a_confirmed_five_replaces_the_projected_five() -> None:
    values = []
    for one in TEAM:
        values.append(Value("B2", "started_share", team_id=LAKERS, player_id=one.player_id, number=one.share))
        values.append(Value("B1", "minutes", team_id=LAKERS, player_id=one.player_id, number=one.minutes))
    values.append(Value("A2", "chance", team_id=LAKERS, player_id=CENTER, number=0.25))
    values.append(Value("A2", "chance", team_id=LAKERS, player_id=SIXTH, number=0.8))
    values.append(Value("B2", "started_share", team_id=NUGGETS, player_id=21, number=1.0))
    # The Lakers confirm a five with the deep reserve and a player signed today in it, and without
    # their second and third guards. The center, who was doubtful, starts.
    five = (ONE, FOUR, CENTER, DEEP, 99)
    values.append(Value("A5", "five", team_id=LAKERS, text="confirmed"))
    for player_id in (*EVERYONE, 99):
        starts = float(player_id in five)
        values.append(Value("A5", "starter", team_id=LAKERS, player_id=player_id, number=starts))
    # Denver's five is still only expected, and its lone player isn't in it.
    values.append(Value("A5", "five", team_id=NUGGETS, text="expected"))
    values.append(Value("A5", "expected_starter", team_id=NUGGETS, player_id=22, number=1.0))
    context = Context(GAME, eastern(date(2026, 1, 20), 20, 45), "fs_test", 1, tuple(values))
    found = {player.player_id: player for player in projected_starters(context)}
    assert {player_id for player_id, player in found.items() if player.projected} == {*five, 21}
    assert found[CENTER] == PlayerStart(LAKERS, CENTER, 1.0, 1.0, True)
    assert found[TWO] == PlayerStart(LAKERS, TWO, 0.0, 1.0, False)
    # The sixth man keeps his chance of playing, and doesn't start if he does.
    assert found[SIXTH] == PlayerStart(LAKERS, SIXTH, 0.0, 0.8, False)
    assert found[99] == PlayerStart(LAKERS, 99, 1.0, 1.0, True)
    assert found[21] == PlayerStart(NUGGETS, 21, 1.0, 1.0, True)
    assert [player.team_id for player in found.values()] == sorted(
        player.team_id for player in found.values()
    )


def test_a_confirmed_starter_the_user_rules_out_loses_his_place_to_a_teammate() -> None:
    values = []
    for one in TEAM:
        values.append(Value("B2", "started_share", team_id=LAKERS, player_id=one.player_id, number=one.share))
        values.append(Value("B1", "minutes", team_id=LAKERS, player_id=one.player_id, number=one.minutes))
        for name, score in zip(("guard", "wing", "big"), one.position, strict=True):
            values.append(Value("P3", name, team_id=LAKERS, player_id=one.player_id, number=score))
    # The Lakers confirm their usual five, with the sixth man and the backup big active and the deep
    # reserve inactive.
    five = (ONE, TWO, THREE, FOUR, CENTER)
    values.append(Value("A5", "five", team_id=LAKERS, text="confirmed"))
    values.append(Value("A5", "active_chance", number=0.99))
    for player_id in sorted(EVERYONE):
        starts, active = float(player_id in five), float(player_id != DEEP)
        values.append(Value("A5", "starter", team_id=LAKERS, player_id=player_id, number=starts))
        values.append(Value("A5", "active", team_id=LAKERS, player_id=player_id, number=active))
    confirmed = Context(GAME, eastern(date(2026, 1, 20), 20, 45), "fs_test", 1, tuple(values))
    assert settled_fives(confirmed) == {LAKERS: frozenset(five)}

    # The center turns an ankle in the warmup, and the user rules him out. The backup big has the
    # most minutes at his positions, and takes his place.
    scratch = Value("A6", "chance", team_id=LAKERS, player_id=CENTER, number=0.0)
    scratched = Context(confirmed.game, confirmed.cutoff, "fs_test", 1, (*values, scratch))
    assert settled_fives(scratched) == {LAKERS: frozenset({ONE, TWO, THREE, FOUR, BACKUP_BIG})}
    found = {player.player_id: player for player in projected_starters(scratched)}
    assert found[CENTER] == PlayerStart(LAKERS, CENTER, 0.0, 0.0, False)
    assert found[BACKUP_BIG] == PlayerStart(LAKERS, BACKUP_BIG, 1.0, 0.99, True)
    assert found[SIXTH] == PlayerStart(LAKERS, SIXTH, 0.0, 0.99, False)
    assert {player_id for player_id, player in found.items() if player.projected} == {
        ONE,
        TWO,
        THREE,
        FOUR,
        BACKUP_BIG,
    }

    # Had the deep reserve started in the center's absence before, the place would be his, but he is
    # inactive tonight. So it is the sixth man's, who has started for the center once.
    stood_in = (
        Value("B2", starts_without(CENTER), team_id=LAKERS, player_id=DEEP, number=2.0, sample=2.0),
        Value("B2", starts_without(CENTER), team_id=LAKERS, player_id=SIXTH, number=1.0, sample=2.0),
    )
    history = Context(confirmed.game, confirmed.cutoff, "fs_test", 1, (*values, scratch, *stood_in))
    assert settled_fives(history) == {LAKERS: frozenset({ONE, TWO, THREE, FOUR, SIXTH})}

    # An override that leaves him some chance leaves him in the five the team confirmed.
    doubt = Value("A6", "chance", team_id=LAKERS, player_id=CENTER, number=0.5)
    doubted = Context(confirmed.game, confirmed.cutoff, "fs_test", 1, (*values, doubt))
    assert settled_fives(doubted) == {LAKERS: frozenset(five)}
    assert projected_starters(doubted)[CENTER - 1] == PlayerStart(LAKERS, CENTER, 1.0, 0.5, True)


def test_a_player_said_to_start_takes_the_place_of_the_starter_who_has_started_least() -> None:
    team = changed(DEEP, said=True)
    assert starting_five(team, EVERYONE) == (DEEP, ONE, TWO, THREE, FOUR)
    # Where a starter is out, the open place is his and nobody else gives theirs up.
    assert starting_five(team, EVERYONE - {TWO}) == (DEEP, ONE, THREE, FOUR, CENTER)
    # He doesn't start a game he isn't in uniform for.
    assert starting_five(team, EVERYONE - {DEEP}) == (ONE, TWO, THREE, FOUR, CENTER)
    # Of six said to start, the five who have started most do.
    every = [replace(one, said=one.player_id in (*range(1, 6), DEEP) or None) for one in TEAM]
    assert starting_five(every, EVERYONE) == (ONE, TWO, THREE, FOUR, CENTER)


def test_a_starter_said_to_come_off_the_bench_is_replaced_as_one_who_is_out() -> None:
    team = changed(CENTER, said=False)
    assert starting_five(team, EVERYONE) == (ONE, TWO, THREE, FOUR, BACKUP_BIG)
    # With only four others in uniform somebody has to start, and it is he.
    assert starting_five(team, {ONE, TWO, THREE, FOUR, CENTER}) == (ONE, TWO, THREE, FOUR, CENTER)
    # A trade of places: the sixth man for the center.
    assert starting_five(changed(SIXTH, team, said=True), EVERYONE) == (SIXTH, ONE, TWO, THREE, FOUR)


def test_a_player_spoken_for_starts_whenever_he_plays() -> None:
    # The center is back from a long absence, and three in ten such starters start.
    team = changed(CENTER, returns=0.3)
    assert start_chances(team)[CENTER] == pytest.approx(0.3)
    assert start_chances(changed(CENTER, team, said=True))[CENTER] == 1.0
    assert start_chances(changed(CENTER, team, said=False))[CENTER] == 0.0
    # The sixth man is a doubt to play. He starts every game he plays, and the center starts the rest.
    doubt = start_chances(changed(SIXTH, said=True, available=0.4))
    assert doubt[SIXTH] == 1.0 and doubt[CENTER] == pytest.approx(0.6)


def test_the_users_word_since_a_team_confirmed_its_five_changes_it() -> None:
    values = []
    for one in TEAM:
        values.append(Value("B2", "started_share", team_id=LAKERS, player_id=one.player_id, number=one.share))
        values.append(Value("B1", "minutes", team_id=LAKERS, player_id=one.player_id, number=one.minutes))
        for name, score in zip(("guard", "wing", "big"), one.position, strict=True):
            values.append(Value("P3", name, team_id=LAKERS, player_id=one.player_id, number=score))
    confirmed = [
        Value("A5", "five", team_id=LAKERS, text="confirmed"),
        Value("A5", "active_chance", number=1.0),
    ]
    for player_id in sorted(EVERYONE):
        starter, active = float(player_id <= CENTER), float(player_id != DEEP)
        confirmed.append(Value("A5", "starter", team_id=LAKERS, player_id=player_id, number=starter))
        confirmed.append(Value("A5", "active", team_id=LAKERS, player_id=player_id, number=active))

    def five(*said: tuple[int, str, float], posted: Sequence[Value] = confirmed) -> set[int]:
        manual = [
            Value("A6", name, team_id=LAKERS, player_id=player_id, number=number)
            for player_id, name, number in said
        ]
        made = (*values, *posted, *manual)
        context = Context(GAME, eastern(date(2026, 1, 20), 20, 45), "fs_test", 1, made)
        starting = {one.player_id for one in projected_starters(context) if one.projected}
        assert settled_fives(context) == ({LAKERS: frozenset(starting)} if posted else {})
        return starting

    assert five() == {ONE, TWO, THREE, FOUR, CENTER}
    # One said to start comes in for the confirmed starter who has started least.
    assert five((SIXTH, "starts", 1.0)) == {ONE, TWO, THREE, FOUR, SIXTH}
    # One said to come off the bench goes, and the backup big stands in for a center.
    assert five((CENTER, "starts", 0.0)) == {ONE, TWO, THREE, FOUR, BACKUP_BIG}
    assert five((ONE, "starts", 0.0), (SIXTH, "starts", 1.0)) == {TWO, THREE, FOUR, CENTER, SIXTH}
    # A starter ruled out leaves the place for the one said to start.
    assert five((TWO, "chance", 0.0), (SIXTH, "starts", 1.0)) == {ONE, THREE, FOUR, CENTER, SIXTH}
    # One said to start who is inactive doesn't, and a word that agrees with the five changes nothing.
    assert five((DEEP, "starts", 1.0)) == {ONE, TWO, THREE, FOUR, CENTER}
    assert five((ONE, "starts", 1.0), (SIXTH, "starts", 0.0)) == {ONE, TWO, THREE, FOUR, CENTER}
    # An entry the confirmed five has overtaken says nothing.
    assert five((SIXTH, "starts_overtaken", 1.0)) == {ONE, TWO, THREE, FOUR, CENTER}
    # Before anything is posted the projected five is changed the same way.
    assert five((SIXTH, "starts", 1.0), posted=()) == {ONE, TWO, THREE, FOUR, SIXTH}
