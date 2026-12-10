"""The baseline's box score lines walked forward and scored against the naive references."""

from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.backtest import walk_each
from swish.backtest.stats import LEAGUE_PRIOR, STAT_TARGETS, baseline_lines, line_steps, new_players
from swish.backtest.walk import AFTERNOON, MINUTES, PLAYER_TARGETS
from swish.cli import app
from swish.common import Paths
from swish.db import visit
from swish.features import build_context, read_registry
from swish.features.box_rates import AGE_PRIOR, ROLE_PRIOR, SIZE_PRIOR, SLOT_PRIOR
from swish.models import player_lines
from tests.backtest.test_baseline import run, use
from tests.backtest.test_walk import add_game
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_box_line,
    add_player,
    add_player_season,
    add_roster_spell,
    eastern,
    repo_registry,
)
from tests.features.test_team_strength import settings
from tests.helpers import repo_paths

LEBRON, AUSTIN, RUI = 11, 12, 13
NIKOLA, JAMAL, AARON = 21, 22, 23
ROSTER = {LAKERS: (LEBRON, AUSTIN, RUI), NUGGETS: (NIKOLA, JAMAL, AARON)}
# Rui and Aaron played no game of last season.
NEW = {RUI, AARON}
MONDAY, WEDNESDAY, SUNDAY = date(2025, 1, 13), date(2025, 1, 15), date(2025, 1, 19)
MONDAY_GAME, WEDNESDAY_GAME = "0022400501", "0022400503"
WEEK = ("--from", "2025-01-13", "--to", "2025-01-19")
# What each does in 30 minutes of every game: points, rebounds, assists, threes, steals, blocks and
# turnovers. LeBron scores 6 more on Wednesday.
BOX = {
    LEBRON: (24, 9, 9, 3, 2, 1, 4),
    AUSTIN: (18, 3, 6, 3, 1, 0, 2),
    RUI: (12, 6, 1, 2, 0, 1, 1),
    NIKOLA: (27, 12, 9, 1, 1, 1, 3),
    JAMAL: (21, 3, 6, 3, 1, 0, 2),
    AARON: (15, 6, 3, 1, 1, 1, 1),
}


def line(paths: Paths, game_id: str, player: int, team: int, more_points: int = 0) -> None:
    points, rebounds, assists, threes, steals, blocks, turnovers = BOX[player]
    add_box_line(
        paths, game_id, player, team, 30,
        points=points + more_points, rebounds=rebounds, assists=assists, threes=threes, steals=steals,
        blocks=blocks, turnovers=turnovers,
    )  # fmt: skip


@pytest.fixture
def paths(home: Path) -> Paths:
    """A game of last March, then two weeks of the 2024-25 season, three players a team: two games
    the week before, and one on Monday and one on Wednesday of the week walked."""
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    paths = repo_paths(home)
    for team, players in ROSTER.items():
        for player in players:
            add_roster_spell(paths, player, team, eastern(date(2023, 10, 1), 12))
    add_game(paths, "0022300900", date(2024, 3, 5), LAKERS, NUGGETS, season=2023)
    games = (
        ("0022400460", date(2025, 1, 7)),
        ("0022400475", date(2025, 1, 9)),
        (MONDAY_GAME, MONDAY),
        (WEDNESDAY_GAME, WEDNESDAY),
    )
    for game_id, day in games:
        add_game(paths, game_id, day, LAKERS, NUGGETS)
    for team, players in ROSTER.items():
        for player in players:
            if player not in NEW:
                line(paths, "0022300900", player, team)
            for game_id, _ in games:
                extra = 6 if (player, game_id) == (LEBRON, WEDNESDAY_GAME) else 0
                line(paths, game_id, player, team, extra)
    return paths


