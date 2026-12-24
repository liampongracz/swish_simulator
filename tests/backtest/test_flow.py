"""Scoring how a possession flows on a season the simulator made up."""

import pickle
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from swish.backtest import flow as scored
from swish.backtest.errors import BacktestError
from swish.backtest.flow import (
    ASSISTED,
    HORN,
    JUDGED,
    MAKE,
    PACE,
    SECOND,
    SECOND_MAKE,
    SECOND_ZONE,
    SHIFTED,
    SHIFTS,
    TRANSITION,
    TURNOVER,
    ZONE,
    Flowed,
    flow_settings,
    laid_chances,
    past_the_horn,
    walk_flow,
)
from swish.common import Paths
from swish.db import visit
from swish.features import read_registry
from swish.features.flow import START_TYPES
from swish.simulator.checks import all_passed, check
from swish.simulator.errors import SimulatorError
from swish.simulator.league import end_of_season, games_of, replay
from swish.simulator.rates import START_TYPES as LOOP_STARTS
from swish.simulator.rates import length_scale, stand_in
from swish.simulator.rotation import AWAY, HOME, REGULATION_STEPS, Plan
from swish.simulator.stage3 import of_the_league
from tests.backtest.test_baseline import run
from tests.features.helpers import LAKERS, NUGGETS, add_roster_spell, database, eastern, repo_registry
from tests.helpers import copy_of
from tests.simulator.helpers import AWAY_PLAYERS, HOME_PLAYERS, played, write_possessions, write_season

# The league is fitted as of a Monday, and the season begins on a Tuesday: the days scored are the first
# Monday after it and the day after that.
GAMES = 32
FIRST, LAST = date(2025, 10, 27), date(2025, 10, 28)
# One value of each part's number beside the registry's own.
SETTINGS = flow_settings(repo_registry(), (1.0,), (50.0,), (100.0,))


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Paths:
    """Eight days of four games between the same two teams, simulated by the loop and written down as
    played ones, built once for the file."""
    paths = database(tmp_path_factory.mktemp("flow") / "NBA_SIM")
    plan = Plan(np.tile(np.arange(5), (REGULATION_STEPS, 2, 1)))
    sims = played(GAMES, traced=GAMES, fouls_out=False, plan=plan)
    write_season(paths, sims, plan)
    for team_id, players in ((NUGGETS, HOME_PLAYERS), (LAKERS, AWAY_PLAYERS)):
        for player_id in players:
            add_roster_spell(paths, player_id, team_id, eastern(date(2025, 10, 1), 12))
    write_possessions(paths, sims)
    with visit(paths) as db:
        db.execute("UPDATE core.games SET tip_at = game_date + INTERVAL 24 HOUR")
        db.execute("UPDATE core.player_games SET fta = 4, ftm = 3")
    return paths


@pytest.fixture(scope="module")
def league() -> Iterator[None]:
    """The league's rates of the season before, which the made-up season hasn't got."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(scored, "count_rates", lambda *_, **__: stand_in())
        yield


@pytest.fixture(scope="module")
def walked(built: Paths, tmp_path_factory: pytest.TempPathFactory, league: None) -> Flowed:
    """The last two days scored."""
    with visit(copy_of(built, tmp_path_factory.mktemp("walked") / "NBA_SIM")) as db:
        return walk_flow(db, FIRST, LAST, "pre_tip", SETTINGS, holdout=True)


@pytest.fixture
def paths(built: Paths, home: Path) -> Paths:
    """A test's own copy of the made-up season."""
    return copy_of(built, home)


def asked(paths: Paths, sql: str) -> list[tuple[Any, ...]]:
    with visit(paths) as db:
        return db.execute(sql).fetchall()


# The chances of the days scored, as the loop played them.
OF_THE_DAYS = f"""
    FROM core.chances AS chance JOIN core.games AS game USING (game_id)
    WHERE game.game_date BETWEEN '{FIRST}' AND '{LAST}'
"""


def test_every_part_is_scored_under_each_value_of_its_number(walked: Flowed) -> None:
    assert (walked.games, walked.dates) == (8, 2)
    assert (walked.without_numbers, walked.without_chances, walked.short_handed) == (0, 0, 0)
    own = SETTINGS.own
    for part in JUDGED:
        values = {value for name, value in walked.draws if name == part}
        if part == HORN:
            assert values == {None}
            continue
        assert own[part] in values and len(values) == 2
        # Stage 2's loss is over the same rows, whatever the part's own number is.
        one, other = (walked.draws[part, value] for value in sorted(one for one in values if one is not None))
        assert one.rows == other.rows
        assert one.league == pytest.approx(other.league)
        assert one.players != pytest.approx(other.players)
    assert all(compared.rows > 0 for draw in walked.draws.values() if (compared := draw.compared()))


