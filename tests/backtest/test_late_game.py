"""Scoring the late game on a season the simulator made up, whose teams play one."""

from dataclasses import replace
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.backtest import late_game as scored
from swish.backtest import queries
from swish.backtest.errors import BacktestError
from swish.backtest.flow import Flowed, day_after
from swish.backtest.late_game import (
    COACHED,
    ENDS,
    FOULS,
    JUDGED,
    OF_THE_LEAGUE,
    PACE,
    REST,
    SCORED,
    TWO,
    Known4,
    late_settings,
    score_ends,
    score_fouls,
    score_pace,
    score_twos,
    walk_late_game,
)
from swish.backtest.penalty import Standing, fouling_of, laid_standings
from swish.common import Paths
from swish.db import visit
from swish.features.known import Known
from swish.features.late_game import SHOT_CLOCK
from swish.features.offense import garbage_time_rule
from swish.models import flow, late_game, penalty
from swish.models.flow import START_TYPES
from swish.simulator.rates import stand_in
from swish.simulator.stage3 import stage3_of
from tests.backtest.test_baseline import run
from tests.backtest.test_penalty import a_row, season_of
from tests.features.helpers import LAKERS, NUGGETS, database, repo_registry
from tests.helpers import copy_of
from tests.models.test_other_fouls import values as fouls_of
from tests.simulator.helpers import STAGE_3_VALUES, stage_2_context

FIRST, LAST = date(2025, 10, 27), date(2025, 10, 28)
SETTINGS = late_settings(repo_registry(), (20.0,))
OWN = SETTINGS.own
DAY = date(2025, 10, 27)
CONTEXT = stage_2_context(*STAGE_3_VALUES, *fouls_of())


@pytest.fixture(scope="module")
def league() -> object:
    """The league's rates of the season before, which the made-up season hasn't got."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(scored, "count_rates", lambda *_, **__: stand_in())
        yield


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Paths:
    later = stage3_of(CONTEXT, (NUGGETS, LAKERS), stand_in(), ("flow", "second_chances"))
    return season_of(database(tmp_path_factory.mktemp("late") / "NBA_SIM"), later)


@pytest.fixture(scope="module")
def walked(built: Paths, tmp_path_factory: pytest.TempPathFactory, league: None) -> Flowed:
    with visit(copy_of(built, tmp_path_factory.mktemp("walked") / "NBA_SIM")) as db:
        return walk_late_game(db, FIRST, LAST, "pre_tip", SETTINGS, holdout=True)


@pytest.fixture
def paths(built: Paths, home: Path) -> Paths:
    """A test's own copy of the made-up season."""
    return copy_of(built, home)


def test_every_part_is_scored_with_the_league_and_with_the_coach(walked: Flowed) -> None:
    assert (walked.games, walked.dates) == (8, 2)
    assert (walked.without_numbers, walked.without_chances) == (0, 0)
    for name in JUDGED:
        expected = {None} if name in OF_THE_LEAGUE else {None, 20.0, OWN}
        assert {value for which, value in walked.draws if which == name} == expected, name
    for name in COACHED.values():
        assert {value for which, value in walked.draws if which == name} == {20.0, OWN}, name
    # The coach's score is what his ratio adds to the league's table, over the same chances.
    for name in (TWO,):
        with_him, alone = walked.draws[name, OWN], walked.draws[name, None]
        added = walked.draws[COACHED[name], OWN]
        for day in alone.rows:
            assert added.players[day] - added.league[day] == pytest.approx(
                with_him.players[day] - alone.players[day]
            )
    assert set(SCORED) == {name for name, _ in walked.draws}


def rows_of(*rows: tuple[object, ...]) -> tuple[Standing, Known4]:
    """Some chances, and what the made-up context has of the late game under a k of 5."""
    laid, _ = laid_standings(rows, NUGGETS, LAKERS)
    standings, flowing, ends = penalty.standings_of(CONTEXT), flow.flow(CONTEXT), flow.ends_of(CONTEXT)
    tactics = late_game.late_game_of(CONTEXT, (NUGGETS, LAKERS))
    assert standings is not None and flowing is not None and ends is not None and tactics is not None
    return laid, Known4(
        CONTEXT, standings, flowing, ends, {None: late_game.of_the_league(tactics), 5.0: tactics},
        dict.fromkeys(START_TYPES, 14.0),
    )  # fmt: skip


def loss(chance: float) -> float:
    return float(-np.log(chance))


