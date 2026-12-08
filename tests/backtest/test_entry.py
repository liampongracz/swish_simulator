"""The chance of entering walked forward and scored against a player's own share of games entered."""

from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.backtest import compare_by_date, log_loss, walk_each
from swish.backtest.baseline import lopsided_games
from swish.backtest.entry import ALWAYS, chance_of_entering, deep_bench, entered_share
from swish.backtest.scoring import calibration, calibration_by_group
from swish.backtest.walk import AFTERNOON, ENTERED, results
from swish.cli import app
from swish.common import Paths
from swish.db import visit
from swish.features import read_registry
from tests.backtest.test_baseline import run
from tests.backtest.test_walk import add_game
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_player_game,
    add_roster_spell,
    eastern,
    repo_registry,
)
from tests.features.test_team_strength import settings
from tests.helpers import repo_paths

# Six players a team. The sixth of each sits by the coach's decision in every second game.
ROSTER = {LAKERS: (11, 12, 13, 14, 15, 16), NUGGETS: (21, 22, 23, 24, 25, 26)}
SIXTH, DENVERS_SIXTH, FIFTH = 16, 26, 15
MONDAY, WEDNESDAY, SUNDAY = date(2025, 1, 13), date(2025, 1, 15), date(2025, 1, 19)
MONDAY_GAME, WEDNESDAY_GAME = "0022400501", "0022400503"


@pytest.fixture
def paths(home: Path) -> Paths:
    """Three weeks of the 2024-25 season, six players a team, each playing 30 minutes when he plays.

    3, 7 January   Everyone plays.
    5, 9 January   Each team's sixth man dresses and sits by the coach's decision.
    Monday         Everyone plays.
    Wednesday      The sixth men sit again, and the Lakers' fifth man is inactive.
    """
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    paths = repo_paths(home)
    for team, players in ROSTER.items():
        for player in players:
            add_roster_spell(paths, player, team, eastern(date(2024, 10, 1), 12))
    for game_id, day, sixth_sits in (
        ("0022400440", date(2025, 1, 3), False),
        ("0022400450", date(2025, 1, 5), True),
        ("0022400460", date(2025, 1, 7), False),
        ("0022400475", date(2025, 1, 9), True),
        (MONDAY_GAME, MONDAY, False),
        (WEDNESDAY_GAME, WEDNESDAY, True),
    ):
        add_game(paths, game_id, day, LAKERS, NUGGETS)
        for team, players in ROSTER.items():
            for player in players:
                if player == FIFTH and game_id == WEDNESDAY_GAME:
                    add_player_game(paths, game_id, player, team, status="inactive")
                elif sixth_sits and player in (SIXTH, DENVERS_SIXTH):
                    add_player_game(
                        paths, game_id, player, team, status="dnp_coach", reason="DNP - Coach's Decision"
                    )
                else:
                    add_player_game(
                        paths, game_id, player, team, starter=player not in (SIXTH, DENVERS_SIXTH)
                    )
    return paths


def test_whether_a_player_entered_is_read_for_those_who_were_available(paths: Paths) -> None:
    with visit(paths) as db:
        happened = results(db, [WEDNESDAY_GAME], [ENTERED])
    # The sixth men sat, which is not entering. The Lakers' fifth man wasn't available, and has none.
    assert happened[WEDNESDAY_GAME, ENTERED, SIXTH] == (LAKERS, 0.0)
    assert happened[WEDNESDAY_GAME, ENTERED, DENVERS_SIXTH] == (NUGGETS, 0.0)
    assert happened[WEDNESDAY_GAME, ENTERED, 11] == (LAKERS, 1.0)
    assert (WEDNESDAY_GAME, ENTERED, FIFTH) not in happened and len(happened) == 11


def test_a_player_is_given_the_leagues_chance_for_his_rank_and_how_often_he_entered(paths: Paths) -> None:
    # Hardly pulled, a cell's chance is its own count. Before Monday a sixth man who had entered half
    # his games was available four times at rank 6, and entered twice.
    registry = read_registry(settings(B1={"entry_k": 1e-6}))
    with visit(paths) as db:
        [walked] = walk_each(db, MONDAY, MONDAY, AFTERNOON, [chance_of_entering(registry)], [ENTERED])
    rows = {row.player_id: row for row in walked.of(ENTERED)}
    assert len(rows) == 12 and all(row.actual == 1.0 for row in rows.values())
    assert rows[SIXTH].group == "50_to_74" and rows[11].group == "95_or_more"
    # He stands a little above sixth, for the chance that a teammate ahead of him sits, and the
    # players at rank 5 had always entered: so his chance is the half, or a touch more.
    assert 0.5 <= rows[SIXTH].projected < 0.55
    assert rows[SIXTH].projected == rows[DENVERS_SIXTH].projected
    assert rows[11].projected == pytest.approx(1.0, abs=1e-3)


