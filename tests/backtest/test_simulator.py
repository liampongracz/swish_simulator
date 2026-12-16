"""Stage 2's simulated games against the real ones: the checks of the simulator's steps S3 and S4."""

import csv
import itertools
import pickle
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from typer.testing import CliRunner

from swish.backtest.cli import _pieces_kept, _switches_of
from swish.backtest.errors import BacktestError
from swish.backtest.gate import AGAINST_STAGE_1, STAGE_1_CLOSE, STAGE_2_CLOSE, GateRows, learn
from swish.backtest.market import Closing
from swish.backtest.simulator import (
    ALL_IN,
    COVERED,
    REALISM,
    Ranged,
    Simulated,
    _flipped,
    backward_scored,
    covered,
    event_words,
    figures_of,
    gated,
    in_middle,
    joined,
    nights_asked,
    pieces_of,
    placed,
    portable,
    ranged_of,
    realism_of,
    reconciled_row,
    score_facts,
    score_game,
    score_without,
    stretches_of,
    walk_simulator,
    weights_asked,
    write_team_games,
)
from swish.cli import app
from swish.common import Paths, PricerSettings, Runtime
from swish.common.checkout import Checkout
from swish.common.settings import load_settings
from swish.db import visit
from swish.features import read_registry
from swish.pricer.settle import Market
from swish.simulator import stage2
from swish.simulator.output import Simulations
from swish.simulator.rates import stand_in
from swish.simulator.record import (
    BENCHING,
    CLOSING,
    FOUL_TROUBLE,
    GAME_STATE,
    NIGHTS,
    RECONCILIATION,
    SHOT_PROFILE,
    RunSettings,
)
from swish.simulator.rotation import AWAY, HOME, REGULATION_STEPS
from tests.backtest.test_baseline import run
from tests.features.helpers import repo_registry
from tests.helpers import repo_paths
from tests.pricer.helpers import stage_one
from tests.simulator.helpers import CONFIG, SEED, stage_2_context


def grid() -> np.ndarray:
    """A team's regulation: its five starters to step 50 and from step 70, and the bench between."""
    fives = np.tile(np.arange(5), (REGULATION_STEPS, 1))
    fives[50:70] += 5
    return fives


def test_the_realism_of_a_rotation() -> None:
    found = realism_of(grid())
    # The starters are together 38 minutes; five come on at step 50 and five at 70; each starter
    # plays spells of 25 and 13 minutes and each reserve one of 10; and any two starters share 38.
    assert found["starting_five"] == 38.0 and found["substitutions"] == 10.0
    assert found["spell_spread"] == pytest.approx(np.std([25.0] * 5 + [13.0] * 5 + [10.0] * 5))
    assert found["top_pair"] == 38.0
    # A change at a quarter's start is the coach's at the break, and isn't counted.
    at_the_break = np.tile(np.arange(5), (REGULATION_STEPS, 1))
    at_the_break[48:72] += 5
    assert realism_of(at_the_break)["substitutions"] == 0.0


def test_a_count_is_placed_among_the_simulated_ones_at_random_within_its_step() -> None:
    drawn = np.array([1, 2, 3, 3, 4])
    assert placed(3, drawn, 0.5) == pytest.approx(0.6)
    assert placed(3, drawn, 0.0) == pytest.approx(0.4) and placed(3, drawn, 1.0) == pytest.approx(0.8)
    assert placed(0, drawn, 0.7) == 0.0 and placed(9, drawn, 0.3) == 1.0


BOX_COLUMNS = ("fgm", "fga", "fg3m", "fg3a", "ftm", "fta", "oreb", "dreb", "ast", "stl", "blk", "tov", "pf")


def real_of(sims: Simulations, game: int) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    """One simulated game written as if it had been played: its players' lines and its box score."""
    roster = sims.roster
    lines, box = [], []
    for team, team_id in enumerate(roster.team_ids):
        for place, player_id in enumerate(roster.player_ids[team]):
            seconds = int(sims.stat("seconds")[game, team, place])
            if player_id and seconds:
                stat = {name: int(sims.stat(name)[game, team, place]) for name in sims.stats}
                lines.append(
                    ("g", team_id, int(player_id), seconds, stat["points"], stat["oreb"] + stat["dreb"],
                     stat["ast"], stat["fg3m"], stat["stl"], stat["blk"], stat["tov"])
                )  # fmt: skip
        assert sims.possessions is not None
        totals = sims.lines[game, team].astype(int).sum(axis=0)
        line = dict(zip(sims.stats, totals, strict=True))
        box.append(
            ("g", team_id, team == HOME, 4 + int(sims.overtimes[game]), int(sims.points[game, team]),
             int(sims.possessions[game, team].sum()), *(line[name] for name in BOX_COLUMNS))
        )  # fmt: skip
    return lines, box


