"""Possessions and chances: each rule on a few actions written out, then whole saved games."""

from typing import Any

import pytest

from swish.parsers import box_test, on_floor, possessions
from swish.parsers.event_fixes import apply_fixes
from swish.parsers.possessions import Built, Chance
from swish.parsers.sources.box_scores import read_box_score
from swish.parsers.sources.events import read_events
from swish.parsers.sources.stats_events import read_stats_events
from tests.parsers.helpers import (
    CELTICS_KNICKS,
    LIVE,
    MAVERICKS_HEAT,
    NUGGETS_WOLVES,
    PLAY_BY_PLAY,
    SECOND_PLAY_BY_PLAY,
    SPURS_ROCKETS,
    SavedGame,
    game_file,
)
from tests.parsers.plays import AWAY, HOME, Play, chances, ends


def opening() -> Play:
    """A first period the away team starts with the ball."""
    play = Play()
    play.start()
    play.tip(AWAY)
    return play


def chance(built: Built, possession: int = 0, order: int = 0) -> Chance:
    return built.possessions[possession].chances[order]


def clean(built: Built) -> bool:
    """Whether the builder found nothing odd on the way."""
    return not (
        built.breaks
        or built.feed_disagreements
        or built.no_rebound
        or built.stray_rebounds
        or built.rebound_kind_disagreements
        or built.trips_without_foul
        or built.penalty_disagreements
        or built.outside
    )


# --- the ball changes hands


def test_a_miss_the_defense_rebounds_a_made_shot_and_a_turnover_each_pass_the_ball() -> None:
    play = opening()
    play.miss(AWAY, 3, at=700)
    play.rebound(HOME, "defensive", at=698, personId=104)
    play.make(HOME, at=690, assistPersonId=102)
    play.turnover(AWAY, "bad pass", at=680, stealPersonId=103)
    play.other("steal", None, HOME, personId=103)
    play.turnover(HOME, "traveling", at=670)
    play.end()

    built = play.built()

    assert ends(built) == [
        ("away", "period_start", "missed_fg", 0),
        ("home", "defensive_rebound", "made_fg", 2),
        ("away", "made_shot", "turnover", 0),
        ("home", "live_turnover", "turnover", 0),
        ("away", "dead_ball", "period_end", 0),
    ]
    assert clean(built)
    # Every action is in the possession it happened in: the steal's own row comes after the turnover,
    # in the possession the steal started. The last possession runs to the end of the period.
    assert built.possession_of == [0, 0, 0, 0, 1, 2, 3, 3, 4]
    assert [(one.start_seconds, one.end_seconds) for one in built.possessions] == [
        (0.0, 22.0),
        (22.0, 30.0),
        (30.0, 40.0),
        (40.0, 50.0),
        (50.0, 720.0),
    ]
    missed, made, stolen, lost = (chance(built, place) for place in range(4))
    assert (missed.player_id, missed.shot_value, missed.is_made) == (201, 3, False)
    assert (missed.rebound_type, missed.rebound_player_id) == ("defensive", 104)
    assert (made.is_made, made.assist_player_id, made.points) == (True, 102, 2)
    assert (stolen.turnover_type, stolen.steal_player_id, stolen.player_id) == ("live", 103, 201)
    assert (lost.turnover_type, lost.steal_player_id) == ("dead", None)
    # The margin is the offense's as the possession starts.
    assert [one.start_margin for one in built.possessions] == [0, 0, -2, 2, -2]


def test_an_offensive_rebound_starts_another_chance_of_the_same_possession() -> None:
    play = opening()
    play.miss(AWAY, at=700, blockPersonId=104)
    play.other("block", None, HOME, personId=104)
    play.rebound(AWAY, "offensive", at=698, personId=205)
    play.miss(AWAY, 3, at=690)
    play.rebound(AWAY, "offensive", at=689, player=None)
    play.make(AWAY, at=680)
    play.end()

    built = play.built()

    assert ends(built)[0] == ("away", "period_start", "made_fg", 2)
    assert chances(built)[0] == [
        ("period_start", "missed_fg"),
        ("offensive_rebound", "missed_fg"),
        ("offensive_rebound", "made_fg"),
    ]
    first, second = chance(built), chance(built, order=1)
    assert (first.block_player_id, first.rebound_type, first.rebound_player_id) == (104, "offensive", 205)
    # A rebound credited to the team has no rebounder.
    assert (second.rebound_type, second.rebound_player_id) == ("team_offensive", None)
    one = built.possessions[0]
    assert (one.fga, one.fg3a, one.oreb, one.tov, one.fta, one.points) == (3, 1, 2, 0, 0, 2)


def test_a_rebound_credited_to_the_defending_team_gives_it_the_ball_from_a_dead_ball() -> None:
    play = opening()
    play.miss(AWAY, at=700)
    play.rebound(HOME, "defensive", at=699, player=None)
    play.make(HOME, at=690)
    play.end()

    built = play.built()

    assert ends(built)[:2] == [
        ("away", "period_start", "missed_fg", 0),
        ("home", "dead_ball", "made_fg", 2),
    ]
    assert chance(built).rebound_type == "team_defensive"


