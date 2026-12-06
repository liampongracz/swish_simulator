"""The baseline's minutes walked forward and scored against the naive references."""

from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.backtest import absolute_error, compare_by_date, mean, signed_error, walk_each
from swish.backtest.baseline import baseline_minutes, recent_minutes
from swish.backtest.references import last_five, season_average
from swish.backtest.walk import AFTERNOON, MINUTES
from swish.cli import app
from swish.common import Paths
from swish.db import visit
from swish.features import build_context, read_registry
from swish.models import player_minutes
from tests.backtest.test_baseline import run
from tests.backtest.test_walk import add_game
from tests.features.helpers import LAKERS, NUGGETS, add_player_game, add_roster_spell, eastern, repo_registry
from tests.helpers import repo_paths

LEBRON, AUSTIN, RUI = 11, 12, 13
NIKOLA, JAMAL, AARON = 21, 22, 23
ROSTER = {LAKERS: (LEBRON, AUSTIN, RUI), NUGGETS: (NIKOLA, JAMAL, AARON)}
MONDAY, WEDNESDAY, SUNDAY = date(2025, 1, 13), date(2025, 1, 15), date(2025, 1, 19)
MONDAY_GAME, WEDNESDAY_GAME = "0022400501", "0022400503"
# The minutes each played in the four games, oldest first: two the week before, then Monday's and
# Wednesday's. None is a game he was inactive for.
PLAYED: dict[int, tuple[int | None, ...]] = {
    LEBRON: (36, 38, None, 34),
    AUSTIN: (30, 28, 40, 30),
    RUI: (20, 22, 30, 24),
    NIKOLA: (34, 36, 35, 33),
    JAMAL: (32, 30, 31, None),
    AARON: (12, 14, 10, 20),
}


@pytest.fixture
def paths(home: Path) -> Paths:
    """Two weeks of the 2024-25 season, three players a team: two games the week before, and one on
    Monday and one on Wednesday of the week walked."""
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    paths = repo_paths(home)
    for team, players in ROSTER.items():
        for player in players:
            add_roster_spell(paths, player, team, eastern(date(2024, 10, 1), 12))
    games = (
        ("0022400460", date(2025, 1, 7)),
        ("0022400475", date(2025, 1, 9)),
        (MONDAY_GAME, MONDAY),
        (WEDNESDAY_GAME, WEDNESDAY),
    )
    for place, (game_id, day) in enumerate(games):
        add_game(paths, game_id, day, LAKERS, NUGGETS)
        for team, players in ROSTER.items():
            for player in players:
                minutes = PLAYED[player][place]
                if minutes is None:
                    add_player_game(paths, game_id, player, team, status="inactive")
                else:
                    add_player_game(paths, game_id, player, team, seconds=minutes * 60)
    return paths


def test_recent_minutes_are_projected_for_each_rostered_player_and_scored_on_those_who_played(
    paths: Paths,
) -> None:
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        [recent] = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [recent_minutes(registry)], [MINUTES])
        context = build_context(db, paths, registry, MONDAY_GAME, eastern(MONDAY, 17), cached=False)
    assert (recent.games, recent.dates, dict(recent.missing)) == (2, 2, {})
    # LeBron was projected on Monday and Jamal on Wednesday, and neither then played.
    assert recent.not_played[MINUTES] == 2 and len(recent.rows) == 10
    monday = {row.player_id: (row.projected, row.actual) for row in recent.rows if row.game_id == MONDAY_GAME}
    assert monday == {
        player: (context.number("B1", "minutes", team_id=team, player_id=player), PLAYED[player][2])
        for team, players in ROSTER.items()
        for player in players
        if player != LEBRON
    }
    # Austin had played 30 and 28, and is projected between them, nearer the later.
    assert 28 < monday[AUSTIN][0] < 29