def test_games_drawn_from_the_simulated_ones_land_in_their_ranges_as_often_as_the_ranges_say() -> None:
    prepared = stage2.prepare(stage_2_context(), CONFIG, stand_in())
    sims = stage2.draw(prepared, 300, SEED, 0, traced=4)
    real = stage2.draw(prepared, 40, SEED, 1)
    walked = Simulated("pre_tip", sims=300)
    expected = {
        (team_id, int(player_id)): float(stage2.expected_seconds(prepared)[team, place])
        for team, team_id in enumerate(sims.roster.team_ids)
        for place, player_id in enumerate(sims.roster.player_ids[team])
    }
    plan = (np.stack([sims.trace.fives[:, 0, HOME], sims.trace.fives[:, 0, AWAY]], axis=1),  # type: ignore[attr-defined]
            list(sims.roster.team_ids))  # fmt: skip
    random = np.random.default_rng(1)
    for game in range(real.games):
        lines, box = real_of(real, game)
        score_game(walked, sims, expected, plan, lines, box, (0.0, 230.0), random)
    # Each real game was one more draw of the same, so its counts fall in the middle 50 and 80
    # percent about as often as those say.
    fifty, eighty, of = walked.minutes_coverage
    assert of > 400 and abs(fifty / of - 0.5) < 0.08 and abs(eighty / of - 0.8) < 0.06
    for stat in COVERED:
        fifty, eighty, of = walked.coverage[stat]
        assert of > 400 and abs(fifty / of - 0.5) < 0.08 and abs(eighty / of - 0.8) < 0.06, stat
    # Every player's average is about stage 1's, and the rotations were looked at.
    apart = [abs(simulated - mine) for mine, _, simulated in walked.minutes]
    assert len(apart) == 40 * 16 and max(apart) < 2.0
    assert all([len(one) for one in walked.realism[name]] == [80, 320, 320] for name, _ in REALISM)
    # The league's figures of the real games are the simulated ones', near enough.
    for name, _words, real_figure, drawn_figure, within in figures_of(walked):
        assert within is not None and abs(real_figure - drawn_figure) < 10 * within, name
    assert len(walked.margins) == 40 and len(walked.spreads["total"][1]) == 40 * 300
    assert len(walked.team_games) == 80
    # The game's facts: blowouts, players fouled out and benches emptied.
    score_facts(walked, sims, 25.0, {sims.roster.team_ids[HOME]: 1})
    assert walked.blowouts[-1][0] == 1.0 and 0.0 <= walked.blowouts[-1][1] <= 1.0
    assert [real for real, _ in walked.fouled_out] == [1.0] and len(walked.emptied) == 2
    # The same games with an event switched off are kept beside them.
    score_without(walked, BENCHING, sims, expected, plan)
    assert len(walked.without_minutes[BENCHING]) == 16 and not walked.without_minutes[CLOSING]
    assert len(walked.without_fouled_out[BENCHING]) == 2 and len(walked.without_emptied[BENCHING]) == 2
    assert all(len(walked.without_realism[BENCHING][name]) == 8 for name, _ in REALISM)


def test_the_team_games_are_written_one_row_each(tmp_path: Path) -> None:
    walked = Simulated("pre_tip")
    walked.team_games = [
        {"game_id": "a", "team_id": 1, "points": 100.0},
        {"game_id": "a", "team_id": 2, "points": 98.0},
    ]
    file = tmp_path / "simulator" / "team-games.csv"
    write_team_games(walked, file)
    with file.open() as written:
        rows = list(csv.DictReader(written))
    assert [row["team_id"] for row in rows] == ["1", "2"] and rows[0]["points"] == "100.0"


@pytest.fixture
def paths(home: Path) -> Paths:
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    return repo_paths(home)


