"""What moved each projection of a run: the steps come to the numbers the run has, and writing them down
changes none of its games."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import numpy as np
import pytest

from swish.common import SimulatorSettings
from swish.features import Value, tables
from swish.features.game_context import ConditionEffects, Effect
from swish.features.minutes import without
from swish.features.tables import Given
from swish.models import player_minutes, team_scores
from swish.overrides.types import AVAILABILITY, MINUTES_CAP, MINUTES_TARGET, STARTER
from swish.simulator import adjustments, files, reconcile, run
from swish.simulator.adjustments import MINUTES_STEPS, PACE_STEPS, SCORING_STEPS
from swish.simulator.anchor import lines_of
from swish.simulator.rates import stand_in
from swish.simulator.record import ACTUAL_ROTATION, ANCHOR, RECONCILIATION, REFEREES, RunSettings
from swish.simulator.run import Run, simulate
from tests.features.helpers import LAKERS, NUGGETS
from tests.helpers import repo_paths
from tests.models.test_depth import TIGHT, kind
from tests.simulator.helpers import CONFIG, stage_1_context, stage_2_context
from tests.simulator.test_run import ACTUAL

SMALL = CONFIG.model_copy(update={"block_size": 100, "sims": 200, "reconcile_sims": 100})
# The Lakers' first player may sit, and hands the second and the third his minutes where he does. The
# second is capped, the third is on a listing that takes a tenth of his minutes, and the fourth has a
# target. Denver is at its usual strength.
MOVED = (
    Value("B4", without(1), team_id=LAKERS, player_id=2, number=5.0),
    Value("B4", without(1), team_id=LAKERS, player_id=3, number=4.0),
    Value("B4", without(5), team_id=LAKERS, player_id=3, number=2.0),
    Value("A1", "minutes_share", team_id=LAKERS, player_id=3, number=0.9),
    Value("B12", "cap", team_id=LAKERS, player_id=2, number=24.0),
    Value("B12", "target", team_id=LAKERS, player_id=4, number=36.0),
    Value("A6", "chance", team_id=LAKERS, player_id=6, number=0.0),
    Value("A6", "starts", team_id=LAKERS, player_id=7, number=1.0),
)
CHANCES = {1: 0.4, 5: 0.9}


def played(*more: Any, stage: int = 2, config: SimulatorSettings = SMALL, **settings: Any) -> Run:
    context = (stage_1_context if stage == 1 else stage_2_context)(*more, chances=CHANCES)
    return simulate(context, RunSettings(stage=stage, **settings), config, league=stand_in())


def account(made: Run) -> dict[str, Any]:
    assert made.adjustments is not None
    return made.adjustments


def steps_of(one: dict[str, Any], key: str = "steps") -> dict[str, float]:
    return {step["step"]: step["by"] for step in one[key]}


def minutes_of(made: Run, player_id: int) -> dict[str, float]:
    [mine] = [one for one in account(made)["players"] if one["player_id"] == player_id]
    return steps_of(mine, "minutes")


@pytest.mark.parametrize(
    ("stage", "off"), [(1, ()), (2, ()), (3, ()), (2, (ANCHOR,)), (2, (ANCHOR, RECONCILIATION))]
)
def test_a_players_steps_come_to_his_average_over_the_games_he_entered(
    stage: int, off: tuple[str, ...]
) -> None:
    made = played(*MOVED, *TIGHT, *kind(True), stage=stage, layers_off=off)
    sims, found = made.simulations, account(made)
    seconds = sims.stat("seconds").astype(float)
    context = (stage_1_context if stage == 1 else stage_2_context)(
        *MOVED, *TIGHT, *kind(True), chances=CHANCES
    )
    lines, _ = lines_of(context, sims.roster)
    assert len(found["players"]) == int((seconds.sum(axis=0) > 0).sum()) == 15
    for one in found["players"]:
        [[team, place]] = np.argwhere(sims.roster.player_ids == one["player_id"])
        his = seconds[:, team, place]
        steps = steps_of(one, "minutes")
        assert list(steps) == [name for name in MINUTES_STEPS if name in steps]
        assert one["simulated"] == pytest.approx(his[his > 0].mean() / 60, abs=1e-4)
        assert sum(steps.values()) == pytest.approx(one["simulated"], abs=1e-3)
        # The first six are stage 1's line.
        assert sum(steps.get(name, 0.0) for name in MINUTES_STEPS[:6]) == pytest.approx(
            lines[team, place], abs=1e-3
        )
        after = {name for name in ("rotation", "anchor", "played") if name in steps}
        assert after == ({"played"} if stage == 1 else {"rotation"} if off else set(MINUTES_STEPS[6:]))


def test_each_step_of_the_baseline_is_what_it_says() -> None:
    made = played(*MOVED)
    found = {player_id: minutes_of(made, player_id) for player_id in (1, 2, 3, 4)}
    assert all(one["usual"] == 30.0 for one in found.values())
    # The first sits in 6 games of 10 and the fifth in 1.
    assert [found[player]["teammates"] for player in (1, 2, 3, 4)] == [0.0, 3.0, 2.6, 0.0]
    # The third plays nine tenths of what the two come to.
    assert found[3]["share"] == pytest.approx(-0.1 * 32.6, abs=1e-3)
    # The second would start from 33 and may play 24, and the fourth is given 36.
    assert found[2]["override"] == pytest.approx(-9.0, abs=1e-3) and found[4]["override"] == 6.0
    assert found[2]["team_total"] == found[4]["team_total"] == 0.0
    assert found[1]["override"] == 0.0 and found[1]["team_total"] > 0
    # Nothing is said of the kind of game.
    assert all(one["game_kind"] == 0.0 for one in found.values())
    [third] = [one for one in account(made)["players"] if one["player_id"] == 3]
    assert third["teammates"] == [{"player_id": 1, "by": 2.4}, {"player_id": 5, "by": 0.2}]


def test_a_player_the_target_alone_puts_in_the_game_starts_from_nothing() -> None:
    target = Value("B12", "target", team_id=LAKERS, player_id=8, number=14.0)
    whole = stage_1_context(target)
    context = replace(
        whole, values=tuple(one for one in whole.values if (one.feature, one.player_id) != ("B3", 8))
    )
    [his] = [one for one in player_minutes(context) if one.player_id == 8]
    assert (his.minutes, his.level, his.own_start, his.gains) == (14.0, 0.0, 0.0, ())
    made = simulate(context, RunSettings(stage=1), SMALL)
    steps = minutes_of(made, 8)
    assert steps["usual"] == 0.0 and steps["override"] == 14.0


REST = tables.given("G1", ConditionEffects({"is_back_to_back": Effect(-2.0, 1.0, 0.1, 0.2)}, 3000))
STRENGTH: tuple[Value | Given, ...] = (
    REST,
    Value("G1", "is_back_to_back", team_id=LAKERS, number=1.0),
    Value("I4", "weight", number=1.0),
    Value("I4", "usual_offense_per_100", team_id=LAKERS, number=1.0),
    Value("I4", "usual_defense_per_100", team_id=LAKERS, number=-0.5),
    *(
        Value("I3", f"{kind}_per_100", team_id=LAKERS, player_id=player, number=number)
        for player in range(1, 9)
        for kind, number in (("offense", 0.1 * player), ("defense", 0.0))
    ),
    Value("G5", "weight", number=1.0),
    Value("G5", "crew_shooting_fouls", number=0.1),
    Value("G5", "crew_other_fouls", number=-0.05),
)


def test_a_teams_steps_come_to_what_its_rating_expects_and_the_pace_to_the_games() -> None:
    context = stage_2_context(*STRENGTH, chances=CHANCES)
    longer = (
        replace(one, number=48.5) if (one.feature, one.name) == ("I2", "game_minutes") else one
        for one in context.values
    )
    context = replace(context, values=tuple(longer))
    made = simulate(context, RunSettings(stage=2), SMALL, league=stand_in())
    scores = team_scores(context)
    assert scores is not None
    home, away = account(made)["scoring"]
    assert (home["team_id"], away["team_id"]) == (NUGGETS, LAKERS)
    for one, points in ((home, scores.home), (away, scores.away)):
        assert tuple(steps_of(one)) == SCORING_STEPS
        assert sum(steps_of(one).values()) == pytest.approx(one["ratings"], abs=1e-3)
        assert one["ratings"] == pytest.approx(100 * points / scores.possessions, abs=1e-3)
    # The Lakers score 108 and played last night, which takes 2 points a hundred from a team, and one
    # night in five is already in a visitor's rating.
    assert steps_of(away)["offense"] == 108.0 and steps_of(away)["conditions"] == -1.6
    assert steps_of(home)["opponent_conditions"] == 0.8 and steps_of(home)["home_edge"] == 2.0
    # Five of its players are worth more than the one point a hundred its rating was earned with, and
    # nothing on defense, where it was earned with half a point.
    assert steps_of(away)["lineup"] > 1 and steps_of(home)["opponent_lineup"] == 0.5
    pace = account(made)["pace"]
    assert steps_of(pace) == {"league": 100.0, "home": 2.0, "away": -3.0, "length": pytest.approx(1.0312)}
    assert tuple(steps_of(pace)) == PACE_STEPS
    assert pace["ratings"] == pytest.approx(scores.possessions, abs=1e-3)
    assert pace["times"] == pytest.approx(scores.possessions / 100, abs=1e-3)


def test_what_the_reconciliation_did_is_what_the_record_says() -> None:
    made = played(*STRENGTH)
    kept: Any = made.record.checks["reconciliation"]
    home, away = account(made)["scoring"]
    for one, name in ((home, "home"), (away, "away"), (account(made)["pace"], "pace")):
        held = one["held"]
        assert held["own"] == pytest.approx(kept["bottom_up"][name], abs=1e-4)
        assert held["target"] == pytest.approx(kept["target"][name], abs=1e-4)
        assert held["landed"] == pytest.approx(kept["landed"][name], abs=1e-4)
        assert held["times"] == pytest.approx(held["target"] / held["own"], abs=1e-3)
        assert one["ratings"] == pytest.approx(kept["top_down"][name], abs=1e-3)
    # With it off there is what the ratings say and nothing held to it.
    alone = account(played(*STRENGTH, layers_off=(ANCHOR, RECONCILIATION)))
    assert "held" not in alone["pace"] and "held" not in alone["scoring"][0]


def test_where_a_run_landed_and_its_ratings_are_worked_out_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Adding up every simulated game takes time, and a backtest over seasons does it for each run."""
    add_up, rate = Mock(wraps=reconcile.bottom_up), Mock(wraps=team_scores)
    monkeypatch.setattr(reconcile, "bottom_up", add_up)
    monkeypatch.setattr(adjustments, "team_scores", rate)
    made = played(*STRENGTH)
    assert "held" in account(made)["pace"] and rate.call_count == 1
    # The run is of 200 games, and each of its pilots of 100.
    games = [call.args[0].games for call in add_up.call_args_list]
    assert games.count(200) == 1 and set(games) == {100, 200}


