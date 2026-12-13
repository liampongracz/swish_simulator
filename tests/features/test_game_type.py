"""Game type (G7), season phase (G6), rotation depth (B11) and coach tenure (E9): step 2.1e's features.

Each is checked by hand on made-up games: a postseason with a series under way, a conference where
ten teams are out of one's reach, and a team's minutes a game at a time.
"""

from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from swish.common import Paths
from swish.db import transaction, visit
from swish.features import Context, read_registry
from swish.features.builder import build_context
from tests.features.helpers import (
    BULLS,
    CELTICS,
    HEAT,
    KNICKS,
    LAKERS,
    NUGGETS,
    ROCKETS,
    add_game,
    add_player_game,
    database,
    eastern,
)
from tests.features.test_rotations import only

# Eight more teams of the West, beside the Lakers, Denver and Houston.
WEST = (1610612740, 1610612742, 1610612744, 1610612746, 1610612750, 1610612756, 1610612757, 1610612758)
EAST = (KNICKS, CELTICS, BULLS, HEAT)
PLAYOFFS = "playoffs"


def build(paths: Paths, game_id: str, cutoff: datetime, feature: str, **change: object) -> Context:
    with visit(paths) as db:
        return build_context(
            db, paths, read_registry(only(feature, **change)), game_id, cutoff, stage=2, cached=False
        )


def numbers(context: Context, feature: str) -> dict[tuple[str, int | None], float | None]:
    return {(value.name, value.team_id): value.number for value in context.of(feature)}


@pytest.fixture
def paths(home: Path) -> Paths:
    return database(home)


def test_a_playoff_game_has_its_series_so_far_and_each_teams_postseason_games(paths: Paths) -> None:
    add_game(paths, "0022500001", date(2026, 4, 10), NUGGETS, LAKERS)
    # The Lakers won a play-in game against Houston, then split the first two of the series with
    # Denver. A play-in game is no game of the series.
    add_game(paths, "0052500001", date(2026, 4, 15), ROCKETS, LAKERS, score=(100, 110), season_type="play_in")
    add_game(
        paths, "0042500101", date(2026, 4, 19), LAKERS, NUGGETS, score=(112, 104), season_type="playoffs"
    )
    add_game(paths, "0042500102", date(2026, 4, 21), LAKERS, NUGGETS, score=(99, 108), season_type="playoffs")
    add_game(
        paths, "0042500103", date(2026, 4, 24), NUGGETS, LAKERS, status="scheduled", season_type="playoffs"
    )
    found = numbers(build(paths, "0042500103", eastern(date(2026, 4, 24), 17), "G7"), "G7")
    assert found == {
        ("playoffs", None): 1.0,
        ("play_in", None): 0.0,
        ("cup", None): 0.0,
        ("postseason_games", LAKERS): 3.0,
        ("postseason_games", NUGGETS): 2.0,
        ("series_wins", LAKERS): 1.0,
        ("series_losses", LAKERS): 1.0,
        ("series_wins", NUGGETS): 1.0,
        ("series_losses", NUGGETS): 1.0,
    }
    # A regular season game has no series, and nobody has played a postseason game yet.
    regular = numbers(build(paths, "0022500001", eastern(date(2026, 4, 10), 17), "G7"), "G7")
    assert regular[("playoffs", None)] == 0.0
    assert regular[("postseason_games", LAKERS)] == 0.0
    assert ("series_wins", LAKERS) not in regular


def test_a_team_ten_of_its_conference_have_passed_for_good_is_out_and_settled(paths: Paths) -> None:
    opened = date(2026, 1, 1)
    # Ten teams of the West each win both their games in the East. The Lakers lose theirs, and have
    # only tonight's left, at Denver.
    for place, team in enumerate((NUGGETS, ROCKETS, *WEST)):
        for game in range(2):
            day = opened + timedelta(days=game)
            add_game(
                paths, f"00225{place:02d}{game:03d}", day, team, EAST[(place + game) % 4], score=(110, 100)
            )
    add_game(paths, "0022599001", opened, LAKERS, KNICKS, score=(100, 110))
    tonight = date(2026, 1, 20)
    add_game(paths, "0022599002", tonight, LAKERS, NUGGETS, status="scheduled")
    found = numbers(build(paths, "0022599002", eastern(tonight, 17), "G6"), "G6")
    # The Lakers can reach one win, and ten teams have two: out, eleventh for good, and two wins
    # behind the tenth with one game left.
    assert found[("out", LAKERS)] == 1.0
    assert found[("settled", LAKERS)] == 1.0
    assert found[("behind", LAKERS)] == pytest.approx(2.0)
    assert found[("games_left", LAKERS)] == 1.0
    assert found[("days_in", LAKERS)] == 19.0
    # Denver can reach three and nobody can pass it: in, and level with nine others it can't
    # fall behind, so settled, tiebreaks ignored.
    assert found[("out", NUGGETS)] == 0.0
    assert found[("behind", NUGGETS)] == 0.0
    assert found[("ease_power", None)] == 0.85 and found[("ease_behind", None)] == 0.3


