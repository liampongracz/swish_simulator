"""The template coverage check: how often a team has enough rotations of its own that fit a game."""

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.backtest.templates import (
    BLOWOUT,
    ENOUGH,
    REPLACED,
    Covered,
    Night,
    covered,
    nights_through,
    replaced,
    share_covered,
)
from swish.cli import app
from swish.common import Paths
from swish.db import visit
from tests.backtest.test_baseline import run
from tests.backtest.test_starters import FIFTH, OUT, SIXTH, box
from tests.backtest.test_walk import add_game
from tests.features.helpers import LAKERS, NUGGETS
from tests.helpers import repo_paths

# A night of eight Lakers: five starters, and three reserves who played.
USUAL = Night(
    date(2025, 1, 3),
    "0022400440",
    2024,
    LAKERS,
    6,
    "JJ Redick",
    frozenset({1, 2, 3, 4, 5}),
    frozenset({6, 7, 8}),
    frozenset(range(1, 11)),
)


def tonight(starters: set[int], available: set[int]) -> Night:
    return replace(
        USUAL,
        game_date=date(2025, 1, 20),
        game_id="0022400600",
        starters=frozenset(starters),
        available=frozenset(available),
    )


def test_a_template_fits_when_each_of_its_starters_who_can_play_starts() -> None:
    everyone = set(range(1, 11))
    assert replaced(USUAL, tonight({1, 2, 3, 4, 5}, everyone)) == 0
    # A starter is out and a reserve starts for him: one of the eight is replaced.
    assert replaced(USUAL, tonight({1, 2, 3, 4, 6}, everyone - {5})) == 1
    # A starter and a top reserve are out, and a player from outside the eight starts.
    assert replaced(USUAL, tonight({1, 2, 3, 4, 9}, everyone - {5, 7})) == 2
    # A reserve from outside the eight being out replaces nobody.
    assert replaced(USUAL, tonight({1, 2, 3, 4, 5}, everyone - {10})) == 0
    # A starter who is available and comes off the bench tonight: the template doesn't fit.
    assert replaced(USUAL, tonight({1, 2, 3, 4, 6}, everyone)) is None


def nights(many: int, like: Night = USUAL) -> list[Night]:
    """A team's games on days in a row from 1 November 2024, each as ``like`` but for its day."""
    return [
        replace(like, game_date=date(2024, 11, 1 + place), game_id=f"{like.game_id[:8]}{place:02d}")
        for place in range(many)
    ]


def test_a_team_game_counts_the_earlier_games_under_its_coach_that_fit() -> None:
    target = replace(tonight({1, 2, 3, 4, 6}, set(range(1, 11)) - {5}), game_date=date(2024, 12, 1))
    library = nights(4) + [
        replace(one, game_id=one.game_id + "b", starters=target.starters) for one in nights(2)
    ]
    [found] = covered([*library, target], date(2024, 12, 1), date(2024, 12, 1))
    # Four need their fifth starter replaced, and the two he missed need nobody.
    assert (found.library, found.fits) == (6, (2, 6, 6, 6)) and len(found.fits) == len(REPLACED)
    assert share_covered([found], 0) == 0.0 and share_covered([found], 1) == 1.0
    assert share_covered([], 0) is None
    # The games are counted in the order they were played, whatever order they are handed in.
    assert covered([target, *reversed(library)], date(2024, 12, 1), date(2024, 12, 1)) == [found]
    # A game before the dates asked for is in the library and isn't itself counted.
    assert len(covered([*library, target], date(2024, 11, 1), date(2024, 12, 1))) == 7


def test_the_library_is_two_seasons_under_the_coach_with_competitive_games_apart() -> None:
    target = replace(tonight({1, 2, 3, 4, 5}, set(range(1, 11))), game_date=date(2024, 12, 1))
    this_season = nights(3)
    last_season = [replace(one, season=2023, game_id="0023" + one.game_id[4:]) for one in nights(2)]
    before_that = [replace(one, season=2022, game_id="0022" + one.game_id[4:]) for one in nights(4)]
    another_coach = [replace(one, coach="Darvin Ham", game_id=one.game_id + "c") for one in nights(4)]
    no_coach = [replace(one, coach=None, game_id=one.game_id + "n") for one in nights(4)]
    blowouts = [replace(one, margin=BLOWOUT, game_id=one.game_id + "x") for one in nights(2)]
    every = [*this_season, *last_season, *before_that, *another_coach, *no_coach, *blowouts, target]
    [found] = covered(every, target.game_date, target.game_date)
    assert found == Covered(target.game_date, target.game_id, LAKERS, 7, (7, 7, 7, 7), (5, 5, 5, 5))
    assert share_covered([found], 0, competitive=True) == 1.0 and ENOUGH == 5
    # A team with no coach on file that day has no library.
    [alone] = covered([*this_season, replace(target, coach=None)], target.game_date, target.game_date)
    assert (alone.library, alone.fits) == (0, (0, 0, 0, 0))