def test_a_walk_of_dates_with_no_game_plays_none(paths: Paths) -> None:
    with visit(paths) as db:
        registry = read_registry(repo_registry())
        walked = walk_simulator(db, date(2024, 11, 1), date(2024, 11, 3), "pre_tip", registry, CONFIG)
    assert (walked.games, walked.dates, walked.team_games) == (0, 0, [])
    run("db", "copy")
    shown = run("backtest", "simulator", "--from", "2024-11-01", "--to", "2024-11-03", code=1)
    assert shown.startswith("Played 0 games on 0 dates, 2024-11-01 to 2024-11-03, 100 times each at stage 2")
    assert "--sims, --every, --pilot and --workers are 1 or more" in run(
        "backtest", "simulator", "--from", "2024-11-01", "--to", "2024-11-03", "--sims", "0", code=1
    )
    dates = ("--from", "2024-11-01", "--to", "2024-11-03")
    assert "--switch names some of" in run("backtest", "simulator", *dates, "--switch", "state", code=1)
    assert "--no-events says not to" in run(
        "backtest", "simulator", *dates, "--switch", "game_state", "--no-events", code=1
    )
    shown = run("backtest", "simulator", *dates, "--switch", "game_state,shot_profile", code=1)
    assert shown.startswith("Played 0 games")


def test_the_switches_named_are_played_once_each_in_their_own_order() -> None:
    assert _switches_of(None, True, CONFIG) is None
    # Named in any order or more than once, the same switches are the same run.
    both = _switches_of("shot_profile, game_state,game_state", True, CONFIG)
    assert both == [GAME_STATE, SHOT_PROFILE] == _switches_of("game_state,shot_profile", True, CONFIG)
    for wrong in ("state", ",", "game_state,state"):
        with pytest.raises(BacktestError, match="--switch names some of"):
            _switches_of(wrong, True, CONFIG)
    with pytest.raises(BacktestError, match="--no-events says not to"):
        _switches_of("game_state", False, CONFIG)
    # The nights are switched only where any is drawn, and naming them where none is is refused.
    spreads = ("team_night", "game_pace", "game_night", "usage_night", "rebounding_night")
    drawn = CONFIG.model_copy(
        update={f"{name}_spread": 0.0 for name in spreads[1:]} | {"game_night_spread": 4.0}
    )
    dark = CONFIG.model_copy(update={f"{name}_spread": 0.0 for name in spreads})
    assert _switches_of("nights", True, drawn) == [NIGHTS]
    with pytest.raises(BacktestError, match="names nights, which the settings leave off"):
        _switches_of("game_state,nights", True, dark)


def test_kept_pieces_are_the_commit_s_own_and_the_working_copy_s(paths: Paths) -> None:
    run("db", "copy")
    checkout = Checkout(root=Path(), kind="working clone", commit="abc123", changes=())
    clean = Runtime(paths=paths, checkout=checkout, settings=load_settings(paths))
    asked = {
        "run": "afternoon",
        "registry": read_registry(repo_registry()),
        "config": CONFIG,
        "switches": None,
        "pricer": PricerSettings(),
    }
    first, last = date(2024, 11, 1), date(2024, 11, 3)
    kept = _pieces_kept(asked, clean, first, last, 4)
    assert kept is not None and kept == _pieces_kept(asked, clean, first, last, 4)
    assert kept.is_relative_to(paths.backtests)
    # Edits the commit doesn't have, or a checkout git can't read: a piece walked then can't be told
    # from the commit's own, so none is read back or kept.
    for changed in (
        replace(checkout, changes=("src/swish/simulator/loop.py",)),
        replace(checkout, commit=None),
    ):
        assert _pieces_kept(asked, replace(clean, checkout=changed), first, last, 4) is None
    # Another commit, other settings, or a fresh working copy of the database: another folder.
    later = replace(clean, checkout=replace(checkout, commit="def456"))
    assert _pieces_kept(asked, later, first, last, 4) != kept
    assert _pieces_kept(asked | {"switches": [GAME_STATE]}, clean, first, last, 4) != kept
    # The pricer's settings price the closing lines the gate scores.
    power = PricerSettings().model_copy(update={"sharp_weight": 2.0})
    assert _pieces_kept(asked | {"pricer": power}, clean, first, last, 4) != kept
    run("db", "copy")
    assert _pieces_kept(asked, clean, first, last, 4) not in (kept, None)