def test_the_parts_judged_together_are_the_sum_of_what_they_score(walked: Flowed) -> None:
    for whole, parts in ((SHIFTS, SHIFTED), (SECOND, (SECOND_ZONE, SECOND_MAKE))):
        value = SETTINGS.own[whole]
        total = walked.draws[whole, value]
        for day in total.rows:
            for side in ("players", "league"):
                # What the teams add to a make after an offensive rebound is scored by itself, and the
                # simulator draws none of it: in the total its makes are stage 2's.
                each = [
                    getattr(walked.draws[one, value], "league" if one == SECOND_MAKE else side)[day]
                    for one in parts
                ]
                assert getattr(total, side)[day] == pytest.approx(sum(each))
    makes = walked.draws[SECOND_MAKE, SETTINGS.own[SECOND]]
    assert any(makes.players[day] != pytest.approx(makes.league[day]) for day in makes.rows)


def test_what_happened_is_counted_from_the_chances(walked: Flowed, paths: Paths) -> None:
    def happened(name: str) -> tuple[int, int]:
        found = [one for (part, _), one in walked.by.items() if part == name]
        return sum(one.rows for one in found), sum(int(one.happened) for one in found)

    # A later chance that isn't after an offensive rebound has a start no count by start takes in.
    counted = f"{OF_THE_DAYS} AND (chance.seq = 1 OR chance.start_type = 'offensive_rebound')"
    by_somebody = "chance.player_id IS NOT NULL AND chance.end_type <> 'period_end'"
    [(shots, threes, clean, went_in, makes, helped, lost)] = asked(
        paths,
        f"""
        SELECT count(zone), count(*) FILTER (zone LIKE '%three'),
            count(*) FILTER (zone IS NOT NULL AND NOT is_shooting_foul),
            count(*) FILTER (is_made AND NOT is_shooting_foul), count(*) FILTER (is_made),
            count(*) FILTER (is_made AND assist_player_id IS NOT NULL),
            count(*) FILTER (chance.end_type = 'turnover')
        {counted} AND {by_somebody} AND NOT is_heave
        """,
    )
    assert happened(ASSISTED) == (makes, helped)
    assert happened(MAKE) == (clean, went_in)
    # A fouled miss is no field goal attempt, and its zone isn't scored.
    [(fouled, fouled_threes)] = asked(
        paths,
        f"""SELECT count(*), count(*) FILTER (zone LIKE '%three') {counted} AND {by_somebody}
        AND zone IS NOT NULL AND chance.end_type NOT IN ('made_fg', 'missed_fg')""",
    )
    assert happened(ZONE) == (shots - fouled, threes - fouled_threes)
    assert happened(TURNOVER)[1] == lost
    [(won, quick)] = asked(
        paths,
        f"""SELECT count(*), count(*) FILTER (end_seconds - chance.start_seconds <= 8)
        {counted} AND chance.start_type IN ('defensive_rebound', 'live_turnover')
        AND chance.end_type <> 'period_end'""",
    )
    assert happened(TRANSITION) == (won, quick)


def test_the_horn_is_scored_on_the_chances_that_began_with_less_than_a_shot_clock_left(
    walked: Flowed, paths: Paths
) -> None:
    left = "CASE WHEN period <= 4 THEN 720 * period ELSE 2880 + 300 * (period - 4) END - start_seconds"
    [(rows, cut)] = asked(
        paths,
        f"""
        WITH ends AS (
            SELECT chance.end_type, chance.start_seconds, possession.period
            FROM core.chances AS chance JOIN core.possessions AS possession USING (possession_id)
            JOIN core.games AS game ON game.game_id = chance.game_id
            WHERE game.game_date BETWEEN '{FIRST}' AND '{LAST}'
        )
        SELECT count(*), count(*) FILTER (end_type = 'period_end') FROM ends WHERE {left} < 24
        """,
    )
    assert sum(walked.draws[HORN, None].rows.values()) == rows
    assert sum(int(one.happened) for (part, _), one in walked.by.items() if part == HORN) == cut
    # The loop has no heave to give.
    assert all(one.happened == 0 for (part, _), one in walked.by.items() if part == "heave")


def test_dates_walked_apart_add_up_to_the_dates_walked_together(
    walked: Flowed, paths: Paths, league: None
) -> None:
    together = Flowed("pre_tip")
    with visit(paths) as db:
        for day in (FIRST, LAST):
            # A run with workers has each stretch of dates back from a process of its own.
            part = walk_flow(db, day, day, "pre_tip", SETTINGS, holdout=True)
            together.add(pickle.loads(pickle.dumps(part)))
    assert (together.games, together.dates, together.seasons) == (8, 2, walked.seasons)
    assert set(together.draws) == set(walked.draws) and set(together.by) == set(walked.by)
    for key, draw in walked.draws.items():
        assert together.draws[key].rows == draw.rows
        assert together.draws[key].players == pytest.approx(draw.players)
    for shown, one in walked.by.items():
        assert together.by[shown].happened == pytest.approx(one.happened)
    # Both dates are of one season, and no other season has any.
    whole = walked.of_season(PACE, SETTINGS.own[PACE], 2025)
    assert whole.rows == walked.draws[PACE, SETTINGS.own[PACE]].rows
    assert not walked.of_season(PACE, SETTINGS.own[PACE], 2024).rows


