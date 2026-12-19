"""Substitution pairs (B13) and the rotations they are counted from, and when a team empties its
bench (B9), on made-up games."""

from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path

import pytest

from swish.common import FeaturesSettings, Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.rotations import (
    LEADING,
    STEPS,
    TRAILING,
    BenchEmptied,
    Regulars,
    Rotation,
    Rotations,
    at_risk,
    cell_of,
    decided_at,
    emptied_at,
    emptied_table,
    margins_on_the_grid,
    on_the_grid,
    pairs_of,
    spells_of,
)
from tests.features.helpers import (
    CELTICS,
    LAKERS,
    NUGGETS,
    add_chance,
    add_game,
    add_player_game,
    batch,
    database,
    eastern,
    repo_registry,
    writing,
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
    paths: Paths,
    game_id: str,
    home: Stretches,
    away: Stretches,
    *,
    overtime: bool = False,
    margins: Sequence[tuple[float, int]] = (),
) -> None:
    """Give a game its stints, from each team's stretches: a stint ends where either team's next
    stretch begins. With ``overtime`` a last stint is played after regulation, by other fives.
    ``margins`` are the seconds the home team's margin changed at and what it became: a stint
    has the margin as it starts."""
    starts = sorted({start for start, _ in (*home, *away)})

    def margin_at(second: float) -> int:
        return next((margin for start, margin in reversed(margins) if start <= second), 0)

    def five_at(stretches: Stretches, second: float) -> list[int]:
        return sorted(next(five for start, five in reversed(stretches) if start <= second))

    rows = [
        (start, end, five_at(home, start), five_at(away, start))
        for start, end in zip(starts, [*starts[1:], 2880.0], strict=True)
    ]
    if overtime:
        rows.append((2880.0, 3180.0, [91, 92, 93, 94, 95], [81, 82, 83, 84, 85]))
    with writing(paths) as db:
        for seq, (start, end, home_five, away_five) in enumerate(rows):
            db.execute(
                """
                INSERT INTO core.stints (
                    stint_id, game_id, seq, start_seconds, end_seconds, home_player_ids, away_player_ids,
                    home_lineup_key, away_lineup_key, home_possessions, away_possessions, home_points,
                    away_points, start_margin, source, source_file_id, parser_version, loaded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 10, 10, 10, 10, ?, ?, ?, ?, ?)
                """,
                [
                    f"{game_id}-{seq:03d}", game_id, seq, start, end, home_five, away_five,
                    "-".join(map(str, home_five)), "-".join(map(str, away_five)), margin_at(start), *_FROM,
                ],
            )  # fmt: skip


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    return paths


def only(feature_id: str, **change: object) -> FeaturesSettings:
    """The repository's registry with nothing built but one feature."""
    features = repo_registry().features
    kept = {
        one: entry.model_copy(update=change if one == feature_id else {"status": "dropped"})
        for one, entry in features.items()
    }
    return FeaturesSettings(description="A test's registry.", features=kept)


def build(paths: Paths, cutoff: datetime = AFTERNOON, feature: str = "B13", **change: object) -> Context:
    with visit(paths) as db:
        return build_context(
            db, paths, read_registry(only(feature, **change)), GAME, cutoff, stage=2, cached=False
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
        late_margin=0,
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
        "spread_scale": 0.9,
        "pair_k": 4.0,
    }
    # A game with its box score and no play-by-play has no stint to make a rotation from.
    add_game(paths, "0022500500", date(2026, 1, 10), CELTICS, LAKERS)
    assert build(paths).table("B13", Rotations) is None


BENCH = (16, 17, 18, 19, 20)


def test_the_margin_at_a_step_is_the_last_possessions() -> None:
    # The home team goes 3 up with the possession that begins 40 seconds in, and 2 down at 95.
    margins = margins_on_the_grid([(95.0, -2), (0.0, 0), (40.0, 3)])
    assert len(margins) == STEPS
    # The step that starts at 30 seconds still has the tip's margin, and the one at 60 has 3.
    assert margins[:5] == [0, 0, 3, 3, -2] and margins[-1] == -2
    assert margins_on_the_grid([]) == [0] * STEPS


