"""Stints: the stretches with the same ten players, and what each one counts."""

from swish.parsers import on_floor, possessions, stints
from swish.parsers.on_floor import Floor, Stretch
from swish.parsers.sources.box_scores import read_box_score
from swish.parsers.sources.events import read_events
from swish.parsers.sources.rotation import read_rotation
from tests.parsers.helpers import CELTICS_KNICKS, LIVE, PLAY_BY_PLAY, SPURS_ROCKETS, SavedGame, game_file
from tests.parsers.plays import AWAY, AWAY_FIVE, HOME, HOME_FIVE, Play


def a_change_between_two_free_throws() -> Play:
    """Two periods: the away team changes a player between the home team's two free throws, and the
    home team makes a technical foul's free throw after them."""
    play = Play(periods=2)
    play.start()
    play.tip(AWAY)
    play.make(AWAY, 3, at=700)
    play.foul(AWAY, "shooting", at=690, tags=("2freethrow",))
    play.free_throw(HOME, "1 of 2")
    play.substitution(AWAY, 205, 206)
    play.free_throw(HOME, "2 of 2")
    play.foul(AWAY, "technical", at=685, kind="technical")
    play.free_throw(HOME, "1 of 1", descriptor="technical")
    play.make(AWAY, at=680, personId=206)
    play.end()
    play.start(2)
    play.make(HOME, at=700)
    play.end()
    return play


def test_a_stint_counts_the_possessions_that_ended_in_it_and_their_points() -> None:
    play = a_change_between_two_free_throws()
    log, floor = play.log(), play.floor(((AWAY, 205, 206, 30.0),))
    built = possessions.build(log, floor, HOME, AWAY)

    made = stints.build(log, floor, built, HOME)

    assert made.problems == () and made.stint_of == (0, 1, 2)
    first, second, third = made.stints
    assert (first.seq, first.period, first.start_seconds, first.end_seconds) == (1, 1, 0.0, 30.0)
    assert (first.home, first.away) == (HOME_FIVE, AWAY_FIVE)
    assert second.away == (201, 202, 203, 204, 206)
    # Both free throws count for the stint on the floor at the foul, though the second was shot after
    # the change. The technical foul's free throw counts for no stint.
    assert (first.home_possessions, first.away_possessions) == (1, 1)
    assert (first.home_points, first.away_points) == (2, 3)
    assert (second.home_points, second.away_points) == (0, 2)
    assert (second.home_possessions, second.away_possessions) == (1, 1)
    # The home team's margin as each stint starts: the technical free throw is in the score.
    assert [one.start_margin for one in made.stints] == [0, -2, -2]
    # A new period is a new stint with the same ten players.
    assert (third.seq, third.period, third.start_seconds, third.end_seconds) == (3, 2, 720.0, 1440.0)
    assert (third.home, third.away) == (second.home, second.away)
    assert (third.home_points, third.away_points) == (2, 0)


def test_a_stretch_with_no_time_is_dropped_and_is_a_problem_if_a_possession_ended_in_it() -> None:
    play = a_change_between_two_free_throws()
    log = play.log()
    whole = [
        Stretch(1, 0.0, 30.0, HOME_FIVE, AWAY_FIVE),
        Stretch(1, 30.0, 30.0, HOME_FIVE, AWAY_FIVE),
        Stretch(1, 30.0, 720.0, HOME_FIVE, AWAY_FIVE),
        Stretch(2, 720.0, 1440.0, HOME_FIVE, AWAY_FIVE),
    ]
    # Only the substitution's two rows are in the stretch with no time.
    empty = Floor(tuple(whole), (0, 0, 0, 0, 0, 1, 1, 2, 2, 2, 2, 2, 3, 3, 3), 0, ())
    # The foul and the first free throw are too, and the free throws' possession ends at the foul.
    used = Floor(tuple(whole), (0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 2, 3, 3, 3), 0, ())

    dropped = stints.build(log, empty, possessions.build(log, empty, HOME, AWAY), HOME)
    held = stints.build(log, used, possessions.build(log, used, HOME, AWAY), HOME)

    assert dropped.problems == () and dropped.stint_of == (0, None, 1, 2)
    assert [one.seq for one in dropped.stints] == [1, 2, 3]
    assert held.problems == ("the stretch at 30.0 seconds has no time and 1 possessions",)


def test_a_lineup_key_is_the_five_player_ids_in_order() -> None:
    assert stints.lineup_key((203084, 1642264, 1628368, 1641705, 1630577)) == (
        "203084-1628368-1630577-1641705-1642264"
    )


def stints_of(game: SavedGame) -> tuple[stints.Stints, possessions.Built]:
    log = read_events(game_file(game, PLAY_BY_PLAY, LIVE))
    box = read_box_score(game_file(game, "boxscoretraditionalv3"))
    floor = on_floor.place(log, read_rotation(game_file(game, "gamerotation")), box.periods or 0)
    built = possessions.build(log, floor, game.home, game.away)
    return stints.build(log, floor, built, game.home), built


def test_a_saved_games_stints_add_up_to_its_score_its_possessions_and_its_time() -> None:
    made, built = stints_of(SPURS_ROCKETS)

    assert len(made.stints) == 35 and made.problems == ()
    assert [one.seq for one in made.stints] == list(range(1, 36))
    # No technical free throw was made in this game, so the stints' points are the final score.
    assert (sum(one.home_points for one in made.stints), sum(one.away_points for one in made.stints)) == (
        111,
        106,
    )
    assert sum(one.home_possessions + one.away_possessions for one in made.stints) == len(built.possessions)
    assert sum(one.end_seconds - one.start_seconds for one in made.stints) == 2880.0
    first, last = made.stints[0], made.stints[-1]
    assert (first.end_seconds, first.home_possessions, first.away_possessions) == (340.0, 11, 11)
    assert (first.home_points, first.away_points, first.start_margin) == (15, 16, 0)
    assert (last.period, last.start_seconds, last.end_seconds, last.start_margin) == (4, 2867.5, 2880.0, 5)


def test_a_double_overtime_games_stints_run_through_its_six_periods() -> None:
    made, _ = stints_of(CELTICS_KNICKS)

    assert len(made.stints) == 33 and made.problems == ()
    assert sorted({one.period for one in made.stints}) == [1, 2, 3, 4, 5, 6]
    assert (made.stints[-1].start_seconds, made.stints[-1].end_seconds) == (3180.0, 3480.0)
    assert (sum(one.home_points for one in made.stints), sum(one.away_points for one in made.stints)) == (
        138,
        134,
    )