def test_the_referees_and_the_users_words_are_said() -> None:
    found = account(played(*STRENGTH, *MOVED))
    assert found["fouls"] == {"shooting": 1.1052, "other": 0.9512}
    assert sorted((one["player_id"], one["kind"], one["value"]) for one in found["overrides"]) == [
        (2, MINUTES_CAP, 24.0), (4, MINUTES_TARGET, 36.0), (6, AVAILABILITY, 0.0), (7, STARTER, 1.0),
    ]  # fmt: skip
    # A run that leaves the referees out says nothing of them.
    assert account(played(*STRENGTH, layers_off=(REFEREES,)))["fouls"] is None
    assert account(played())["fouls"] is None and account(played())["overrides"] == []


@pytest.mark.parametrize("stage", [1, 2, 3])
def test_the_games_are_the_same_without_the_account(stage: int, monkeypatch: pytest.MonkeyPatch) -> None:
    made = played(*MOVED, *STRENGTH, stage=stage)
    monkeypatch.setattr(run, "adjustments_of", lambda *_: None)
    bare = played(*MOVED, *STRENGTH, stage=stage)
    assert bare.adjustments is None and bare.simulations.digest() == made.simulations.digest()
    assert bare.record.checks == made.record.checks
    assert bare.record.context_hash == made.record.context_hash


