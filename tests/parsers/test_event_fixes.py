"""The NBA's later fixes, put on the live play-by-play's actions: on saved real games the NBA changed
after the fact, and on a clean game with one thing altered at a time."""

from collections.abc import Callable
from typing import Any

import pytest

from swish.parsers import event_fixes
from swish.parsers.event_fixes import Fix, Fixed
from swish.parsers.game_load import count_differences
from swish.parsers.sources.box_scores import BoxScore, read_box_score
from swish.parsers.sources.events import Event, EventLog, read_events
from swish.parsers.sources.stats_events import read_stats_events
from tests.parsers.helpers import (
    BUCKS,
    CELTICS,
    CELTICS_BUCKS,
    CELTICS_KNICKS,
    LIVE,
    MAVERICKS_HEAT,
    NUGGETS,
    NUGGETS_WOLVES,
    PLAY_BY_PLAY,
    ROCKETS,
    SECOND_PLAY_BY_PLAY,
    SPURS,
    SPURS_ROCKETS,
    WOLVES,
    SavedGame,
    changed,
    game_file,
)

CONNAUGHTON, WHITE, KORNET, PRITCHARD, MIDDLETON = 1626192, 1628401, 1628436, 1630202, 203114
MCDANIELS, PORTER, JOKIC, RUSSELL, BARTON = 1630183, 1629008, 203999, 1626156, 203115
CASTLE, SENGUN, THOMPSON, FOX, OKOGIE, BARNES = 1642264, 1630578, 1641708, 1628368, 1629006, 203084
REFEREE = 1627534

Change = Callable[[list[dict[str, Any]]], None]


def _actions(content: bytes, change: Change | None) -> bytes:
    if change is None:
        return content

    def on_actions(whole: Any) -> None:
        change(whole["game"]["actions"])

    return changed(content, on_actions)


def fixed(
    game: SavedGame, live: Change | None = None, second: Change | None = None
) -> tuple[EventLog, Fixed]:
    """A game's live actions and what the fixes make of them, with either file's actions changed."""
    log = read_events(_actions(game_file(game, PLAY_BY_PLAY, LIVE), live))
    stats = read_stats_events(_actions(game_file(game, SECOND_PLAY_BY_PLAY), second))
    return log, event_fixes.apply_fixes(log, stats, game.home, game.away)


def box_of(game: SavedGame) -> BoxScore:
    return read_box_score(game_file(game, "boxscoretraditionalv3"))


def action(log: EventLog, number: int) -> Event:
    return next(event for event in log.events if event.action_number == number)


def numbers(log: EventLog) -> list[int]:
    return [event.action_number for event in log.events]


def row(actions: list[dict[str, Any]], number: int) -> dict[str, Any]:
    """An action's own row: in the second file, not the steal or block row under the same number."""
    return next(one for one in actions if one["actionNumber"] == number and one["actionType"])


def without(*gone: int) -> Change:
    def change(actions: list[dict[str, Any]]) -> None:
        actions[:] = [one for one in actions if one["actionNumber"] not in gone]

    return change


@pytest.mark.parametrize("game", [SPURS_ROCKETS, CELTICS_KNICKS, MAVERICKS_HEAT])
def test_a_game_the_nba_did_not_change_has_no_fixes(game: SavedGame) -> None:
    log, found = fixed(game)

    assert found == Fixed(log, ())
    assert found.log is log


