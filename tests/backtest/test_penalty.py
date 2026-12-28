"""Scoring the penalty on a season the simulator made up, whose defenses foul by it."""

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from swish.backtest import penalty as scored
from swish.backtest.errors import BacktestError
from swish.backtest.flow import Flowed
from swish.backtest.penalty import (
    FOUL,
    FREE_THROWS,
    LINE,
    OTHERS,
    PENALTY,
    SHOOTING,
    fouling_of,
    laid_standings,
    of_three,
    penalty_settings,
    quarter_of,
    score_penalty,
    standing_of,
    walk_penalty,
)
from swish.common import Paths
from swish.db import visit
from swish.features.offense import garbage_time_rule
from swish.models import other_fouls, penalty
from swish.simulator.rotation import AWAY, HOME, REGULATION_STEPS, Plan
from swish.simulator.stage3 import Stage3
from tests.backtest.test_baseline import run
from tests.features.helpers import LAKERS, NUGGETS, add_roster_spell, database, eastern, repo_registry
from tests.helpers import copy_of
from tests.models.test_other_fouls import values as fouls_of
from tests.simulator.helpers import (
    AWAY_PLAYERS,
    HOME_PLAYERS,
    PENALTY_VALUES,
    played,
    stage_2_context,
    write_fouls,
    write_possessions,
    write_season,
)

GAMES = 32
FIRST, LAST = date(2025, 10, 27), date(2025, 10, 28)
SETTINGS = penalty_settings(repo_registry(), (500.0,))
OWN = SETTINGS.own


def season_of(paths: Paths, later: Stage3) -> Paths:
    """Eight days of four games between the same two teams, played with some of stage 3's layers and
    written down as real ones, with their fouls."""
    plan = Plan(np.tile(np.arange(5), (REGULATION_STEPS, 2, 1)))
    sims = played(GAMES, traced=GAMES, fouls_out=False, plan=plan, later=later)
    write_season(paths, sims, plan)
    for team_id, players in ((NUGGETS, HOME_PLAYERS), (LAKERS, AWAY_PLAYERS)):
        for player_id in players:
            add_roster_spell(paths, player_id, team_id, eastern(date(2025, 10, 1), 12))
    write_possessions(paths, sims)
    write_fouls(paths)
    with visit(paths) as db:
        db.execute("UPDATE core.games SET tip_at = game_date + INTERVAL 24 HOUR")
        db.execute("UPDATE core.player_games SET fta = 4, ftm = 3")
    return paths


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Paths]:
    rule = penalty.standings_of(stage_2_context(*PENALTY_VALUES))
    yield season_of(database(tmp_path_factory.mktemp("penalty") / "NBA_SIM"), Stage3(penalty=rule, rule=rule))


@pytest.fixture(scope="module")
def walked(built: Paths, tmp_path_factory: pytest.TempPathFactory) -> Flowed:
    with visit(copy_of(built, tmp_path_factory.mktemp("walked") / "NBA_SIM")) as db:
        return walk_penalty(db, FIRST, LAST, "pre_tip", SETTINGS, holdout=True)


@pytest.fixture
def paths(built: Paths, home: Path) -> Paths:
    """A test's own copy of the made-up season."""
    return copy_of(built, home)


def test_the_standing_beats_one_share_for_every_foul(walked: Flowed) -> None:
    assert (walked.games, walked.dates) == (8, 2)
    assert (walked.without_numbers, walked.without_chances, walked.short_handed) == (0, 0, 0)
    for name in (FOUL, LINE, PENALTY, FREE_THROWS):
        assert {value for which, value in walked.draws if which == name} == {500.0, OWN}
    # What the clock adds has no number of its own.
    for name in (OTHERS, SHOOTING):
        assert {value for which, value in walked.draws if which == name} == {None}
    # In the made-up season every foul in the penalty gives free throws and no other does.
    for name in (LINE, PENALTY, FREE_THROWS):
        compared = walked.draws[name, OWN].compared()
        assert compared is not None and compared.new < compared.old, name
    alone = walked.draws[LINE, OWN].compared()
    assert alone is not None and alone.new < 0.25 * alone.old


def test_what_happened_is_counted_by_the_standing_and_the_quarter(walked: Flowed, paths: Paths) -> None:
    margin, seconds = garbage_time_rule()
    of_the_days = f"""
        FROM core.chances AS chance
        JOIN core.possessions AS possession USING (possession_id)
        JOIN core.games AS game ON game.game_id = chance.game_id
        WHERE game.game_date BETWEEN '{FIRST}' AND '{LAST}'
            AND NOT (abs(possession.start_margin) >= {margin} AND possession.start_seconds > {seconds})
    """
    trip = "chance.end_type = 'free_throws' AND NOT chance.is_shooting_foul"
    with visit(paths) as db:
        chances, fouled, trips = db.execute(
            f"""SELECT count(*), count(*) FILTER (len(chance.other_foul_actions) > 0),
                count(*) FILTER ({trip}) {of_the_days}"""
        ).fetchall()[0]
        by_quarter = db.execute(
            f"""SELECT least(possession.period, 4), sum(chance.fta) FILTER ({trip})
                {of_the_days} GROUP BY 1 ORDER BY 1"""
        ).fetchall()
    spots = {shown: one for (name, shown), one in walked.by.items() if name == FOUL}
    assert sum(one.rows for one in spots.values()) == chances
    assert sum(one.happened for one in spots.values()) == fouled
    lines = {shown: one for (name, shown), one in walked.by.items() if name == LINE}
    assert sum(one.happened for one in lines.values()) == trips
    for shown, one in lines.items():
        assert one.happened == (one.rows if shown.endswith("in it") else 0), shown
    for quarter, free_throws in by_quarter:
        assert walked.by[FREE_THROWS, quarter_of(quarter)].happened == free_throws
    # A team-game is a row of each quarter.
    assert {one.rows for (name, _), one in walked.by.items() if name == FREE_THROWS} == {16}