def test_a_miss_with_no_rebound_in_the_feed_goes_to_the_team_that_plays_next() -> None:
    play = opening()
    play.miss(AWAY, at=700)
    play.make(HOME, at=690)
    play.miss(AWAY, at=680)
    play.miss(AWAY, at=670)
    play.rebound(HOME, "defensive", at=669)
    play.end()

    built = play.built()

    assert chances(built) == [
        [("period_start", "missed_fg")],
        [("defensive_rebound", "made_fg")],
        [("made_shot", "missed_fg"), ("offensive_rebound", "missed_fg")],
        [("defensive_rebound", "period_end")],
    ]
    assert (built.no_rebound, built.breaks) == (2, [])
    assert chance(built).rebound_type is None


def test_a_team_that_plays_while_the_other_has_the_ball_breaks_the_alternation() -> None:
    play = opening()
    play.miss(AWAY, at=700)
    play.rebound(HOME, "defensive", at=698)
    shot = play.make(AWAY, at=690)
    play.end()

    built = play.built()

    assert built.breaks == [shot]
    # The possessions still alternate: the one that lost the ball there ends with nothing to say how.
    assert ends(built) == [
        ("away", "period_start", "missed_fg", 0),
        ("home", "defensive_rebound", "unlogged", 0),
        ("away", "dead_ball", "made_fg", 2),
        ("home", "made_shot", "period_end", 0),
    ]
    assert chances(built)[1] == [("defensive_rebound", "unlogged")]


def put_in_the_penalty(play: Play, team: int, last_at: float = 710) -> None:
    """Three fouls of a team, one short of the penalty: its next one is the fourth."""
    for count in range(3):
        play.foul(team, at=last_at + 2 - count)


@pytest.mark.parametrize("how", ["no rebound", "unlogged"])
def test_a_possession_nothing_says_the_start_of_starts_from_the_game_before_its_first_action(
    how: str,
) -> None:
    play = opening()
    put_in_the_penalty(play, AWAY)
    if how == "no rebound":
        play.miss(AWAY, at=700)
    play.make(HOME, 3, at=690)
    play.miss(AWAY, at=680)
    play.end()

    home, away = play.built().possessions[1:3]

    # The three points the home team scored on it aren't in its own margin, and are in the next one's.
    assert (home.start_margin, home.points, home.is_defense_in_bonus) == (0, 3, False)
    assert away.start_margin == -3


@pytest.mark.parametrize("miss", [True, False])
def test_a_foul_on_a_possession_nothing_says_the_start_of_is_not_in_the_game_it_starts_from(
    miss: bool,
) -> None:
    play = opening()
    put_in_the_penalty(play, AWAY)
    if miss:
        play.miss(AWAY, at=700)
    play.foul(AWAY, at=695)
    play.foul(AWAY, "shooting", at=690, tags=("inpenalty", "2freethrow"))
    play.free_throw(HOME, "1 of 2")
    play.free_throw(HOME, "2 of 2")
    play.miss(AWAY, at=680)
    play.rebound(HOME, "defensive", at=679)
    play.end()

    possessions_ = play.built().possessions

    # The away team made both fouls as the defense. So the home team had the ball before the first of
    # them, with the away team a foul short of the penalty.
    assert [one.is_defense_in_bonus for one in possessions_] == [False, False, False, True]
    assert [one.start_margin for one in possessions_] == [0, 0, -2, 2]


def test_a_rebound_that_follows_no_miss_and_one_of_the_wrong_kind_are_counted() -> None:
    play = opening()
    play.rebound(AWAY, "offensive", at=710)
    play.miss(AWAY, at=700)
    play.rebound(HOME, "offensive", at=698)
    play.end()

    built = play.built()

    assert (built.stray_rebounds, built.rebound_kind_disagreements) == (1, 1)
    # The team that came away with the ball says which kind it was, whatever the feed calls it.
    assert chance(built).rebound_type == "defensive"
    assert ends(built)[1][:2] == ("home", "defensive_rebound")


def test_the_feeds_own_word_on_who_has_the_ball_is_compared_on_shots_and_turnovers() -> None:
    play = opening()
    play.miss(AWAY, at=700, possession=HOME)
    play.rebound(HOME, "defensive", at=698, possession=AWAY)
    play.turnover(HOME, at=690, possession=HOME)
    play.end()

    assert play.built().feed_disagreements == 1


# --- the start and the end of a period


def test_the_tip_gives_the_first_period_and_the_first_team_to_play_gives_the_others() -> None:
    play = Play(periods=2)
    play.start()
    play.tip(AWAY)
    play.make(AWAY, at=700)
    play.end()
    play.start(2)
    play.miss(HOME, at=700)
    play.rebound(AWAY, "defensive", at=698)
    play.end()

    built = play.built()

    assert ends(built) == [
        ("away", "period_start", "made_fg", 2),
        ("home", "made_shot", "period_end", 0),
        ("home", "period_start", "missed_fg", 0),
        ("away", "defensive_rebound", "period_end", 0),
    ]
    assert [(one.period, one.start_seconds, one.end_seconds) for one in built.possessions] == [
        (1, 0.0, 20.0),
        (1, 20.0, 720.0),
        (2, 720.0, 742.0),
        (2, 742.0, 1440.0),
    ]
    # The period ran out on the chance in play: it has no last action and no player.
    last = chance(built, 3)
    assert (last.end_type, last.end_place, last.player_id) == ("period_end", None, None)