def test_a_replay_has_no_account_since_no_context_drew_it() -> None:
    settings = RunSettings(stage=2, roster_mode=ACTUAL_ROTATION, run_type="backtest")
    assert simulate(stage_2_context(), settings, SMALL, league=stand_in(), actual=ACTUAL).adjustments is None


def test_the_account_is_kept_beside_the_runs_record(home: Path) -> None:
    made, paths = played(*MOVED, *STRENGTH), repo_paths(home)
    folder = files.keep(paths, made.simulations, made.record, made.adjustments)
    assert json.loads((folder / files.ADJUSTMENTS_FILE).read_text()) == made.adjustments
    assert files.read_simulations(folder).digest() == made.simulations.digest()
    assert files.read_record(folder).run_id == made.record.run_id
    # A run without one has the files it always had.
    older = files.keep(paths, made.simulations, replace(made.record, run_id="older"))
    assert not (older / files.ADJUSTMENTS_FILE).exists()
    assert {one.name for one in folder.iterdir()} - {one.name for one in older.iterdir()} == {
        files.ADJUSTMENTS_FILE
    }


def test_the_order_of_the_steps_is_the_one_documented() -> None:
    said = adjustments.__doc__ or ""
    places = [said.index(f"``{name}``") for name in (*MINUTES_STEPS, *SCORING_STEPS)]
    assert places == sorted(places)
