"""Scoring who guards whom and the size mismatch on a season the simulator made up, whose matchup box
score has each player guarded by the one across from him."""

import pickle
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from swish.backtest.errors import BacktestError
from swish.backtest.flow import Flowed
from swish.backtest.matchups import (
    FOULER,
    LEANING,
    LEANS,
    RIM_MAKE,
    SCORED,
    SIZE,
    SIZE_IN_THE_BOX,
    SIZE_MAKE,
    SIZE_ZONE,
    STEALER,
    THREES,
    WHO,
    WHO_SHARES,
    laid_ended,
    matchup_settings,
    score_size,
    score_who,
    squared,
    walk_matchups,
)
from swish.common import Paths
from swish.db import visit
from swish.features.matchups import MEETING_K, SLOPES
from swish.models.matchups import Matchups
from swish.simulator.players import ids_of, players_of
from swish.simulator.rotation import REGULATION_STEPS, Plan
from tests.backtest.test_baseline import run
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_player,
    add_roster_spell,
    batch,
    database,
    eastern,
)
from tests.features.test_team_strength import settings
from tests.helpers import copy_of
from tests.simulator.helpers import (
    AWAY_PLAYERS,
    HOME_PLAYERS,
    played,
    stage_2_context,
    write_possessions,
    write_season,
)

GAMES = 32
FIRST, LAST = date(2025, 10, 27), date(2025, 10, 28)
# One value of each number beside the registry's own. The made-up season has 100 possessions or so of each
# player's meetings, so a small meeting_k is what holds his chances to them.
SETTINGS = matchup_settings(settings(D8={MEETING_K: 50}), (20.0,), (300.0,), (30000.0,))
OWN = SETTINGS.own


def season_with_matchups(paths: Paths) -> Paths:
    """Eight days of four games between the same two teams, played by the loop and written down as real
    ones. Each of the ten starters was guarded by the one in his place on the other team for 30
    possessions a game, and by each of the other four for 5."""
    plan = Plan(np.tile(np.arange(5), (REGULATION_STEPS, 2, 1)))
    sims = played(GAMES, traced=GAMES, fouls_out=False, plan=plan)
    write_season(paths, sims, plan)
    write_possessions(paths, sims)
    with batch(paths):
        for team_id, players in ((NUGGETS, HOME_PLAYERS), (LAKERS, AWAY_PLAYERS)):
            for place, player_id in enumerate(players):
                add_player(paths, player_id, height=74 + 2 * (place % 5))
                add_roster_spell(paths, player_id, team_id, eastern(date(2025, 10, 1), 12))
    with visit(paths) as db:
        db.execute("UPDATE core.games SET tip_at = game_date + INTERVAL 24 HOUR")
        db.execute("UPDATE core.player_games SET fta = 4, ftm = 3")
        db.execute(
            """
            INSERT INTO core.player_matchups (
                game_id, off_player_id, def_player_id, matchup_seconds, partial_possessions, points,
                fgm, fga, fg3m, fg3a, ast, tov, extra, source, source_file_id, parser_version, loaded_at
            )
            SELECT
                game.game_id, attacker, defender, 60,
                CASE WHEN attacker % 100 = defender % 100 THEN 30 ELSE 5 END,
                0, 0, 0, 0, 0, 0, 0, '{}', game.source, game.source_file_id, game.parser_version,
                game.loaded_at
            FROM core.games AS game, unnest($1) AS one(attacker), unnest($1) AS other(defender)
            WHERE attacker // 100 <> defender // 100
            """,
            [[*HOME_PLAYERS[:5], *AWAY_PLAYERS[:5]]],
        )
        # Whoever stole the ball or fouled the shooter was the one across from him.
        for credited in ("steal_player_id", "foul_player_id"):
            db.execute(
                f"UPDATE core.chances SET {credited} = player_id % 100 + 100 * (3 - player_id // 100) "
                f"WHERE {credited} IS NOT NULL AND player_id IS NOT NULL"
            )
    return paths


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Paths:
    return season_with_matchups(database(tmp_path_factory.mktemp("matchups") / "NBA_SIM"))


@pytest.fixture
def paths(built: Paths, home: Path) -> Paths:
    """A test's own copy of the made-up season."""
    return copy_of(built, home)


@pytest.fixture(scope="module")
def walked(built: Paths, tmp_path_factory: pytest.TempPathFactory) -> Flowed:
    with visit(copy_of(built, tmp_path_factory.mktemp("walked") / "NBA_SIM")) as db:
        return walk_matchups(db, FIRST, LAST, "pre_tip", SETTINGS, holdout=True)


def losses(walked: Flowed, name: str, value: float) -> tuple[float, float]:
    compared = walked.draws[name, value].compared()
    assert compared is not None
    return compared.new, compared.old