def test_a_heave_is_a_missed_three_and_one_the_feed_credits_to_the_team_is_no_field_goal_attempt() -> None:
    play = opening()
    play.make(AWAY, at=5)
    play.heave(HOME, at=0)
    play.end()

    built = play.built()

    assert ends(built)[1] == ("home", "made_shot", "missed_fg", 0)
    team_heave = chance(built, 1)
    assert (team_heave.is_heave, team_heave.shot_value, team_heave.player_id) == (True, 3, None)
    assert (built.possessions[1].fga, built.possessions[1].fg3a) == (0, 0)

    # A player's attempt from 36 feet or more with 3 seconds or less left is a heave too, and his.
    play = opening()
    play.make(AWAY, at=5)
    play.miss(HOME, 3, at=3, shotDistance=36.0)
    play.end()
    late = chance(play.built(), 1)
    assert (late.is_heave, late.player_id, play.built().possessions[1].fg3a) == (True, 101, 1)

    for at, feet in ((3.1, 60.0), (3, 35.9)):
        play = opening()
        play.make(AWAY, at=5)
        play.miss(HOME, 3, at=at, shotDistance=feet)
        play.end()
        assert not chance(play.built(), 1).is_heave


# --- jump balls


def test_a_jump_ball_the_defense_wins_ends_the_possession_with_no_turnover() -> None:
    play = opening()
    held = play.jump(HOME, at=700)
    play.make(HOME, at=690)
    play.end()

    built = play.built()

    assert ends(built)[:2] == [
        ("away", "period_start", "jump_ball", 0),
        ("home", "dead_ball", "made_fg", 2),
    ]
    assert (chance(built).end_place, chance(built).end_seconds) == (held - 1, 20.0)
    assert built.possessions[0].tov == 0 and built.breaks == []


def test_a_possession_won_at_a_jump_ball_starts_from_the_game_at_the_jump() -> None:
    play = opening()
    put_in_the_penalty(play, AWAY)
    play.jump(HOME, at=700)
    play.foul(AWAY, at=695)
    play.make(HOME, 3, at=690)
    play.miss(AWAY, at=680)
    play.rebound(HOME, "defensive", at=679)
    play.end()

    built = play.built()

    # The foul and the basket came after the jump, which the builder first hears of at the basket.
    assert [one.start_margin for one in built.possessions] == [0, 0, -3, 3]
    assert [one.is_defense_in_bonus for one in built.possessions] == [False, False, False, True]
    assert built.possessions[1].start_seconds == 20.0


@pytest.mark.parametrize("winner", [AWAY, HOME])
def test_a_jump_ball_changes_nothing_when_the_offense_plays_next(winner: int) -> None:
    play = opening()
    play.jump(winner, at=700)
    play.make(AWAY, at=690)
    play.end()

    assert ends(play.built()) == [
        ("away", "period_start", "made_fg", 2),
        ("home", "made_shot", "period_end", 0),
    ]


def test_a_jump_ball_the_scorer_charges_a_turnover_for_ends_in_the_turnover() -> None:
    play = opening()
    play.jump(HOME, at=700)
    play.turnover(AWAY, "lost ball")
    play.make(HOME, at=690)
    play.end()

    built = play.built()

    assert ends(built)[0] == ("away", "period_start", "turnover", 0)
    assert built.possessions[0].tov == 1


def test_a_jump_ball_the_defense_wins_as_the_period_ends_still_ends_the_possession() -> None:
    play = opening()
    play.jump(HOME, at=2)
    play.end()

    assert ends(play.built()) == [
        ("away", "period_start", "jump_ball", 0),
        ("home", "dead_ball", "period_end", 0),
    ]


# --- free throws


def test_two_free_throws_end_the_chance_at_the_foul_and_the_last_one_says_who_has_the_ball() -> None:
    play = opening()
    foul = play.foul(HOME, "shooting", at=700, tags=("2freethrow",), personId=103, foulDrawnPersonId=202)
    play.free_throw(AWAY, "1 of 2", False, personId=202)
    play.free_throw(AWAY, "2 of 2", personId=202)
    play.foul(AWAY, "shooting", at=690, tags=("2freethrow",))
    play.free_throw(HOME, "1 of 2")
    play.free_throw(HOME, "2 of 2", False)
    play.rebound(AWAY, "defensive", at=688)
    play.end()

    built = play.built()

    assert ends(built) == [
        ("away", "period_start", "free_throws", 1),
        ("home", "made_shot", "free_throws", 1),
        ("away", "defensive_rebound", "period_end", 0),
    ]
    trip = chance(built)
    assert (trip.end_place, trip.end_seconds, trip.fta, trip.ftm) == (foul - 1, 20.0, 2, 1)
    # The player fouled, the defender, and the shot the foul was on: two free throws, a two.
    assert (trip.player_id, trip.foul_player_id, trip.is_shooting_foul) == (202, 103, True)
    assert (trip.shot_value, trip.is_made, trip.other_foul_actions) == (2, None, [])
    assert chance(built, 1).rebound_type == "defensive"
    assert clean(built)