def test_early_in_a_season_nobody_is_out_or_settled(paths: Paths) -> None:
    add_game(paths, "0022500001", date(2026, 1, 1), LAKERS, NUGGETS, score=(100, 110))
    add_game(paths, "0022500002", date(2026, 1, 3), NUGGETS, LAKERS, status="scheduled")
    add_game(paths, "0022500003", date(2026, 1, 5), LAKERS, NUGGETS, status="scheduled")
    found = numbers(build(paths, "0022500002", eastern(date(2026, 1, 3), 17), "G6"), "G6")
    for team in (LAKERS, NUGGETS):
        assert found[("out", team)] == 0.0 and found[("settled", team)] == 0.0
        assert found[("games_left", team)] == 2.0
        assert found[("behind", team)] == 0.0


def test_a_teams_depth_is_its_top_eights_share_kept_apart_in_the_postseason(paths: Paths) -> None:
    # Two regular season games of the Lakers: ten players, the top eight with 4 of every 5 minutes
    # in the older and all of them in the newer, then a playoff game with nine players.
    older, newer, playoff = "0022500001", "0022500002", "0042500101"
    add_game(paths, older, date(2026, 4, 1), NUGGETS, LAKERS)
    add_game(paths, newer, date(2026, 4, 3), NUGGETS, LAKERS)
    add_game(paths, playoff, date(2026, 4, 19), NUGGETS, LAKERS, season_type=PLAYOFFS)
    add_game(
        paths, "0042500102", date(2026, 4, 21), NUGGETS, LAKERS, status="scheduled", season_type="playoffs"
    )
    for player in range(1, 11):
        add_player_game(paths, older, player, LAKERS, seconds=1600)
        add_player_game(paths, newer, player, LAKERS, seconds=1800 if player <= 8 else 0)
    for player in range(1, 10):
        add_player_game(paths, playoff, player, LAKERS, seconds=2000 if player <= 8 else 400)
    with visit(paths) as db, transaction(db):
        db.execute("DELETE FROM core.player_games WHERE seconds = 0")
    found = {
        (value.name, value.team_id): (value.number, value.sample)
        for value in build(paths, "0042500102", eastern(date(2026, 4, 21), 17), "B11").of("B11")
    }
    # The older counts half as much as the newer with a half-life of one game.
    assert found[("tight_power", None)] == (1.4, None)
    assert found[("tight_half_life", None)] == (5.0, None)
    shares = build(paths, "0042500102", eastern(date(2026, 4, 21), 17), "B11", half_life_games=1)
    halved = {(value.name, value.team_id): value.number for value in shares.of("B11")}
    assert halved[("top_eight_share", LAKERS)] == pytest.approx((1.0 * 1.0 + 0.5 * 0.8) / 1.5)
    assert halved[("postseason_top_eight_share", LAKERS)] == pytest.approx(16000 / 16400)
    assert found[("top_eight_share", LAKERS)][1] == 2
    # Denver has no minutes on file, so its depth is missing.
    assert found[("top_eight_share", NUGGETS)] == (None, None)


def test_a_teams_coach_and_its_games_under_him(paths: Paths) -> None:
    # The Lakers are coached by whoever the hand-kept list has: count their games since his spell
    # began, and see that a team's games of the preseason don't count.
    add_game(paths, "0012500001", date(2026, 1, 2), NUGGETS, LAKERS, season_type="preseason")
    add_game(paths, "0022500001", date(2026, 1, 3), NUGGETS, LAKERS)
    add_game(paths, "0022500002", date(2026, 1, 5), LAKERS, NUGGETS)
    add_game(paths, "0022500003", date(2026, 1, 7), NUGGETS, LAKERS, status="scheduled")
    context = build(paths, "0022500003", eastern(date(2026, 1, 7), 17), "E9", status="kept")
    found = {(value.name, value.team_id): value for value in context.of("E9")}
    with visit(paths) as db:
        [(coach, since)] = db.execute(
            "SELECT coach, from_date FROM ref.coach_spells WHERE team_id = ? AND from_date <= ? "
            "AND (to_date IS NULL OR to_date >= ?)",
            [LAKERS, date(2026, 1, 7), date(2026, 1, 7)],
        ).fetchall()
    assert found["coach", LAKERS].text == coach
    assert found["since", LAKERS].text == since.isoformat()
    assert found["games", LAKERS].number == 2.0
    assert found["previous_coach", None].number == 0.2