def test_each_event_is_switched_the_other_way_from_the_settings() -> None:
    settings = RunSettings(stage=2)
    # A player is sat from his fifth foul, and the check plays the games with nobody sat.
    assert CONFIG.foul_trouble_from == 5 and event_words(CONFIG)[FOUL_TROUBLE] == "No fouls"
    flipped, config = _flipped(FOUL_TROUBLE, settings, CONFIG)
    assert flipped.layers_off == (FOUL_TROUBLE,) and config == CONFIG
    # Where nobody is sat, it plays them with every foul's sits.
    none = CONFIG.model_copy(update={"foul_trouble_from": 6})
    assert event_words(none)[FOUL_TROUBLE] == "All fouls"
    flipped, config = _flipped(FOUL_TROUBLE, settings, none)
    assert flipped == settings and config.foul_trouble_from == 2
    flipped, config = _flipped(CLOSING, settings, CONFIG)
    assert flipped.layers_off == (CLOSING,) and config == CONFIG
    flipped, config = _flipped(GAME_STATE, settings, CONFIG)
    assert flipped.layers_off == (GAME_STATE,) and config == CONFIG
    assert event_words(CONFIG)[GAME_STATE] == "No state"
    assert event_words(CONFIG)[SHOT_PROFILE] == "No profile"
    flipped, config = _flipped(SHOT_PROFILE, settings, CONFIG)
    assert flipped.layers_off == (SHOT_PROFILE,) and config == CONFIG
    assert stage2.prepare(stage_2_context(), none, stand_in()).trouble is None


def real_lines(sims: Simulations, game: int) -> list[tuple[Any, ...]]:
    """Each player's line in one of the simulated games, as ``PLAYER_RESULTS`` gives a real game's:
    the game, team and player, his seconds and then his counts of ``COVERED``."""
    lines = []
    for team, team_id in enumerate(sims.roster.team_ids):
        for place, player_id in enumerate(sims.roster.player_ids[team]):
            seconds = float(sims.stat("seconds")[game, team, place])
            if player_id and seconds > 0:
                counts = [
                    float(sims.stat("points")[game, team, place]),
                    float(sims.stat("oreb")[game, team, place] + sims.stat("dreb")[game, team, place]),
                    *(
                        float(sims.stat(name)[game, team, place])
                        for name in ("ast", "fg3m", "stl", "blk", "tov")
                    ),
                ]
                lines.append(("g", int(team_id), int(player_id), seconds, *counts))
    return lines


def test_the_backward_pass_scores_everything_in_against_the_same_games_switched() -> None:
    context = stage_2_context()
    prepared = stage2.prepare(context, CONFIG, stand_in())
    sims = stage2.draw(prepared, 200, SEED, 0)
    real = stage2.draw(prepared, 1, SEED, 5)
    lines = real_lines(real, 0)
    home, away = (float(real.stat("points")[0, team].sum()) for team in (HOME, AWAY))
    box = [("g", 1, True, None, home), ("g", 2, False, None, away)]
    day = date(2025, 1, 2)
    # The same games against themselves: every score is level.
    rows = GateRows()
    backward_scored(rows, day, sims, sims, lines, box)
    for name in ("minutes", *COVERED):
        assert rows.lines[name].rows[day] > 0, name
        assert rows.lines[name].players[day] == pytest.approx(rows.lines[name].league[day])
        assert rows.ranged[name].players[day] == pytest.approx(rows.ranged[name].league[day])
    for name in ("margin", "total"):
        assert rows.games[name].rows[day] == 1
        assert rows.games[name].players[day] == pytest.approx(rows.games[name].league[day])
    # Against other games, as a switch flipped gives, everything in is the new version and those
    # the old.
    switched = GateRows()
    other = stage2.draw(prepared, 200, SEED, 1)
    backward_scored(switched, day, sims, other, lines, box)
    assert switched.lines["points"].players[day] == pytest.approx(rows.lines["points"].players[day])
    assert switched.lines["points"].league[day] != pytest.approx(rows.lines["points"].league[day])
    assert switched.games["margin"].compared() is not None
    # The ranges are counted by season, for everything in and for each switch.
    walked = Simulated("afternoon")
    random = np.random.default_rng(3)
    covered(walked, ALL_IN, 2024, sims, lines, random)
    covered(walked, GAME_STATE, 2024, other, lines, random)
    counts = walked.seasons_covered[ALL_IN][2024]
    assert set(counts) == {"minutes", *COVERED}
    assert all(0 <= fifty <= eighty <= placed_ for fifty, eighty, placed_ in counts.values())
    assert counts["minutes"][2] == rows.lines["minutes"].rows[day]
    assert walked.seasons_covered[GAME_STATE][2024]["minutes"][2] > 0


