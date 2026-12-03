"""Who is on the floor: the spells the feed gives, and the ten players on every action."""

from typing import Any

import pytest

from swish.parsers import on_floor
from swish.parsers.sources.box_scores import BoxScore, read_box_score
from swish.parsers.sources.events import EventLog, read_events
from swish.parsers.sources.rotation import Rotation, Spell, read_rotation
from tests.parsers.helpers import (
    CELTICS_KNICKS,
    LIVE,
    PLAY_BY_PLAY,
    SPURS_ROCKETS,
    SavedGame,
    changed,
    game_file,
)
from tests.parsers.plays import AWAY, HOME, Play


def read(game: SavedGame, change: Any = None) -> tuple[EventLog, BoxScore, Rotation]:
    feed = game_file(game, PLAY_BY_PLAY, LIVE)
    return (
        read_events(changed(feed, change) if change else feed),
        read_box_score(game_file(game, "boxscoretraditionalv3")),
        read_rotation(game_file(game, "gamerotation")),
    )


def opening() -> Play:
    play = Play()
    play.start()
    play.tip(AWAY)
    return play


@pytest.mark.parametrize(("game", "spells"), [(SPURS_ROCKETS, 79), (CELTICS_KNICKS, 65)])
def test_the_starters_and_the_feeds_substitutions_give_the_rotations_spells(
    game: SavedGame, spells: int
) -> None:
    log, box, rotation = read(game)

    found = on_floor.feed_spells(log, box)

    assert len(found.spells) == len(rotation.spells) == spells
    assert found.problems(box.game_seconds or 0) == []
    # No player is on the floor in one and off it in the other for as much as a tenth of a second.
    assert on_floor.seconds_apart(found, rotation) == 0.0
    assert (found.game_id, found.home_team_id, found.away_team_id) == (game.game_id, game.home, game.away)
    # The feed gives the times and not the points.
    assert {(spell.points, spell.point_diff) for spell in found.spells} == {(None, None)}


def test_a_substitution_the_feed_leaves_out_shows_in_the_spells_it_gives() -> None:
    def drop_one(whole: Any) -> None:
        actions = whole["game"]["actions"]
        actions.remove(next(one for one in actions if one["actionType"] == "substitution"))

    log, box, rotation = read(SPURS_ROCKETS, drop_one)

    found = on_floor.feed_spells(log, box)

    assert found.problems(box.game_seconds or 0) != []
    assert on_floor.seconds_apart(found, rotation) > on_floor.SLACK


def test_two_sets_of_spells_are_as_far_apart_as_their_worst_player() -> None:
    def spells(*times: tuple[float, float]) -> Rotation:
        return Rotation(
            "1", AWAY, HOME, tuple(Spell(7, AWAY, start, end, None, None) for start, end in times)
        )

    assert on_floor.seconds_apart(spells((0, 100)), spells((0, 100))) == 0.0
    assert on_floor.seconds_apart(spells((0, 100)), spells((0, 97.5))) == 2.5
    assert on_floor.seconds_apart(spells((0, 100), (200, 300)), spells((10, 100), (200, 320))) == 30.0
    assert on_floor.seconds_apart(spells((0, 100)), spells()) == 100.0


@pytest.mark.parametrize(("game", "stretches"), [(SPURS_ROCKETS, 35), (CELTICS_KNICKS, 33)])
def test_every_action_of_a_saved_game_has_ten_players_on_the_floor(game: SavedGame, stretches: int) -> None:
    log, box, rotation = read(game)

    floor = on_floor.place(log, rotation, box.periods or 0)

    assert (len(floor.stretches), floor.unmatched, floor.off_floor) == (stretches, 0, ())
    assert all(len(one.home) == len(one.away) == 5 for one in floor.stretches)
    assert all(one.seconds > 0 for one in floor.stretches)
    # The stretches cover the game end to end, and a new one starts with every period.
    assert floor.stretches[0].start_seconds == 0.0
    assert floor.stretches[-1].end_seconds == box.game_seconds
    assert all(
        one.end_seconds == next_.start_seconds
        for one, next_ in zip(floor.stretches, floor.stretches[1:], strict=False)
    )
    assert {720.0, 1440.0, 2160.0} <= {one.start_seconds for one in floor.stretches}
    # Each action is in the stretch its time is in, give or take the two seconds a substitution can
    # be off by, and the stretches only go forward.
    assert list(floor.stretch_of) == sorted(floor.stretch_of)
    for event, at in zip(log.events, floor.stretch_of, strict=True):
        stretch = floor.stretches[at]
        assert stretch.start_seconds - on_floor.SLACK <= event.elapsed_seconds
        assert event.elapsed_seconds <= stretch.end_seconds + on_floor.SLACK
    # The spells the feed gives put every action in the same stretch.
    assert on_floor.place(log, on_floor.feed_spells(log, box), box.periods or 0) == floor


def test_a_change_takes_effect_at_its_substitution_in_the_feed() -> None:
    play = opening()
    play.make(AWAY, at=700)
    play.foul(AWAY, "shooting", at=690, tags=("2freethrow",))
    first = play.free_throw(HOME, "1 of 2")
    play.substitution(AWAY, 205, 206)
    second = play.free_throw(HOME, "2 of 2")
    play.make(AWAY, at=680, personId=206)
    play.end()

    floor = play.floor(((AWAY, 205, 206, 30.0),))

    assert [(one.start_seconds, one.end_seconds, one.away[-1]) for one in floor.stretches] == [
        (0.0, 30.0, 205),
        (30.0, 720.0, 206),
    ]
    # The two free throws share a clock time, and only the feed's order says which came first.
    assert (floor.stretch_of[first - 1], floor.stretch_of[second - 1]) == (0, 1)
    assert (floor.unmatched, floor.off_floor) == (0, ())


