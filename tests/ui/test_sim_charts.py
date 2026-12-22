"""The charts of the Game page: a player's simulated games read from a run's own files, counted to the
shares the pricer stored, and drawn with the market's line where it is."""

import csv
from dataclasses import replace
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pytest

from swish.common import Paths
from swish.pricer import stats
from swish.pricer.stats import NOTHING_DRAWN
from swish.simulator import files
from swish.ui import format, queries, sim_charts
from swish.ui.queries import OddsPoint, StatSummary
from swish.ui.views import game
from tests.helpers import repo_paths
from tests.pricer.helpers import AWAY_PLAYERS, HOME_PLAYERS, built, stage_one
from tests.ui.game_day import MORNING_RUN, NEWS_RUN, STAR, TONIGHT, at, game_day, record, simulated
from tests.ui.test_queries_readonly import reading

CHARTED = {sim_charts.MINUTES, *sim_charts.STAT_COLUMNS, *sim_charts.COMBINATIONS}


@pytest.fixture
def day(home: Path) -> Paths:
    return game_day(home)


def folder_of(paths: Paths, run_id: str = NEWS_RUN) -> Path:
    return paths.run_folder(TONIGHT, run_id)


def test_the_statistics_are_counted_as_the_pricer_counts_them(home: Path) -> None:
    """The UI may not import the pricer, so it has the list again."""
    assert {name: stats.BASE_STATS[name] for name in sim_charts.STAT_COLUMNS} == sim_charts.STAT_COLUMNS
    assert stats.COMBINATIONS == sim_charts.COMBINATIONS
    assert sim_charts._NOTHING_DRAWN == NOTHING_DRAWN and stats.MINUTES == sim_charts.MINUTES
    assert CHARTED | {"double_double", "triple_double"} == set(format.STATS)
    # The page can show every statistic a book's over and under is collected on.
    seeds = (repo_paths(home).checkout / "database/seeds/market.markets.csv").read_text().splitlines()
    posted = {row["stat_name"] for row in csv.DictReader(seeds) if row["collect_group"] == "props_standard"}
    assert posted <= set(format.STATS) and set(game._CHARTED) == CHARTED


def test_the_shares_over_and_under_are_those_the_pricer_stored(day: Paths) -> None:
    """Every line of every prop of the run, counted again from its files."""
    with reading(day) as db:
        stored = db.execute(
            """
            SELECT lines.player_id, markets.stat_name, lines.outcome, lines.line, lines.model_prob
            FROM output.market_projections AS lines
            JOIN market.markets AS markets USING (market_key)
            WHERE lines.run_id = ? AND lines.player_id IS NOT NULL AND lines.outcome IN ('over', 'under')
            """,
            [NEWS_RUN],
        ).fetchall()
    assert len(stored) > 60 and {row[1] for row in stored} >= {"points", "points_rebounds_assists"}
    for player_id, stat, outcome, line, share in stored:
        values = sim_charts.read_player_distribution(folder_of(day), player_id, stat)
        assert values is not None
        counted = sim_charts.bins_of(values, 1, line).groupby("side")["games"].sum()
        assert counted.get(outcome.capitalize(), 0) / len(values) == share


def test_the_games_read_have_the_average_the_database_has(day: Paths) -> None:
    with reading(day) as db:
        lines = queries.game_player_box_score(db, NEWS_RUN)
    for line in lines[:4]:
        for stat in CHARTED:
            values = sim_charts.read_player_distribution(folder_of(day), line.player_id, stat)
            assert values is not None and float(np.mean(values)) == line.stats[stat].mean
            assert float(np.percentile(values, 90)) == line.stats[stat].p90


def kept(home: Path, sims: Any) -> Path:
    return files.keep(
        repo_paths(home), sims, replace(record("made", sims.game_id, at(17)), n_sims=sims.games)
    )