def test_a_missed_last_free_throw_the_offense_rebounds_starts_another_chance() -> None:
    play = opening()
    play.foul(HOME, "shooting", at=700, tags=("2freethrow",))
    first = play.free_throw(AWAY, "1 of 2", False)
    # The rebound the feed logs between the two leaves the ball dead, and is in no chance.
    play.rebound(AWAY, "offensive", of=first, player=None, qualifiers=["deadball", "team"])
    play.free_throw(AWAY, "2 of 2", False)
    play.rebound(AWAY, "offensive", at=698, personId=204)
    play.make(AWAY, at=690)
    play.end()

    built = play.built()

    assert chances(built)[0] == [("period_start", "free_throws"), ("offensive_rebound", "made_fg")]
    assert (chance(built).rebound_type, chance(built).rebound_player_id) == ("offensive", 204)
    assert (built.possessions[0].oreb, built.stray_rebounds) == (1, 0)


def test_a_free_throw_after_a_made_shot_belongs_to_the_chance_that_scored() -> None:
    play = opening()
    shot = play.make(AWAY, at=700)
    play.foul(HOME, "shooting", tags=("1freethrow",), personId=105)
    play.free_throw(AWAY, "1 of 1")
    play.miss(HOME, at=690)
    play.end()

    built = play.built()

    assert ends(built)[:2] == [
        ("away", "period_start", "made_fg", 3),
        ("home", "made_shot", "missed_fg", 0),
    ]
    scored = chance(built)
    assert (scored.end_place, scored.is_made, scored.fta, scored.ftm) == (shot - 1, True, 1, 1)
    assert (scored.is_shooting_foul, scored.foul_player_id, scored.points) == (True, 105, 3)


def test_a_missed_free_throw_after_a_made_shot_is_rebounded_like_any_other() -> None:
    play = opening()
    play.make(AWAY, at=700)
    play.foul(HOME, "shooting", tags=("1freethrow",))
    play.free_throw(AWAY, "1 of 1", False)
    play.rebound(AWAY, "offensive", at=698)
    play.miss(AWAY, at=690)
    play.rebound(HOME, "defensive", at=688)
    play.end()

    built = play.built()

    assert chances(built)[0] == [("period_start", "made_fg"), ("offensive_rebound", "missed_fg")]
    assert ends(built)[0] == ("away", "period_start", "missed_fg", 2)
    assert (chance(built).fta, chance(built).ftm, chance(built).rebound_type) == (1, 0, "offensive")


def test_a_free_throw_the_feed_puts_a_moment_after_the_basket_still_belongs_to_it() -> None:
    play = opening()
    play.make(AWAY, at=700)
    play.foul(HOME, "shooting", at=695, tags=("1freethrow",))
    play.free_throw(AWAY, "1 of 1")
    play.make(HOME, at=680)
    # Any foul on the shot or right after it, which gives one free throw in the penalty.
    play.foul(AWAY, at=679, tags=("1freethrow",))
    play.free_throw(HOME, "1 of 1")
    play.end()

    built = play.built()

    # A shooting foul that gives one free throw is always for a shot that went in, whatever the clock.
    assert ends(built)[:2] == [("away", "period_start", "made_fg", 3), ("home", "made_shot", "made_fg", 3)]
    assert built.breaks == []


def test_a_shooting_foul_of_more_than_one_free_throw_is_never_for_a_shot_that_went_in() -> None:
    play = opening()
    play.foul(HOME, "shooting", at=700, tags=("2freethrow",))
    play.free_throw(AWAY, "1 of 2")
    play.free_throw(AWAY, "2 of 2")
    foul = play.foul(HOME, "shooting", tags=("2freethrow",), personId=105)
    first = play.free_throw(AWAY, "1 of 2")
    play.free_throw(AWAY, "2 of 2")
    play.end()

    built = play.built()

    # The feed has nothing of the home team between the two trips, which is a break in the play and
    # not one chance of four points.
    assert [one.points for one in built.possessions[:1]] == [2]
    assert built.breaks != [] and built.possession_of[first - 1] != 0
    assert foul not in chance(built).other_foul_actions


def test_a_technical_fouls_free_throw_is_in_no_possession() -> None:
    play = opening()
    play.foul(HOME, "technical", at=700, kind="technical")
    shot = play.free_throw(AWAY, "1 of 1", descriptor="technical")
    play.make(AWAY, at=690)
    play.foul(HOME, "technical", at=685, kind="technical")
    play.free_throw(AWAY, "1 of 1", False, descriptor="technical")
    play.foul(AWAY, "technical", at=684, kind="technical")
    play.free_throw(HOME, "1 of 1", descriptor="technical")
    play.miss(HOME, at=680)
    play.end()

    built = play.built()

    # Play goes on as it was, whichever team shoots the free throw.
    assert ends(built) == [
        ("away", "period_start", "made_fg", 2),
        ("home", "made_shot", "missed_fg", 0),
    ]
    assert built.technical_points == {AWAY: 1, HOME: 1}
    assert built.possession_of[shot - 1] is None
    assert (built.possessions[0].fta, chance(built).other_foul_actions) == (0, [])