def test_the_baselines_lines_are_what_the_model_makes_of_each_games_context(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        [ours] = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [baseline_lines(registry)], PLAYER_TARGETS)
        context = build_context(db, paths, registry, WEDNESDAY_GAME, eastern(WEDNESDAY, 17), cached=False)
    # Seven statistics for six players in each of two games, and no minutes: those have their own
    # command.
    assert (ours.games, ours.dates, len(ours.rows)) == (2, 2, 2 * 6 * 7)
    assert {row.target for row in ours.rows} == set(STAT_TARGETS)
    wednesday = {
        (row.player_id, row.target): (row.projected, row.actual)
        for row in ours.rows
        if row.game_id == WEDNESDAY_GAME
    }
    made = player_lines(context)
    assert wednesday == {
        (made_line.player_id, stat): (count, BOX[made_line.player_id][STAT_TARGETS.index(stat)] + extra)
        for made_line in made
        for stat, count in made_line.counts.items()
        for extra in [6 if (made_line.player_id, stat) == (LEBRON, "points") else 0]
    }
    # Each has done the same in every game, so a rate is pulled only toward the league's: LeBron,
    # who scores more than most, is projected a little under his 24 a game for the minutes he gets.
    lebron = next(made_line for made_line in made if made_line.player_id == LEBRON)
    rate = context.number("C12", "points_per_minute", team_id=LAKERS, player_id=LEBRON)
    assert rate is not None and 0.65 < rate < 0.8
    assert lebron.counts["points"] == pytest.approx(lebron.minutes * rate)


def test_new_players_are_those_with_no_game_of_an_earlier_season(paths: Paths) -> None:
    with visit(paths) as db:
        [new] = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [new_players], [MINUTES])
    assert {(row.game_id, row.player_id) for row in new.rows} == {
        (game, player) for game in (MONDAY_GAME, WEDNESDAY_GAME) for player in NEW
    }
    assert {row.projected for row in new.rows} == {1.0}
    # One of them has the totals of an earlier season on file, as a veteran has of the seasons
    # before the box scores start. He is no longer new.
    add_player_season(paths, RUI, 2023, 1800.0)
    with visit(paths) as db:
        [new] = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [new_players], [MINUTES])
    assert {row.player_id for row in new.rows} == NEW - {RUI}


def test_the_stats_command_scores_each_statistic_against_the_season_average_and_the_last_five(
    paths: Paths,
) -> None:
    run("db", "copy")
    lines = run("backtest", "stats", *WEEK).splitlines()
    registry = read_registry(repo_registry())
    assert lines[0] == (
        "Walked 2025-01-13 to 2025-01-19 at the afternoon cutoff: 2 games on 2 dates, with feature set "
        f"{registry.feature_set_id}."
    )
    # Each statistic has a heading, a scored line for each reference and each step of the lines, each
    # step after the first against the one before, and the baseline against the two references.
    steps = len(line_steps(repo_registry(), "the baseline"))
    each = 4 + 2 * steps
    assert [lines[place] for place in range(1, 1 + 7 * each, each)] == [
        f"{stat.capitalize()}, for each player who played:" for stat in STAT_TARGETS
    ]
    points = lines[2 : 1 + each]
    scored = [one for one in points if " projected. Mean absolute error " in one]
    assert [one.split()[:2] for one in scored[:2]] == [["season", "average"], ["last", "five"]]
    assert scored[-1].split()[:2] == ["the", "baseline"] and len(scored) == 2 + steps
    assert all(" 12 projected. " in one for one in scored)
    # Everyone scored his usual but LeBron on Wednesday, so the references miss by 6 once in 12.
    assert "Mean absolute error 0.500, bias -0.500." in points[0]
    assert points[-2].startswith("  The baseline against season average, on the 12 both projected: ")
    assert points[-1].startswith("  The baseline against last five games, on the 12 both projected: ")
    # No one was away, and the two with no game of last season played both games.
    after = 1 + 7 * each
    assert lines[after] == (
        "The same, for the 0 times players in their first five games back from an absence of three "
        "games or more played:"
    )
    assert lines[after + 1] == "  None in these games."
    assert lines[after + 2] == "The same, for the 4 times players with no game of an earlier season played:"
    assert lines[after + 3] == "Points:"
    assert all(" 4 projected. Mean absolute error " in one for one in lines[after + 4 : after + 6])
    assert len(lines) == after + 3 + 7 * each