def test_the_gate_prices_each_closing_line_from_both_stages_simulated_games() -> None:
    context = stage_2_context()
    prepared = stage2.prepare(context, CONFIG, stand_in())
    sims = stage2.draw(prepared, 200, SEED, 0)
    real = stage2.draw(prepared, 1, SEED, 5)
    lines = real_lines(real, 0)
    home, away = (float(real.stat("points")[0, team].sum()) for team in (HOME, AWAY))
    box = [("g", 1, True, None, home), ("g", 2, False, None, away)]
    day = date(2025, 1, 2)
    _, _, played, _, points, *_ = lines[0]
    markets = {
        "points": Market(
            "player_points", "player", "full_game", "points", "player_over_under", "props_standard"
        ),
        "moneyline": Market("h2h", "game", "full_game", "margin", "moneyline", "game_lines"),
    }
    closing = [
        Closing(markets["points"], int(played), "over", points - 0.5, 0.55),
        Closing(markets["moneyline"], None, "home", None, 0.5),
        # A player who didn't play.
        Closing(markets["points"], 999_999, "over", 9.5, 0.5),
    ]
    rows = GateRows()
    # Stage 1's games are of the same teams and players, each line drawn by itself.
    gated(rows, day, 2024, context, sims, stage_one(400), lines, box, closing)
    # His points went over the line: only he is priced, by both stages.
    assert rows.props[AGAINST_STAGE_1].rows[day] == 1
    assert rows.props[STAGE_2_CLOSE].league[day] == pytest.approx(-np.log(0.55))
    assert rows.props[STAGE_1_CLOSE].players[day] == pytest.approx(rows.props[AGAINST_STAGE_1].league[day])
    assert rows.props[STAGE_2_CLOSE].players[day] == pytest.approx(rows.props[AGAINST_STAGE_1].players[day])
    assert set(rows.markets) == {"player_points", "h2h"}
    [(_, chance, market, won)] = rows.markets["h2h"]
    assert chance == pytest.approx(float((sims.margin > 0).mean())) and market == 0.5 and won == (home > away)


def test_real_margins_and_totals_drawn_like_the_simulated_land_in_their_ranges() -> None:
    prepared = stage2.prepare(stage_2_context(), CONFIG, stand_in())
    sims = stage2.draw(prepared, 400, SEED, 0)
    real = stage2.draw(prepared, 200, SEED, 1)
    random = np.random.default_rng(2)
    ranged = [
        ranged_of(sims, float(margin), float(total), random)
        for margin, total in zip(real.margin, real.total, strict=True)
    ]
    for name in ("margin", "total"):
        places = [getattr(one, f"{name}_at") for one in ranged]
        assert abs(np.mean([in_middle(at)[0] for at in places]) - 0.5) < 0.12, name
        assert abs(np.mean([in_middle(at)[1] for at in places]) - 0.8) < 0.1, name
        # What happened misses the simulated average by about the simulated spread.
        miss = np.sqrt(np.mean([(getattr(one, name) - getattr(one, f"{name}_mean")) ** 2 for one in ranged]))
        assert miss == pytest.approx(getattr(ranged[0], f"{name}_spread"), rel=0.25), name
    assert all(0.0 <= one.blowouts <= 1.0 for one in ranged)
    assert ranged[0].margin_spread == pytest.approx(float(np.std(sims.margin)))


# The reconciliation (S5) and the team's night and the game's pace (2.6b).


def written(bottom: float, top: float, pace: float = 98.0) -> dict[str, Any]:
    """A run record's reconciliation, the home team rated ``bottom`` and ``top`` and the visitors 4
    lower in each."""
    figures = {
        "bottom_up": {"home": bottom, "away": bottom - 4, "pace": pace},
        "top_down": {"home": top, "away": top - 4, "pace": pace + 2},
    }
    return {**figures, "target": figures["bottom_up"], "landed": figures["bottom_up"]}