def test_a_rebound_moved_to_the_other_team_a_steal_moved_and_a_turnover_put_in() -> None:
    log, found = fixed(CELTICS_BUCKS)
    box = box_of(CELTICS_BUCKS)

    # The live feed has Connaughton rebounding his own team's miss. The box score has White
    # rebounding it for Boston, losing the ball, and Connaughton stealing it.
    assert count_differences(log, box) == {
        str(CONNAUGHTON): {"oreb": [1, 2], "stl": [2, 1]},
        str(WHITE): {"dreb": [7, 6], "tov": [3, 2]},
        str(KORNET): {"stl": [0, 1]},
        str(PRITCHARD): {"stl": [2, 1]},
    }
    assert found.fixes == (
        Fix(288, "player", CONNAUGHTON, WHITE),
        Fix(288, "team", BUCKS, CELTICS),
        Fix(288, "rebound_kind", "offensive", "defensive"),
        Fix(575, "steal", KORNET, PRITCHARD),
        Fix(672, "added", None, "White Lost Ball Turnover (P3.T8)"),
    )
    assert count_differences(found.log, box) == {}
    assert found.log.score_problems(BUCKS, CELTICS) == []

    rebound = action(found.log, 288)
    assert (rebound.player_id, rebound.team_id, rebound.sub_type) == (WHITE, CELTICS, "defensive")
    # The feed's words named Connaughton, so the second file's are used.
    assert rebound.description == "White REBOUND (Off:0 Def:4)"
    # Everything else about the action is still the live feed's.
    was = action(log, 288)
    assert (rebound.order_number, rebound.wall_clock_at, rebound.extra) == (
        was.order_number,
        was.wall_clock_at,
        was.extra,
    )


def test_an_action_only_the_second_file_has_goes_after_the_one_it_follows_there() -> None:
    log, found = fixed(CELTICS_BUCKS)
    turnover = action(found.log, 672)

    assert len(found.log.events) == len(log.events) + 1
    assert (turnover.action_type, turnover.sub_type) == ("turnover", "lost_ball")
    assert (turnover.player_id, turnover.team_id, turnover.steal_player_id) == (WHITE, CELTICS, CONNAUGHTON)
    assert (turnover.period, turnover.clock_seconds, turnover.elapsed_seconds) == (2, 210.0, 1230.0)
    # It has the score of the moment, no real time and no tags, and says where it came from.
    assert (turnover.home_score, turnover.away_score) == (56, 47)
    assert (turnover.wall_clock_at, turnover.qualifiers) == (None, ())
    assert turnover.extra == {"added_from": "playbyplayv3"}
    at = numbers(found.log).index(672)
    assert numbers(found.log)[at - 1] == 288
    assert turnover.order_number == action(found.log, 288).order_number + 1


def test_the_feeds_own_steal_row_follows_the_steal() -> None:
    log, found = fixed(CELTICS_BUCKS)

    assert (action(log, 576).action_type, action(log, 576).player_id) == ("steal", KORNET)
    assert (action(found.log, 576).player_id, action(found.log, 576).description) == (PRITCHARD, None)
    assert action(found.log, 575).steal_player_id == PRITCHARD
    assert action(found.log, 575).player_id == MIDDLETON


def test_a_shot_and_its_rebound_taken_out_and_a_block_moved_to_another_shot() -> None:
    log, found = fixed(NUGGETS_WOLVES)
    box = box_of(NUGGETS_WOLVES)

    assert count_differences(log, box) == {
        str(JOKIC): {"blk": [2, 3]},
        str(MCDANIELS): {"fga": [6, 7], "oreb": [1, 2]},
    }
    assert found.fixes == (
        Fix(61, "player", MCDANIELS, PORTER),
        Fix(61, "team", WOLVES, NUGGETS),
        Fix(61, "rebound_kind", "offensive", "defensive"),
        Fix(107, "dropped", "MISS J. McDaniels tip Layup - blocked", None),
        Fix(109, "dropped", "M. Porter Jr. REBOUND (Off:0 Def:3)", None),
        Fix(152, "block", RUSSELL, None),
        Fix(155, "block", None, RUSSELL),
    )
    assert count_differences(found.log, box) == {}
    # The tip, the feed's own row for Jokic's block of it, and the rebound are gone, and so is the
    # feed's own row for the block that moved.
    assert sorted(set(numbers(log)) - set(numbers(found.log))) == [107, 108, 109, 153]
    assert (action(found.log, 152).block_player_id, action(found.log, 155).block_player_id) == (None, RUSSELL)
    assert (action(found.log, 152).player_id, action(found.log, 155).player_id) == (BARTON, BARTON)