def test_a_bench_is_emptied_where_no_regular_returns() -> None:
    # The starters go off at step 72. One of them is back from 80 to 84, and none after.
    fives = [list(STARTERS)] * 72 + [list(BENCH)] * 8 + [[11, 17, 18, 19, 20]] * 4 + [list(BENCH)] * 12
    assert emptied_at(fives, STARTERS) == 84
    assert emptied_at(fives[:84], STARTERS) is None
    assert emptied_at(fives, (12, 13, 14, 15, 21)) == 72
    # 20 up from step 50, and 12 up from step 82: the steps at risk are those 15 or more apart,
    # up to the one the bench was emptied at, which is not at risk itself at 12 up.
    margins = [0] * 50 + [20] * 32 + [12] * 14
    risked = at_risk(fives, margins, STARTERS)
    assert [step for step, _, _ in risked] == list(range(50, 82))
    assert not any(emptied for _, _, emptied in risked)
    # With the margin held, the bench was emptied at step 84 and no step after it is at risk.
    held = at_risk(fives, [0] * 50 + [-20] * 46, STARTERS)
    assert [step for step, _, _ in held] == list(range(50, 85))
    assert [emptied for _, _, emptied in held] == [False] * 34 + [True]
    # Nothing in the first half is at risk, however far apart the teams are.
    assert at_risk(fives, [30] * 96, STARTERS)[0][0] == 48
    # A step is counted by the side, the margin and the minutes left: step 84 has six left.
    assert cell_of(84, -20) == (TRAILING, 1, 3)
    assert cell_of(48, 15) == (LEADING, 0, 6)
    assert cell_of(95, 41) == (LEADING, 3, 0)


def test_regulars_are_the_five_who_play_with_the_most_minutes_a_game() -> None:
    regulars = Regulars()
    usual = [list(STARTERS)] * 72 + [list(BENCH)] * 24
    # Before a team has played, its regulars are the five who start.
    assert regulars.of(LAKERS, usual) == STARTERS
    regulars.add(LAKERS, usual)
    # 15 sits the next one out: the reserve with the lowest number is a regular in his place,
    # whoever starts, and another team's games don't count.
    without_15 = [[16, 17, 18, 19, 20]] * 10 + [[11, 12, 13, 14, 16]] * 86
    assert regulars.of(LAKERS, without_15) == (11, 12, 13, 14, 16)
    assert regulars.of(NUGGETS, without_15) == (16, 17, 18, 19, 20)
    # A player's minutes are over the games he played in: 21 played one whole game of two.
    regulars.add(LAKERS, [[21, 12, 13, 14, 15]] * 96)
    assert regulars.of(LAKERS, [[11, 12, 13, 14, 21]] * 96) == (11, 12, 13, 14, 21)
    assert regulars.of(LAKERS, [[11, 12, 13, 15, 21]] * 48 + [[14, 16, 17, 18, 19]] * 48) == (
        12, 13, 14, 15, 21,
    )  # fmt: skip


def test_a_cell_is_pulled_toward_its_margin_and_that_toward_the_side() -> None:
    counted = {(LEADING, 1, 5): (12, 1), (LEADING, 1, 6): (11, 0), (TRAILING, 1, 6): (46, 0)}
    table = emptied_table(counted, 23)
    assert table.overall == {LEADING: pytest.approx(1 / 23, abs=1e-6), TRAILING: 0.0}
    # The margin's own share is one in 23 too: (1 + 23/23) / (23 + 23).
    leading = table.chances[LEADING]
    assert leading[1][5] == pytest.approx(2 / 35, abs=1e-6) and leading[1][6] == pytest.approx(
        1 / 34, abs=1e-6
    )
    # A cell nothing was counted in has its margin's share, and a margin with nothing the side's.
    assert leading[1][0] == pytest.approx(1 / 23, abs=1e-6) and leading[3][2] == pytest.approx(
        1 / 23, abs=1e-6
    )
    assert table.steps[LEADING][1] == (0, 0, 0, 0, 0, 12, 11)
    assert table.steps[TRAILING][1][6] == 46 and sum(map(sum, table.steps[TRAILING])) == 46
    assert all(chance == 0.0 for row in table.chances[TRAILING] for chance in row)
    # With no pull a cell is its own share, and one with nothing counted is 0.
    plain = emptied_table(counted, 0)
    assert (
        plain.chances[LEADING][1][5] == pytest.approx(1 / 12, abs=1e-6)
        and plain.chances[LEADING][0][0] == 0.0
    )