def test_every_score_is_under_each_value_of_its_number(walked: Flowed) -> None:
    assert (walked.games, walked.dates) == (8, 2)
    assert (walked.without_numbers, walked.without_chances) == (0, 0)
    for name in SCORED:
        expected = {
            WHO: {20.0, OWN[WHO]},
            WHO_SHARES: {300.0, OWN[WHO_SHARES]},
            **{one: {30000.0, OWN[SIZE]} for one in (SIZE, SIZE_MAKE, SIZE_ZONE)},
            SIZE_IN_THE_BOX: {OWN[SIZE]},
        }.get(name, set(LEANS))
        assert {value for which, value in walked.draws if which == name} == expected, name


def test_the_matchups_of_a_game_are_scored_by_their_possessions(walked: Flowed) -> None:
    # Ten players a game, each guarded for 50 possessions, three fifths of them by one man.
    assert sum(walked.draws[WHO, OWN[WHO]].rows.values()) == 8 * 10 * 50
    new, old = losses(walked, WHO, OWN[WHO])
    assert old == pytest.approx(np.log(5)) and new < 0.8 * old
    # What was expected of the man across from him is close to what happened.
    likeliest = [one for (name, words), one in walked.by.items() if name == WHO and "0.4 to 0.6" in words]
    assert len(likeliest) == 1 and likeliest[0].rows == 8 * 10 * 50
    assert likeliest[0].happened / likeliest[0].rows == pytest.approx(0.6)
    assert likeliest[0].players / likeliest[0].rows == pytest.approx(0.6, abs=0.03)


def test_leaning_to_the_man_on_him_finds_who_is_credited(walked: Flowed) -> None:
    for name in (STEALER, FOULER):
        by_lean = [losses(walked, name, lean)[0] for lean in LEANS]
        assert by_lean == sorted(by_lean, reverse=True)
        assert by_lean[-1] < 0.7 * losses(walked, name, LEANS[0])[1]


def test_defenders_who_are_all_alike_move_nothing_however_they_lean(walked: Flowed) -> None:
    # The made-up season has no shot kept from the rim or from three by anybody.
    for lean in LEANS:
        for name in (THREES, RIM_MAKE):
            new, old = losses(walked, name, lean)
            assert new == pytest.approx(old, abs=1e-9)


def test_dates_walked_apart_add_up_to_the_dates_walked_together(walked: Flowed, paths: Paths) -> None:
    together = Flowed("pre_tip")
    with visit(paths) as db:
        for day in (FIRST, LAST):
            # A run with workers has each stretch of dates back from a process of its own.
            part = walk_matchups(db, day, day, "pre_tip", SETTINGS, holdout=True)
            together.add(pickle.loads(pickle.dumps(part)))
    assert set(together.draws) == set(walked.draws)
    for key, draw in walked.draws.items():
        assert together.draws[key].rows == draw.rows
        assert together.draws[key].players == pytest.approx(draw.players)
    assert set(together.slopes) == {(f"{outcome} for each inch", 2025) for outcome in SLOPES}
    assert all(games == 8 for _, games in together.slopes.values())


def test_the_season_held_back_is_refused(paths: Paths) -> None:
    with visit(paths) as db, pytest.raises(BacktestError, match="held back"):
        walk_matchups(db, FIRST, LAST, "pre_tip", SETTINGS)


def test_the_matchups_command_gives_each_score(paths: Paths) -> None:
    run("db", "copy")
    dates = ("--from", str(FIRST), "--to", str(LAST), "--holdout")
    small = ("--meeting-k", "20", "--shares-k", "100", "--size-k", "30000", "--every", "4")
    lines = run("backtest", "matchups", *dates, *small).splitlines()
    assert lines[0].startswith("Scored who guards whom and the size mismatch in 2 games on 2 dates")
    heads = [line for line in lines if "lower is better" in line]
    assert len(heads) == len(SCORED)
    assert "with any of the five alike:" in heads[0] and "at stage 2:" in heads[-1]
    assert any(line.startswith("  with meeting_k 500*: ") for line in lines)
    assert any(line.startswith("    against meeting_k 500: ") for line in lines)
    assert sum(line.startswith("  with a lean of 0.5: ") for line in lines) == len(LEANING)
    slopes = lines.index("The slopes, on average over each season's games, under the registry's own numbers:")
    assert lines[slopes + 1].split() == ["2025-26"] and len(lines[slopes + 2].split()) == 5


HOME_FIVE, AWAY_FIVE = HOME_PLAYERS[:5], AWAY_PLAYERS[:5]


def a_row(player: int | None, end: str, **more: Any) -> tuple[Any, ...]:
    """A chance of the home team, as ``queries.GUARDED_PLAYED`` gives it."""
    columns = {
        "turnover": None, "zone": None, "made": None, "fouled": False, "running": False, "thief": None,
        "charged": None, "value": None, "five": HOME_FIVE,
    } | more  # fmt: skip
    return (
        "0022500001", NUGGETS, columns["five"], AWAY_FIVE, player, end,
        *(columns[name] for name in ("turnover", "zone", "made", "fouled", "running")),
        *(columns[name] for name in ("thief", "charged", "value")),
    )  # fmt: skip