def test_a_reconciled_games_forecasts_are_set_beside_what_happened() -> None:
    # The home team scores 110 on 100 possessions, the visitors 99 on 98.
    box = [("g", 1, True, 4, 110, 100.0), ("g", 2, False, 4, 99, 98.0)]
    row = reconciled_row(date(2025, 1, 2), written(110.0, 114.0), box)
    assert row is not None
    assert row["real_home"] == pytest.approx(110.0) and row["real_away"] == pytest.approx(99 / 0.98)
    assert row["real_pace"] == 99.0 and row["top_down_pace"] == 100.0 and row["bottom_up_away"] == 106.0
    assert reconciled_row(date(2025, 1, 2), written(110.0, 114.0), box[:1]) is None
    assert reconciled_row(date(2025, 1, 2), {"bottom_up": {}}, box) is None


def test_the_weight_asked_for_puts_the_blend_nearest_what_happened() -> None:
    random = np.random.default_rng(5)
    rows = []
    for day in range(60):
        bottom, top = 110 + random.normal(0, 2), 110 + random.normal(0, 4)
        # What happens is 70% of the way from the bottom-up figure to the top-down one, with noise.
        real = bottom + 0.7 * (top - bottom) + random.normal(0, 1)
        row = reconciled_row(
            date(2025, 1, 1 + day % 28),
            written(bottom, top),
            [("g", 1, True, 4, real, 100.0), ("g", 2, False, 4, real - 4, 100.0)],
        )
        assert row is not None
        rows.append(row)
    asked = weights_asked(rows, np.random.default_rng(1), resamples=200)
    assert asked["rate"].weight == pytest.approx(0.7, abs=0.05)
    assert asked["rate"].low < asked["rate"].weight < asked["rate"].high and asked["rate"].count == 120
    # The real pace is the top-down one every time, 100 possessions: a weight of 1.
    assert asked["pace"].weight == pytest.approx(1.0)
    assert weights_asked([], random) == {}


def test_the_team_night_and_the_game_pace_are_sized_from_what_the_simulated_games_leave_over() -> None:
    random = np.random.default_rng(3)
    team_games = []
    for game in range(400):
        # Real points miss their averages by 12 and the simulated games vary by 10 around them, so
        # a night of the root of 144 less 100 is asked for, on top of the run's 2. With 100
        # possessions a game, a point a game is a point for each 100 possessions.
        shared = random.normal(0, 0.03)
        for is_home in (True, False):
            team_games.append(
                {
                    "game_id": str(game),
                    "is_home": is_home,
                    "points": 110 + random.normal(0, 12),
                    "points_mean": 110.0,
                    "points_var": 100.0,
                    "possessions": 100 * np.exp(shared + random.normal(0, 0.01)),
                    "possessions_mean": 100.0,
                    "possessions_var": 1.0,
                    "points_link": 0.2,
                }
            )
    asked = nights_asked(team_games, 2.0, 0.0)
    assert asked is not None and asked.team_games == 800
    assert asked.missed == pytest.approx(12, rel=0.08) and asked.within == pytest.approx(10.0)
    assert asked.team_night == pytest.approx(np.sqrt(4 + asked.missed**2 - 100))
    # Possessions miss by about 3.2% and vary 1%: a game's pace of about 3%.
    assert asked.game_pace == pytest.approx(0.03, abs=0.005)
    assert abs(asked.link) < 0.15 and asked.simulated_link == pytest.approx(0.2)
    # The simulated points move together by 0.2 of their variance of 100, 20 points, and the real
    # misses by about nothing, so no game's night is asked for.
    assert asked.simulated_together == pytest.approx(20.0) and asked.game_night == 0.0
    assert nights_asked([], 0.0, 0.0) is None


