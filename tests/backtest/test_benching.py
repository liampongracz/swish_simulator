"""Scoring when a team empties its bench, and its fourth quarter, on made-up games."""

from datetime import date
from pathlib import Path

import pytest

from swish.backtest.benching import EVERY, apart_of, league_chance, left_of, margin_of, walk_benches
from swish.backtest.errors import BacktestError
from swish.backtest.rotation import rotation_registry
from swish.common import Paths
from swish.db import visit
from swish.features import Registry
from swish.features.rotations import LEADING, TRAILING, emptied_table
from tests.backtest.test_baseline import run
from tests.backtest.test_rotation import BENCH, FIVES
from tests.features.helpers import (
    CELTICS,
    LAKERS,
    NUGGETS,
    add_chance,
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
# Each team's last three players, who come on only when the bench is emptied.
DEEP = {LAKERS: (18, 19, 20), NUGGETS: (28, 29, 30), CELTICS: (38, 39, 40)}
FOURTH, RESERVES_ON = 2160.0, 420.0
# In a blowout the team ahead empties its bench with five minutes left and the one behind with three.
AHEAD_EMPTIES, BEHIND_EMPTIES = 2580.0, 2700.0


def night(team_id: int, emptied: float | None = None) -> Stretches:
    """A team's night: each quarter the five start, and the two reserves come on for the fourth
    and fifth starters seven minutes in. With ``emptied`` its last five play from that second."""
    five, reserves = FIVES[team_id], BENCH[team_id]
    stretches = [
        stretch
        for quarter in range(4)
        for stretch in ((quarter * 720.0, five), (quarter * 720.0 + RESERVES_ON, (*five[:3], *reserves)))
    ]
    if emptied is None:
        return stretches
    return [*(one for one in stretches if one[0] < emptied), (emptied, (*reserves, *DEEP[team_id]))]


def play(paths: Paths, game_id: str, day: date, away: int, home: int, *, blowout: bool = False) -> None:
    """A finished game with its box score and its score. In a blowout the home team is 20 up
    from the start of the fourth quarter, and both teams empty their benches."""
    with batch(paths):
        add_game(paths, game_id, day, away, home, score=(90, 110) if blowout else (100, 104))
        ends = {home: AHEAD_EMPTIES, away: BEHIND_EMPTIES} if blowout else {}
        margins = [(FOURTH, 20)] if blowout else []
        add_rotation(
            paths, game_id, night(home, ends.get(home)), night(away, ends.get(away)), margins=margins
        )
        add_chance(paths, game_id, 1, home, away, FIVES[home][0], stint=0)
        if blowout:
            add_chance(
                paths, game_id, 2, home, away, FIVES[home][0], stint=0, start_seconds=FOURTH, start_margin=20
            )
        for team_id in (home, away):
            end = ends.get(team_id, 2880.0)
            garbage = int(2880.0 - end)
            for player_id in FIVES[team_id][:3]:
                add_player_game(paths, game_id, player_id, team_id, seconds=2880 - garbage)
            late = int(min(end - FOURTH, RESERVES_ON))
            for player_id in FIVES[team_id][3:]:
                add_player_game(paths, game_id, player_id, team_id, seconds=3 * 420 + late)
            for player_id in BENCH[team_id]:
                on = 3 * 300 + int(2880.0 - FOURTH - late)
                add_player_game(paths, game_id, player_id, team_id, seconds=on, starter=False)
            for player_id in DEEP[team_id]:
                if garbage:
                    add_player_game(paths, game_id, player_id, team_id, seconds=garbage, starter=False)
                else:
                    add_player_game(
                        paths,
                        game_id,
                        player_id,
                        team_id,
                        status="dnp_coach",
                        reason="DNP - Coach's Decision",
                    )


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Paths:
    """Six rounds of the three teams, every second one of blowouts, built once for the file."""
    paths = database(tmp_path_factory.mktemp("benching") / "NBA_SIM")
    with batch(paths):
        for team_id in FIVES:
            for player_id in (*FIVES[team_id], *BENCH[team_id], *DEEP[team_id]):
                add_player(paths, player_id)
                add_roster_spell(paths, player_id, team_id, eastern(date(2025, 10, 1), 12))
        days = iter(range(2, 20))
        for place in range(6):
            for visitor, host in ((LAKERS, NUGGETS), (NUGGETS, CELTICS), (CELTICS, LAKERS)):
                game_id = f"00225001{place}{visitor % 10}"
                play(paths, game_id, date(2026, 1, next(days)), visitor, host, blowout=place % 2 == 1)
    return paths


@pytest.fixture
def paths(built: Paths, home: Path) -> Paths:
    """The test's own copy of those games, to which it adds tonight's."""
    return copy_of(built, home)


def registry() -> Registry:
    """Stage 1, the rotations and the bench. A cell of the bench's table is pulled toward its
    margin's share by one step and not by 50: nine made-up blowouts are all there is to count."""
    features = repo_registry()
    features.features["B9"] = features.features["B9"].model_copy(update={"k": 1.0})
    return rotation_registry(features, also=("B9",))


def test_the_bench_is_built_beside_stage_1_and_the_rotations() -> None:
    stage_2 = [one.feature_id for one in registry().at_stage(2) if one.settings.stage == 2]
    assert stage_2 == ["B13", "B9"] or stage_2 == ["B9", "B13"]


def test_the_groups_are_said_in_words() -> None:
    assert apart_of(0) == apart_of(-9) == "0 to 9 apart"
    assert apart_of(15) == "15 to 19 apart" and apart_of(-31) == "25 or more apart"
    assert (
        margin_of(LEADING, 0) == "leading by 15 to 19" and margin_of(TRAILING, 3) == "trailing by 30 or more"
    )
    assert left_of(0) == "0 to 2 minutes left" and left_of(6) == "18 minutes or more left"


def test_one_chance_for_every_step_is_the_leagues_share() -> None:
    table = emptied_table({(LEADING, 1, 0): (30, 3), (TRAILING, 2, 4): (70, 2)}, 0)
    assert league_chance(table) == pytest.approx(0.05, abs=1e-6)
    assert league_chance(emptied_table({}, 50)) == 0.0


def test_a_blowout_is_scored_along_its_margin(paths: Paths) -> None:
    play(paths, TONIGHT, DAY, LAKERS, NUGGETS, blowout=True)
    with visit(paths) as db:
        benched = walk_benches(db, DAY, DAY, "pre_tip", registry(), holdout=True)
    assert (benched.games, benched.dates, benched.teams, benched.emptied) == (1, 1, 2, 2)
    assert (benched.without_stints, benched.without_table, benched.without_library) == (0, 0, 0)
    # Denver is 20 up from step 72 and empties its bench at step 86: 15 steps at risk. The Lakers
    # empty theirs at step 90: 19.
    assert benched.when.rows[DAY] == 34
    ahead, behind = benched.by_margin["leading by 20 to 24"], benched.by_margin["trailing by 20 to 24"]
    assert (ahead.rows, ahead.happened, behind.rows, behind.happened) == (15, 1, 19, 1)
    assert set(benched.by_margin) == {"leading by 20 to 24", "trailing by 20 to 24"}
    late, later = benched.by_time["4 to 6 minutes left"], benched.by_time["2 to 4 minutes left"]
    assert (late.rows, late.happened, later.rows, later.happened) == (6, 1, 2, 1)
    assert benched.by_time["6 to 9 minutes left"].happened == 0
    # Every blowout before tonight's went the same way, so the table knows when: it beats one
    # chance for every step, and expects about the two benches that were emptied.
    assert benched.when.players[DAY] < benched.when.league[DAY]
    assert ahead.players + behind.players == pytest.approx(2.0, abs=1.0)
    # The templates have no garbage time in them: a rotation in which the bench was emptied ends
    # as the team's usual night does. With the bench emptied along tonight's margin they are closer.
    group = "20 to 24 apart"
    fourth, minutes = benched.fourth[group], benched.regulars[group]
    assert fourth.rows[DAY] == 2 * 10 * 24 == benched.fourth[EVERY].rows[DAY]
    assert fourth.players[DAY] < fourth.league[DAY]
    # The five play 7 minutes of the quarter each and Denver's are done. Three of the Lakers'
    # play two more.
    assert (minutes.rows, minutes.played) == (2, 35.0 + 41.0)
    # Stage 1's minutes have half a season of blowouts in them. With garbage time taken out, the
    # templates alone give the regulars their usual fourth quarter, 50 minutes a team, and with
    # the bench emptied what they played.
    assert minutes.templates == pytest.approx(100.0, abs=4.0)
    assert minutes.benched == pytest.approx(minutes.played, abs=2.0)
    assert minutes.benched_apart < minutes.templates_apart
    assert not benched.fourth["0 to 9 apart"].rows


def test_a_close_game_has_no_step_at_risk(paths: Paths) -> None:
    play(paths, TONIGHT, DAY, LAKERS, NUGGETS)
    with visit(paths) as db:
        benched = walk_benches(db, DAY, DAY, "pre_tip", registry(), holdout=True)
    assert benched.teams == 2 and benched.emptied == 0 and benched.when.compared() is None
    # With the margin under where it closes the bench is never emptied: the two versions agree.
    fourth = benched.fourth["0 to 9 apart"]
    assert fourth.players[DAY] == pytest.approx(fourth.league[DAY])
    minutes = benched.regulars[EVERY]
    assert minutes.benched == pytest.approx(minutes.templates) and minutes.played == 2 * (3 * 12.0 + 2 * 7.0)


def test_the_holdout_season_is_refused_unless_asked_for(paths: Paths) -> None:
    play(paths, TONIGHT, DAY, LAKERS, NUGGETS)
    with visit(paths) as db, pytest.raises(BacktestError, match="held back"):
        walk_benches(db, DAY, DAY, "pre_tip", registry())


def test_the_command_prints_when_and_the_fourth_quarter(paths: Paths) -> None:
    play(paths, TONIGHT, DAY, LAKERS, NUGGETS, blowout=True)
    run("db", "copy")
    shown = run("backtest", "benching", "--from", str(DAY), "--to", str(DAY), "--holdout")
    lines = shown.splitlines()
    assert lines[0].startswith("Scored the benches of 2 teams in 1 games on 1 dates")
    assert lines[1].startswith("A bench was emptied 2 times. Log loss on whether a team emptied its bench")
    assert "at each of 34 half-minute steps" in lines[1]
    assert any(line.startswith("  leading by 20 to 24") and " 15 " in line for line in lines)
    assert any(line.startswith("  4 to 6 minutes left") for line in lines)
    assert any(line.startswith("  20 to 24 apart") and "480 scored." in line for line in lines)
    assert any(line.startswith("  0 to 9 apart") and "nothing to score." in line for line in lines)
    assert any(line.startswith("  every team-game") and "38.00" in line for line in lines)
    assert lines[-1].startswith("0 teams' games had no whole rotation or no possession loaded, 0 had no")