def test_a_combination_is_added_up_game_by_game_and_a_game_he_sat_out_is_left_out(home: Path) -> None:
    shape = (4, 2, len(HOME_PLAYERS))
    lines = {name: np.zeros(shape, dtype=np.int64) for name in ("seconds", "points", "oreb", "dreb", "ast")}
    lines |= {name: np.zeros(shape, dtype=np.int64) for name in ("stl", "blk")}
    lines["seconds"][:, 1, 0] = (1800, 0, 1230, 600)
    lines["points"][:, 1, 0] = (20, 0, 11, 0)
    lines["oreb"][:, 1, 0], lines["dreb"][:, 1, 0] = (1, 0, 2, 0), (4, 0, 3, 1)
    lines["ast"][:, 1, 0], lines["stl"][:, 1, 0], lines["blk"][:, 1, 0] = (
        (7, 0, 5, 0),
        (1, 0, 0, 2),
        (0, 0, 3, 0),
    )
    folder = kept(home, built(lines, np.full((4, 2), 100) + np.array([[3, 0], [0, 5], [1, 0], [0, 9]])))

    def read(stat: str) -> list[float] | None:
        found = sim_charts.read_player_distribution(folder, AWAY_PLAYERS[0], stat)
        return None if found is None else found.tolist()

    assert read("points") == [20, 11, 0] and read("rebounds") == [5, 5, 1]
    assert read("points_rebounds_assists") == [32, 21, 1] and read("blocks_steals") == [1, 3, 2]
    assert read("minutes") == [30.0, 20.5, 10.0]
    # A player who never took the floor, one who isn't in the run, and a statistic there isn't.
    assert sim_charts.read_player_distribution(folder, AWAY_PLAYERS[1], "points") is None
    assert sim_charts.read_player_distribution(folder, 999, "minutes") is None
    assert read("dunks") is None
    scores = sim_charts.read_game_distribution(folder)
    assert scores is not None
    assert scores[0].tolist() == [3, -5, 1, -9] and scores[1].tolist() == [203, 205, 201, 209]


def test_the_baselines_columns_are_read_and_a_game_with_nothing_drawn_is_left_out(home: Path) -> None:
    sims = stage_one(300)
    folder = kept(home, sims)
    last = len(AWAY_PLAYERS) - 1
    rebounds = sim_charts.read_player_distribution(folder, HOME_PLAYERS[0], "rebounds")
    assert rebounds is not None
    played = sims.stat("seconds")[:, 0, 0] > 0
    assert rebounds.tolist() == sims.stat("rebounds")[played, 0, 0].tolist()
    # The visitors' last player has no rate for steals, so no game of his has any.
    assert (sims.stat("seconds")[:, 1, last] > 0).any()
    assert sim_charts.read_player_distribution(folder, AWAY_PLAYERS[last], "steals") is None
    assert sim_charts.read_player_distribution(folder, AWAY_PLAYERS[last], "blocks_steals") is None
    assert sim_charts.read_player_distribution(folder, AWAY_PLAYERS[last], "blocks") is not None


def test_the_margin_and_the_total_are_those_of_the_simulated_games(day: Paths) -> None:
    sims = simulated()
    found = sim_charts.read_game_distribution(folder_of(day))
    assert found is not None
    assert found[0].tolist() == sims.margin.tolist() and found[1].tolist() == sims.total.tolist()


def test_a_run_whose_files_are_gone_gives_nothing(day: Paths, tmp_path: Path) -> None:
    for gone in (None, tmp_path / "nowhere"):
        assert sim_charts.read_player_distribution(gone, STAR, "points") is None
        assert sim_charts.read_game_distribution(gone) is None


# What is drawn.


def named(chart: Any) -> list[str]:
    """The names of the lines drawn over a chart, from the top."""
    spec = chart.to_dict()
    texts = [layer for layer in spec["layer"] if layer["mark"]["type"] == "text"]
    return [spec["datasets"][layer["data"]["name"]][0]["name"] for layer in texts]


def places(chart: Any) -> list[float]:
    """Where those lines are."""
    spec = chart.to_dict()
    rules = [layer for layer in spec["layer"] if layer["mark"]["type"] == "rule"]
    return [spec["datasets"][layer["data"]["name"]][0]["at"] for layer in rules]


def legend(chart: Any) -> list[str]:
    return list(chart.to_dict()["layer"][0]["encoding"]["color"]["scale"]["domain"])


def test_a_histogram_is_split_at_the_line_with_the_share_of_each_side() -> None:
    values = np.array([10, 12, 12, 13, 15, 15, 16, 20])
    chart = sim_charts.player_histogram_chart(values, "points", 12.5, 13.5)
    assert legend(chart) == ["Over 12.5: 62.5%", "Under 12.5: 37.5%"]
    assert named(chart) == ["Market 12.5", "Best price 13.5"] and places(chart) == [12.5, 13.5]
    # The same line isn't drawn twice, and a whole number can land on it.
    whole = sim_charts.player_histogram_chart(values, "points", 12.0, 12.0)
    assert named(whole) == ["Market 12.0"]
    assert legend(whole) == ["Over 12.0: 62.5%", "Under 12.0: 12.5%", "Exactly 12.0: 25.0%"]
    alone = sim_charts.player_histogram_chart(values, "points")
    assert named(alone) == [] and alone.to_dict()["layer"][0]["encoding"]["color"]["legend"] is None