def test_the_baselines_minutes_are_what_the_model_makes_of_each_games_context(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        [ours] = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [baseline_minutes(registry)], [MINUTES])
        context = build_context(db, paths, registry, WEDNESDAY_GAME, eastern(WEDNESDAY, 17), cached=False)
    wednesday = {row.player_id: row.projected for row in ours.rows if row.game_id == WEDNESDAY_GAME}
    made = {player.player_id: player for player in player_minutes(context)}
    assert wednesday == {player: made[player].minutes for player in made if player != JAMAL}
    assert set(made) - set(wednesday) == {JAMAL}
    # Three players can't fill 240 minutes, so each is at his ceiling: the high end of his role or
    # his own, whichever is the higher.
    assert all(player.minutes == player.ceiling >= player.recent for player in made.values())


def test_the_minutes_command_scores_each_step_against_the_one_before_and_the_last_five(paths: Paths) -> None:
    run("db", "copy")
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        by_season, by_last_five, recent, ours = walk_each(
            db,
            MONDAY,
            SUNDAY,
            AFTERNOON,
            [season_average, last_five, recent_minutes(registry), baseline_minutes(registry)],
            [MINUTES],
        )
    lines = run("backtest", "minutes", "--from", "2025-01-13", "--to", "2025-01-19").splitlines()

    def scored(name: str, rows: list) -> str:  # type: ignore[type-arg]
        return (
            f"  {name:<16}{10:>7,} projected. Mean absolute error {mean(rows, absolute_error):.3f}, "
            f"bias {mean(rows, signed_error):+.3f}."
        )

    def compared(new: str, old: str, new_rows: list, old_rows: list) -> str:  # type: ignore[type-arg]
        found = compare_by_date(new_rows, old_rows, absolute_error)
        assert found is not None
        return (
            f"    {new.capitalize()} against {old}, on the 10 both projected: {found.difference:+.3f} "
            f"({found.low:+.3f} to {found.high:+.3f} in 90% of resamples of the dates). Better in "
            f"{found.wins:.1%} of them."
        )

    assert lines == [
        "Walked 2025-01-13 to 2025-01-19 at the afternoon cutoff: 2 games on 2 dates, with feature set "
        f"{registry.feature_set_id}.",
        "Minutes, for each player who played:",
        scored("season average", by_season.rows),
        scored("last five games", by_last_five.rows),
        scored("recent minutes", recent.rows),
        compared("recent minutes", "last five games", recent.rows, by_last_five.rows),
        scored("the baseline", ours.rows),
        compared("the baseline", "recent minutes", ours.rows, recent.rows),
        compared("the baseline", "last five games", ours.rows, by_last_five.rows),
        "  2 times the baseline projected a rostered player who then didn't play. Those are left out.",
    ]


def test_the_tune_command_can_list_a_features_settings_by_the_baselines_minutes(paths: Paths) -> None:
    run("db", "copy")
    asked = ("backtest", "tune", "B1", "--from", "2025-01-13", "--to", "2025-01-19", "--by", "minutes")
    lines = run(*asked, "--half-life", "2,8,none").splitlines()
    assert lines[:3] == [
        "Tried 3 settings of B1 over 2025-01-13 to 2025-01-19 at the afternoon cutoff: 2 games on 2 dates.",
        "The baseline's mean absolute error under each, the best on the minutes first:",
        "     half_life_games           minutes",
    ]
    assert sorted(line.split()[0] for line in lines[3:6]) == ["2", "8", "none"]
    errors = [float(line.split()[1]) for line in lines[3:6]]
    assert errors == sorted(errors)
    assert [line.endswith("   the registry's") for line in lines[3:6]].count(True) == 1
    assert lines[6].startswith("Minutes: ")


def test_the_minutes_command_says_plainly_what_it_cannot_do(paths: Paths) -> None:
    run("db", "copy")
    message = run("backtest", "minutes", "--from", "2025-03-01", "--to", "2025-03-07", code=1)
    assert "No finished regular season game from 2025-03-01 to 2025-03-07 is in the database." in message
    message = run(
        "backtest", "minutes", "--from", "2025-01-13", "--to", "2025-01-19", "--run", "noon", code=1
    )
    assert "There is no noon run." in message