def test_a_games_chances_are_laid_out_by_what_became_of_them() -> None:
    rows, roster, left_out = laid_ended(
        [
            a_row(HOME_FIVE[1], "turnover", turnover="live", thief=AWAY_FIVE[3]),
            a_row(
                HOME_FIVE[2], "free_throws", fouled=True, value=3, zone="corner_three", charged=AWAY_FIVE[0]
            ),
            a_row(HOME_FIVE[0], "made_fg", zone="restricted_area", value=2, made=True, running=True),
            # A steal credited to somebody who wasn't one of the five, and two chances left out.
            a_row(HOME_FIVE[0], "turnover", turnover="live", thief=AWAY_PLAYERS[7]),
            a_row(None, "turnover", turnover="dead"),
            a_row(HOME_FIVE[0], "missed_fg", five=HOME_PLAYERS[:4]),
        ],
        NUGGETS,
        LAKERS,
    )
    assert left_out == 2
    ids = np.array(ids_of(roster))
    assert ids[rows.shooter].tolist() == [HOME_FIVE[1], HOME_FIVE[2], HOME_FIVE[0], HOME_FIVE[0]]
    assert ids[rows.against[0]].tolist() == list(AWAY_FIVE)
    assert rows.thief.tolist() == [3, -1, -1, -1] and rows.whistled.tolist() == [-1, 0, -1, -1]
    # A fouled miss is a try and no attempt.
    assert rows.value.tolist() == [0, 3, 2, 0] and rows.zone.tolist() == [-1, -1, 0, -1]
    assert rows.stolen.tolist() == [True, False, False, True] and rows.home.all()
    assert rows.running.tolist() == [False, False, True, False]


def test_a_pair_never_on_the_floor_together_is_left_out_of_who_guards_whom() -> None:
    rows, roster, _ = laid_ended([a_row(HOME_FIVE[0], "missed_fg")], NUGGETS, LAKERS)
    ids = ids_of(roster)
    met = [
        ("0022500001", HOME_FIVE[0], AWAY_FIVE[0], 9.0),
        ("0022500001", HOME_FIVE[0], AWAY_PLAYERS[8], 4.0),
    ]
    guarded = squared(met, ids)
    # The defender off the floor has no place in the game's chances.
    assert guarded.sum() == 9.0
    weight = np.ones((len(ids), len(ids)))
    weight[ids.index(HOME_FIVE[0]), ids.index(AWAY_FIVE[0])] = 4.0
    nobody = np.full(len(ids), np.nan)
    flowed = Flowed("pre_tip")
    score_who(
        flowed, FIRST, rows, Matchups(ids, weight, nobody, nobody, np.zeros(5)), guarded, WHO, 50.0, True
    )
    [draw] = flowed.draws.values()
    assert draw.players[FIRST] == pytest.approx(-9 * np.log(4 / 8))
    assert draw.league[FIRST] == pytest.approx(-9 * np.log(1 / 5)) and draw.rows[FIRST] == 9
    # Nothing is scored of a game with no matchup of the players on the floor.
    score_who(
        flowed, LAST, rows, Matchups(ids, weight, nobody, nobody, np.zeros(5)), 0 * guarded, WHO, 50.0, True
    )
    assert LAST not in draw.rows


def test_a_shooter_with_an_edge_takes_and_makes_more_at_the_rim() -> None:
    [at_rim, midrange] = [
        a_row(HOME_FIVE[0], end, zone=zone, value=2, made=end == "made_fg")
        for end, zone in (("made_fg", "restricted_area"), ("missed_fg", "midrange"))
    ]
    context = stage_2_context()
    found = {}
    for name, row in (("rim", at_rim), ("other", midrange)):
        rows, roster, _ = laid_ended([row], NUGGETS, LAKERS)
        players = players_of(context, roster)
        ids = ids_of(roster)
        tall = np.array([80.0 if one == HOME_FIVE[0] else 76.0 for one in ids])
        # Four inches above whoever guards him, and two is usual. A slope for each of the five outcomes.
        given = Matchups(
            ids,
            np.ones((len(ids), len(ids))),
            tall,
            np.full(len(ids), 2.0),
            np.array([-0.1, 0.2, 0.3, 0.0, 0.0]),
        )
        flowed = Flowed("pre_tip")
        score_size(flowed, FIRST, rows, players, np.zeros((1, 5)), given, 1000.0, True)
        found[name] = flowed
    for name, better in ((SIZE_ZONE, True), (SIZE_MAKE, True), (SIZE, True)):
        draw = found["rim"].draws[name, 1000.0]
        assert (draw.players[FIRST] < draw.league[FIRST]) == better, name
        assert draw.rows[FIRST] == 1
    zone = found["other"].draws[SIZE_ZONE, 1000.0]
    assert zone.players[FIRST] > zone.league[FIRST]
    [shown] = [one for (words, _), one in found["rim"].by.items() if words == "a make at the rim"]
    assert shown.players > shown.league and shown.happened == 1
    assert {band for _, band in found["rim"].by} == {"inches above his usual 3: 1 to 3"}