def test_the_reference_is_a_players_own_share_and_the_deep_bench_are_marked(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        own, deep = walk_each(
            db, MONDAY, SUNDAY, AFTERNOON, [entered_share(registry), deep_bench(registry)], [ENTERED]
        )
    monday = {row.player_id: row.projected for row in own.of(ENTERED) if row.game_id == MONDAY_GAME}
    # Of his four games the newest counts most, at B1's half-life of 8: in, out, in, out.
    weights = [0.5 ** (age / 8) for age in (3, 2, 1, 0)]
    assert monday[SIXTH] == pytest.approx((weights[0] + weights[2]) / sum(weights), abs=1e-6)
    assert monday[11] == 1.0
    # The two sixth men are the ones who don't always enter, each night.
    marked = {(row.game_id, row.player_id) for row in deep.of(ENTERED)}
    assert marked == {
        (game, player) for game in (MONDAY_GAME, WEDNESDAY_GAME) for player in (SIXTH, DENVERS_SIXTH)
    }
    assert all(row.projected < ALWAYS for row in deep.of(ENTERED))
    # The inactive fifth man was projected and has no result.
    assert own.not_played[ENTERED] == 1 and len(own.of(ENTERED)) == 23


def test_no_chance_is_given_when_the_registry_switches_it_off(paths: Paths) -> None:
    registry = read_registry(settings(B1={"enter_by_rank": 0.0}))
    with visit(paths) as db:
        [walked] = walk_each(db, MONDAY, MONDAY, AFTERNOON, [chance_of_entering(registry)], [ENTERED])
    assert walked.of(ENTERED) == [] and walked.missing[ENTERED] == 12


def test_the_entry_command_scores_the_chance_against_a_players_own_share(paths: Paths) -> None:
    run("db", "copy")
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        reference, ours, fringe, by_rank, apart = walk_each(
            db,
            MONDAY,
            SUNDAY,
            AFTERNOON,
            [
                entered_share(registry),
                chance_of_entering(registry),
                deep_bench(registry),
                chance_of_entering(registry, blowouts=False),
                lopsided_games(registry, ENTERED),
            ],
            [ENTERED],
        )
    theirs, mine = reference.of(ENTERED), ours.of(ENTERED)
    lines = run("backtest", "entry", "--from", "2025-01-13", "--to", "2025-01-19").splitlines()

    def scored(name: str, rows: list) -> str:  # type: ignore[type-arg]
        loss = sum(log_loss(row) for row in rows) / len(rows)
        given = sum(row.projected for row in rows) / len(rows)
        happened = sum(row.actual for row in rows) / len(rows)
        return (
            f"  {name:<18}{len(rows):>7,} projected. Log loss {loss:.4f}. The mean chance given was "
            f"{given:.1%}, and {happened:.1%} entered."
        )

    assert lines[:4] == [
        "Walked 2025-01-13 to 2025-01-19 at the afternoon cutoff: 2 games on 2 dates, with feature set "
        f"{registry.feature_set_id}.",
        "Entered, for each rostered player who was available:",
        scored("his own share", theirs),
        scored("the baseline", mine),
    ]
    # 23 were available over the two nights, and the two sixth men sat on Wednesday.
    assert "     23 projected." in lines[3] and lines[3].endswith("and 91.3% entered.")
    compared = compare_by_date(mine, theirs, log_loss)
    assert compared is not None
    assert lines[4].startswith(
        f"  The baseline against his own share, on the 23 both projected: {compared.difference:+.4f} ("
    )
    assert lines[5] == (
        "The same, for the 4 who don't always enter. Each had entered under 95% of the games he was "
        "available for:"
    )
    deep = {(row.game_id, row.player_id) for row in fringe.of(ENTERED)}
    assert lines[6] == scored(
        "his own share", [row for row in theirs if (row.game_id, row.player_id) in deep]
    )
    assert lines[7] == scored("the baseline", [row for row in mine if (row.game_id, row.player_id) in deep])
    assert lines[7].endswith("and 50.0% entered.")
    place = lines.index(
        "The baseline's chance, against how often those players entered, by how often they had:"
    )
    groups = calibration_by_group(mine)
    assert [line.split()[0] for line in lines[place + 2 : place + 2 + len(groups)]] == [
        group.group for group in groups
    ]
    assert {group.group for group in groups} == {"50_to_74", "95_or_more"}
    assert lines[place + 2 + len(groups)] == "And by the size of the chance:"
    # The registry moves a deep reserve's chance for the chance of a blowout, so the baseline is set
    # against the chance by rank alone, on those who don't always enter.
    last = place + 4 + len(groups) + len(calibration(mine))
    rank_deep = [row for row in by_rank.of(ENTERED) if (row.game_id, row.player_id) in deep]
    lopsided = {(row.game_id, row.player_id) for row in apart.of(ENTERED)} & deep
    assert lines[last : last + 3] == [
        "The baseline moves a deep reserve's chance for the chance of a blowout. Against the chance by "
        "rank alone, for those who don't always enter:",
        scored("rank alone", rank_deep),
        lines[7],
    ]
    assert lines[last + 3].startswith("  The baseline against rank alone, on the 4 both projected: ")
    # Neither game was expected to end 8 points apart.
    assert not lopsided
    assert lines[last + 4 :] == [
        "The same, for the 0 of them in games the baseline expected to end 8 points apart or more:",
        "  None in these games.",
    ]


def test_the_entry_command_scores_the_lopsided_games_on_their_own(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    run("db", "copy")
    # These made-up games have no ratings, so none is expected to end far apart. Here every game
    # counts as one: the marker is put on each player who doesn't always enter.
    monkeypatch.setattr("swish.backtest.cli.lopsided_games", lambda registry, target: deep_bench(registry))
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        ours, fringe, by_rank = walk_each(
            db,
            MONDAY,
            SUNDAY,
            AFTERNOON,
            [
                chance_of_entering(registry),
                deep_bench(registry),
                chance_of_entering(registry, blowouts=False),
            ],
            [ENTERED],
        )
    lines = run("backtest", "entry", "--from", "2025-01-13", "--to", "2025-01-19").splitlines()
    place = lines.index(
        "The same, for the 4 of them in games the baseline expected to end 8 points apart or more:"
    )
    assert len(lines) == place + 4
    assert lines[place + 1 : place + 3] == lines[place - 3 : place - 1]
    assert lines[place + 1].startswith("  rank alone") and lines[place + 2].startswith("  the baseline")
    assert lines[place + 3].startswith("  The baseline against rank alone, on the 4 both projected: ")
    # No team here has nine players, so nobody is deep enough to be moved, and the two are the same.
    deep = {(row.game_id, row.player_id) for row in fringe.of(ENTERED)}
    assert [row.projected for row in ours.of(ENTERED) if (row.game_id, row.player_id) in deep] == [
        row.projected for row in by_rank.of(ENTERED) if (row.game_id, row.player_id) in deep
    ]


def test_the_entry_command_says_plainly_what_it_cannot_do(paths: Paths) -> None:
    run("db", "copy")
    none = run("backtest", "entry", "--from", "2025-02-01", "--to", "2025-02-02", code=1)
    assert "No finished regular season game from 2025-02-01 to 2025-02-02 is in the database." in none


def test_the_tune_command_can_list_a_features_settings_by_the_chance_of_entering(paths: Paths) -> None:
    run("db", "copy")
    lines = run(
        "backtest", "tune", "B1", "--from", "2025-01-13", "--to", "2025-01-19", "--by", "entered",
        "--set", "entry_k=5,50",
    ).splitlines()  # fmt: skip
    assert lines[:3] == [
        "Tried 2 settings of B1 over 2025-01-13 to 2025-01-19 at the afternoon cutoff: 2 games on 2 dates.",
        "The chance of entering's log loss under each, the best on the entered first:",
        f"  {'entry_k':>18}{'entered':>18}",
    ]
    assert sorted(line.split()[0] for line in lines[3:5]) == ["5", "50"]
