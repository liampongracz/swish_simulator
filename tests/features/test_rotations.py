"""Substitution pairs (B13) and the rotations they are counted from, on made-up games."""

from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path

import pytest

from swish.common import FeaturesSettings, Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.rotations import STEPS, Rotation, Rotations, on_the_grid, pairs_of, spells_of
from tests.features.helpers import (
    CELTICS,
    LAKERS,
    NUGGETS,
    add_game,
    add_player_game,
    database,
    eastern,
    repo_registry,
)

# Tuesday 20 January 2026: the Lakers at Denver.
GAME, GAME_DAY = "0022500615", date(2026, 1, 20)
AFTERNOON = eastern(GAME_DAY, 17)
STARTERS, SIXTH, SEVENTH, DEEP = (11, 12, 13, 14, 15), 16, 17, 18
DENVER = (21, 22, 23, 24, 25)
BOSTON = (31, 32, 33, 34, 35)
_FROM = ("nba_stats", 1, 1, datetime(2026, 12, 1, 12))

# A team's stretches of a game: the second each starts at, and the five from then on.
Stretches = Sequence[tuple[float, Sequence[int]]]
WHOLE: dict[int, Stretches] = {
    DENVER[0]: [(0.0, DENVER)],
    BOSTON[0]: [(0.0, BOSTON)],
}


def without(five: Sequence[int], off: int, on: int) -> tuple[int, ...]:
    return tuple(on if player_id == off else player_id for player_id in five)


def add_rotation(
    paths: Paths, game_id: str, home: Stretches, away: Stretches, *, overtime: bool = False
) -> None:
    """Give a game its stints, from each team's stretches: a stint ends where either team's next
    stretch begins. With ``overtime`` a last stint is played after regulation, by other fives."""
    starts = sorted({start for start, _ in (*home, *away)})

    def five_at(stretches: Stretches, second: float) -> list[int]:
        return sorted(next(five for start, five in reversed(stretches) if start <= second))

    rows = [
        (start, end, five_at(home, start), five_at(away, start))
        for start, end in zip(starts, [*starts[1:], 2880.0], strict=True)
    ]
    if overtime:
        rows.append((2880.0, 3180.0, [91, 92, 93, 94, 95], [81, 82, 83, 84, 85]))
    with visit(paths) as db:
        for seq, (start, end, home_five, away_five) in enumerate(rows):
            db.execute(
                """
                INSERT INTO core.stints (
                    stint_id, game_id, seq, start_seconds, end_seconds, home_player_ids, away_player_ids,
                    home_lineup_key, away_lineup_key, home_possessions, away_possessions, home_points,
                    away_points, start_margin, source, source_file_id, parser_version, loaded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 10, 10, 10, 10, 0, ?, ?, ?, ?)
                """,
                [
                    f"{game_id}-{seq:03d}", game_id, seq, start, end, home_five, away_five,
                    "-".join(map(str, home_five)), "-".join(map(str, away_five)), *_FROM,
                ],
            )  # fmt: skip


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    return paths


def only_b13(**change: object) -> FeaturesSettings:
    """The repository's registry with nothing built but B13."""
    features = repo_registry().features
    kept = {
        feature_id: entry.model_copy(update=change if feature_id == "B13" else {"status": "dropped"})
        for feature_id, entry in features.items()
    }
    return FeaturesSettings(description="A test's registry.", features=kept)


def build(paths: Paths, cutoff: datetime = AFTERNOON, **change: object) -> Context:
    with visit(paths) as db:
        return build_context(
            db, paths, read_registry(only_b13(**change)), GAME, cutoff, stage=2, cached=False
        )


def library(context: Context) -> Rotations:
    table = context.table("B13", Rotations)
    assert table is not None
    return table


def test_a_substitution_is_moved_to_the_half_minute() -> None:
    # The sixth man comes on 95 seconds in: nearer the step that starts at 90 than the one at 120.
    stints = [(0.0, 95.0, STARTERS), (95.0, 2880.0, without(STARTERS, 15, SIXTH))]
    fives = on_the_grid(stints)
    assert fives is not None and len(fives) == STEPS
    assert fives[2] == list(STARTERS) and fives[3] == [11, 12, 13, 14, 16]
    assert spells_of(fives) == (
        (11, 0, 96), (12, 0, 96), (13, 0, 96), (14, 0, 96), (15, 0, 3), (16, 3, 96),
    )  # fmt: skip
    # A game whose stints stop short, or that has a stint with four players, has no rotation.
    assert on_the_grid([(0.0, 2000.0, STARTERS)]) is None
    assert on_the_grid([(0.0, 600.0, STARTERS), (600.0, 2880.0, STARTERS[:4])]) is None
    assert on_the_grid([(30.0, 2880.0, STARTERS)]) is None


