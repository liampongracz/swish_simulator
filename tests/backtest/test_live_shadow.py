"""The scored runs of games with an override, beside the same runs made without it."""

import json
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from swish.backtest.bets import Around, Score
from swish.backtest.live import LIVE_ID, LiveDay, score_day, score_to_date
from swish.backtest.pairs import GAME, WITH, WITHOUT, override_scores, pair_columns, projection_scores
from swish.backtest.record import read_rows
from swish.common import Paths
from swish.db import visit
from swish.pricer.price import price_run
from swish.simulator import files
from tests.backtest.test_live import DAY, NOW, live_game, stored
from tests.features.helpers import add_lineup_row, add_override, add_roster_spell, eastern
from tests.helpers import seeded_database
from tests.pricer.helpers import CONFIG, CUTOFF, GAME_ID, HOME_PLAYERS, HOME_TEAM, played
from tests.pricer.test_price import record_of

SHADOW = "shadow_test"
# A starter who played and one with no line in the box score, as ``live_game`` has it.
PLAYED, SAT = HOME_PLAYERS[0], HOME_PLAYERS[4]
ENTERED = CUTOFF - timedelta(hours=3)


@pytest.fixture
def paths(home: Path) -> Paths:
    return seeded_database(home)


def enter(paths: Paths, player_id: int, kind: str, value: float) -> int:
    return add_override(paths, ENTERED, player_id, value, game_id=GAME_ID, kind=kind)


def pair_of(paths: Paths, *, priced: bool = True, finished: bool = True) -> tuple[str, list[int]]:
    """A game with a live run that applied three overrides, and the run without them: other games, as
    another seed plays them. The one who sat was ruled out by hand, so the live run has nothing of him."""
    run_id = live_game(paths, played(400), finished=finished)
    for player_id in (PLAYED, SAT):
        add_roster_spell(paths, player_id, HOME_TEAM, eastern(date(2025, 10, 1), 12))
    entered = [
        enter(paths, PLAYED, "minutes_cap", 24),
        enter(paths, PLAYED, "minutes_target", 22),
        enter(paths, SAT, "availability", 0),
    ]
    other = played(400, seed=11)
    shadow = replace(record_of(other, run_type="shadow"), run_id=SHADOW, base_run_id=run_id)
    kept = files.read_record(files.keep(paths, other, shadow))
    with visit(paths) as db:
        price_run(db, paths, CONFIG, other, kept, CUTOFF + timedelta(minutes=16), "abc123")
        db.execute("UPDATE output.projection_runs SET override_ids = ? WHERE run_id = ?", [entered, run_id])
        db.execute("DELETE FROM output.projections WHERE run_id = ? AND entity_id = ?", [run_id, str(SAT)])
        # What each run flagged is said here: the live run the two sides of the spread, and its
        # shadow the over.
        db.execute("UPDATE output.market_edges SET status = 'no_edge' WHERE snapshot_id IN (2, 3)")
        for flagged, market, outcomes in (
            (run_id, "spreads", ["home", "away"]),
            (SHADOW, "totals", ["over"]),
        ):
            db.execute(
                "UPDATE output.market_edges SET status = 'flagged' WHERE run_id = ? AND snapshot_id = 2 "
                "AND market_key = ? AND outcome IN (SELECT unnest(?))",
                [flagged, market, outcomes],
            )
        if not priced:
            db.execute("DELETE FROM output.market_edges WHERE run_id = ?", [SHADOW])
    return run_id, entered


def score(paths: Paths) -> LiveDay:
    return score_day(paths, DAY, CONFIG, Around([]), NOW, "abc123")


def by_name(scores: list[Score]) -> dict[tuple[str, str], Any]:
    return {
        (one.segment, one.metric): (one.value, one.n)
        for one in scores
        if one.segment.startswith("overrides=")
    }


def expected(paths: Paths, run_id: str, entity: Any, stat: str) -> tuple[float, float]:
    [(mean, p_plays)] = stored(
        paths,
        "SELECT mean, coalesce(p_plays, 1) FROM output.projections "
        "WHERE run_id = ? AND entity_id = ? AND stat_name = ? AND period = 'full_game'",
        run_id, str(entity), stat,
    )  # fmt: skip
    return mean, p_plays


