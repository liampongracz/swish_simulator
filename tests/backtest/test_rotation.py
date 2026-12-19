"""Scoring who is on the floor at each half minute, from each team's templates, on made-up games."""

from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.backtest.errors import BacktestError
from swish.backtest.rotation import (
    AS_PLAYED,
    COVERED,
    ENTRIES,
    FLAT,
    FLOOR,
    PAIRS,
    PLAYED,
    QUARTERS_TOGETHER,
    SHORT,
    SPELL,
    STAGE_1,
    TOGETHER,
    UNEDITED,
    _losses,
    rotation_registry,
    walk_rotations,
)
from swish.common import Paths
from swish.db import visit
from tests.backtest.test_baseline import run
from tests.features.helpers import (
    CELTICS,
    LAKERS,
    NUGGETS,
    add_game,
    add_player,
    add_player_game,
    add_roster_spell,
    batch,
    database,
    eastern,
    repo_registry,
)
from tests.features.test_rotations import Stretches, add_rotation
from tests.helpers import copy_of

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
FIVES = {LAKERS: (11, 12, 13, 14, 15), NUGGETS: (21, 22, 23, 24, 25), CELTICS: (31, 32, 33, 34, 35)}
# Each team's first two reserves: one comes on for the fourth starter and one for the fifth.
BENCH = {LAKERS: (16, 17), NUGGETS: (26, 27), CELTICS: (36, 37)}


def usual(team_id: int, away: float = 360.0) -> Stretches:
    """A team's usual night: each quarter the five start, and the two reserves come on for the
    fourth and fifth starters ``away`` seconds in, to the quarter's end."""
    five, (sixth, seventh) = FIVES[team_id], BENCH[team_id]
    second = (*five[:3], sixth, seventh)
    return [
        stretch
        for quarter in range(4)
        for stretch in ((quarter * 720.0, five), (quarter * 720.0 + away, second))
    ]


def play(paths: Paths, game_id: str, day: date, away: int, home: int, *, late: float = 360.0) -> None:
    """A finished game in which both teams play their usual night, with its box score."""
    with batch(paths):
        add_game(paths, game_id, day, away, home, score=(100, 104))
        add_rotation(paths, game_id, usual(home, late), usual(away, late))
        for team_id in (home, away):
            sat = int(4 * (720 - late))
            for player_id in FIVES[team_id][:3]:
                add_player_game(paths, game_id, player_id, team_id, seconds=2880)
            for player_id in FIVES[team_id][3:]:
                add_player_game(paths, game_id, player_id, team_id, seconds=2880 - sat)
            for player_id in BENCH[team_id]:
                add_player_game(paths, game_id, player_id, team_id, seconds=sat, starter=False)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Paths:
    """Six rounds of the three teams' usual nights and tonight's game, built once for the file."""
    paths = database(tmp_path_factory.mktemp("rotation") / "NBA_SIM")
    with batch(paths):
        for team_id in FIVES:
            for player_id in (*FIVES[team_id], *BENCH[team_id]):
                add_player(paths, player_id)
                add_roster_spell(paths, player_id, team_id, eastern(date(2025, 10, 1), 12))
        days = iter(range(2, 20))
        for place in range(6):
            for visitor, host in ((LAKERS, NUGGETS), (NUGGETS, CELTICS), (CELTICS, LAKERS)):
                play(paths, f"00225001{place}{visitor % 10}", date(2026, 1, next(days)), visitor, host)
        # Tonight the reserves come on a minute later than they have been.
        play(paths, TONIGHT, DAY, LAKERS, NUGGETS, late=420.0)
    return paths


@pytest.fixture
def paths(built: Paths, home: Path) -> Paths:
    """The test's own copy of those games, which it may change."""
    return copy_of(built, home)


def test_only_stage_1_and_the_rotations_are_built() -> None:
    registry = rotation_registry(repo_registry())
    assert [declared.feature_id for declared in registry.at_stage(2) if declared.settings.stage == 2] == [
        "B13"
    ]
    assert len(registry.at_stage(1)) > 20


