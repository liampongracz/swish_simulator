"""The baseline's ranges walked forward, and how often they held what happened."""

from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.backtest import Scored, walk_each
from swish.backtest.ranges import Coverage, coverage, end_names, held, range_ends
from swish.backtest.walk import AFTERNOON, MINUTES, PLAYER_TARGETS
from swish.cli import app
from swish.common import Paths
from swish.db import visit
from swish.features import build_context, read_registry
from swish.models import player_ranges
from tests.backtest.test_baseline import run
from tests.backtest.test_stats import BOX, NEW, ROSTER
from tests.backtest.test_walk import add_game
from tests.features.helpers import LAKERS, NUGGETS, add_box_line, add_roster_spell, eastern, repo_registry
from tests.helpers import repo_paths

MONDAY, WEDNESDAY, SUNDAY = date(2025, 1, 13), date(2025, 1, 15), date(2025, 1, 19)
MONDAY_GAME, WEDNESDAY_GAME = "0022400501", "0022400503"
WEEK = ("--from", "2025-01-13", "--to", "2025-01-19")


@pytest.fixture
def paths(home: Path) -> Paths:
    """A game of last March, twelve from the 2nd of December on every third day, and one on Monday
    and one on Wednesday of the week walked. Three players a team, each playing 28 minutes and then
    32 by turns, and doing in each what ``BOX`` says of him."""
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    paths = repo_paths(home)
    for team, players in ROSTER.items():
        for player in players:
            add_roster_spell(paths, player, team, eastern(date(2023, 10, 1), 12))
    games = [("0022300900", date(2024, 3, 5))]
    games += [
        (f"00224003{place:02d}", date.fromordinal(date(2024, 12, 2).toordinal() + 3 * place))
        for place in range(12)
    ]
    games += [(MONDAY_GAME, MONDAY), (WEDNESDAY_GAME, WEDNESDAY)]
    for place, (game_id, day) in enumerate(games):
        add_game(paths, game_id, day, LAKERS, NUGGETS, season=2023 if place == 0 else 2024)
        for team, players in ROSTER.items():
            for player in players:
                if place == 0 and player in NEW:
                    continue
                points, rebounds, assists, threes, steals, blocks, turnovers = BOX[player]
                add_box_line(
                    paths, game_id, player, team, 28 if place % 2 else 32,
                    points=points, rebounds=rebounds, assists=assists, threes=threes, steals=steals,
                    blocks=blocks, turnovers=turnovers,
                )  # fmt: skip
    return paths


def test_a_result_is_inside_a_range_below_it_or_above_it() -> None:
    # Minutes are inside or not, the ends counted in.
    assert held(25.0, 35.0, 30.0, whole=False) == (1.0, 0.0, 0.0)
    assert held(25.0, 35.0, 35.0, whole=False) == (1.0, 0.0, 0.0)
    assert held(25.0, 35.0, 24.9, whole=False) == (0.0, 1.0, 0.0)
    assert held(25.0, 35.0, 36.0, whole=False) == (0.0, 0.0, 1.0)
    # A count is spread from half below it to half above. A 2 against a range from 1.75 to 4.5 is
    # three quarters inside and a quarter below.
    assert held(1.75, 4.5, 2.0, whole=True) == (0.75, 0.25, 0.0)
    assert held(1.75, 4.5, 3.0, whole=True) == (1.0, 0.0, 0.0)
    assert held(1.75, 4.5, 5.0, whole=True) == (0.0, 0.0, 1.0)
    assert held(1.75, 4.5, 1.0, whole=True) == (0.0, 1.0, 0.0)
    # A range narrower than one count holds only part of the count it is in.
    assert held(-0.25, 0.25, 0.0, whole=True) == (0.5, 0.25, 0.25)


def test_coverage_is_the_share_of_results_inside_a_range_on_those_with_both_ends() -> None:
    def rows(*ends: tuple[int, float, float]) -> list[Scored]:
        return [
            Scored(MONDAY, MONDAY_GAME, "points", LAKERS, player, projected, actual)
            for player, projected, actual in ends
        ]

    lows = rows((11, 1.75, 2.0), (12, 1.75, 5.0), (13, 0.0, 9.0))
    highs = rows((11, 4.5, 2.0), (12, 4.5, 5.0))
    assert coverage(lows, highs, "points") == Coverage(2, 0.375, 0.125, 0.5)
    assert coverage(lows, [], "points") is None
    assert end_names() == ("low_50", "high_50", "low_80", "high_80")


