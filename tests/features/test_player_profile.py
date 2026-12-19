"""The player profile: position scores (P3), from box score counts planted by hand."""

import math
from datetime import date, datetime
from pathlib import Path

import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.leaks import check
from swish.features.player_profile import NO_POSITION, Position, overlap
from tests.features.helpers import (
    CELTICS,
    LAKERS,
    NUGGETS,
    add_game,
    add_player_game,
    add_roster_spell,
    batch,
    database,
    eastern,
    finish_game,
    repo_registry,
    writing,
)

PLAYERS = (11, 12, 13, 14, 15)
# Tuesday 20 January 2026: the Lakers at Denver. The scores are as of Monday the 19th.
GAME, GAME_DAY = "0022500615", date(2026, 1, 20)
AFTERNOON = eastern(GAME_DAY, 17)
EARLIER = "0022500540"


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
        for player in (*PLAYERS, 16):
            add_roster_spell(paths, player, LAKERS, eastern(date(2025, 10, 1), 12))
    return paths


def played(
    paths: Paths,
    game_id: str,
    player_id: int,
    *,
    minutes: int = 36,
    shots: int = 10,
    threes: int = 4,
    assists: int = 4,
    rebounds: int = 6,
    blocks: int = 1,
    team_id: int = LAKERS,
) -> None:
    """One player's line in a game, with the counts his position is read from."""
    add_player_game(paths, game_id, player_id, team_id, seconds=minutes * 60)
    with writing(paths) as db:
        db.execute(
            "UPDATE core.player_games SET fga = ?, fg3a = ?, ast = ?, oreb = 0, dreb = ?, blk = ? "
            "WHERE game_id = ? AND player_id = ?",
            [shots, threes, assists, rebounds, blocks, game_id, player_id],
        )


def five_by_rebounds(paths: Paths) -> None:
    """One game in which five Lakers play the same minutes and differ only in their rebounds: 2, 4,
    6, 8 and 10."""
    with batch(paths):
        add_game(paths, EARLIER, date(2026, 1, 8), LAKERS, CELTICS)
        for place, player in enumerate(PLAYERS):
            played(paths, EARLIER, player, rebounds=2 + 2 * place)


def build(paths: Paths, cutoff: datetime = AFTERNOON) -> Context:
    with visit(paths) as db:
        return build_context(db, paths, read_registry(repo_registry()), GAME, cutoff, cached=False)


def scores(context: Context, player_id: int) -> tuple[float | None, ...]:
    return tuple(
        context.number("P3", name, team_id=LAKERS, player_id=player_id) for name in ("guard", "wing", "big")
    )


def test_a_guard_is_in_the_smallest_two_fifths_of_the_leagues_minutes_and_a_big_in_the_largest_fifth(
    paths: Paths,
) -> None:
    five_by_rebounds(paths)
    context = build(paths)
    # Two fifths of the minutes are played at or below the second player's size, and four fifths at
    # or below the fourth's. A player on a line is half one position and half the next, less the
    # little he is of the third.
    assert scores(context, 12)[0] == 0.5 and scores(context, 14)[2] == 0.5
    # The change from one position to the next is a quarter as wide as the wings' range, and the
    # third player is in the middle of it: two widths from each line.
    far = round(1 / (1 + math.exp(2)), 6)
    assert scores(context, 13) == pytest.approx((far, 1 - 2 * far, far), abs=1e-6)
    # The smallest is two widths past the guards' line, and six from the bigs'.
    assert scores(context, 11)[0] == round(1 / (1 + math.exp(-2)), 6)
    assert scores(context, 11)[2] == round(1 / (1 + math.exp(6)), 6)
    for player in PLAYERS:
        assert math.fsum(score or 0.0 for score in scores(context, player)) == pytest.approx(1.0, abs=1e-6)
    # The sample is the minutes the scores were counted over.
    [value] = [one for one in context.of("P3") if one.name == "guard" and one.player_id == 11]
    assert value.sample == 36.0


def test_rebounds_and_blocks_count_toward_a_players_size_and_assists_and_threes_against_it(
    paths: Paths,
) -> None:
    add_game(paths, EARLIER, date(2026, 1, 8), LAKERS, CELTICS)
    played(paths, EARLIER, 11, assists=12, threes=8, rebounds=2, blocks=0)
    played(paths, EARLIER, 12, assists=11, threes=7, rebounds=3, blocks=0)
    played(paths, EARLIER, 13)
    played(paths, EARLIER, 14, rebounds=8)
    played(paths, EARLIER, 15, assists=1, threes=0, rebounds=14, blocks=4)
    context = build(paths)
    guard, wing, big = (scores(context, player) for player in (11, 13, 15))
    assert guard[0] > 0.5 and wing[1] > 0.5 and big[2] > 0.5  # type: ignore[operator]
    # The playmaker is hardly a big at all, and the rebounder hardly a guard.
    assert guard[2] < 0.01 and big[0] < 0.01  # type: ignore[operator]


def test_two_players_overlap_by_the_scores_they_share() -> None:
    assert overlap(Position(0.6, 0.4, 0.0, 100), Position(0.2, 0.5, 0.3, 100)) == pytest.approx(0.6)
    assert overlap(NO_POSITION, NO_POSITION) == 1.0
    assert overlap(Position(1.0, 0.0, 0.0, 1), Position(0.0, 0.0, 1.0, 1)) == 0.0


def test_a_player_who_hasnt_played_has_each_score_and_each_is_missing(paths: Paths) -> None:
    five_by_rebounds(paths)
    context = build(paths)
    assert scores(context, 16) == (None, None, None)
    assert {value.name for value in context.of("P3") if value.player_id == 16} == {"guard", "wing", "big"}
    # With nothing to tell the league's players apart, each is counted as the league's minutes are.
    with visit(paths) as db:
        db.execute("UPDATE core.player_games SET dreb = 6")
    assert scores(build(paths), 11) == NO_POSITION.scores


def test_last_seasons_games_count_for_half_and_a_game_of_monday_waits_a_week(paths: Paths) -> None:
    five_by_rebounds(paths)
    add_game(paths, "0022400900", date(2025, 3, 28), LAKERS, CELTICS, season=2024)
    played(paths, "0022400900", 11, minutes=20, rebounds=1)
    before = build(paths)
    [value] = [one for one in before.of("P3") if one.name == "guard" and one.player_id == 11]
    assert value.sample == 46.0
    add_game(paths, "0022500600", date(2026, 1, 19), LAKERS, CELTICS)
    played(paths, "0022500600", 11, rebounds=20, blocks=9)
    assert scores(build(paths), 11) == scores(before, 11)
    # A preseason game is no part of it.
    add_game(paths, "0012500010", date(2025, 10, 10), LAKERS, CELTICS, season_type="preseason")
    played(paths, "0012500010", 11, rebounds=20, blocks=9)
    assert scores(build(paths), 11) == scores(before, 11)


def test_position_scores_read_nothing_from_after_the_cutoff(paths: Paths) -> None:
    five_by_rebounds(paths)
    # Tonight's game is played, and one after it. In each the smallest of the five rebounds like the
    # largest, which would move every player's scores.
    finish_game(paths, GAME)
    played(paths, GAME, 11, rebounds=20)
    add_game(paths, "0022500630", date(2026, 1, 22), LAKERS, CELTICS)
    played(paths, "0022500630", 11, rebounds=20)
    found = check(paths, read_registry(repo_registry()), AFTERNOON)
    assert found.leaks == ()
    # Both games' results were there to forget, and both lines.
    assert found.forgot("core.games") == 2 and found.forgot("core.player_games") == 2