def add_blowout(paths: Paths, game_id: str, day: date) -> None:
    """A game at the Lakers that Boston trails by 20 from the possession that begins 1,500 seconds
    in. The Lakers take their starters off for good with 12 minutes left, and Boston never does."""
    with batch(paths):
        add_game(paths, game_id, day, CELTICS, LAKERS, score=(90, 110))
        add_rotation(
            paths, game_id, [(0.0, STARTERS), (1500.0, STARTERS), (2160.0, BENCH)], WHOLE[BOSTON[0]],
            margins=[(1500.0, 20)],
        )  # fmt: skip
        add_chance(paths, game_id, 1, LAKERS, CELTICS, 11, stint=0)
        add_chance(paths, game_id, 2, LAKERS, CELTICS, 11, stint=0, start_seconds=1500.0, start_margin=20)
        add_chance(paths, game_id, 3, CELTICS, LAKERS, 31, stint=0, start_seconds=1515.0, start_margin=-20)


def test_blowout_benching_is_the_leagues_as_of_monday(paths: Paths) -> None:
    add_blowout(paths, "0022500500", date(2026, 1, 10))
    # One played on Monday the 19th isn't read until the next Monday's fit, nor is the preseason.
    add_blowout(paths, "0022500600", date(2026, 1, 19))
    add_blowout(paths, "0012500010", date(2025, 10, 8))
    with visit(paths) as db:
        db.execute("UPDATE core.games SET season_type = 'preseason' WHERE game_id = '0012500010'")
    context = build(paths, feature="B9", k=23)
    assert context.number("B9", "margin_closes") == 10.0
    table = context.table("B9", BenchEmptied)
    assert table is not None
    assert (table.least_margin, table.first_step) == (15, 48)
    assert table.margins == (15, 20, 25, 30) and len(table.minutes_left) == 7
    # The Lakers lead by 20 from step 50 and empty their bench at step 72: 23 steps at risk, 11
    # with 18 minutes or more left and 12 with 12 to 18. Boston has 46, and never does.
    assert table.steps[LEADING] == ((0,) * 7, (0, 0, 0, 0, 0, 12, 11), (0,) * 7, (0,) * 7)
    assert table.steps[TRAILING] == ((0,) * 7, (3, 4, 4, 6, 6, 12, 11), (0,) * 7, (0,) * 7)
    assert table.overall == {LEADING: pytest.approx(1 / 23, abs=1e-6), TRAILING: 0.0}
    assert table.chances[LEADING][1][5] == pytest.approx(2 / 35, abs=1e-6)
    # The library says where each rotation's team emptied its bench: the Lakers at step 72 of both
    # of their games before tonight, and Boston, who kept its five on, in neither.
    library_of = build(paths).table("B13", Rotations)
    assert library_of is not None
    assert [(one.game_id, one.emptied) for one in library_of.by_team[LAKERS]] == [
        ("0022500500", 72),
        ("0022500600", 72),
    ]
    # Nobody came on for anybody before the bench was emptied, so no pair is counted.
    assert library_of.came_on[LAKERS] == {} and library_of.left[LAKERS] == {}


def test_a_bench_is_emptied_only_in_a_second_half_that_is_decided() -> None:
    fives = [list(STARTERS)] * 72 + [list(BENCH)] * 24
    # The stint on the floor at step 72 began with the team 16 down.
    assert decided_at(fives, [(0.0, 0), (1500.0, -12), (2150.0, -16)], STARTERS) == 72
    # At 14 down the five sat for another reason, and a five that sits the second quarter out
    # and never comes back did too, whatever the margin.
    assert decided_at(fives, [(0.0, 0), (2150.0, -14)], STARTERS) is None
    early = [list(STARTERS)] * 40 + [list(BENCH)] * 56
    assert decided_at(early, [(0.0, 30)], STARTERS) is None
    assert decided_at([list(STARTERS)] * 96, [(0.0, 30)], STARTERS) is None
    # From the step the bench is emptied at no substitution is counted as a pair.
    spells = ((11, 0, 96), (12, 0, 96), (13, 0, 96), (14, 0, 60), (15, 0, 80), (16, 60, 96), (17, 80, 96))
    played = Rotation("a", date(2026, 1, 10), 2025, 25, spells, (), 80)
    assert pairs_of([played], [1.0]) == ({14: {16: 1.0}}, {14: 1.0})


def test_with_no_play_by_play_no_bench_was_emptied(paths: Paths) -> None:
    add_game(paths, "0022500500", date(2026, 1, 10), CELTICS, LAKERS)
    context = build(paths, feature="B9")
    assert context.table("B9", BenchEmptied) is None
    assert [(value.name, value.number) for value in context.of("B9")] == [("margin_closes", 10.0)]