def test_a_technical_free_throw_the_feed_does_not_mark_is_known_by_its_foul() -> None:
    play = opening()
    play.foul(HOME, "technical", at=700, kind="technical")
    play.free_throw(AWAY, "1 of 1")
    play.make(AWAY, at=690)
    play.end()

    built = play.built()

    assert built.technical_points == {AWAY: 1, HOME: 0}
    assert ends(built)[0] == ("away", "period_start", "made_fg", 2)


def test_free_throws_shot_after_an_unmarked_technical_one_are_not_taken_to_follow_a_score() -> None:
    play = opening()
    play.foul(HOME, "technical", at=700, kind="technical")
    play.free_throw(AWAY, "1 of 1")
    foul = play.foul(HOME, "shooting", tags=("2freethrow",), personId=105)
    play.free_throw(AWAY, "1 of 2")
    play.free_throw(AWAY, "2 of 2")
    play.miss(HOME, at=690)
    play.end()

    built = play.built()

    # The made technical free throw is no score of the play, so the two that follow it are a trip of
    # their own, in a chance that ends at the foul.
    assert built.technical_points == {AWAY: 1, HOME: 0}
    assert ends(built)[0] == ("away", "period_start", "free_throws", 2)
    assert (chance(built).end_place, chance(built).fta, chance(built).ftm) == (foul - 1, 2, 2)
    assert box_test.chance_coverage(play.log(), built).ok


@pytest.mark.parametrize(
    ("foul", "word", "shots"),
    [
        ("flagrant-type-1", "flagrant", 2),
        ("flagrant-type-2", "flagrant", 2),
        ("clear-path", "clear-path", 2),
        ("transition take", "transition take", 1),
        ("away-from-play", "away-from-play", 1),
        # The feed leaves the word off the free throws in some seasons: the foul says it too.
        ("flagrant-type-1", None, 2),
        ("away-from-play", None, 1),
        # A take foul that gives one free throw is a transition take foul, whatever the feed calls it.
        ("take", None, 1),
    ],
)
def test_a_foul_that_gives_free_throws_and_the_ball_starts_a_new_chance(
    foul: str, word: str | None, shots: int
) -> None:
    play = opening()
    play.foul(HOME, foul, at=700, tags=(f"{shots}freethrow",))
    for which in range(1, shots + 1):
        play.free_throw(AWAY, f"{which} of {shots}", which == 1, descriptor=word)
    play.make(AWAY, 3, at=690)
    play.end()

    built = play.built()

    assert chances(built)[0] == [("period_start", "free_throws"), ("dead_ball", "made_fg")]
    assert ends(built)[0] == ("away", "period_start", "made_fg", 4)
    assert (chance(built).fta, chance(built).is_shooting_foul) == (shots, False)
    assert clean(built)


def test_two_free_throws_for_a_foul_away_from_the_play_are_an_ordinary_trip() -> None:
    play = opening()
    play.foul(HOME, "away-from-play", at=700, tags=("2freethrow",))
    play.free_throw(AWAY, "1 of 2")
    play.free_throw(AWAY, "2 of 2")
    play.make(HOME, at=690)
    play.end()

    assert ends(play.built())[:2] == [
        ("away", "period_start", "free_throws", 2),
        ("home", "made_shot", "made_fg", 2),
    ]


def test_a_free_throw_for_a_foul_away_from_the_play_on_a_made_shot_is_all_the_foul_gives() -> None:
    play = opening()
    play.make(AWAY, at=700)
    foul = play.foul(HOME, "away-from-play", tags=("1freethrow",))
    play.free_throw(AWAY, "1 of 1", descriptor="away-from-play")
    play.make(HOME, at=690)
    play.end()

    built = play.built()

    assert ends(built)[:2] == [
        ("away", "period_start", "made_fg", 3),
        ("home", "made_shot", "made_fg", 2),
    ]
    # It wasn't a shooting foul, so it is listed among the chance's other fouls.
    assert (chance(built).is_shooting_foul, chance(built).other_foul_actions) == (False, [foul])

    # Two seconds after the basket it is a foul of the next possession, and gives the ball too.
    play = opening()
    play.make(AWAY, at=700)
    play.foul(AWAY, "away-from-play", at=698, tags=("1freethrow",))
    play.free_throw(HOME, "1 of 1", descriptor="away-from-play")
    play.make(HOME, at=690)
    play.end()
    assert chances(play.built())[1] == [("made_shot", "free_throws"), ("dead_ball", "made_fg")]


def test_a_foul_in_the_penalty_gives_free_throws_and_is_one_of_the_chances_other_fouls() -> None:
    play = opening()
    fouls = [play.foul(HOME, at=700 - 10 * count) for count in range(4)]
    fifth = play.foul(HOME, at=650, tags=("inpenalty", "2freethrow"), personId=102, foulDrawnPersonId=203)
    play.free_throw(AWAY, "1 of 2", personId=203)
    play.free_throw(AWAY, "2 of 2", personId=203)
    play.make(HOME, at=640)
    play.miss(AWAY, at=630)
    play.rebound(HOME, "defensive", at=629)
    play.end()

    built = play.built()

    trip = chance(built)
    assert (trip.end_type, trip.player_id, trip.fta) == ("free_throws", 203, 2)
    assert (trip.is_shooting_foul, trip.foul_player_id, trip.shot_value) == (False, None, None)
    assert trip.other_foul_actions == [*fouls, fifth]
    # The away team's later possession starts with the home team in the penalty, and not the other way.
    assert [one.is_defense_in_bonus for one in built.possessions] == [False, False, True, False]
    assert built.penalty_disagreements == 0


