"""The game state (H1 and H2): how a team's scoring moves with the margin and the time left, beyond
what its ten players give.

The regression is held to planted numbers on made-up rows. Then whole games are planted as player
impact's tests plant them, every five against every five, with each stint's points moved by a slope
on the margin of the team with the ball. The margins are laid out so that every player is on the
floor for as many leads as deficits in each band, so the impacts are found as planted and only the
slopes are left over.
"""

from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.game_state import (
    BANDS,
    GARBAGE_LEAST,
    MARGIN_CAP,
    Observed,
    band_of,
    both_emptied,
    conversion_of,
    fit_state,
    garbage_of,
    per_point_name,
)
from swish.features.team_strength import Impact
from tests.features.helpers import LAKERS, NUGGETS, add_game, add_player_game, add_stint, batch, database
from tests.features.test_player_impact import (
    AFTERNOON,
    ALONE,
    DEFENSE,
    EDGE,
    FIRST,
    GAME,
    LEAGUE,
    OFFENSE,
    PLAYERS,
    SECOND,
    SECONDS,
    fives,
    settings,
)

NEAR = 1e-4
# Points for each 100 possessions for each point of margin, by band: leads shrink, and fastest late.
SLOPES = (-0.1, -0.2, -0.3, -0.5)
# Where a stint of each band starts, in seconds from the tip.
STARTS = (100.0, 1500.0, 2200.0, 2700.0)
MARGIN = 10


def observed(margins: list[int], seconds: list[float], beyond: list[float], home: list[float]) -> Observed:
    count = len(margins)
    return Observed(
        np.array(beyond), np.ones(count), np.array(margins), np.array(seconds), np.array(home, dtype=float)
    )


def test_the_bands_of_the_clock() -> None:
    times = np.array([0.0, 1439.0, 1440.0, 2159.0, 2160.0, 2639.0, 2640.0, 2880.0, 3100.0])
    assert band_of(times).tolist() == [0, 0, 1, 1, 2, 2, 3, 3, 3]
    assert [name for name, _ in BANDS] == [
        "first_half",
        "third_quarter",
        "fourth_quarter",
        "last_four_minutes",
    ]


def test_the_regression_finds_what_is_planted() -> None:
    rows: list[tuple[int, float, float, float]] = []
    for band, start in enumerate(STARTS):
        for margin in (-15, -5, 0, 6, 12, 30):
            for home in (0.5, -0.5, 0.0):
                capped = max(-MARGIN_CAP, min(MARGIN_CAP, margin))
                rows.append((margin, start, 3.0 + EDGE * home + SLOPES[band] * capped, home))
    constant, edge, slopes, behind = fit_state(
        observed([r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows], [r[3] for r in rows])
    )
    assert constant == pytest.approx(3.0, abs=NEAR)
    assert edge == pytest.approx(EDGE, abs=NEAR)
    assert slopes == pytest.approx(SLOPES, abs=NEAR)
    assert behind == (18.0, 18.0, 18.0, 18.0)


def test_a_band_with_too_little_behind_has_no_slope() -> None:
    rows = [(margin, 100.0, 2.0 - 0.2 * margin) for margin in (-10, -5, 5, 10)]
    rows.append((8, 2700.0, 0.0))
    found = fit_state(
        Observed(
            np.array([r[2] for r in rows]),
            np.array([1.0, 1.0, 1.0, 1.0, 0.5]),
            np.array([r[0] for r in rows]),
            np.array([r[1] for r in rows]),
            np.zeros(len(rows)),
        )
    )
    assert found[2][0] == pytest.approx(-0.2, abs=NEAR)
    assert found[2][1:] == (None, None, None)
    assert found[3] == (4.0, 0.0, 0.0, 0.5)


