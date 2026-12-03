"""The state of a game at each action: the score, the penalty, personal fouls and time on the floor."""

from swish.parsers import game_state, on_floor, possessions
from swish.parsers.game_state import State
from swish.parsers.sources.box_scores import read_box_score
from swish.parsers.sources.events import read_events
from swish.parsers.sources.rotation import read_rotation
from tests.parsers.helpers import CELTICS_KNICKS, LIVE, PLAY_BY_PLAY, SPURS_ROCKETS, SavedGame, game_file
from tests.parsers.plays import AWAY, HOME, Play

SENGUN = 1630578


def state(period: int, clock: float, fouls: int = 0, late: int = 0) -> State:
    return State(period, clock, {HOME: 10, AWAY: 14}, {HOME: fouls}, {HOME: late}, {})


def test_the_margin_is_the_teams_own() -> None:
    assert (state(1, 600).margin(HOME), state(1, 600).margin(AWAY)) == (-4, 4)


def test_a_team_is_in_the_penalty_from_its_fifth_foul_of_a_quarter_and_its_fourth_of_an_overtime() -> None:
    assert not state(1, 600, fouls=3).in_penalty(HOME)
    assert state(1, 600, fouls=4).in_penalty(HOME)
    assert state(4, 600, fouls=4).in_penalty(HOME)
    assert not state(5, 200, fouls=2).in_penalty(HOME)
    assert state(5, 200, fouls=3).in_penalty(HOME)
    # The other team's fouls are its own.
    assert not state(1, 600, fouls=4).in_penalty(AWAY)


def test_the_second_foul_of_the_last_two_minutes_is_in_the_penalty() -> None:
    assert not state(2, 120, fouls=1, late=0).in_penalty(HOME)
    assert state(2, 120, fouls=1, late=1).in_penalty(HOME)
    # A foul made in the last two minutes counts there only once they have come.
    assert not state(2, 120.1, fouls=1, late=1).in_penalty(HOME)


def test_the_states_of_a_play_are_those_just_before_each_action() -> None:
    play = Play(periods=2)
    play.start()
    play.tip(AWAY)
    play.make(AWAY, 3, at=700)
    play.foul(HOME, at=690, personId=102)
    play.foul(AWAY, at=680, kind="offensive", personId=203)
    play.foul(HOME, "technical", at=670, kind="technical", personId=102)
    play.foul(HOME, "double", at=660, personId=102)
    last = play.foul(HOME, at=100, personId=102)
    play.end()
    play.start(2)
    play.make(HOME, at=700)
    play.end()

    states = game_state.states(play.log(), HOME, AWAY)

    assert len(states) == len(play.actions)
    # The three is in the state of the action after it.
    assert (states[2].scores, states[3].scores) == ({HOME: 0, AWAY: 0}, {HOME: 0, AWAY: 3})
    assert (states[3].period, states[3].clock_seconds) == (1, 690.0)
    before_end = states[last]
    # Offensive, technical and double fouls don't count toward the penalty. The technical isn't a
    # personal foul either.
    assert before_end.team_fouls == {HOME: 2}
    assert before_end.late_team_fouls == {HOME: 1}
    assert before_end.player_fouls == {102: 3, 203: 1}
    # Team fouls start again with the period, and personal fouls carry on.
    assert (states[-1].period, states[-1].team_fouls, states[-1].player_fouls) == (2, {}, {102: 3, 203: 1})
    assert states[-1].scores == {HOME: 2, AWAY: 3}


def built_states(game: SavedGame) -> tuple[list[State], possessions.Built]:
    log = read_events(game_file(game, PLAY_BY_PLAY, LIVE))
    box = read_box_score(game_file(game, "boxscoretraditionalv3"))
    rotation = read_rotation(game_file(game, "gamerotation"))
    floor = on_floor.place(log, rotation, box.periods or 0)
    return (
        game_state.states(log, game.home, game.away),
        possessions.build(log, floor, game.home, game.away),
    )


def test_a_saved_games_states_end_on_its_score_and_its_players_fouls() -> None:
    log = read_events(game_file(CELTICS_KNICKS, PLAY_BY_PLAY, LIVE))
    box = read_box_score(game_file(CELTICS_KNICKS, "boxscoretraditionalv3"))

    states = game_state.states(log, CELTICS_KNICKS.home, CELTICS_KNICKS.away)

    assert states[-1].scores == {CELTICS_KNICKS.home: 138, CELTICS_KNICKS.away: 134}
    assert states[-1].period == 6
    assert states[-1].player_fouls == {
        player.player_id: player.counts["pf"]
        for player in box.players
        if player.counts is not None and player.counts["pf"]
    }


def test_a_possessions_margin_and_penalty_are_the_states_at_its_first_action() -> None:
    states, built = built_states(SPURS_ROCKETS)

    first: dict[int, int] = {}
    for place, owner in enumerate(built.possession_of):
        if owner is not None:
            first.setdefault(owner, place)
    assert len(first) == len(built.possessions) == 196
    for at, possession in enumerate(built.possessions):
        seen = states[first[at]]
        assert possession.start_margin == seen.margin(possession.offense_team_id)
        assert possession.is_defense_in_bonus == seen.in_penalty(possession.defense_team_id)
    assert sum(one.is_defense_in_bonus for one in built.possessions) == 25


def test_a_players_time_on_the_floor_comes_from_his_spells() -> None:
    rotation = read_rotation(game_file(SPURS_ROCKETS, "gamerotation"))
    # His spells: 0 to 532, 714.9 to 720, 961 to 1,992 and 2,422 to 2,867.5 seconds.

    assert game_state.seconds_played(rotation, SENGUN, 0.0) == 0
    assert game_state.seconds_played(rotation, SENGUN, 100.0) == 100.0
    assert game_state.seconds_played(rotation, SENGUN, 600.0) == 532.0
    assert round(game_state.seconds_played(rotation, SENGUN, 1000.0), 1) == 576.1
    # The whole game: the 2,014 seconds of his box score, to the second.
    assert round(game_state.seconds_played(rotation, SENGUN, 2880.0), 1) == 2013.6

    assert game_state.seconds_since_entering(rotation, SENGUN, 100.0) == 100.0
    assert game_state.seconds_since_entering(rotation, SENGUN, 600.0) is None
    assert game_state.seconds_since_entering(rotation, SENGUN, 1000.0) == 39.0
    assert game_state.seconds_since_entering(rotation, SENGUN, 1992.0) is None
    assert game_state.seconds_played(rotation, 1, 2880.0) == 0