def test_free_throws_with_no_foul_in_the_feed_still_end_the_chance() -> None:
    play = opening()
    first = play.free_throw(AWAY, "1 of 2", at=700)
    play.free_throw(AWAY, "2 of 2")
    play.make(HOME, at=690)
    play.end()

    built = play.built()

    assert ends(built)[0] == ("away", "period_start", "free_throws", 2)
    assert (chance(built).end_place, chance(built).foul_player_id) == (first - 1, None)
    assert built.trips_without_foul == 1


def test_a_trip_the_feed_never_finishes_leaves_the_ball_to_the_team_that_plays_next() -> None:
    play = opening()
    play.foul(HOME, "shooting", at=700, tags=("2freethrow",))
    play.free_throw(AWAY, "1 of 2")
    play.make(HOME, at=690)
    play.end()

    assert chances(play.built())[:2] == [[("period_start", "free_throws")], [("dead_ball", "made_fg")]]

    play = opening()
    play.foul(HOME, "shooting", at=700, tags=("2freethrow",))
    play.free_throw(AWAY, "1 of 2", False)
    play.make(AWAY, at=690)
    play.end()

    built = play.built()
    assert chances(built)[0] == [("period_start", "free_throws"), ("dead_ball", "made_fg")]
    assert built.breaks == []


def test_a_trip_the_feed_numbers_two_ways_is_one_chance() -> None:
    play = opening()
    play.foul(HOME, "shooting", at=700, tags=("2freethrow",))
    play.free_throw(AWAY, "1 of 3")
    play.free_throw(AWAY, "2 of 2")
    play.make(HOME, at=690)
    play.end()

    built = play.built()

    assert ends(built)[:2] == [
        ("away", "period_start", "free_throws", 2),
        ("home", "made_shot", "made_fg", 2),
    ]
    assert (chance(built).fta, chance(built).shot_value, built.trips_without_foul) == (2, 2, 0)
    assert [(trip.number, trip.is_complete, len(trip.shots)) for trip in built.trips] == [(2, True, 2)]
    assert box_test.chance_coverage(play.log(), built).ok


def test_a_substitution_between_the_free_throws_is_marked_on_the_chance() -> None:
    play = opening()
    play.foul(HOME, "shooting", at=700, tags=("2freethrow",))
    play.free_throw(AWAY, "1 of 2")
    play.substitution(HOME, 105, 106)
    play.free_throw(AWAY, "2 of 2", False)
    play.rebound(HOME, "defensive", at=698)
    play.end()
    log = play.log()

    stayed = possessions.build(log, play.floor(), HOME, AWAY)
    changed = possessions.build(log, play.floor(((HOME, 105, 106, 20.0),)), HOME, AWAY)

    assert not chance(stayed).is_sub_during_fts
    assert chance(changed).is_sub_during_fts
    # The chance is in the stretch on the floor at the foul.
    assert (chance(changed).stretch, chance(changed, 1).stretch) == (0, 1)


# --- the offense loses the ball by a foul of its own


def test_an_offensive_foul_ends_the_possession_in_its_turnover() -> None:
    play = opening()
    play.foul(AWAY, at=700, kind="offensive")
    lost = play.turnover(AWAY, "offensive foul")
    play.make(HOME, at=690)
    play.end()

    built = play.built()

    assert ends(built)[0] == ("away", "period_start", "turnover", 0)
    assert (chance(built).end_place, chance(built).turnover_type) == (lost - 1, "dead")


def test_an_offensive_foul_the_scorer_charges_no_turnover_for_ends_the_possession_at_the_foul() -> None:
    play = opening()
    foul = play.foul(AWAY, at=700, kind="offensive")
    play.make(HOME, at=690)
    play.end()

    built = play.built()

    assert ends(built)[:2] == [
        ("away", "period_start", "foul", 0),
        ("home", "dead_ball", "made_fg", 2),
    ]
    assert (chance(built).end_place, built.possessions[0].tov, built.breaks) == (foul - 1, 0, [])


def test_a_flagrant_foul_by_the_team_with_the_ball_gives_the_other_team_free_throws_and_the_ball() -> None:
    play = opening()
    foul = play.foul(AWAY, "flagrant-type-1", at=700, tags=("2freethrow",))
    play.free_throw(HOME, "1 of 2", descriptor="flagrant")
    play.free_throw(HOME, "2 of 2", descriptor="flagrant")
    play.make(HOME, at=690)
    play.end()

    built = play.built()

    assert ends(built)[:2] == [
        ("away", "period_start", "foul", 0),
        ("home", "dead_ball", "made_fg", 4),
    ]
    assert chances(built)[1] == [("dead_ball", "free_throws"), ("dead_ball", "made_fg")]
    assert chance(built).end_place == foul - 1 and built.breaks == []
    assert built.possessions[1].start_margin == 0