def test_a_foul_on_purpose_is_expected_by_the_margin_the_standing_and_the_coach() -> None:
    late = {"end": "free_throws", "during": 1, "fta": 2}
    rows, given = rows_of(
        # Up by three with 40 seconds left: fouled at once in the penalty, and fouled with one to give.
        a_row(4, 40.0, LAKERS, fouls=5, late=1, first=1.0, **late),  # type: ignore[arg-type]
        a_row(4, 40.0, LAKERS, fouls=5, late=1),
        a_row(4, 40.0, NUGGETS, fouls=1, late=0, during=1, first=1.0),
        # Nobody fouls on purpose in the first quarter, or with three minutes left.
        a_row(1, 40.0, LAKERS, fouls=5, late=1),
        a_row(4, 180.0, LAKERS, fouls=5, late=0),
    )
    _, roster = laid_standings([a_row(4, 40.0, LAKERS, fouls=0)], NUGGETS, LAKERS)
    fouling = fouling_of(CONTEXT, roster)
    assert fouling is not None
    # Five players at the league's rates, for round numbers.
    even = replace(fouling, given=replace(fouling.given, drawn_weight=0.0, committed_weight=0.0))
    flowed = Flowed("pre_tip")
    score_fouls(flowed, DAY, rows, even, given, 5.0)
    # 0.6 of such chances are fouled on purpose, and a fifth of the others later. The Nuggets foul 1.2
    # times as often as the league.
    apart = given.standings.apart_line[0]
    league = [
        loss(0.6 + 0.4 * 0.2 * apart[0]),
        loss(0.4 * 0.8),
        loss(0.6 + 0.4 * 0.2 - (0.6 * (0.7 + 0.3 * 0.2 * apart[0]) + 0.4 * 0.2 * apart[1])),
    ]
    draw = flowed.draws[FOULS, None]
    assert draw.rows[DAY] == 3
    assert draw.players[DAY] == pytest.approx(sum(league), abs=1e-3)
    coached = flowed.draws[COACHED[FOULS], 5.0]
    assert coached.players[DAY] == pytest.approx(loss(0.72) + loss(0.28) + loss(0.6), abs=1e-3)
    assert coached.league[DAY] == pytest.approx(loss(0.6) + loss(0.4) + loss(0.6), abs=1e-3)
    shown = flowed.by[COACHED[FOULS], "ahead by 1 to 6, from 0 left"]
    assert (shown.rows, shown.happened) == (3, 2) and shown.players == pytest.approx(0.72 * 2 + 0.6)
    # The tables of the parts themselves are the league's alone.
    alone = flowed.by[FOULS, "ahead by 1 to 6, from 0 left"]
    assert alone.rows == 3 and alone.players == pytest.approx(3 * (0.6 + 0.4 * 0.2), abs=1e-3)


def test_the_pace_of_the_last_five_minutes_is_expected_by_the_margin_and_the_coach() -> None:
    rows, given = rows_of(
        a_row(4, 200.0, LAKERS, fouls=0),
        a_row(4, 100.0, LAKERS, fouls=0),
        # Not one fouled at once, or within a shot clock of the horn.
        a_row(4, 100.0, LAKERS, fouls=0, during=1, first=2.0),
        a_row(4, 20.0, LAKERS, fouls=0),
    )
    flowed = Flowed("pre_tip")
    score_pace(flowed, DAY, rows, given)
    # The seconds the simulator draws from, at the two teams' pace.
    usual = 14.0 * flow.length_scale(given.flow, LAKERS, NUGGETS, "made_shot")
    draw = flowed.draws[PACE, None]
    # Each took ten seconds. A team ahead takes 1.15 times the usual, and the Lakers 1.05 times that.
    assert draw.rows[DAY] == 2
    assert draw.league[DAY] == pytest.approx(2 * abs(usual - 10))
    assert draw.players[DAY] == pytest.approx(2 * abs(1.15 * usual - 10))
    assert flowed.draws[COACHED[PACE], 5.0].players[DAY] == pytest.approx(2 * abs(1.05 * 1.15 * usual - 10))
    assert flowed.by[PACE, "ahead by 1 to 20"].happened == pytest.approx(20.0)
    assert not [name for name, _ in flowed.draws if name == REST]


def test_the_pace_of_the_rest_of_the_game_is_expected_by_the_quarter() -> None:
    rows, given = rows_of(
        a_row(1, 400.0, NUGGETS, fouls=0),
        a_row(1, 100.0, NUGGETS, fouls=0),
        a_row(1, 20.0, NUGGETS, fouls=0),
        # Up by three, before the last five minutes.
        a_row(4, 400.0, NUGGETS, fouls=0),
    )
    slower = replace(
        given.tactics[None],
        quarter_pace=np.array([0.95, 1.0, 1.0]), fourth_pace=np.array([1.0, 1.0, 1.1]),
    )  # fmt: skip
    flowed = Flowed("pre_tip")
    score_pace(flowed, DAY, rows, replace(given, tactics={None: slower, 5.0: slower}))
    usual = 14.0 * flow.length_scale(given.flow, NUGGETS, LAKERS, "made_shot")
    assert usual > 14.5
    draw = flowed.draws[REST, None]
    assert draw.rows[DAY] == 3 and set(flowed.draws) == {(REST, None)}
    assert draw.league[DAY] == pytest.approx(2 * abs(usual - 10) + abs(usual - 10))
    assert draw.players[DAY] == pytest.approx(2 * abs(0.95 * usual - 10) + abs(1.1 * usual - 10))
    assert flowed.by[REST, "first quarter"].rows == 2
    shown = flowed.by[REST, "fourth and overtime quarter, ahead by 1 to 20 or more"]
    assert shown.rows == 1 and shown.happened == pytest.approx(10.0)