def rookies_on_file(paths: Paths) -> None:
    """Put Rui on file as the fourth pick of the last draft, with the totals of the season before, in
    which a fourth pick did half of what the league did for each minute."""
    add_player(paths, RUI, pick=4, born=date(2003, 6, 1), draft_year=2024)
    add_player(paths, 301, pick=4, born=date(2002, 6, 1), draft_year=2023)
    add_player(paths, 300, pick=20, born=date(1994, 6, 1), draft_year=2014)
    for player, minutes, count in ((301, 1000, 250), (300, 3000, 1750)):
        add_player_season(
            paths, player, 2023, minutes, age=21 if player == 301 else 29,
            points=count, rebounds=count, assists=count, threes=count, steals=count, blocks=count,
            turnovers=count,
        )  # fmt: skip


def test_the_lines_are_built_up_a_prior_at_a_time(paths: Paths) -> None:
    rookies_on_file(paths)
    on, off = (
        settings(C12={SLOT_PRIOR: 1, SIZE_PRIOR: 0, AGE_PRIOR: 0, ROLE_PRIOR: 0}),
        settings(C12={SLOT_PRIOR: 0, SIZE_PRIOR: 0, AGE_PRIOR: 0, ROLE_PRIOR: 0}),
    )
    # With every prior off the baseline is the only step.
    assert [name for name, _ in line_steps(off, "the baseline")] == ["the baseline"]
    steps = line_steps(on, "the baseline")
    assert [name for name, _ in steps] == [LEAGUE_PRIOR, "the baseline"]
    # Each prior the registry uses is a step, in the order they are added, and the last is the
    # baseline.
    both = line_steps(
        settings(C12={SLOT_PRIOR: 1, SIZE_PRIOR: 1, AGE_PRIOR: 0, ROLE_PRIOR: 0}), "the baseline"
    )
    assert [name for name, _ in both] == [LEAGUE_PRIOR, "draft slot", "the baseline"]
    only_size = line_steps(
        settings(C12={SLOT_PRIOR: 0, SIZE_PRIOR: 1, AGE_PRIOR: 0, ROLE_PRIOR: 0}), "the baseline"
    )
    assert [name for name, _ in only_size] == [LEAGUE_PRIOR, "the baseline"]
    every = line_steps(
        settings(C12={SLOT_PRIOR: 1, SIZE_PRIOR: 1, AGE_PRIOR: 1, ROLE_PRIOR: 0}), "the baseline"
    )
    assert [name for name, _ in every] == [LEAGUE_PRIOR, "draft slot", "size", "the baseline"]
    all_four = line_steps(
        settings(C12={SLOT_PRIOR: 1, SIZE_PRIOR: 1, AGE_PRIOR: 1, ROLE_PRIOR: 1}), "the baseline"
    )
    assert [name for name, _ in all_four] == [LEAGUE_PRIOR, "draft slot", "size", "age", "the baseline"]
    with visit(paths) as db:
        league, ours, without = walk_each(
            db,
            MONDAY,
            SUNDAY,
            AFTERNOON,
            [*(projector for _, projector in steps), baseline_lines(read_registry(off))],
            PLAYER_TARGETS,
        )
    # The first step is the registry with the slot prior off.
    assert league.rows == without.rows
    # The slot prior moves the rookie on file, down toward half the league's rate, and no one else.
    moved = {
        (mine.player_id, mine.target)
        for mine, theirs in zip(ours.rows, league.rows, strict=True)
        if mine.projected != theirs.projected
    }
    assert moved == {(RUI, stat) for stat in STAT_TARGETS}
    assert all(
        mine.projected < theirs.projected
        for mine, theirs in zip(ours.rows, league.rows, strict=True)
        if mine.player_id == RUI
    )