def test_a_possession_gained_by_the_other_teams_own_foul_starts_from_the_game_after_the_foul() -> None:
    play = opening()
    put_in_the_penalty(play, AWAY)
    play.foul(AWAY, "flagrant-type-1", at=700, tags=("2freethrow",))
    play.free_throw(HOME, "1 of 2", descriptor="flagrant")
    play.free_throw(HOME, "2 of 2", descriptor="flagrant")
    play.make(HOME, at=690)
    play.end()

    built = play.built()

    # That foul is the away team's fourth, and was made before the home team had the ball.
    assert ends(built)[:2] == [("away", "period_start", "foul", 0), ("home", "dead_ball", "made_fg", 4)]
    assert [one.is_defense_in_bonus for one in built.possessions] == [False, True, False]
    assert [one.start_margin for one in built.possessions] == [0, 0, -4]


@pytest.mark.parametrize(
    ("descriptor", "number"), [("flagrant-type-1", 2), ("loose ball", 2), ("away-from-play", 1)]
)
def test_free_throws_by_a_foul_of_the_team_that_gets_the_ball_after_a_basket_are_not_part_of_the_basket(
    descriptor: str, number: int
) -> None:
    play = opening()
    play.make(AWAY, at=700)
    play.foul(HOME, descriptor, at=690, tags=(f"{number}freethrow",))
    for which in range(1, number + 1):
        play.free_throw(AWAY, f"{which} of {number}")
    play.end()

    built = play.built()

    # Ten seconds after the basket the home team has had the ball, and fouled with it.
    assert ends(built)[:2] == [("away", "period_start", "made_fg", 2), ("home", "made_shot", "foul", 0)]
    assert (built.possessions[2].offense_team_id, built.possessions[2].points) == (AWAY, number)
    assert built.breaks == []


def test_a_loose_ball_foul_by_the_team_with_the_ball_sends_the_other_team_to_the_line() -> None:
    play = opening()
    play.foul(AWAY, "loose ball", at=700, tags=("2freethrow",))
    play.free_throw(HOME, "1 of 2")
    play.free_throw(HOME, "2 of 2")
    play.end()

    built = play.built()

    assert ends(built)[:2] == [
        ("away", "period_start", "foul", 0),
        ("home", "dead_ball", "free_throws", 2),
    ]
    assert built.breaks == []


def test_free_throws_for_any_other_foul_by_the_team_with_the_ball_break_the_alternation() -> None:
    play = opening()
    play.foul(AWAY, "shooting", at=700, tags=("2freethrow",))
    first = play.free_throw(HOME, "1 of 2")
    play.free_throw(HOME, "2 of 2")
    play.end()

    assert play.built().breaks == [first]


# --- turnovers the scorer logs out of place


def test_a_turnover_right_after_the_teams_own_basket_is_put_on_that_possession() -> None:
    play = opening()
    play.make(AWAY, at=700)
    play.turnover(AWAY, "offensive goaltending")
    play.make(HOME, at=690)
    play.end()

    built = play.built()

    assert ends(built)[:2] == [
        ("away", "period_start", "turnover", 2),
        ("home", "dead_ball", "made_fg", 2),
    ]
    assert chances(built)[0] == [("period_start", "made_fg"), ("dead_ball", "turnover")]
    assert built.breaks == []

    # A second later it is no part of the basket, and breaks the alternation.
    play = opening()
    play.make(AWAY, at=700)
    late = play.turnover(AWAY, "offensive goaltending", at=699)
    play.end()
    assert play.built().breaks == [late]


def test_a_shot_clock_violation_logged_after_the_defending_teams_rebound_is_the_shooting_teams() -> None:
    play = opening()
    play.miss(AWAY, at=700)
    play.rebound(HOME, "defensive", at=699, player=None)
    play.turnover(AWAY, "shot clock", at=699, player=None)
    play.make(HOME, at=690)
    play.end()

    built = play.built()

    assert chances(built)[0] == [("period_start", "missed_fg"), ("dead_ball", "turnover")]
    assert ends(built)[1] == ("home", "dead_ball", "made_fg", 2)
    assert (built.possessions[0].tov, built.breaks) == (1, [])


def test_a_turnover_logged_before_free_throws_still_to_come_ends_the_possession_after_them() -> None:
    play = opening()
    play.make(AWAY, at=700)
    play.foul(HOME, "shooting", tags=("1freethrow",))
    play.foul(AWAY, kind="offensive")
    play.turnover(AWAY, "offensive foul")
    play.free_throw(AWAY, "1 of 1")
    play.make(HOME, at=690)
    play.end()

    built = play.built()

    assert chances(built)[0] == [("period_start", "made_fg"), ("dead_ball", "turnover")]
    assert ends(built)[:2] == [
        ("away", "period_start", "turnover", 3),
        ("home", "dead_ball", "made_fg", 2),
    ]
    assert built.breaks == []