def test_a_two_for_one_is_expected_by_the_coach_and_by_the_usual_lengths() -> None:
    rows, given = rows_of(
        a_row(3, 40.0, NUGGETS, fouls=0),
        a_row(3, 32.0, NUGGETS, fouls=0),
        a_row(3, 50.0, NUGGETS, fouls=0),
        a_row(4, 40.0, NUGGETS, fouls=0),
    )
    # Every chance after a made shot takes 13 seconds, so one with 40 left is over in time.
    past = np.ones((len(START_TYPES), 241))
    past[:, 130:] = 0.0
    flowed = Flowed("pre_tip")
    score_twos(flowed, DAY, rows, given, past)
    draw = flowed.draws[TWO, 5.0]
    # The league goes for two half the time and Denver 0.7. The first did, with 30 left, and the
    # second, with 22, didn't.
    assert draw.rows[DAY] == 2
    assert draw.players[DAY] == pytest.approx(loss(0.7) + loss(0.3), abs=1e-3)
    assert flowed.draws[TWO, None].players[DAY] == pytest.approx(2 * loss(0.5), abs=1e-3)
    assert draw.league[DAY] < 1e-3


def test_a_games_last_chances_are_expected_by_the_margin() -> None:
    rows, given = rows_of(
        a_row(4, 12.0, LAKERS, fouls=0, end="period_end"),
        # It took ten seconds, and the next chance began one after it ended.
        a_row(5, 12.0, LAKERS, fouls=0, spent=11.0),
        a_row(4, 12.0, LAKERS, fouls=0, during=1, first=1.0),
        a_row(3, 12.0, LAKERS, fouls=0, end="period_end"),
    )
    flowed = Flowed("pre_tip")
    score_ends(flowed, DAY, rows, given)
    draw = flowed.draws[ENDS, None]
    # Ahead by three, the horn ends six in ten and nothing is thrown up. Whatever the margin it ends two
    # in ten, and one in twenty is a heave.
    assert draw.rows[DAY] == 2
    assert draw.players[DAY] == pytest.approx(loss(0.6) + loss(0.4))
    assert draw.league[DAY] == pytest.approx(loss(0.2) + loss(0.75))
    [used] = [one for (name, _), one in flowed.by.items() if name == scored._USED]
    assert used.rows == 1 and used.happened == pytest.approx(11 / 12)


def test_the_seconds_a_chance_uses_are_the_end_of_a_periods(paths: Paths) -> None:
    with visit(paths) as db, Known(db, day_after(LAST)) as known:
        games = [game_id for (game_id,) in known.rows("SELECT DISTINCT game_id FROM known_chances", [])]
        ends = known.rows(queries.PERIOD_ENDS_PLAYED, [games, SHOT_CLOCK])
        played = known.rows(queries.STANDINGS_PLAYED, [games, *garbage_time_rule()])
    # The game, the period, the seconds left and the seconds to the next chance or the horn.
    of_the_end = sorted((row[0], row[1], row[3], row[4]) for row in ends)
    assert of_the_end == sorted((row[0], row[1], row[6], row[19]) for row in played if row[6] < SHOT_CLOCK)
    assert len(of_the_end) > 50 and any(spent < left for _, _, left, spent in of_the_end)


def test_the_season_held_back_is_refused(paths: Paths) -> None:
    with visit(paths) as db, pytest.raises(BacktestError, match="held back"):
        walk_late_game(db, FIRST, LAST, "pre_tip", SETTINGS)


def test_the_late_game_command_gives_each_score(paths: Paths, league: None) -> None:
    run("db", "copy")
    dates = ("--from", str(FIRST), "--to", str(LAST), "--holdout")
    lines = run("backtest", "late-game", *dates, "--k", "5").splitlines()
    assert lines[0].startswith("Scored the late game in 8 games on 2 dates, 2025-10-27 to 2025-10-28")
    heads = [line for line in lines if "lower is better" in line]
    assert len(heads) == len(SCORED)
    assert sum("without it" in line for line in heads) == len(JUDGED)
    assert sum("with the league's table alone:" in line for line in heads) == len(COACHED)
    assert sum("  with the league's table alone: " in line for line in lines) == len(JUDGED)