def test_a_teams_templates_are_scored_against_who_was_on_the_floor(paths: Paths) -> None:
    with visit(paths) as db:
        rotated = walk_rotations(db, DAY, DAY, "pre_tip", rotation_registry(repo_registry()), holdout=True)
    assert (rotated.games, rotated.dates, rotated.teams) == (1, 1, 2)
    assert (rotated.without_stints, rotated.without_library) == (0, 0)
    # Seven players in uniform a team, at each of 96 steps.
    rows = 2 * 7 * 96
    edited = rotated.losses["all"][FLAT]
    assert edited.rows[DAY] == rows == rotated.losses[COVERED][AS_PLAYED].rows[DAY]
    assert not rotated.losses[SHORT][FLAT].rows
    # A team's rotations have all been the same, so the templates say who is on at every step
    # but the two each quarter by which the reserves were late tonight: for those, four players
    # a team were given the floor's chance of what happened, and every other row the most.
    sure, wrong = -np.log(1 - FLOOR), -np.log(FLOOR)
    late = 2 * 4 * 2 * 4
    assert edited.players[DAY] == pytest.approx(late * wrong + (rows - late) * sure)
    # Every step alike gives the three who never sit the whole game and the other four half of
    # it: it knows no more.
    alike = 2 * (3 * 96 * sure + 4 * 96 * np.log(2))
    assert edited.league[DAY] == pytest.approx(alike, rel=0.02)
    assert edited.players[DAY] < edited.league[DAY]
    # Nobody was replaced and the minutes were already theirs: the rotations as played are the
    # templates.
    as_played = rotated.losses["all"][AS_PLAYED]
    assert as_played.league[DAY] == pytest.approx(as_played.players[DAY])
    # The second quarter is like the first, so each quarter has a quarter of the loss.
    assert [draw.rows[DAY] for draw in rotated.by_quarter] == [rows // 4] * 4
    assert rotated.by_quarter[0].players[DAY] == pytest.approx(edited.players[DAY] / 4)


def test_the_realism_checks_set_the_templates_beside_what_was_played(paths: Paths) -> None:
    with visit(paths) as db:
        rotated = walk_rotations(db, DAY, DAY, "pre_tip", rotation_registry(repo_registry()), holdout=True)
    together, pairs = rotated.checks[TOGETHER], rotated.checks[PAIRS]
    # The five have started each quarter together for six minutes, and tonight for seven.
    assert (together.rows, together.played) == (2, 2 * 28.0)
    assert together.templates == pytest.approx(2 * 24.0)
    assert together.apart == pytest.approx(8.0)
    # A quarter of it in each quarter, and the same before the templates were edited.
    for check in QUARTERS_TOGETHER:
        by_quarter = rotated.checks[check]
        assert by_quarter.templates == pytest.approx(2 * 6.0) and by_quarter.played == 2 * 7.0
    unedited = rotated.checks[UNEDITED]
    assert unedited.templates == pytest.approx(2 * 24.0) and unedited.played == 2 * 28.0
    # Seven players make 21 pairs a team.
    assert pairs.rows == 42 and pairs.apart > 0
    # Two reserves come on four times a game and two starters come back three times.
    entries = rotated.checks[ENTRIES]
    assert entries.templates == pytest.approx(2 * 14.0) and entries.played == 2 * 14.0
    spell = rotated.checks[SPELL]
    assert spell.templates == pytest.approx(spell.played) == pytest.approx(2 * 240 / 19)
    # In the templates each plays stage 1's minutes to within a half minute, and tonight two
    # starters played four minutes more than usual and the reserves four fewer.
    assert rotated.minutes[STAGE_1].apart / rotated.minutes[STAGE_1].rows < 0.5
    assert rotated.minutes[PLAYED].apart == pytest.approx(2 * 4 * 4.0, abs=4.0)


def test_the_losses_hold_a_chance_off_none_and_off_certain() -> None:
    lost = _losses(np.array([[0.0, 1.0, 0.5, 1.0]]), np.array([[True, True, True, False]]))
    assert lost[0] == pytest.approx([-np.log(FLOOR), -np.log(1 - FLOOR), -np.log(0.5), -np.log(FLOOR)])


def test_the_holdout_season_is_refused_unless_asked_for(paths: Paths) -> None:
    with visit(paths) as db, pytest.raises(BacktestError, match="held back"):
        walk_rotations(db, DAY, DAY, "pre_tip", rotation_registry(repo_registry()))


def test_the_command_prints_the_losses_the_checks_and_the_minutes(paths: Paths) -> None:
    run("db", "copy")
    shown = run("backtest", "rotation", "--from", str(DAY), "--to", str(DAY), "--holdout")
    lines = shown.splitlines()
    assert lines[0].startswith("Scored the rotations of 2 teams in 1 games on 1 dates")
    assert sum(line.startswith("  every step alike") for line in lines) == 3
    assert sum("Better in 100.0% of them." in line for line in lines) == 2
    assert any(line.startswith(" Where fewer than 5 fit:") for line in lines)
    assert sum("nothing to score." in line for line in lines) == 2
    assert any(line.strip().startswith("quarter 4") for line in lines)
    assert any("minutes the starting five played together" in line and "24.00" in line for line in lines)
    assert sum(line.split()[:2] == ["in", "quarter"] and "6.00" in line for line in lines) == 4
    assert any("before the templates were edited" in line and "24.00" in line for line in lines)
    assert (
        "the templates and stage 1's minutes" in shown and "stage 1's minutes and the minutes played" in shown
    )
    assert lines[-1].startswith("0 teams' games had no whole rotation loaded, and 0 had no rotation")
