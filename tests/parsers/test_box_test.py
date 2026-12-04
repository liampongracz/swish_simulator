"""The box score test: what a game's actions, possessions and chances must add up to."""

from dataclasses import replace

from swish.parsers import box_test
from swish.parsers.box_test import TeamLine
from swish.parsers.checks import Check
from swish.parsers.corrections import Hand, read_corrections
from swish.parsers.event_fixes import apply_fixes
from swish.parsers.possessions import Built
from swish.parsers.sources.events import EventLog, read_events
from swish.parsers.sources.stats_events import StatsLog, read_stats_events
from tests.parsers.helpers import (
    CELTICS_BUCKS,
    LIVE,
    PLAY_BY_PLAY,
    SECOND_PLAY_BY_PLAY,
    correction,
    game_file,
)
from tests.parsers.plays import AWAY, HOME, Play

LINES = [TeamLine(AWAY, 3, (3, 0), 0, 0), TeamLine(HOME, 4, (2, 2), 2, 1)]


def two_periods() -> Play:
    """Two short periods the summary's lines in ``LINES`` are right about: the home team has a
    technical foul's free throw, a dead-ball rebound, a team rebound and a team turnover."""
    play = Play(periods=2)
    play.start()
    play.tip(AWAY)
    play.make(AWAY, 3, at=700)
    play.foul(AWAY, "shooting", at=690, tags=("2freethrow",))
    first = play.free_throw(HOME, "1 of 2", False)
    play.rebound(HOME, "offensive", of=first, player=None, qualifiers=["deadball", "team"])
    play.free_throw(HOME, "2 of 2")
    play.foul(AWAY, "technical", at=685, kind="technical")
    play.free_throw(HOME, "1 of 1", descriptor="technical")
    play.miss(AWAY, at=680)
    play.rebound(HOME, "defensive", at=679, player=None)
    play.turnover(HOME, "shot clock", at=660, player=None)
    play.end()
    play.start(2)
    play.make(HOME, at=700)
    play.turnover(AWAY, at=690)
    play.end()
    return play


def checked(play: Play, lines: list[TeamLine] = LINES) -> dict[str, tuple[bool, object]]:
    found = box_test.run(play.log(), play.built(), lines)
    return {check.name: (check.ok, check.detail) for check in found}


def test_a_game_that_adds_up_passes_every_check() -> None:
    assert checked(two_periods()) == dict.fromkeys(
        (
            "team_points",
            "team_rebounds",
            "team_turnovers",
            "possession_points",
            "chance_coverage",
            "feed_view",
        ),
        (True, None),
    )


def test_each_teams_points_are_compared_for_the_game_and_by_period() -> None:
    play = two_periods()

    wrong_total = [LINES[0], replace(LINES[1], points=5)]
    wrong_period = [LINES[0], replace(LINES[1], period_points=(3, 1))]
    no_summary = [replace(line, period_points=None) for line in LINES]

    # The box score's number first, then the actions'.
    assert checked(play, wrong_total)["team_points"] == (False, {str(HOME): {"game": [5, 4]}})
    assert checked(play, wrong_period)["team_points"] == (False, {str(HOME): {"by_period": [[3, 1], [2, 2]]}})
    assert checked(play, no_summary)["team_points"] == (True, None)


def test_team_rebounds_count_the_dead_ball_ones_and_team_turnovers_those_with_no_player() -> None:
    play = two_periods()

    lines = [replace(LINES[0], team_rebounds=1), replace(LINES[1], team_rebounds=1, team_turnovers=0)]
    found = checked(play, lines)

    assert found["team_rebounds"] == (False, {str(AWAY): [1, 0], str(HOME): [1, 2]})
    assert found["team_turnovers"] == (False, {str(HOME): [0, 1]})
    # A game with no summary has nothing to compare them with.
    bare = [replace(line, team_rebounds=None, team_turnovers=None) for line in LINES]
    assert checked(play, bare)["team_rebounds"] == checked(play, bare)["team_turnovers"] == (True, None)


def hand(*lines: str) -> Hand:
    """A game's lines of the corrections file."""
    return Hand(read_corrections("\n".join(lines).encode()).of("0029900001"))


def test_a_line_of_the_corrections_file_accepts_one_teams_difference_in_a_count() -> None:
    play = two_periods()
    lines = [replace(LINES[0], team_rebounds=1), replace(LINES[1], team_rebounds=1, team_turnovers=0)]
    accepted = hand(
        correction("0029900001", "waive", check="team_rebounds", team=AWAY, box=1, actions=0),
        correction("0029900001", "waive", check="team_turnovers", team=HOME, box=0, actions=1),
    )

    found = {
        check.name: (check.ok, check.detail)
        for check in box_test.run(play.log(), play.built(), lines, accepted)
    }

    # The home team's rebounds still differ, and no line names them.
    assert found["team_rebounds"] == (False, {str(HOME): [1, 2]})
    assert found["team_turnovers"] == (True, {"waived": {str(HOME): [0, 1]}})
    assert accepted.unused() == []