def test_the_flagged_bets_of_both_runs_are_scored_side_by_side(paths: Paths) -> None:
    pair_of(paths)
    day = score(paths)
    assert day.pairs == 1 and day.table is not None and day.shadow is not None
    scores = by_name(day.scores)

    spreads = day.table.columns["market"] == day.table.market_keys.index("spreads")
    flagged = day.table.where(spreads & day.table.word("status", "flagged"))
    assert len(flagged) == 2
    assert scores[WITH, "clv"] == (pytest.approx(float(flagged.clv.mean())), 2)
    assert scores[WITH, "roi"] == (pytest.approx(float(flagged.profit.mean())), 2)
    over = day.shadow.where(day.shadow.word("status", "flagged"))
    assert len(over) == 1
    assert scores[WITHOUT, "clv"] == (pytest.approx(float(over.clv[0])), 1)
    assert scores[WITHOUT, "roi"] == (pytest.approx(float(over.profit[0])), 1)
    assert {name for name, metric in scores if metric == "clv"} == {
        f"{side}{more}" for side in (WITH, WITHOUT) for more in ("", "|group=game_lines", "|cutoff=afternoon")
    }


def test_the_projections_of_the_overridden_players_are_scored_side_by_side(paths: Paths) -> None:
    run_id, _ = pair_of(paths)
    day = score(paths)
    scores = by_name(day.scores)

    # The one who played had 20 points in 30 minutes. A run expects of him his mean if he plays times
    # his chance of playing. The one ruled out by hand did nothing, as the live run said he would, and
    # the run without the override expected something of him.
    for side, run in ((WITH, run_id), (WITHOUT, SHADOW)):
        for stat, actual in (("points", 20), ("minutes", 30)):
            mean, plays = expected(paths, run, PLAYED, stat)
            missed = [mean * plays - actual]
            if run == SHADOW:
                mean, plays = expected(paths, run, SAT, stat)
                missed.append(mean * plays)
            else:
                missed.append(0.0)
            # Two overrides of one player are one projection.
            assert scores[f"{side}|stat={stat}", "mae"] == (pytest.approx(np.abs(missed).mean()), 2)
            assert scores[f"{side}|stat={stat}", "bias"] == (pytest.approx(np.mean(missed)), 2)
        margin, _ = expected(paths, run, GAME_ID, "margin")
        assert scores[f"{side}|stat=margin", "bias"] == (pytest.approx(margin - 10), 1)
        assert f"{side}|stat=total" in {name for name, _ in scores}


def test_each_override_has_its_rows_in_the_days_file(paths: Paths) -> None:
    run_id, entered = pair_of(paths)
    score(paths)
    rows = read_rows(paths.backtests / "live" / "2025-11-20.overrides.parquet")
    points = rows["stat"] == "points"
    assert sorted(
        zip(rows["override_id"][points], rows["override_type"][points], rows["entity"][points], strict=True)
    ) == [
        (entered[0], "minutes_cap", str(PLAYED)), (entered[1], "minutes_target", str(PLAYED)),
        (entered[2], "availability", str(SAT)),
    ]  # fmt: skip
    assert set(rows["source"]) == {"news_report"} and set(rows["cutoff"]) == {"afternoon"}
    # The game's margin is under each of the three, with the same numbers.
    margins = rows["stat"] == "margin"
    assert list(rows["entity"][margins]) == [GAME] * 3 and set(rows["actual"][margins]) == {10.0}
    assert set(rows["projected_with"][margins]) == {expected(paths, run_id, GAME_ID, "margin")[0]}
    assert set(rows["projected_without"][margins]) == {expected(paths, SHADOW, GAME_ID, "margin")[0]}