def test_the_ends_walked_are_the_models_for_each_games_context(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        ends = walk_each(db, MONDAY, SUNDAY, AFTERNOON, range_ends(registry), PLAYER_TARGETS)
        context = build_context(db, paths, registry, WEDNESDAY_GAME, eastern(WEDNESDAY, 17), cached=False)
    made = {player.player_id: player for player in player_ranges(context)}
    for (share, side), walked in zip([(0.5, 0), (0.5, 1), (0.8, 0), (0.8, 1)], ends, strict=True):
        assert (walked.games, walked.dates) == (2, 2)
        wednesday = {
            (row.player_id, row.target): row.projected for row in walked.rows if row.game_id == WEDNESDAY_GAME
        }
        assert wednesday == {
            (player_id, target): (player.middle(target, share) or ())[side]
            for player_id, player in made.items()
            for target in PLAYER_TARGETS
        }
        # Minutes and seven statistics for six players in each of two games.
        assert len(walked.rows) == 2 * 6 * 8
    # Everyone has been playing 28 or 32 minutes by turns, two or so off the mean of his last five
    # either way, and the registry counts nine tenths of a miss.
    misses = made[11].misses
    assert misses is not None and -0.9 * 4 < misses[0] < -1.5 and 1.5 < misses[-1] < 0.9 * 4


def test_the_ranges_command_says_how_often_each_range_held_what_happened(paths: Paths) -> None:
    run("db", "copy")
    lines = run("backtest", "ranges", *WEEK).splitlines()
    registry = read_registry(repo_registry())
    assert lines[0] == (
        "Walked 2025-01-13 to 2025-01-19 at the afternoon cutoff: 2 games on 2 dates, with feature set "
        f"{registry.feature_set_id}."
    )
    assert lines[1].startswith("How often each range held what happened, for each player who played.")
    assert lines[2].split() == [
        "statistic", "projected", "in", "the", "50%", "below", "above", "in", "the", "80%", "below", "above",
    ]  # fmt: skip
    assert [line.split()[0] for line in lines[3:11]] == list(PLAYER_TARGETS)
    with visit(paths) as db:
        low, high, wide_low, wide_high = walk_each(
            db, MONDAY, SUNDAY, AFTERNOON, range_ends(registry), PLAYER_TARGETS
        )
    for line, target in zip(lines[3:11], PLAYER_TARGETS, strict=True):
        half, wide = (
            coverage(low.of(target), high.of(target), target),
            coverage(wide_low.of(target), wide_high.of(target), target),
        )
        assert half is not None and wide is not None
        assert line.split() == [
            target, "12",
            f"{half.inside:.1%}", f"{half.below:.1%}", f"{half.above:.1%}",
            f"{wide.inside:.1%}", f"{wide.below:.1%}", f"{wide.above:.1%}",
        ]  # fmt: skip
    # Everyone did just what he always does, so every count is inside its wider range.
    points = coverage(wide_low.of("points"), wide_high.of("points"), "points")
    assert points is not None and points.inside > 0.9
    assert coverage(low.of(MINUTES), high.of(MINUTES), MINUTES) is not None
    assert lines[11] == (
        "The same, for the 0 times players in their first five games back from an absence of three "
        "games or more played:"
    )
    assert lines[12] == "  None in these games."
    assert lines[13] == "The same, for the 4 times players with no game of an earlier season played:"
    assert lines[15].split()[:2] == ["minutes", "4"] and len(lines) == 15 + 8


def test_the_ranges_command_says_plainly_what_it_cannot_do(paths: Paths) -> None:
    run("db", "copy")
    message = run("backtest", "ranges", "--from", "2025-03-01", "--to", "2025-03-07", code=1)
    assert "No finished regular season game from 2025-03-01 to 2025-03-07 is in the database." in message
    assert "There is no noon run." in run("backtest", "ranges", *WEEK, "--run", "noon", code=1)