def test_the_conversion_from_log_odds_to_points() -> None:
    # 50 twos, 27 made, and 38 threes, 14 made, over 100 possessions.
    expected = (2 * 50 * 0.54 * 0.46 + 3 * 38 * (14 / 38) * (24 / 38)) / 100
    assert conversion_of(88, 38, 41, 14, 100) == pytest.approx(expected, abs=1e-6)
    assert conversion_of(0, 0, 0, 0, 100) is None
    assert conversion_of(88, 38, 41, 14, 0) is None


# Garbage time, on made-up stints in EVERY_STINT's form.

HOME_STARTERS, HOME_BENCH = [1, 2, 3, 4, 5], [6, 7, 8, 9, 10]
AWAY_STARTERS, AWAY_BENCH = [11, 12, 13, 14, 15], [16, 17, 18, 19, 20]


def stint(
    game_id: str,
    start: float,
    end: float,
    margin: int,
    home_five: list[int],
    away_five: list[int],
    points: tuple[int, int] = (110, 110),
) -> tuple[object, ...]:
    """One stint of EVERY_STINT, with 100 possessions a side, the home team 10 and the visitor 20."""
    return (
        game_id, False, start, margin, home_five, away_five, 100, points[0], 100, points[1], end, 10, 20,
    )  # fmt: skip


def blowout(
    game_id: str, away_empties: bool = True, points: tuple[int, int] = (110, 110)
) -> list[tuple[object, ...]]:
    """A game the home team leads by 20 and more from 25 minutes in: it takes its regulars off
    from 2,000 seconds, and the visitor from 2,400 where it empties its bench at all."""
    away_late = AWAY_BENCH if away_empties else AWAY_STARTERS
    return [
        stint(game_id, 0.0, 1500.0, 0, HOME_STARTERS, AWAY_STARTERS),
        stint(game_id, 1500.0, 2000.0, 20, HOME_STARTERS, AWAY_STARTERS),
        stint(game_id, 2000.0, 2400.0, 22, HOME_BENCH, AWAY_STARTERS),
        stint(game_id, 2400.0, 2880.0, 25, HOME_BENCH, away_late, points),
    ]


def test_garbage_time_starts_where_the_second_bench_is_emptied() -> None:
    # The home team's last regular is on the floor at step 66 (1,980 to 2,010 seconds, its middle
    # 1,995), the visitor's at step 79: garbage time is from the middle of step 80.
    found = both_emptied(blowout("first") + blowout("second", away_empties=False))
    assert found == {"first": 80 * 30 + 15}