def test_a_count_has_a_bar_for_each_number_and_minutes_one_for_every_two() -> None:
    bars = sim_charts.bins_of(np.array([0, 1, 1, 3]), 1)
    assert bars[["start", "end", "covers", "games"]].to_numpy().tolist() == [
        [-0.5, 0.5, "0", 1], [0.5, 1.5, "1", 2], [2.5, 3.5, "3", 1],
    ]  # fmt: skip
    minutes = sim_charts.bins_of(np.array([30.0, 31.9, 32.0, 33.5]), 2, 32.5)
    assert minutes[["start", "covers", "side", "games"]].to_numpy().tolist() == [
        [30.0, "30 to 32", "Under", 2], [32.0, "32 to 34", "Over", 1], [32.0, "32 to 34", "Under", 1],
    ]  # fmt: skip
    assert minutes["share"].sum() == 1


def test_a_games_chart_has_the_markets_line_and_the_models() -> None:
    chart = sim_charts.game_market_chart(
        np.array([-3, 4, 8]), "NYK margin", ("Market NYK -4.5", 4.5), ("Fair NYK -5.0", 5.0)
    )
    assert named(chart) == ["Market NYK -4.5", "Fair NYK -5.0"] and places(chart) == [4.5, 5.0]
    assert named(sim_charts.game_market_chart(np.array([1]), "NYK margin")) == []


def test_the_percentiles_are_drawn_where_the_games_are_gone(day: Paths) -> None:
    with reading(day) as db:
        [star] = [line for line in queries.game_player_box_score(db, MORNING_RUN) if line.player_id == STAR]
    points = star.stats["points"]
    chart = sim_charts.quantile_chart(points, "points", 14.5)
    assert chart is not None and points.p50 is not None
    assert named(chart) == [f"Median {points.p50:.1f}", "Market 14.5"]
    [bands] = [rows for rows in chart.to_dict()["datasets"].values() if "low" in rows[0]]
    assert [(band["low"], band["high"]) for band in bands] == [
        (points.p10, points.p90), (points.p25, points.p75),
    ]  # fmt: skip
    # A chance, such as a double-double's, has an average alone.
    assert (
        sim_charts.quantile_chart(
            StatSummary(0.2, None, None, None, None, None, None, False), "double_double"
        )
        is None
    )


def test_the_odds_are_drawn_on_a_scale_of_their_own_with_the_runs_made_meanwhile() -> None:
    points = [
        OddsPoint(at(hour), "interval", key, line, 0.5, 4)
        for hour, line in ((10, -4.5), (14, -5.5))
        for key in ("spreads", "h2h")
    ]
    runs = [("Morning run", at(10, 3)), ("News run", at(18))]
    chart = sim_charts.odds_timeline_chart(points, "spreads", runs)
    assert chart is not None
    spec = chart.to_dict()
    drawn = [spec["datasets"][layer["data"]["name"]] for layer in spec["layer"]]
    # A run made after the last snapshot would stretch the chart past the odds.
    assert [one["name"] for one in drawn[0]] == ["Morning run"]
    assert [one["value"] for one in drawn[1]] == [-4.5, -5.5]
    chance = sim_charts.odds_timeline_chart(points, "h2h", [])
    assert chance is not None
    assert [one["value"] for one in list(chance.to_dict()["datasets"].values())[-1]] == [0.5, 0.5]
    assert sim_charts.odds_timeline_chart(points, "totals", runs) is None


def test_one_players_games_are_read_without_the_rest_of_the_run(day: Paths) -> None:
    """The statement asks the file for one player, so a click doesn't wait for a whole run."""
    file = str(folder_of(day) / files.PLAYERS_FILE)
    with duckdb.connect() as scratch:
        [(_, plan)] = scratch.execute(f"EXPLAIN {queries.SIMULATED_LINES}", [file, STAR]).fetchall()
    assert "player_id=" in plan.replace(" ", "")