def test_a_block_or_steal_credited_to_somebody_who_is_no_player_is_not_taken_over() -> None:
    """The second play-by-play of Toronto at Orlando on 2026-12-26 gave a block to the referee who had
    called the foul before the shot, and the game was held over a count no box score has."""
    log, _ = fixed(SPURS_ROCKETS)
    players = {player.player_id for player in box_of(SPURS_ROCKETS).players}
    shots = [event for event in log.events if event.action_type == "shot" and not event.is_made]
    plain = next(event for event in shots if event.block_player_id is None)
    blocked = next(event for event in shots if event.block_player_id is not None)
    lost = next(event for event in log.events if event.steal_player_id is not None)

    def to_the_referee(actions: list[dict[str, Any]]) -> None:
        for number, says in (
            (plain.action_number, "Nagy BLOCK (1 BLK)"),
            (blocked.action_number, "Nagy BLOCK (2 BLK)"),
            (lost.action_number, "Nagy STEAL (1 STL)"),
        ):
            theirs = row(actions, number)
            credit = {**theirs, "actionType": "", "personId": REFEREE, "teamId": 0, "description": says}
            actions[:] = [one for one in actions if one["actionNumber"] != number or one["actionType"]]
            actions.insert(actions.index(theirs) + 1, credit)

    stats = read_stats_events(_actions(game_file(SPURS_ROCKETS, SECOND_PLAY_BY_PLAY), to_the_referee))
    as_it_came = event_fixes.apply_fixes(log, stats, SPURS_ROCKETS.home, SPURS_ROCKETS.away)
    assert [fix.now for fix in as_it_came.fixes] == [REFEREE] * 3

    # The live feed's own player keeps the credit, and where it has none there is none.
    checked = event_fixes.credited_to_players(stats, log, players)
    assert event_fixes.apply_fixes(log, checked, SPURS_ROCKETS.home, SPURS_ROCKETS.away) == Fixed(log, ())


def test_a_fix_is_written_down_as_json() -> None:
    assert Fix(575, "steal", KORNET, PRITCHARD).as_json() == {
        "action": 575,
        "fix": "steal",
        "was": KORNET,
        "now": PRITCHARD,
    }
    _, found = fixed(CELTICS_BUCKS)
    assert {fix.kind for fix in found.fixes} <= set(event_fixes.KINDS)


def test_a_three_ruled_a_two() -> None:
    def a_two(actions: list[dict[str, Any]]) -> None:
        row(actions, 7)["shotValue"] = 2

    log, found = fixed(SPURS_ROCKETS, second=a_two)

    assert found.fixes == (Fix(7, "shot_value", 3, 2),)
    assert (action(found.log, 7).shot_value, action(found.log, 7).player_id) == (2, CASTLE)
    before, after = log.tally().players[CASTLE], found.log.tally().players[CASTLE]
    assert (after["fg3a"], after["fga"]) == (before["fg3a"] - 1, before["fga"])


def test_a_free_throw_ruled_good_moves_the_score_from_there_on() -> None:
    def good(actions: list[dict[str, Any]]) -> None:
        row(actions, 28)["description"] = "Okogie Free Throw 1 of 1 (1 PTS)"

    log, found = fixed(SPURS_ROCKETS, second=good)

    assert found.fixes == (Fix(28, "made", False, True),)
    assert (log.final_score, found.log.final_score) == ((111, 106), (112, 106))
    assert found.log.score_problems(ROCKETS, SPURS) == []
    free_throw = action(found.log, 28)
    assert (free_throw.is_made, free_throw.home_score, free_throw.away_score) == (True, 7, 6)
    assert action(found.log, 26).home_score == 6
    assert found.log.tally().players[OKOGIE]["ftm"] == log.tally().players[OKOGIE]["ftm"] + 1