def test_a_shadow_run_changes_none_of_the_other_scores(paths: Paths) -> None:
    pair_of(paths)
    with_it = score(paths)
    with visit(paths) as db:
        db.execute("DELETE FROM output.projection_runs WHERE run_id = ?", [SHADOW])
    alone = score(paths)
    assert (with_it.runs, with_it.games, with_it.unpriced) == (alone.runs, alone.games, alone.unpriced)
    assert alone.pairs == 0 and by_name(alone.scores) == {}
    assert alone.scores == [one for one in with_it.scores if not one.segment.startswith("override")]
    # Its files went with it.
    assert sorted(file.name for file in (paths.backtests / "live").iterdir()) == [
        "2025-11-20.bets.parquet", "2025-11-20.projections.parquet",
    ]  # fmt: skip


def test_a_pair_with_one_run_unpriced_has_no_bets_to_compare(paths: Paths) -> None:
    pair_of(paths, priced=False)
    day = score(paths)
    names = {segment for segment, _ in by_name(day.scores)}
    assert day.pairs == 1 and names and all("|stat=" in name for name in names)


def test_a_pair_is_left_out_where_the_inputs_were_out_of_date(paths: Paths) -> None:
    pair_of(paths)
    with visit(paths) as db:
        db.execute(
            "UPDATE output.projection_runs SET stale_inputs = ?", [json.dumps({"features": "Not finished."})]
        )
    day = score(paths)
    assert day.stale == 1 and day.pairs == 0 and by_name(day.scores) == {}


def test_an_override_the_lineups_file_had_overtaken_is_not_scored(paths: Paths) -> None:
    pair_of(paths)
    add_lineup_row(paths, ENTERED + timedelta(hours=1), GAME_ID, HOME_TEAM, SAT, active=False)
    day = score(paths)
    assert set(day.overridden["entity"]) == {str(PLAYED), GAME}


def test_a_run_whose_only_override_was_overtaken_has_no_pair_at_all(paths: Paths) -> None:
    """The two runs are the same run, so their bets set side by side would say an override did nothing
    when none was tried."""
    run_id, entered = pair_of(paths)
    with visit(paths) as db:
        db.execute(
            "UPDATE output.projection_runs SET override_ids = ? WHERE run_id = ?", [entered[2:], run_id]
        )
    before = score(paths)
    assert before.pairs == 1 and (WITH, "clv") in by_name(before.scores)
    add_lineup_row(paths, ENTERED + timedelta(hours=1), GAME_ID, HOME_TEAM, SAT, active=False)
    day = score(paths)
    assert day.pairs == 0 and by_name(day.scores) == {}
    assert day.shadow is not None and not len(day.shadow)
    assert not len(day.overridden["actual"])
    # The live run is scored as ever, and the files of the pair there was are gone.
    assert day.scores == [one for one in before.scores if not one.segment.startswith("override")]
    assert sorted(file.name for file in (paths.backtests / "live").iterdir()) == [
        "2025-11-20.bets.parquet", "2025-11-20.projections.parquet",
    ]  # fmt: skip


def test_a_game_with_no_result_yet_has_nothing_projected_to_compare(paths: Paths) -> None:
    pair_of(paths, finished=False)
    day = score(paths)
    assert day.pairs == 1 and not len(day.overridden["actual"])
    assert {metric for _, metric in by_name(day.scores)} <= {"clv", "clv_dates", "model_edge"}


def test_every_live_day_so_far_has_its_pairs_scored_as_one(paths: Paths) -> None:
    pair_of(paths)
    day = score(paths)
    _, scores = score_to_date(paths, NOW)
    assert by_name(scores) == by_name(day.scores) != {}
    assert stored(
        paths,
        "SELECT count(*) FROM output.backtest_scores "
        "WHERE backtest_run_id = ? AND segment LIKE 'overrides=%'",
        LIVE_ID,
    ) == [(len(by_name(scores)),)]
    # The bets of the days before the flag rule are left out of both sides. The projections count.
    _, scores = score_to_date(paths, NOW, bets_from=DAY + timedelta(days=1))
    assert {metric for _, metric in by_name(scores)} == {"mae", "bias"}