@pytest.fixture
def paths(home: Path) -> Paths:
    """Eight games of January 2025 between the Lakers and Denver, six players a team: the first five
    of each start and the sixth comes off the bench. The first game ended 30 apart. In the fifth
    and the eighth the Lakers' fifth starter is inactive and their sixth man starts."""
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    paths = repo_paths(home)
    stood_in = {FIFTH: OUT, SIXTH: "starts"}
    for place in range(8):
        game_id = f"00224005{place:02d}"
        score = (100, 130) if place == 0 else (100, 110)
        add_game(paths, game_id, date(2025, 1, 3 + 2 * place), LAKERS, NUGGETS, score=score)
        box(paths, game_id, stood_in if place in (4, 7) else {})
    return paths


def test_the_nights_are_read_from_the_box_scores_with_the_coach_of_the_day(paths: Paths) -> None:
    with visit(paths) as db:
        found = nights_through(db, date(2025, 1, 15), date(2025, 1, 17))
    # Seven games through the 15th. The 17th's is the eighth.
    assert len(found) == 16
    by_game = {(night.game_id, night.team_id): night for night in found}
    first, fifth = by_game["0022400500", LAKERS], by_game["0022400504", LAKERS]
    assert (first.coach, first.margin, first.season) == ("JJ Redick", 30, 2024)
    assert first.starters == frozenset({11, 12, 13, 14, 15}) and first.reserves == frozenset({16})
    # The inactive starter isn't available, and the sixth man who started isn't a reserve.
    assert fifth.starters == frozenset({11, 12, 13, 14, 16}) and fifth.reserves == frozenset()
    assert fifth.available == frozenset({11, 12, 13, 14, 16})
    assert by_game["0022400500", NUGGETS].coach == "Michael Malone"


def test_the_templates_command_says_how_often_enough_templates_fit(paths: Paths) -> None:
    run("db", "copy")
    lines = run("backtest", "templates", "--from", "2025-01-15", "--to", "2025-01-17").splitlines()
    # On the 15th each team has six earlier games. Five of the Lakers' fit as they are, four of
    # them competitive, and all of Denver's. On the 17th the Lakers' fifth starter is out: one
    # earlier game fits as it is, and the rest with him replaced.
    assert lines[:6] == [
        "Counted 2025-01-15 to 2025-01-17: 4 team-games in 2 games.",
        "The share with 5 or more templates that fit, by how many of a template's starters and top 3 "
        "reserves are replaced. A competitive game ended under 20 points apart:",
        "  replaced at most    every game   competitive",
        "  none                     75.0%         50.0%",
        "  one                     100.0%         75.0%",
        "  two                     100.0%         75.0%",
    ]
    assert lines[6] == "  any number              100.0%         75.0%"
    assert lines[7] == "The same, by the games the team had played under its coach, this season and last:"
    assert lines[8:10] == [" under 10 games, 4 team-games:", "  replaced at most    every game   competitive"]
    assert " 10 to 19 games, 0 team-games:" in lines
    assert "  none                      none          none" in lines
    assert lines[-1].startswith("0 team-games had no earlier game under the coach")


def test_the_templates_command_says_plainly_what_it_cannot_do(paths: Paths) -> None:
    run("db", "copy")
    none = run("backtest", "templates", "--from", "2025-02-01", "--to", "2025-02-02", code=1)
    assert "No finished regular season game from 2025-02-01 to 2025-02-02 is in the database." in none
    # The season held back is refused, as a walk refuses it.
    add_game(paths, "0022500001", date(2025, 10, 25), LAKERS, NUGGETS, season=2025)
    run("db", "copy")
    held = run("backtest", "templates", "--from", "2025-10-20", "--to", "2025-10-30", code=1)
    assert "the season held back" in held