def test_an_assist_given_to_another_player_and_one_taken_away() -> None:
    def to_okogie(actions: list[dict[str, Any]]) -> None:
        dunk = row(actions, 12)
        dunk["description"] = dunk["description"].replace("Sengun 1 AST", "Okogie 1 AST")

    def to_no_one(actions: list[dict[str, Any]]) -> None:
        dunk = row(actions, 12)
        dunk["description"] = dunk["description"].replace(" (Sengun 1 AST)", "")

    _, moved = fixed(SPURS_ROCKETS, second=to_okogie)
    _, taken = fixed(SPURS_ROCKETS, second=to_no_one)

    assert moved.fixes == (Fix(12, "assist", SENGUN, OKOGIE),)
    assert action(moved.log, 12).assist_player_id == OKOGIE
    assert taken.fixes == (Fix(12, "assist", SENGUN, None),)
    assert action(taken.log, 12).assist_player_id is None


def test_an_assist_by_a_name_two_teammates_share_stays_the_live_feeds() -> None:
    def another_sengun(actions: list[dict[str, Any]]) -> None:
        other = next(one for one in actions if one["personId"] == OKOGIE and one["teamId"] == ROCKETS)
        other["playerName"] = "Sengun"

    log, found = fixed(SPURS_ROCKETS, second=another_sengun)

    assert found.fixes == ()
    assert found.unsure_assists == sum(
        event.assist_player_id == SENGUN for event in log.events if event.action_type == "shot"
    )
    assert found.unsure_assists > 0
    assert action(found.log, 12).assist_player_id == SENGUN


def test_a_heave_the_league_gave_to_its_shooter_is_his_missed_shot() -> None:
    def a_shot(actions: list[dict[str, Any]]) -> None:
        heave = row(actions, 517)
        heave |= {
            "actionType": "Missed Shot",
            "subType": "Jump Shot",
            "personId": CASTLE,
            "teamId": SPURS,
            "shotValue": 3,
            "shotResult": "Missed",
            "description": "MISS Castle 3PT Jump Shot",
            "xLegacy": -120,
            "yLegacy": 790,
        }

    log, found = fixed(SPURS_ROCKETS, second=a_shot)

    assert found.fixes == (Fix(517, "heave", "heave", "shot"),)
    shot = action(found.log, 517)
    assert (shot.action_type, shot.sub_type, shot.player_id, shot.team_id) == (
        "shot",
        "jump_shot",
        CASTLE,
        SPURS,
    )
    assert (shot.is_made, shot.shot_value, shot.x_ft, shot.y_ft) == (False, 3, -12.0, 79.0)
    # The live feed's words are of the team's heave: the second file's name him.
    assert (action(log, 517).description, shot.description) == ("SAS Heave", "MISS Castle 3PT Jump Shot")
    before, after = log.tally().players[CASTLE], found.log.tally().players[CASTLE]
    assert (after["fga"], after["fg3a"]) == (before["fga"] + 1, before["fg3a"] + 1)


def blocked_heave(live: int | None, second: str | None) -> tuple[Change, Change]:
    """The heave of a game blocked by a player in the live feed, and by a name in the second file, which
    has neither the ID nor the team of who blocks a heave."""

    def in_live(actions: list[dict[str, Any]]) -> None:
        if live is not None:
            row(actions, 517)["blockPersonId"] = live
            at = next(place for place, one in enumerate(actions) if one["actionNumber"] == 517)
            own = {"actionType": "block", "subType": "", "personId": live, "teamId": ROCKETS}
            actions.insert(at + 1, actions[at] | own | {"actionNumber": 5170, "orderNumber": 5086000})

    def in_second(actions: list[dict[str, Any]]) -> None:
        if second is not None:
            at = next(place for place, one in enumerate(actions) if one["actionNumber"] == 517)
            words = {"actionType": "", "personId": 0, "teamId": 0, "description": f"{second} BLOCK (2 BLK)"}
            actions.insert(at + 1, actions[at] | words)

    return in_live, in_second