def test_garbage_time_is_what_is_left_over_beyond_the_players_and_the_margin() -> None:
    nobody = Impact({}, {}, {}, (0.0, 0.0), 1)
    rows = [one for at in range(12) for one in blowout(f"game{at}", points=(100, 90))]
    slopes = (None, None, -0.2, -0.5)
    garbage = garbage_of(nobody, rows, 105.0, 3.0, slopes)
    assert garbage is not None
    # The home team leads by 25 in the last stint, held to 20, in the last band: it is expected to
    # score 105 + 1.5 - 10 for each 100 possessions, and the visitor 105 - 1.5 + 10.
    expected = ((100 - 96.5) + (90 - 113.5)) / 2
    assert garbage.points == pytest.approx(expected, abs=NEAR)
    assert garbage.behind == pytest.approx(12 * 2.0)
    # 480 seconds for 200 possessions in garbage time, against 2,880 for 800.
    assert garbage.pace == pytest.approx((480 / 200) / (2880 / 800), abs=NEAR)
    # Too little behind it gives nothing.
    few = int(GARBAGE_LEAST // 2) - 1
    assert garbage_of(nobody, rows[: 4 * few], 105.0, 3.0, slopes) is None


# The whole feature, on planted games.


def played(paths: Paths, game_id: str, day: date, home: int, away: int, bands: tuple[int, int, int]) -> None:
    """A game of 36 stints, every five of each team against every five of the other, as player
    impact's tests plant them, with each stint started at a margin of 10 either way and in one of
    three bands of the clock. Home five i against away five j leads when i + j is even, and is in
    the band of (i // 2 + j // 2) % 3, so for each five and each band there are as many leads as
    deficits."""
    with batch(paths):
        add_game(paths, game_id, day, away, home, score=(3960, 3960), possessions=(3600, 3600))
        seq = 0
        for i, home_five in enumerate(fives(home)):
            for j, away_five in enumerate(fives(away)):
                seq += 1
                margin = MARGIN if (i + j) % 2 == 0 else -MARGIN
                band = bands[(i // 2 + j // 2) % 3]
                moved = round(SLOPES[band] * margin)
                home_points = LEAGUE + sum(OFFENSE[p] for p in home_five) + sum(DEFENSE[p] for p in away_five)
                away_points = LEAGUE + sum(OFFENSE[p] for p in away_five) + sum(DEFENSE[p] for p in home_five)
                add_stint(
                    paths, game_id, seq, home_five, away_five, (100, home_points + EDGE // 2 + moved),
                    (100, away_points - EDGE // 2 - moved), start_seconds=STARTS[band], start_margin=margin,
                )  # fmt: skip
        for team_id in (home, away):
            for player_id in PLAYERS[team_id]:
                add_player_game(paths, game_id, player_id, team_id, SECONDS[player_id])


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, date(2026, 1, 20), LAKERS, NUGGETS, status="scheduled")
        played(paths, FIRST, date(2026, 1, 5), LAKERS, NUGGETS, (0, 1, 2))
        played(paths, SECOND, date(2026, 1, 7), NUGGETS, LAKERS, (1, 2, 3))
    return paths


def build(paths: Paths, **change: object) -> Context:
    with visit(paths) as db:
        registry = read_registry(settings(H1=ALONE | change))
        return build_context(db, paths, registry, GAME, AFTERNOON, stage=2, cached=False)


def test_the_slopes_are_found_beyond_the_players(paths: Paths) -> None:
    context = build(paths)
    for (band, _), slope in zip(BANDS, SLOPES, strict=True):
        assert context.number("H1", per_point_name(band)) == pytest.approx(slope, abs=NEAR)
    assert context.number("H1", "beyond_the_players") == pytest.approx(LEAGUE, abs=NEAR)
    assert context.number("H1", "home_edge") == pytest.approx(EDGE, abs=NEAR)
    assert context.number("H1", "margin_cap") == MARGIN_CAP
    assert context.number("H1", "weight") == 1.0
    # The first half and the last four minutes are in one game each, the rest in both: 12 stints
    # of 100 possessions each way in a game.
    samples = {value.name: value.sample for value in context.of("H1") if value.name.startswith("per_point")}
    assert samples == {
        per_point_name("first_half"): 24.0,
        per_point_name("third_quarter"): 48.0,
        per_point_name("fourth_quarter"): 48.0,
        per_point_name("last_four_minutes"): 24.0,
    }
    # No box score counts yet, so nothing to turn a slope into log odds with.
    assert context.number("H1", "points_per_log_odds") is None


def test_the_conversion_comes_from_the_box_scores(paths: Paths) -> None:
    with visit(paths) as db:
        db.execute(
            "UPDATE core.team_games SET fga = 88, fg3a = 38, fgm = 41, fg3m = 14 WHERE points IS NOT NULL"
        )
    context = build(paths)
    # Four lines of 3,600 possessions each.
    assert context.number("H1", "points_per_log_odds") == pytest.approx(
        conversion_of(4 * 88, 4 * 38, 4 * 41, 4 * 14, 4 * 3600), abs=1e-6
    )


def test_garbage_time_is_left_out(paths: Paths) -> None:
    before = build(paths)
    lakers, nuggets = fives(LAKERS)[0], fives(NUGGETS)[0]
    add_stint(
        paths, FIRST, 40, lakers, nuggets, (100, 300), (100, 110), start_seconds=2600.0, start_margin=-25
    )
    after = build(paths)
    assert [value.number for value in after.of("H1")] == [value.number for value in before.of("H1")]