def test_a_lane_violation_costs_one_free_throw_and_the_ball_only_on_the_last() -> None:
    play = opening()
    play.foul(HOME, "shooting", at=700, tags=("2freethrow",))
    play.turnover(AWAY, "lane violation")
    play.free_throw(AWAY, "2 of 2")
    play.make(HOME, at=690)
    play.end()

    built = play.built()

    # The first free throw is lost and the second is shot: the possession goes on to it.
    assert chances(built)[0] == [("period_start", "turnover"), ("dead_ball", "free_throws")]
    assert ends(built)[:2] == [
        ("away", "period_start", "free_throws", 1),
        ("home", "made_shot", "made_fg", 2),
    ]
    assert (built.possessions[0].tov, built.possessions[0].fta) == (1, 1)

    play = opening()
    play.foul(HOME, "shooting", at=700, tags=("2freethrow",))
    play.free_throw(AWAY, "1 of 2")
    play.turnover(AWAY, "lane violation")
    play.make(HOME, at=690)
    play.end()

    built = play.built()
    assert chances(built)[0] == [("period_start", "free_throws"), ("dead_ball", "turnover")]
    assert ends(built)[1] == ("home", "dead_ball", "made_fg", 2)


# --- fouls and the penalty


def test_the_feeds_penalty_tag_is_checked_against_the_count_of_team_fouls() -> None:
    play = opening()
    play.foul(HOME, at=700, tags=("inpenalty",))
    play.make(AWAY, at=690)
    play.end()

    assert play.built().penalty_disagreements == 1


def test_the_second_team_foul_of_the_last_two_minutes_is_in_the_penalty() -> None:
    play = opening()
    play.foul(HOME, at=100)
    play.foul(HOME, at=90, tags=("inpenalty", "2freethrow"))
    play.free_throw(AWAY, "1 of 2")
    play.free_throw(AWAY, "2 of 2")
    play.miss(HOME, at=80)
    play.rebound(AWAY, "defensive", at=79)
    play.end()

    built = play.built()

    assert built.penalty_disagreements == 0
    assert [one.is_defense_in_bonus for one in built.possessions] == [False, False, True]


def test_a_double_foul_is_no_teams_foul() -> None:
    play = opening()
    play.foul(HOME, "double", at=700)
    play.foul(AWAY, "double")
    play.make(AWAY, at=690)
    play.end()

    built = play.built()

    assert chance(built).other_foul_actions == [] and clean(built)


def test_a_foul_by_the_defense_before_the_shot_is_one_of_the_chances_other_fouls() -> None:
    play = opening()
    foul = play.foul(HOME, at=700)
    play.foul(AWAY, at=695, kind="offensive")
    play.turnover(AWAY, "offensive foul")
    play.end()

    assert chance(play.built()).other_foul_actions == [foul]


# --- whole games


def built_from(game: SavedGame) -> tuple[Any, Built]:
    """A saved game's possessions, with the NBA's later fixes on its actions and the spells its
    play-by-play gives."""
    stats = read_stats_events(game_file(game, SECOND_PLAY_BY_PLAY))
    log = apply_fixes(read_events(game_file(game, PLAY_BY_PLAY, LIVE)), stats, game.home, game.away).log
    box = read_box_score(game_file(game, "boxscoretraditionalv3"))
    floor = on_floor.place(log, on_floor.feed_spells(log, box), box.periods or log.periods)
    return log, possessions.build(log, floor, game.home, game.away)


@pytest.mark.parametrize(
    ("game", "counts"),
    [
        (SPURS_ROCKETS, (196, 227)),
        (CELTICS_KNICKS, (249, 286)),
        (MAVERICKS_HEAT, (205, 238)),
        (NUGGETS_WOLVES, (193, 231)),
    ],
)
def test_a_saved_games_possessions_alternate_and_add_up_to_its_score(
    game: SavedGame, counts: tuple[int, int]
) -> None:
    log, built = built_from(game)

    assert built.breaks == [] and built.outside == []
    assert (len(built.possessions), sum(len(one.chances) for one in built.possessions)) == counts
    for one, next_ in zip(built.possessions, built.possessions[1:], strict=False):
        assert one.period != next_.period or one.offense_team_id != next_.offense_team_id
        assert one.end_seconds <= next_.start_seconds
    scored = {game.home: 0, game.away: 0}
    for one in built.possessions:
        scored[one.offense_team_id] += one.points
    technical = built.technical_points
    assert (scored[game.home] + technical[game.home], scored[game.away] + technical[game.away]) == (
        game.home_score,
        game.away_score,
    )
    # Every shot and every turnover ends one chance.
    ended = sorted(
        chance.end_place
        for one in built.possessions
        for chance in one.chances
        if chance.end_type in ("made_fg", "missed_fg", "turnover") and chance.end_place is not None
    )
    assert ended == [
        place for place, event in enumerate(log.events) if event.action_type in ("shot", "heave", "turnover")
    ]


def test_a_double_overtime_game_has_possessions_in_each_of_its_six_periods() -> None:
    _, built = built_from(CELTICS_KNICKS)

    assert sorted({one.period for one in built.possessions}) == [1, 2, 3, 4, 5, 6]
    starts = [one for one in built.possessions if one.start_type == "period_start"]
    assert [one.start_seconds for one in starts] == [0.0, 720.0, 1440.0, 2160.0, 2880.0, 3180.0]
    assert built.possessions[-1].end_seconds == 3480.0