@pytest.mark.parametrize(
    ("live", "second", "blocked_by"),
    [
        (None, "Okogie", OKOGIE),
        (THOMPSON, "Okogie", OKOGIE),
        (OKOGIE, "Okogie", OKOGIE),
        # The second file can lack the block on a heave that the box score counts.
        (OKOGIE, None, OKOGIE),
        # No player has this name, so nothing says whose the block is.
        (OKOGIE, "Nobody", OKOGIE),
    ],
)
def test_a_block_on_a_heave_is_given_to_the_player_the_second_file_names(
    live: int | None, second: str | None, blocked_by: int
) -> None:
    in_live, in_second = blocked_heave(live, second)

    log, found = fixed(SPURS_ROCKETS, live=in_live, second=in_second)

    assert action(found.log, 517).block_player_id == blocked_by
    assert found.fixes == (() if live == blocked_by else (Fix(517, "block", live, blocked_by),))
    if live is not None:
        assert action(found.log, 5170).player_id == blocked_by
    blocks = {player: log.tally().players[player]["blk"] for player in (OKOGIE, THOMPSON)}
    if live != blocked_by:
        blocks[OKOGIE] += 1
        if live is not None:
            blocks[live] -= 1
    assert {player: found.log.tally().players[player]["blk"] for player in blocks} == blocks


def test_a_shot_the_league_ruled_a_heave_is_no_ones_shot() -> None:
    def a_heave(actions: list[dict[str, Any]]) -> None:
        row(actions, 7).update({"actionType": "Heave", "subType": "Team Field Goal Attempt", "personId": 0})

    log, found = fixed(SPURS_ROCKETS, second=a_heave)

    assert found.fixes == (Fix(7, "heave", "shot", "heave"),)
    heave = action(found.log, 7)
    assert (heave.action_type, heave.is_made, heave.x_ft, heave.y_ft, heave.area) == (
        "heave",
        None,
        None,
        None,
        None,
    )
    assert found.log.tally().players[CASTLE]["fga"] == log.tally().players[CASTLE]["fga"] - 1


def test_a_steal_taken_away_takes_the_feeds_own_row_with_it() -> None:
    def no_steal(actions: list[dict[str, Any]]) -> None:
        actions[:] = [one for one in actions if one["actionNumber"] != 54 or one["actionType"]]

    log, found = fixed(SPURS_ROCKETS, second=no_steal)

    assert found.fixes == (Fix(54, "steal", BARNES, None),)
    assert sorted(set(numbers(log)) - set(numbers(found.log))) == [55]
    assert action(found.log, 54).steal_player_id is None
    assert found.log.tally().players[BARNES]["stl"] == log.tally().players[BARNES]["stl"] - 1


def test_a_made_shot_ruled_a_miss_has_no_assist() -> None:
    def missed(actions: list[dict[str, Any]]) -> None:
        row(actions, 12).update({"actionType": "Missed Shot", "shotResult": "Missed", "description": "MISS"})

    log, found = fixed(SPURS_ROCKETS, second=missed)

    assert found.fixes == (Fix(12, "made", True, False), Fix(12, "assist", SENGUN, None))
    assert (action(found.log, 12).is_made, action(found.log, 12).assist_player_id) == (False, None)
    before, after = log.tally().players[SENGUN], found.log.tally().players[SENGUN]
    assert after["ast"] == before["ast"] - 1


def one_apart(actions: list[dict[str, Any]]) -> None:
    """Number the actions as the live feed does from 2026-27 on, each right after the one before."""
    for place, one in enumerate(sorted(actions, key=lambda one: one["orderNumber"])):
        one["orderNumber"] = 10_000 + place