def test_a_change_the_feed_has_no_substitution_for_comes_after_the_last_action_at_its_time() -> None:
    play = opening()
    play.make(AWAY, at=700)
    play.foul(AWAY, "shooting", at=690, tags=("2freethrow",))
    play.free_throw(HOME, "1 of 2")
    second = play.free_throw(HOME, "2 of 2")
    shot = play.make(AWAY, at=680, personId=206)
    play.end()

    floor = play.floor(((AWAY, 205, 206, 30.0),))

    # One player off and one on, with no substitution for either.
    assert floor.unmatched == 2
    assert (floor.stretch_of[second - 1], floor.stretch_of[shot - 1]) == (0, 1)
    assert floor.off_floor == ()


def test_a_substitution_the_feed_lists_late_does_not_hold_back_the_change() -> None:
    play = opening()
    play.make(AWAY, at=700)
    play.foul(AWAY, at=690)
    miss = play.miss(HOME, at=680)
    rebound = play.rebound(AWAY, "defensive", at=678, personId=206)
    # The substitution made at the foul, listed two plays later.
    play.substitution(AWAY, 205, 206, at=689)
    play.end()

    floor = play.floor(((AWAY, 205, 206, 30.0),))

    assert (floor.stretch_of[miss - 1], floor.stretch_of[rebound - 1]) == (1, 1)
    assert (floor.unmatched, floor.off_floor) == (0, ())


def test_the_changes_between_two_periods_come_before_every_action_of_the_new_one() -> None:
    play = Play(periods=2)
    play.start()
    play.tip(AWAY)
    play.make(AWAY, at=700)
    play.end()
    start = play.start(2)
    play.substitution(HOME, 105, 106, at=720)
    play.make(HOME, at=700, personId=106)
    play.end()

    floor = play.floor(((HOME, 105, 106, 720.0),))

    assert [(one.period, one.start_seconds, one.home[-1]) for one in floor.stretches] == [
        (1, 0.0, 105),
        (2, 720.0, 106),
    ]
    assert floor.stretch_of[start - 2 : start] == (0, 1)
    assert floor.off_floor == ()


def test_a_period_starts_a_new_stretch_even_with_the_same_ten_players() -> None:
    play = Play(periods=2)
    play.start()
    play.tip(AWAY)
    play.end()
    play.start(2)
    play.end()

    floor = play.floor()

    assert [(one.period, one.start_seconds, one.end_seconds) for one in floor.stretches] == [
        (1, 0.0, 720.0),
        (2, 720.0, 1440.0),
    ]
    assert floor.stretches[0].home == floor.stretches[1].home


def test_a_player_who_plays_while_off_the_floor_is_listed() -> None:
    play = opening()
    stranger = play.make(AWAY, at=700, personId=299)
    # A technical foul can be called on the bench, and a free throw shot by a player sent on for it.
    play.foul(HOME, "technical", at=690, kind="technical", personId=199)
    play.free_throw(AWAY, "1 of 1", descriptor="technical", personId=298)
    # A second before the change the feed gives him: at a stoppage the order can be either way.
    play.miss(HOME, at=680, personId=106)
    play.rebound(AWAY, "defensive", at=679)
    play.substitution(HOME, 105, 106, at=679)
    play.turnover(AWAY, at=600, personId=None)
    gone = play.foul(HOME, at=500, personId=105)
    play.end()

    floor = play.floor(((HOME, 105, 106, 41.0),))

    assert floor.off_floor == (stranger, gone)


def test_a_player_sent_on_and_taken_off_at_one_stoppage_can_still_foul_in_it() -> None:
    play = opening()
    play.make(AWAY, at=700)
    play.other("substitution", "in", HOME, personId=107, at=690)
    play.foul(HOME, at=690, personId=107)
    play.other("substitution", "out", HOME, personId=107)
    play.end()

    assert play.floor().off_floor == ()


def test_a_turnover_charged_after_a_lost_jump_ball_is_timed_at_the_jump_ball() -> None:
    play = opening()
    play.miss(AWAY, at=700)
    play.rebound(HOME, "defensive", at=698)
    # A Rocket is tied up and goes off at the stoppage. The scorer charges him the turnover once the
    # jump ball is lost, ten seconds on.
    play.substitution(HOME, 105, 106, at=600)
    play.jump(AWAY, at=600)
    play.turnover(HOME, "lost ball", at=590, personId=105)
    # Any other action of his that late is from off the floor.
    play.miss(AWAY, at=580)
    foul = play.foul(HOME, at=570, personId=105)
    play.end()

    floor = play.floor(((HOME, 105, 106, 120.0),))

    assert floor.off_floor == (foul,)


def test_a_turnover_after_a_jump_ball_by_a_player_long_off_the_floor_is_still_listed() -> None:
    play = opening()
    play.substitution(HOME, 105, 106, at=700)
    play.miss(AWAY, at=650)
    play.rebound(HOME, "defensive", at=648)
    play.jump(AWAY, at=600)
    lost = play.turnover(HOME, "lost ball", at=590, personId=105)
    play.end()

    assert play.floor(((HOME, 105, 106, 20.0),)).off_floor == (lost,)