def test_a_projection_under_two_overrides_is_counted_once() -> None:
    rows = {
        "game_id": np.array(["g", "g", "g"], dtype=object),
        "cutoff": np.array(["morning", "morning", "pre_tip"], dtype=object),
        "entity": np.array(["1", "1", "1"], dtype=object),
        "stat": np.array(["points", "points", "points"], dtype=object),
        "projected_with": np.array([10.0, 10.0, 16.0]),
        "projected_without": np.array([20.0, 20.0, 18.0]),
        "actual": np.array([12.0, 12.0, 12.0]),
    }
    assert by_name(projection_scores(rows)) == {
        (f"{WITH}|stat=points", "mae"): (3.0, 2), (f"{WITH}|stat=points", "bias"): (1.0, 2),
        (f"{WITHOUT}|stat=points", "mae"): (7.0, 2), (f"{WITHOUT}|stat=points", "bias"): (7.0, 2),
    }  # fmt: skip
    assert projection_scores({}) == []


def test_an_overrides_gain_is_scored_by_its_type_and_by_its_source() -> None:
    """Three overrides of two types over two dates. The first was in two runs of its game, and one game
    has two of them."""
    cap = ("minutes_cap", "news_report")
    rows = [
        # A morning's run and the pre-tip run it was still in, which is the one that counts.
        ("2026-12-22", "g1", "morning", "1", "minutes", 1, *cap, 10.0, 30.0, 24.0),
        ("2026-12-22", "g1", "pre_tip", "1", "minutes", 1, *cap, 25.0, 30.0, 24.0),
        ("2026-12-22", "g1", "pre_tip", "game", "margin", 1, *cap, 4.0, 5.0, 1.0),
        # Out by hand, and he did play a little.
        ("2026-12-22", "g1", "pre_tip", "2", "minutes", 2, "availability", "team", 0.0, 3.0, 6.0),
        ("2026-12-22", "g1", "pre_tip", "game", "margin", 2, "availability", "team", 4.0, 5.0, 1.0),
        # Another date, and a cap that moved nothing.
        ("2026-12-23", "g2", "afternoon", "1", "minutes", 3, *cap, 20.0, 20.0, 24.0),
    ]
    scores = {
        (one.segment, one.metric): (one.value, one.n, one.low is not None)
        for one in override_scores(pair_columns(rows))
    }
    assert scores["override_type=minutes_cap|stat=minutes", "scored"] == (2.0, 2, False)
    # 5 minutes closer, and nothing.
    assert scores["override_type=minutes_cap|stat=minutes", "gain"] == (2.5, 2, True)
    assert scores["override_type=minutes_cap|stat=minutes", "win_rate"] == (1.0, 1, False)
    assert scores["override_source=team|stat=minutes", "gain"] == (-3.0, 1, False)
    assert scores["override_source=team|stat=minutes", "win_rate"] == (0.0, 1, False)
    assert scores["override=all|stat=minutes", "scored"] == (3.0, 3, False)
    assert scores["override=all|stat=minutes", "gain"] == pytest.approx((2 / 3, 3, True))
    assert scores["override=all|stat=minutes", "win_rate"] == (0.5, 2, False)
    # The game's margin moved a point the right way, once, however many overrides it was under.
    assert scores["override=all|stat=margin", "gain"] == (1.0, 1, False)
    assert scores["override=all|stat=margin", "scored"] == (2.0, 2, False)
    assert override_scores({}) == []


def test_the_scores_of_a_days_overrides_are_written_with_the_rest(paths: Paths) -> None:
    pair_of(paths)
    day = score(paths)
    _, scores = score_to_date(paths, NOW)

    def of_type(found: list[Score]) -> dict[tuple[str, str], float]:
        return {
            (one.segment, one.metric): one.value for one in found if one.segment.startswith("override_type")
        }

    assert of_type(scores) == of_type(day.scores)
    rows = day.overridden
    sat = (rows["entity"] == str(SAT)) & (rows["stat"] == "minutes")
    # He sat, as the override said, so all that the run without it gave him is gained.
    [without] = rows["projected_without"][sat]
    assert without > 0
    assert of_type(scores)["override_type=availability|stat=minutes", "gain"] == pytest.approx(without)