def test_actions_put_in_keep_their_place_where_the_order_numbers_leave_no_room() -> None:
    def lacking(actions: list[dict[str, Any]]) -> None:
        without(7, 8, 45)(actions)
        one_apart(actions)

    log, found = fixed(SPURS_ROCKETS, live=lacking)
    whole, _ = fixed(SPURS_ROCKETS)

    assert numbers(found.log) == numbers(whole)
    orders = [event.order_number for event in found.log.events]
    assert orders == sorted(set(orders))
    # Nothing before the first one moves, and what follows moves by as many as were put in before it.
    assert action(found.log, 4).order_number == action(log, 4).order_number
    assert action(found.log, 9).order_number == action(log, 9).order_number + 2
    assert action(found.log, 47).order_number == action(log, 47).order_number + 3


def test_order_numbers_with_room_between_them_stay_as_they_are() -> None:
    log, found = fixed(SPURS_ROCKETS, live=without(7, 8))

    assert action(found.log, 7).order_number == action(log, 4).order_number + 1
    assert action(found.log, 8).order_number == action(log, 4).order_number + 2
    assert {event.order_number for event in log.events} < {event.order_number for event in found.log.events}


def test_a_rebound_moved_to_the_other_team_has_its_kind_from_the_second_file_when_the_miss_is_gone() -> None:
    # The live feed never had Castle's miss, which the second file has before the rebound.
    def to_the_spurs(actions: list[dict[str, Any]]) -> None:
        row(actions, 8).update({"personId": CASTLE, "teamId": SPURS, "description": "Castle REBOUND"})

    _, found = fixed(SPURS_ROCKETS, live=without(7), second=to_the_spurs)

    assert found.fixes[:3] == (
        Fix(8, "player", SENGUN, CASTLE),
        Fix(8, "team", ROCKETS, SPURS),
        Fix(8, "rebound_kind", "defensive", "offensive"),
    )
    assert action(found.log, 8).sub_type == "offensive"


def renumber(changes: dict[int, int], clock: str | None = None) -> Change:
    """The second file with some of its actions under other numbers, as when the NBA writes them again."""

    def change(actions: list[dict[str, Any]]) -> None:
        for one in actions:
            if one["actionNumber"] in changes:
                one["actionNumber"] = changes[one["actionNumber"]]
                one["clock"] = clock or one["clock"]

    return change


def test_an_action_the_second_file_has_under_another_number_is_the_same_action() -> None:
    log = read_events(game_file(SPURS_ROCKETS, PLAY_BY_PLAY, LIVE))

    def read(change: Change) -> Fixed:
        stats = read_stats_events(_actions(game_file(SPURS_ROCKETS, SECOND_PLAY_BY_PLAY), change))
        return event_fixes.apply_fixes(log, event_fixes.renumbered(stats, log), ROCKETS, SPURS)

    # A foul and its free throws, at their own moment and a second and a half off.
    again = {26: 9026, 28: 9028}
    assert read(renumber(again)) == Fixed(log, ())
    assert read(renumber(again, clock="PT09M40.50S")) == Fixed(log, ())

    # At another moment of the period it is another free throw: one is taken out and one put in.
    other = read(renumber(again, clock="PT09M30.00S"))
    assert [(fix.action_number, fix.kind) for fix in other.fixes] == [(28, "dropped"), (9028, "added")]


def test_a_shot_and_a_rebound_the_live_feed_lacks_are_put_in_in_order() -> None:
    log, found = fixed(SPURS_ROCKETS, live=without(7, 8))
    whole, _ = fixed(SPURS_ROCKETS)

    assert found.fixes == (
        Fix(7, "added", None, "MISS Castle 25' 3PT Step Back Jump Shot"),
        Fix(8, "added", None, "Sengun REBOUND (Off:0 Def:1)"),
    )
    assert numbers(found.log) == numbers(whole)
    shot, rebound = action(found.log, 7), action(found.log, 8)
    assert (shot.sub_type, shot.player_id, shot.is_made, shot.shot_value) == ("jump_shot", CASTLE, False, 3)
    assert (shot.x_ft, shot.y_ft, shot.shot_distance_ft) == (-10.7, 22.4, 25.0)
    assert (rebound.sub_type, rebound.player_id, rebound.team_id) == ("defensive", SENGUN, ROCKETS)
    assert count_differences(log, box_of(SPURS_ROCKETS)) != {}
    assert count_differences(found.log, box_of(SPURS_ROCKETS)) == {}


