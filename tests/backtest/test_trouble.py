"""Scoring what a coach does with a player who fouls, on made-up games."""

from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.backtest.errors import BacktestError
from swish.backtest.rotation import rotation_registry
from swish.backtest.trouble import FOULS, TROUBLE, foul_of, in_trouble, minutes_after, walk_fouls
from swish.common import Paths
from swish.db import visit
from swish.features import Registry
from swish.features.fouls import trouble_table
from swish.features.rotations import STEPS
from swish.models.foul_trouble import by_step
from swish.models.rotation import Templates
from tests.backtest.test_baseline import run
from tests.backtest.test_rotation import BENCH, FIVES, play, usual
from tests.features.helpers import (
    CELTICS,
    LAKERS,
    NUGGETS,
    add_foul,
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

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
SECOND_IN_THE_FIRST = "second foul in the first quarter"


def troubled(team_id: int) -> Stretches:
    """A night on which a team's first starter sits from two and a half minutes in until the
    second quarter. The sixth man comes on for him, and the seventh for the fifth starter at
    six minutes as usual, so the fourth starter plays the quarter out."""
    five, (sixth, seventh) = FIVES[team_id], BENCH[team_id]
    first_quarter: Stretches = [
        (0.0, five),
        (150.0, (*five[1:], sixth)),
        (360.0, (*five[1:4], sixth, seventh)),
    ]
    return [*first_quarter, *(stretch for stretch in usual(team_id) if stretch[0] >= 720.0)]


def play_in_trouble(paths: Paths, game_id: str, day: date, away: int, home: int) -> None:
    """A finished game in which the home team's first starter picks up his second foul two
    minutes in and sits until the second quarter. Its second starter fouls once and stays on."""
    with batch(paths):
        add_game(paths, game_id, day, away, home, score=(100, 104))
        add_rotation(paths, game_id, troubled(home), usual(away))
        first, second = FIVES[home][:2]
        add_foul(paths, game_id, 1, home, first, 60.0)
        add_foul(paths, game_id, 2, home, second, 100.0)
        add_foul(paths, game_id, 3, home, first, 120.0, kind="shooting")
        seconds = {
            home: dict(
                zip((*FIVES[home], *BENCH[home]), (2310, 2880, 2880, 1800, 1440, 1650, 1440), strict=True)
            ),
            away: dict(
                zip((*FIVES[away], *BENCH[away]), (2880, 2880, 2880, 1440, 1440, 1440, 1440), strict=True)
            ),
        }
        for team_id, played in seconds.items():
            for player_id, on in played.items():
                add_player_game(
                    paths, game_id, player_id, team_id, seconds=on, starter=player_id in FIVES[team_id]
                )


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    with batch(paths):
        for team_id in FIVES:
            for player_id in (*FIVES[team_id], *BENCH[team_id]):
                add_player(paths, player_id)
                add_roster_spell(paths, player_id, team_id, eastern(date(2025, 10, 1), 12))
        days = iter(range(2, 20))
        for place in range(6):
            for visitor, host in ((LAKERS, NUGGETS), (NUGGETS, CELTICS), (CELTICS, LAKERS)):
                game_id, day = f"00225001{place}{visitor % 10}", date(2026, 1, next(days))
                if place % 2:
                    play_in_trouble(paths, game_id, day, visitor, host)
                else:
                    play(paths, game_id, day, visitor, host)
    return paths


def registry() -> Registry:
    """Stage 1, the rotations and foul trouble, a cell pulled toward its period's share by one
    foul and not by 50: nine made-up games are all there is to count."""
    features = repo_registry()
    features.features["E6"] = features.features["E6"].model_copy(update={"k": 1.0})
    return rotation_registry(features, also=("E6",))


def test_a_foul_is_in_trouble_where_it_runs_ahead_of_the_period() -> None:
    assert foul_of(2, 1) == SECOND_IN_THE_FIRST and foul_of(5, 4) == "fifth foul in the fourth quarter"
    assert in_trouble(2, 1) and in_trouble(3, 2) and in_trouble(4, 3) and in_trouble(5, 4)
    assert not in_trouble(2, 2) and not in_trouble(3, 3) and not in_trouble(4, 4)
    assert len(FOULS) == 16 and len(TROUBLE) == 10 and set(TROUBLE) < set(FOULS)


def test_the_minutes_after_a_foul_are_the_templates_that_had_him_on() -> None:
    # Two templates of equal weight. In the first the player at place 0 plays the whole first
    # quarter, and in the second he comes on at step 12.
    fives = np.tile(np.array([1, 2, 3, 4, 5]), (2, STEPS, 1))
    fives[0, :24, 0] = 0
    fives[1, 12:24, 0] = 0
    ids = (10, 11, 12, 13, 14, 15, 16)
    templates = Templates(ids, fives, np.array([0.5, 0.5]), ("a", "b"), np.zeros((2, 7)))
    table = trouble_table({(0, 0, 2): (10, 0), (1, 0, 2): (10, 5), (4, 3, 2): (10, 10)}, 0)
    trouble = by_step(table, 5.0)
    # A second foul at step 4: only the first template has him on, for the 19 steps left, and
    # half the time he is benched for all of them.
    assert minutes_after(templates, trouble, 0, 2, 4) == pytest.approx((9.5, 4.75))
    # At step 14 both have him on, for the nine steps left.
    assert minutes_after(templates, trouble, 0, 2, 14)[0] == pytest.approx(4.5)
    # No template has the player at place 6 on: all of them are read, and give him nothing.
    assert minutes_after(templates, trouble, 6, 2, 4) == (0.0, 0.0)
    # A fifth foul at the start of the fourth quarter: he is back with five minutes left. The
    # player at place 1 is on throughout: 23 steps alone, and the last 10 once benched.
    assert minutes_after(templates, trouble, 1, 5, 72) == pytest.approx((11.5, 5.0))


def test_a_second_foul_is_scored_along_the_game(paths: Paths) -> None:
    play_in_trouble(paths, TONIGHT, DAY, LAKERS, NUGGETS)
    with visit(paths) as db:
        troubled_ = walk_fouls(db, DAY, DAY, "pre_tip", registry(), holdout=True)
    assert (troubled_.games, troubled_.dates, troubled_.teams) == (1, 1, 2)
    assert (troubled_.without_stints, troubled_.without_table, troubled_.without_library) == (0, 0, 0)
    # One row: Denver's first starter's second foul. His first and his teammate's aren't scored.
    assert troubled_.sat.rows[DAY] == 1
    cell = troubled_.by_foul[SECOND_IN_THE_FIRST]
    assert (cell.rows, cell.happened) == (1, 1)
    # Every second foul before tonight's sat its player, and no first did.
    assert cell.players == pytest.approx(1.0, abs=0.01)
    assert sum(one.rows for one in troubled_.by_foul.values()) == 1
    # He sat out the rest of the quarter. The templates alone have him on for some of it, and
    # with the benching played for none.
    minutes = troubled_.after[SECOND_IN_THE_FIRST]
    assert (minutes.rows, minutes.played) == (1, 0.0)
    assert minutes.templates > 2.0 and minutes.benched == pytest.approx(0.0, abs=0.2)
    assert sum(one.rows for one in troubled_.after.values()) == 1


def test_a_game_without_a_second_foul_has_nothing_to_score(paths: Paths) -> None:
    play(paths, TONIGHT, DAY, LAKERS, NUGGETS)
    with visit(paths) as db:
        troubled_ = walk_fouls(db, DAY, DAY, "pre_tip", registry(), holdout=True)
    assert troubled_.teams == 2 and troubled_.sat.compared() is None
    with visit(paths) as db, pytest.raises(BacktestError, match="held back"):
        walk_fouls(db, DAY, DAY, "pre_tip", registry())


def test_the_command_prints_whether_he_sat_and_the_minutes_after(paths: Paths) -> None:
    play_in_trouble(paths, TONIGHT, DAY, LAKERS, NUGGETS)
    run("db", "copy")
    shown = run("backtest", "fouls", "--from", str(DAY), "--to", str(DAY), "--holdout")
    lines = shown.splitlines()
    assert lines[0].startswith("Scored the fouls of 2 teams in 1 games on 1 dates")
    assert lines[1].startswith(
        "Log loss on whether a player was off the floor a minute after each of 1 fouls"
    )
    assert sum(line.startswith(f"  {SECOND_IN_THE_FIRST}") for line in lines) == 2
    assert not any("third foul" in line for line in lines)
    assert lines[-1].startswith("0 teams' games had no whole rotation loaded, 0 had no table of foul trouble")