def test_possession_points_and_technical_free_throws_are_the_teams_score() -> None:
    play = two_periods()

    lines = [LINES[0], replace(LINES[1], points=6)]

    # The box score's points, the possessions' and the technical free throws'.
    assert checked(play, lines)["possession_points"] == (False, {str(HOME): [6, 3, 1]})


def test_possessions_that_do_not_alternate_fail_with_the_actions_where_they_break() -> None:
    play = Play()
    play.start()
    play.tip(AWAY)
    play.miss(AWAY, at=700)
    play.rebound(HOME, "defensive", at=698)
    shot = play.make(AWAY, at=690)
    play.end()

    found = box_test.alternation(play.built())

    assert (found.name, found.ok) == ("alternation", False)
    assert found.detail == {"breaks_at_actions": [shot], "breaks": 1, "same_team_twice": 0}
    assert box_test.alternation(two_periods().built()) == Check("alternation", True)
    # A line of the corrections file accepts the break at that action.
    accepted = hand(correction("0029900001", "waive", check="alternation", action=shot))
    assert box_test.alternation(play.built(), accepted) == Check("alternation", True, {"waived": [shot]})
    elsewhere = hand(correction("0029900001", "waive", check="alternation", action=shot + 1))
    assert not box_test.alternation(play.built(), elsewhere).ok


def test_the_same_team_twice_in_a_row_within_a_period_fails_and_across_two_periods_does_not() -> None:
    built = two_periods().built()
    # The home team ends the first period with the ball and starts the second with it.
    assert [one.offense_team_id for one in built.possessions[3:6]] == [HOME, AWAY, HOME]
    without = replace(built, possessions=[*built.possessions[:4], *built.possessions[5:]])
    assert box_test.alternation(without).ok

    twice = replace(built, possessions=[built.possessions[0], *built.possessions[2:]])

    assert box_test.alternation(twice).detail == {"breaks_at_actions": [], "breaks": 0, "same_team_twice": 1}


def test_every_shot_turnover_and_trip_is_in_exactly_one_chance() -> None:
    play = two_periods()
    log, built = play.log(), play.built()
    assert box_test.chance_coverage(log, built).ok

    def without(possession: int) -> Built:
        kept = [one for place, one in enumerate(built.possessions) if place != possession]
        return replace(built, possessions=kept)

    # Each count as the log's number and then the chances'.
    assert box_test.chance_coverage(log, without(0)).detail == {"shots": [3, 2]}
    assert box_test.chance_coverage(log, without(1)).detail == {"trips": [1, 0], "free_throws": [2, 0]}
    assert box_test.chance_coverage(log, without(3)).detail == {"turnovers": [2, 1]}
    twice = replace(built, possessions=[*built.possessions, built.possessions[0]])
    assert box_test.chance_coverage(log, twice).detail == {"shots": [3, 4]}


def test_the_feeds_view_of_the_ball_may_differ_on_five_shots_and_turnovers_a_game() -> None:
    built = two_periods().built()

    assert box_test.feed_view(built) == Check("feed_view", True)
    assert box_test.feed_view(replace(built, feed_disagreements=5)) == Check("feed_view", True, 5)
    assert box_test.feed_view(replace(built, feed_disagreements=6)) == Check("feed_view", False, 6)


def test_what_the_builder_counted_on_the_way_is_noted_and_holds_nothing() -> None:
    built = two_periods().built()
    assert box_test.notes(built) == []

    odd = replace(
        built,
        penalty_disagreements=2,
        no_rebound=1,
        rebound_kind_disagreements=3,
        trips_without_foul=1,
    )

    assert box_test.notes(odd) == [
        Check("penalty_tags", False, 2),
        Check("rebound_rows", False, {"misses_with_no_rebound": 1, "kind_differs": 3}),
        Check("free_throw_fouls", False, 1),
    ]


def fixed_log() -> tuple[EventLog, StatsLog]:
    stats = read_stats_events(game_file(CELTICS_BUCKS, SECOND_PLAY_BY_PLAY))
    log = read_events(game_file(CELTICS_BUCKS, PLAY_BY_PLAY, LIVE))
    return apply_fixes(log, stats, CELTICS_BUCKS.home, CELTICS_BUCKS.away).log, stats


def test_every_scoring_play_of_a_saved_game_is_in_the_second_play_by_play() -> None:
    log, stats = fixed_log()

    assert box_test.scoring_plays(log, stats) == Check("scoring_plays", True)


def test_a_scoring_play_the_two_play_by_plays_have_differently_is_listed() -> None:
    log, stats = fixed_log()
    baskets = [place for place, event in enumerate(log.events) if event.points == 2]
    actions = list(log.events)
    # One basket by another player, one worth three, and one that isn't in the feed.
    actions[baskets[0]] = replace(actions[baskets[0]], player_id=1)
    actions[baskets[1]] = replace(actions[baskets[1]], shot_value=3)
    gone = actions.pop(baskets[2])
    numbers = sorted(
        [log.events[baskets[0]].action_number, log.events[baskets[1]].action_number, gone.action_number]
    )

    found = box_test.scoring_plays(replace(log, events=tuple(actions)), stats)

    assert (found.ok, found.detail) == (False, numbers)