def test_a_foul_is_moved_to_another_player_and_never_put_in_or_taken_out() -> None:
    def to_castle(actions: list[dict[str, Any]]) -> None:
        row(actions, 26)["personId"] = CASTLE

    log, moved = fixed(SPURS_ROCKETS, second=to_castle)
    _, lacking = fixed(SPURS_ROCKETS, second=without(26))
    _, extra = fixed(SPURS_ROCKETS, live=without(26))

    assert moved.fixes == (Fix(26, "player", action(log, 26).player_id, CASTLE),)
    assert action(moved.log, 26).foul_drawn_player_id == OKOGIE
    assert (lacking.fixes, extra.fixes) == ((), ())


def test_a_shot_is_never_moved_to_the_team() -> None:
    def to_the_team(actions: list[dict[str, Any]]) -> None:
        row(actions, 7).update({"personId": SPURS, "teamId": 0})

    _, found = fixed(SPURS_ROCKETS, second=to_the_team)

    assert found.fixes == ()


def test_a_rebound_moved_to_the_team_is_the_teams() -> None:
    def to_the_team(actions: list[dict[str, Any]]) -> None:
        row(actions, 8).update({"personId": ROCKETS, "teamId": 0, "description": "Rockets Rebound"})

    log, found = fixed(SPURS_ROCKETS, second=to_the_team)

    assert found.fixes == (Fix(8, "player", SENGUN, None),)
    rebound = action(found.log, 8)
    assert (rebound.player_id, rebound.team_id, rebound.sub_type) == (None, ROCKETS, "defensive")
    assert found.log.tally().team_rebounds[ROCKETS] == log.tally().team_rebounds[ROCKETS] + 1


def test_a_teams_own_rebound_moved_to_the_other_team_changes_kind_with_it() -> None:
    # The Spurs' team rebound of a Rockets miss, which the second file gives to the Rockets.
    def to_the_rockets(actions: list[dict[str, Any]]) -> None:
        row(actions, 45).update({"personId": ROCKETS, "description": "ROCKETS Rebound"})

    log, found = fixed(SPURS_ROCKETS, second=to_the_rockets)

    assert found.fixes == (
        Fix(45, "team", SPURS, ROCKETS),
        Fix(45, "rebound_kind", "defensive", "offensive"),
    )
    rebound = action(found.log, 45)
    assert (rebound.player_id, rebound.team_id, rebound.sub_type) == (None, ROCKETS, "offensive")
    assert rebound.description == "ROCKETS Rebound"
    assert found.log.tally().team_rebounds[SPURS] == log.tally().team_rebounds[SPURS] - 1


@pytest.mark.parametrize(
    ("second_file", "number", "word"),
    [
        ("Free Throw 1 of 1", "1_of_1", None),
        ("Free Throw Flagrant 1 of 2", "1_of_2", "flagrant"),
        ("Free Throw Clear Path 2 of 2", "2_of_2", "clear-path"),
        ("Free Throw Technical", "1_of_1", "technical"),
    ],
)
def test_a_free_throw_put_in_is_named_as_the_live_feed_names_it(
    second_file: str, number: str, word: str | None
) -> None:
    def rename(actions: list[dict[str, Any]]) -> None:
        row(actions, 28)["subType"] = second_file

    _, found = fixed(SPURS_ROCKETS, live=without(28), second=rename)

    shot = action(found.log, 28)
    assert (shot.action_type, shot.sub_type, shot.is_made) == ("free_throw", number, False)
    # The possession builder reads the kind of foul from this word.
    assert shot.extra.get("descriptor") == word