def test_the_games_night_is_sized_from_how_much_more_the_real_misses_move_together() -> None:
    random = np.random.default_rng(4)
    team_games = []
    for game in range(4000):
        # The two teams' real points share a miss of 6 points a game, 36 together, and the simulated
        # points move together by 0.1 of their variance of 100, 10: a game's night of the root of 26
        # less the 3 the run drew, squared, is asked for.
        both = random.normal(0, 6)
        for is_home in (True, False):
            team_games.append(
                {
                    "game_id": str(game),
                    "is_home": is_home,
                    "points": 110 + both + random.normal(0, 8),
                    "points_mean": 110.0,
                    "points_var": 100.0,
                    "possessions": 100.0,
                    "possessions_mean": 100.0,
                    "possessions_var": 1.0,
                    "points_link": 0.1,
                }
            )
    asked = nights_asked(team_games, 0.0, 0.0, 3.0)
    assert asked is not None
    assert asked.together == pytest.approx(36, abs=3) and asked.simulated_together == pytest.approx(10.0)
    assert asked.game_night == pytest.approx(np.sqrt(9 + asked.together - 10))
    assert asked.link == pytest.approx(36 / 100, abs=0.04)


def test_the_reconciliation_and_the_nights_are_switched_off_by_the_check() -> None:
    settings = RunSettings(stage=2)
    # The nights are switched only where any is drawn: a player's usage or rebounding on the night
    # is enough.
    spreads = (
        "team_night_spread",
        "game_pace_spread",
        "game_night_spread",
        "usage_night_spread",
        "rebounding_night_spread",
    )
    assert NIGHTS not in event_words(CONFIG.model_copy(update=dict.fromkeys(spreads, 0.0)))
    for spread in spreads:
        drawn = CONFIG.model_copy(update=dict.fromkeys(spreads, 0.0) | {spread: 0.03})
        assert event_words(drawn)[NIGHTS] == "No nights"
    words = event_words(CONFIG.model_copy(update={"game_pace_spread": 0.03}))
    assert words[RECONCILIATION] == "No reconcile" and words[NIGHTS] == "No nights"
    for switch in (RECONCILIATION, NIGHTS):
        flipped, config = _flipped(switch, settings, CONFIG)
        assert flipped.layers_off == (switch,) and config == CONFIG


def test_a_walk_refuses_dates_that_reach_into_the_season_held_back_even_off_its_stride() -> None:
    class Games:
        """A database that has two games: one of 2024-25, then one of the season held back."""

        def execute(self, *_: Any) -> "Games":
            return self

        def fetchall(self) -> list[tuple[Any, ...]]:
            return [
                (date(2025, 4, 13), "0022401230", None, 2024),
                (date(2025, 10, 21), "0022500001", None, 2025),
            ]

    # Every other game is only the first, of 2024-25; the dates still reach into 2025-26.
    with pytest.raises(BacktestError, match="reaches into 2025-26, the season held back"):
        walk_simulator(Games(), date(2025, 4, 13), date(2025, 10, 21), "pre_tip", {}, CONFIG, every=2)  # type: ignore[arg-type]


def test_the_dates_are_cut_into_stretches_of_about_as_many_games_none_sharing_a_date() -> None:
    days = [date(2025, 1, day) for day in (2, 2, 2, 3, 5, 5, 6, 7, 7, 9)]

    class Games:
        def execute(self, *_: Any) -> "Games":
            return self

        def fetchall(self) -> list[tuple[Any, ...]]:
            return [(day, f"g{at}", None, 2024) for at, day in enumerate(days)]

    found = stretches_of(Games(), date(2025, 1, 1), date(2025, 1, 10), 3)  # type: ignore[arg-type]
    assert found == [
        (date(2025, 1, 1), date(2025, 1, 3)),
        (date(2025, 1, 5), date(2025, 1, 6)),
        (date(2025, 1, 7), date(2025, 1, 10)),
    ]
    whole = stretches_of(Games(), date(2025, 1, 1), date(2025, 1, 10), 1)  # type: ignore[arg-type]
    assert whole == [(date(2025, 1, 1), date(2025, 1, 10))]
    # Dates that reach into the season held back are refused before any stretch is walked.
    days.append(date(2025, 10, 22))

    class Later(Games):
        def fetchall(self) -> list[tuple[Any, ...]]:
            return [(day, f"g{at}", None, 2025 if day.month == 10 else 2024) for at, day in enumerate(days)]

    with pytest.raises(BacktestError, match="the season held back"):
        stretches_of(Later(), date(2025, 1, 1), date(2025, 10, 22), 3)  # type: ignore[arg-type]
    assert len(stretches_of(Later(), date(2025, 1, 1), date(2025, 10, 22), 3, holdout=True)) == 3  # type: ignore[arg-type]