def a_row(period: int, left: float, team: int, *, fouls: int, late: int = 0, end: str = "made_fg",
          during: int = 0, first: float | None = None, fta: int = 0,
          spent: float = 12.0) -> tuple[Any, ...]:  # fmt: skip
    lakers, nuggets = [1, 2, 3, 4, 5], [6, 7, 8, 9, 10]
    five, against = (lakers, nuggets) if team == LAKERS else (nuggets, lakers)
    trip = end == "free_throws"
    return (
        "0022500001", period, team, five, against, 3, left, left - 10.0, 1, "made_shot", end, False, False,
        trip, fta, fouls, late, during, first, spent,
    )  # fmt: skip


def test_a_chance_is_scored_by_the_standing_it_began_with() -> None:
    context = stage_2_context(*PENALTY_VALUES, *fouls_of())
    rows, roster = laid_standings(
        [
            a_row(1, 400.0, LAKERS, fouls=3),
            a_row(1, 390.0, NUGGETS, fouls=4, end="free_throws", during=1, first=10.0, fta=2),
            a_row(4, 100.0, LAKERS, fouls=2, late=0, during=1, first=2.0),
            a_row(5, 200.0, LAKERS, fouls=3),
        ],
        NUGGETS, LAKERS,
    )  # fmt: skip
    assert rows.offense.tolist() == [AWAY, HOME, AWAY, AWAY] and rows.placed.all()
    assert rows.sent.tolist() == [False, True, False, False] and rows.shots.tolist() == [0, 2, 0, 0]
    assert rows.quick.tolist() == [np.inf, 10.0, 2.0, np.inf]
    given = penalty.standings_of(context)
    fouling = fouling_of(context, roster)
    assert given is not None and fouling is not None
    at = np.arange(4)
    give, more, line = standing_of(given, rows, at)
    assert give.tolist() == [1, 0, 1, 0]
    assert line == pytest.approx([0.0, 1.0, 0.0, 1.0], abs=0.01)
    assert (more[1] > 0) and more[1] == pytest.approx(more[3], abs=0.2)
    # Stage 2's are the players' own, whatever the standing. The Lakers have the player who draws
    # twice the league's.
    chances = fouling.chances(rows, at)
    assert chances[0] == chances[2] == chances[3] > other_fouls.of_the_league(fouling.given).fouls
    three = of_three(rows.fouled, rows.sent, chances, 0.25 * chances)
    assert three == pytest.approx([1 - chances[0], 0.25 * chances[1], 0.75 * chances[2], 1 - chances[3]])


def test_the_free_throws_are_counted_again_as_the_late_game_leaves_them() -> None:
    context = stage_2_context(*PENALTY_VALUES, *fouls_of())
    late = {"end": "free_throws", "during": 1, "first": 5.0, "fta": 2}
    rows, roster = laid_standings(
        [
            a_row(1, 100.0, LAKERS, fouls=5, late=2, **late),  # type: ignore[arg-type]
            a_row(4, 400.0, LAKERS, fouls=5, **late),  # type: ignore[arg-type]
            # Up by three with a minute left a team may be fouled on purpose, which is the late game's.
            a_row(4, 60.0, LAKERS, fouls=5, late=2, **late),  # type: ignore[arg-type]
        ],
        NUGGETS, LAKERS,
    )  # fmt: skip
    given, fouling = penalty.standings_of(context), fouling_of(context, roster)
    assert given is not None and fouling is not None
    flowed = Flowed("pre_tip")
    score_penalty(flowed, FIRST, rows, fouling, given, 500.0, True)
    whole = {quarter: flowed.by[FREE_THROWS, quarter_of(quarter)] for quarter in (1, 4)}
    rest = {quarter: flowed.by[scored.REST, quarter_of(quarter)] for quarter in (1, 4)}
    assert [one.happened for one in whole.values()] == [2, 4]
    assert [one.happened for one in rest.values()] == [2, 2]
    # The first quarter's last two minutes are at the rates of their own.
    _, more, line = standing_of(given, rows, np.array([0]), apart=True)
    expected = 2 * fouling.chances(rows, np.array([0]), more) * line
    assert rest[1].players == pytest.approx(float(expected[0]))
    assert rest[4].league == pytest.approx(whole[4].league / 2)


def test_the_season_held_back_is_refused(paths: Paths) -> None:
    with visit(paths) as db, pytest.raises(BacktestError, match="held back"):
        walk_penalty(db, FIRST, LAST, "pre_tip", SETTINGS)


def test_the_penalty_command_gives_each_score(paths: Paths) -> None:
    run("db", "copy")
    dates = ("--from", str(FIRST), "--to", str(LAST), "--holdout")
    lines = run("backtest", "penalty", *dates, "--k", "500", "--every", "4").splitlines()
    assert lines[0].startswith("Scored the penalty in 2 games on 2 dates, 2025-10-27 to 2025-10-28")
    heads = [line for line in lines if "lower is better" in line]
    assert len(heads) == len(scored.SCORED)
    *by_standing, on_shots, off_shots = heads
    assert all("at stage 2" in line for line in (*by_standing, on_shots))
    assert "by the standing alone" in off_shots
    assert by_standing[-1].startswith("Free throws from one")
    assert "Absolute error in free throws" in by_standing[-1]
    assert sum(f"with k {OWN:g}*" in line for line in lines) == len(by_standing)
    assert sum("with it in" in line for line in lines) == 2