def test_the_library_is_each_teams_rotations_as_they_were_known(paths: Paths) -> None:
    # Two Lakers games before tonight's: at home to Boston, and at Denver. In the first the sixth
    # man comes on for 15 after six minutes and goes off for him at the half.
    first: Stretches = [(0.0, STARTERS), (360.0, without(STARTERS, 15, SIXTH)), (1440.0, STARTERS)]
    add_game(paths, "0022500500", date(2026, 1, 10), CELTICS, LAKERS, score=(100, 112))
    add_rotation(paths, "0022500500", first, WHOLE[BOSTON[0]], overtime=True)
    for player_id in (*STARTERS, SIXTH, SEVENTH):
        add_player_game(paths, "0022500500", player_id, LAKERS)
    add_player_game(paths, "0022500500", DEEP, LAKERS, status="dnp_coach", reason="DNP - Coach's Decision")
    add_player_game(paths, "0022500500", 19, LAKERS, status="dnp_injury", reason="DNP - Injury/Illness")
    sixth_starts = without(STARTERS, 15, SIXTH)
    second: Stretches = [(0.0, sixth_starts), (700.0, without(sixth_starts, 11, SEVENTH))]
    add_game(paths, "0022500560", date(2026, 1, 15), LAKERS, NUGGETS, score=(101, 99))
    add_rotation(paths, "0022500560", WHOLE[DENVER[0]], second)
    # One played last night whose result is known, and one from the preseason that isn't read.
    add_game(paths, "0022500600", date(2026, 1, 19), LAKERS, CELTICS, score=(90, 120))
    add_rotation(paths, "0022500600", WHOLE[BOSTON[0]], [(0.0, STARTERS)])
    add_game(paths, "0012500010", date(2025, 10, 8), LAKERS, NUGGETS, season_type="preseason")
    add_rotation(paths, "0012500010", WHOLE[DENVER[0]], [(0.0, STARTERS)])

    table = library(build(paths))
    assert set(table.by_team) == {LAKERS, NUGGETS}
    lakers = table.by_team[LAKERS]
    assert [rotation.game_id for rotation in lakers] == ["0022500500", "0022500560", "0022500600"]
    assert lakers[0] == Rotation(
        "0022500500",
        date(2026, 1, 10),
        2025,
        12,
        ((11, 0, 96), (12, 0, 96), (13, 0, 96), (14, 0, 96), (15, 0, 12), (16, 12, 48), (15, 48, 96)),
        (11, 12, 13, 14, 15, 16, 17, 18),
    )
    assert lakers[0].starters == STARTERS and lakers[1].starters == (11, 12, 13, 14, 16)
    assert lakers[0].steps_of() == {11: 96, 12: 96, 13: 96, 14: 96, 15: 60, 16: 36}
    assert lakers[0].fives()[12] == [11, 12, 13, 14, 16]
    # 700 seconds is nearest the step that starts at 690: the seventh man comes on at step 23.
    assert (17, 23, 96) in lakers[1].spells and (11, 0, 23) in lakers[1].spells
    assert lakers[2].margin == 30
    assert [rotation.game_id for rotation in table.by_team[NUGGETS]] == ["0022500560"]
    # With every game counting alike: 15 left once and the sixth man came on, the sixth man left
    # once for 15, and 11 left once for the seventh.
    alike = library(build(paths, half_life_games=None))
    assert alike.came_on[LAKERS] == {11: {17: 1.0}, 15: {16: 1.0}, 16: {15: 1.0}}
    assert alike.left[LAKERS] == {11: 1.0, 15: 1.0, 16: 1.0}
    assert alike.came_on[NUGGETS] == {} and alike.left[NUGGETS] == {}
    # With a half-life of one game the oldest of the three counts a quarter and the next a half.
    aged = library(build(paths, half_life_games=1))
    assert aged.came_on[LAKERS] == {11: {17: 0.5}, 15: {16: 0.25}, 16: {15: 0.25}}
    # At a cutoff before last night's game was played it isn't in the library.
    earlier = library(build(paths, cutoff=eastern(date(2026, 1, 19), 17)))
    assert [rotation.game_id for rotation in earlier.by_team[LAKERS]] == ["0022500500", "0022500560"]


def test_two_who_come_on_together_each_count_as_half() -> None:
    both = ((11, 0, 96), (12, 0, 96), (13, 0, 96), (14, 0, 10), (15, 0, 10), (16, 10, 96), (17, 10, 96))
    rotation = Rotation("a", date(2026, 1, 10), 2025, 5, both, ())
    came_on, left = pairs_of([rotation, rotation], [1.0, 0.5])
    assert came_on == {14: {16: 0.75, 17: 0.75}, 15: {16: 0.75, 17: 0.75}}
    assert left == {14: 1.5, 15: 1.5}


def test_with_no_game_loaded_only_the_models_numbers_are_given(paths: Paths) -> None:
    context = build(paths)
    assert context.table("B13", Rotations) is None
    assert {value.name: value.number for value in context.of("B13")} == {
        "template_half_life": 15.0,
        "starter_out": 0.35,
        "reserve_out": 0.7,
        "spread_scale": 1.0,
        "pair_k": 4.0,
    }
    # A game with its box score and no play-by-play has no stint to make a rotation from.
    add_game(paths, "0022500500", date(2026, 1, 10), CELTICS, LAKERS)
    assert build(paths).table("B13", Rotations) is None