def test_each_stretch_is_cut_into_pieces_that_play_the_games_it_would() -> None:
    days = [date(2025, 1, day) for day in (2, 2, 2, 3, 5, 5, 6, 7, 7, 9, 10, 10, 11, 12, 12, 13)]

    class Games:
        def execute(self, *_: Any) -> "Games":
            return self

        def fetchall(self) -> list[tuple[Any, ...]]:
            return [(day, f"g{at}", None, 2024) for at, day in enumerate(days)]

    def played(spans: list[tuple[date, date]], every: int) -> list[int]:
        """The games walks of ``spans`` play, every ``every``-th of each span's own."""
        return [
            at
            for one, two in spans
            for at in [at for at, day in enumerate(days) if one <= day <= two][::every]
        ]

    first, last = date(2025, 1, 1), date(2025, 1, 14)
    for count, every, size in ((1, 1, 3), (1, 3, 2), (2, 2, 2), (3, 3, 1)):
        stretches = stretches_of(Games(), first, last, count)  # type: ignore[arg-type]
        pieces = pieces_of(Games(), first, last, count, every, size=size)  # type: ignore[arg-type]
        assert pieces[0][0] == first and pieces[-1][1] == last and len(pieces) > len(stretches)
        # Each piece starts on a date after the last one's end, and no date is cut in two.
        assert all(one[1] < two[0] for one, two in itertools.pairwise(pieces))
        # The games the pieces play are those their stretches play.
        assert played(pieces, every) == played(stretches, every), (count, every, size)


def test_walks_of_stretches_apart_are_joined_into_one() -> None:
    one, two = Simulated("pre_tip", sims=10), Simulated("pre_tip", sims=10)
    for part, day, games in ((one, date(2025, 1, 2), 3), (two, date(2025, 1, 9), 4)):
        part.games, part.dates, part.seconds = games, 1, float(games)
        part.minutes_coverage = [1, 2, games]
        part.coverage["points"] = [1, 1, games]
        part.minutes.append((30.0, 30.0, 29.0))
        part.failed["minutes"] += 1
        part.gate.lines["points"].add_losses(day, 1.0, 2.0)
        part.gate.milestones["double_double"].append((day, 0.5, 0.4, True))
        part.gate.props[AGAINST_STAGE_1].add_losses(day, 0.6, 0.7)
        part.gate.markets["h2h"].append((day, 0.6, 0.55, True))
        part.gate.pushes["spreads"] += 1
        part.ranged[ALL_IN].append(ranged_of_numbers())
        learn(part.gate, 2024, 1, (20, 10, 10, 1, 1))
        part.backward[GAME_STATE] = GateRows()
        part.backward[GAME_STATE].lines["points"].add_losses(day, 1.0, 1.5)
        learn(part.backward[GAME_STATE], 2024, 1, (20, 10, 10, 1, 1))
        part.seasons_covered[ALL_IN] = {2024: {"points": [1, 2, games]}}
    # Each is handed back from a process of its own, so it must survive pickling.
    one, two = (pickle.loads(pickle.dumps(portable(part))) for part in (one, two))
    whole = joined([one, two])
    assert (whole.games, whole.dates, whole.seconds) == (7, 2, 4.0)
    assert whole.minutes_coverage == [2, 4, 7] and whole.coverage["points"] == [2, 2, 7]
    assert len(whole.minutes) == 2 and whole.failed["minutes"] == 2 and len(whole.ranged[ALL_IN]) == 2
    assert whole.gate.lines["points"].compared() is not None
    assert list(whole.gate.lines["points"].rows) == [date(2025, 1, 2), date(2025, 1, 9)]
    assert len(whole.gate.milestones["double_double"]) == 2
    assert list(whole.gate.props[AGAINST_STAGE_1].rows) == [date(2025, 1, 2), date(2025, 1, 9)]
    assert len(whole.gate.markets["h2h"]) == 2 and whole.gate.pushes["spreads"] == 2
    assert list(whole.backward[GAME_STATE].lines["points"].rows) == [date(2025, 1, 2), date(2025, 1, 9)]
    assert whole.seasons_covered[ALL_IN][2024]["points"] == [2, 4, 7]


def ranged_of_numbers() -> Ranged:
    return Ranged(5.0, 4.0, 12.0, 0.6, 220.0, 222.0, 18.0, 0.45, 0.2)