def test_the_stats_command_shows_the_league_prior_beside_the_baseline_where_the_slot_prior_is_used(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    rookies_on_file(paths)
    run("db", "copy")
    use(monkeypatch, settings(C12={SLOT_PRIOR: 1, SIZE_PRIOR: 0, AGE_PRIOR: 0, ROLE_PRIOR: 0}))
    lines = run("backtest", "stats", *WEEK).splitlines()
    points = lines[2:9]
    assert [" ".join(one.split()[:2]) for one in points[:4]] == [
        "season average",
        "last five",
        "league prior",
        "the baseline",
    ]
    assert points[4].startswith("  The baseline against league prior, on the 12 both projected: ")
    assert points[5].startswith("  The baseline against season average, on the 12 both projected: ")
    assert len(lines) == 4 + 14 * 8
    use(monkeypatch, settings(C12={SLOT_PRIOR: 0, SIZE_PRIOR: 0, AGE_PRIOR: 0, ROLE_PRIOR: 0}))
    lines = run("backtest", "stats", *WEEK).splitlines()
    assert not [one for one in lines if "league prior" in one]
    assert len(lines) == 4 + 14 * 6
    # With both priors there is a step for each, each against the one before.
    use(monkeypatch, settings(C12={SLOT_PRIOR: 1, SIZE_PRIOR: 1, AGE_PRIOR: 0, ROLE_PRIOR: 0}))
    lines = run("backtest", "stats", *WEEK).splitlines()
    assert [" ".join(one.split()[:2]) for one in lines[2:10]] == [
        "season average",
        "last five",
        "league prior",
        "draft slot",
        "Draft slot",
        "the baseline",
        "The baseline",
        "The baseline",
    ]
    assert lines[6].startswith("  Draft slot against league prior, on the 12 both projected: ")
    # Nobody on file has a height, so size adds nothing here, and the command says so.
    assert lines[8].startswith("  The baseline projected just what draft slot did, for all 12: ")
    assert len(lines) == 4 + 14 * 10


def test_the_stats_command_says_when_a_step_projected_just_what_the_one_before_did(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No season's totals are on file, so the draft slot has no rookie to go on and changes nothing.
    run("db", "copy")
    use(monkeypatch, settings(C12={SLOT_PRIOR: 1, SIZE_PRIOR: 0, AGE_PRIOR: 0, ROLE_PRIOR: 0}))
    lines = run("backtest", "stats", *WEEK).splitlines()
    assert lines[6] == (
        "  The baseline projected just what league prior did, for all 12: what it adds had nothing "
        "to go on in these games, or is switched off."
    )
    # It is still set against the two references.
    assert lines[7].startswith("  The baseline against season average, on the 12 both projected: ")
    assert len([one for one in lines if "projected just what" in one]) == 14


def test_the_tune_command_can_list_a_features_settings_by_a_statistic(paths: Paths) -> None:
    run("db", "copy")
    # The registry's own two numbers are among those tried, whatever they are, with one other of each.
    tuned = repo_registry().features["C12"].tuned
    points_k, prior_k = f"{tuned['points_k']:g}", f"{tuned['prior_k']:g}"
    asked = ("backtest", "tune", "C12", *WEEK, "--by", "points")
    lines = run(*asked, "--set", f"points_k=7,{points_k}", "--set", f"prior_k=0,{prior_k}").splitlines()
    assert lines[0] == (
        "Tried 4 settings of C12 over 2025-01-13 to 2025-01-19 at the afternoon cutoff: 2 games on 2 dates."
    )
    assert lines[2].split()[:3] == ["points_k", "prior_k", "points"]
    assert set(lines[2].split()[2:]) == set(STAT_TARGETS)
    tried = [tuple(one.split()[:2]) for one in lines[3:7]]
    assert sorted(tried) == sorted([(points_k, "0"), (points_k, prior_k), ("7", "0"), ("7", prior_k)])
    errors = [float(one.split()[2]) for one in lines[3:7]]
    assert errors == sorted(errors)
    [registrys] = [one for one in lines[3:7] if one.endswith("   the registry's")]
    assert registrys.split()[:2] == [points_k, prior_k]
    # The pull of points is its own: the other statistics' errors don't move with it.
    by_setting = {tuple(one.split()[:2]): one.split()[3:9] for one in lines[3:7]}
    assert by_setting["7", prior_k] == by_setting[points_k, prior_k]
    # Each statistic has a k of its own, so there is no one k to try.
    assert "C12 has no number called k." in run(*asked, "--k", "30,250", code=1)


def test_the_stats_command_says_plainly_what_it_cannot_do(paths: Paths) -> None:
    run("db", "copy")
    message = run("backtest", "stats", "--from", "2025-03-01", "--to", "2025-03-07", code=1)
    assert "No finished regular season game from 2025-03-01 to 2025-03-07 is in the database." in message
    assert "There is no noon run." in run("backtest", "stats", *WEEK, "--run", "noon", code=1)