def test_the_season_held_back_is_refused(paths: Paths) -> None:
    with visit(paths) as db, pytest.raises(BacktestError, match="held back"):
        walk_flow(db, FIRST, LAST, "pre_tip", SETTINGS)


def a_row(offense: Sequence[int], defense: Sequence[int], player: int | None, end: str) -> tuple[Any, ...]:
    return (
        "0022500001", LAKERS, NUGGETS, list(offense), list(defense), "made_shot", True, 14.0, False, True,
        True, player, end, "live" if end == "turnover" else None, "rim" if end == "made_fg" else None,
        end == "made_fg", False, end == "made_fg",
    )  # fmt: skip


def test_a_chance_is_placed_only_with_five_on_each_side_and_its_player_among_them() -> None:
    lakers, nuggets = [1, 2, 3, 4, 5], [11, 12, 13, 14, 15]
    rows, roster = laid_chances(
        [
            a_row(lakers, nuggets, 3, "made_fg"),
            a_row([2, 3, 4, 5, 6], nuggets, 6, "turnover"),
            a_row(lakers, nuggets, 6, "made_fg"),
            a_row(lakers[:4], nuggets, 1, "made_fg"),
            a_row(lakers, nuggets, None, "turnover"),
        ],
        NUGGETS,
        LAKERS,
    )
    assert rows.placed.tolist() == [True, True, False, False, True]
    assert not rows.home.any()
    ids = roster.player_ids
    assert [int(ids[AWAY, one - roster.places]) for one in rows.shooter[:2]] == [3, 6]
    assert [int(ids[HOME, one]) for one in rows.against[0]] == nuggets
    # A turnover charged to the team has nobody's seat.
    assert rows.seat[4] == -1 and rows.turned[4]
    assert rows.stolen.tolist() == [False, True, False, False, True]


def test_stage_2_ends_a_chance_at_the_horn_when_its_length_runs_past_it() -> None:
    rates = stand_in()
    by_start = np.zeros((len(LOOP_STARTS), len(rates.lengths)))
    # Every chance takes 10 seconds, but one after a steal, which takes 5 or 15.
    by_start[:, 100] = 1.0
    by_start[LOOP_STARTS.index("live_turnover"), [50, 100, 150]] = 0.5, 0.0, 0.5
    given = replace(rates, lengths_by_start=tuple(tuple(row) for row in by_start.tolist()))
    past, by = past_the_horn(given), length_scale(given)
    steal, made = START_TYPES.index("live_turnover"), START_TYPES.index("made_shot")
    assert past[made, int(100 * by) - 2] == 1.0 and past[made, int(100 * by) + 2] == 0.0
    assert past[steal, int(50 * by) - 2] == 1.0 and past[steal, int(100 * by)] == 0.5
    assert past[steal, int(150 * by) + 2] == 0.0


def test_the_league_at_its_seasons_end_is_what_a_replay_at_stage_3_has(paths: Paths) -> None:
    with visit(paths) as db:
        later = of_the_league(end_of_season(db, read_registry(repo_registry()), 2025), stand_in())
        with pytest.raises(SimulatorError, match="2019 has no regular game"):
            end_of_season(db, read_registry(repo_registry()), 2019)
        [game], league = games_of(db, 2025)[-1:], stand_in()
    assert later.flow is not None and later.flow.shifts is not None and later.ends is not None
    assert later.second is None and not later.flow.added.any()
    sims, _, _ = replay(game, league, 40, 7, later=later)
    assert sims.stage == 3 and all_passed(check(sims))
    assert sims.digest() != replay(game, league, 40, 7)[0].digest()


def test_the_flow_command_gives_each_part_and_what_was_expected(paths: Paths, league: None) -> None:
    run("db", "copy")
    dates = ("--from", str(FIRST), "--to", str(LAST))
    small = ("--start-k", "3", "--shift-k", "100", "--second-k", "200", "--every", "4")
    lines = run("backtest", "flow", *dates, *small, "--holdout").splitlines()
    assert lines[0].startswith(
        "Scored how a possession flows in 2 games on 2 dates, 2025-10-27 to 2025-10-28, each game as "
        "known at the pre_tip run, in "
    )
    heads = [line for line in lines if "lower is better" in line]
    assert len(heads) == len(scored.SCORED)
    assert heads[0].startswith("Chance length by start, over ") and "Absolute error in seconds" in heads[0]
    # A value other than the registry's own is set against it.
    assert sum(line.startswith("    against k 1000: ") for line in lines) == 3
    assert "What was expected and what happened, for each row, under the registry's own numbers:" in lines
    assert lines[-1].startswith("0 games had no numbers to start from and 0 had no chance loaded. 0 chances")
    assert "the season held back" in run("backtest", "flow", *dates, code=1)
    assert "numbers above 0" in run("backtest", "flow", *dates, "--start-k", "a,b", "--holdout", code=1)
    assert "1 or more" in run("backtest", "flow", *dates, "--every", "0", "--holdout", code=1)
