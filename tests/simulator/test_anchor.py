"""The players' anchor: each player's simulated averages held to stage 1's line."""

from dataclasses import replace
from typing import Any

import numpy as np
import pytest

from swish.features.offense import ZONES
from swish.models import PlayerLine
from swish.simulator import anchor, stage2
from swish.simulator.anchor import LEAST, MOST, SHARE_POWER, STATISTICS, Anchored, Anchors, Pilot
from swish.simulator.output import Simulations
from swish.simulator.rates import stand_in
from swish.simulator.record import ANCHOR, PLAYERS, RunSettings
from swish.simulator.run import simulate
from tests.models.test_depth import TIGHT, kind
from tests.simulator.helpers import CONFIG, stage_2_context

SMALL = CONFIG.model_copy(update={"block_size": 100, "sims": 300, "reconcile_sims": 300})
# A count so small it moves nothing.
TINY = 1e-9


def at(name: str) -> int:
    return STATISTICS.index(name)


def pilot() -> tuple[Pilot, np.ndarray, np.ndarray]:
    """Two teams of three places, each player in 100 games of the pilot at 25 minutes a game but the
    visitors' third, in none. Stage 1 has a line for each player who played but the visitors'
    second."""
    entered = np.array([[100.0, 100.0, 100.0], [100.0, 100.0, 0.0]])
    games = np.zeros((2, 3, len(STATISTICS)))
    games[..., at("points")] = [[20, 10, 10], [10, 10, 0]]
    games[..., at("assists")] = [[2, 4, 1], [3, 3, 0]]
    games[..., at("threes")] = [[2, 1, 1], [1, 1, 0]]
    games[..., at("blocks")] = [[0.5, 1.0, 0.0], [1.0, 1.0, 0.0]]
    games[..., at("turnovers")] = [[1, 1, 1], [1, 1, 0]]
    games[..., at("rebounds")] = [[5, 5, 5], [5, 5, 0]]
    games[..., at("steals")] = [[0.5, 0.5, 0.5], [0.5, 0.5, 0]]
    made = Pilot(entered, 25 * entered, games * entered[..., None], np.full((2, 3), 0.4))
    # Stage 1, a game: the first home player half the pilot's points, the second twice, the third
    # the same. Every assist count twice the pilot's, which as a share of the team's is the same.
    # The first's blocks twice the pilot's. Everyone's minutes as the pilot's.
    minutes = np.full((2, 3), 25.0)
    counts = games.copy()
    counts[0, :, at("points")] = [10, 20, 10]
    counts[..., at("assists")] *= 2
    counts[0, 0, at("blocks")] = 1.0
    minutes[1, 1:] = np.nan
    counts[1, 1:] = np.nan
    return made, minutes, counts


def numbers(minutes: np.ndarray | None = None, **more: Any) -> Anchored:
    made, held_minutes, counts = pilot()
    settings = {"minutes_weight": 0.5, "points_weight": 0.0, "pseudo": TINY} | more
    return anchor.anchors_of(made, held_minutes if minutes is None else minutes, counts, **settings)


def test_a_share_of_the_teams_is_held_to_stage_1s_and_the_teams_own_is_left() -> None:
    found = numbers()
    usage = found.anchors.usage
    # The home players' points, 20, 10 and 10 a game in the pilot, are to be 10, 20 and 10: a ratio
    # of 0.5, 2 and 1 with the team's the same, raised for a share of the five.
    assert usage[1] / usage[0] == pytest.approx(4**SHARE_POWER)
    assert usage[2] / usage[0] == pytest.approx(2**SHARE_POWER)
    # Scaled so the team's average over what its players scored is 1.
    assert float(usage[:3] @ np.array([20, 10, 10])) == pytest.approx(40.0)
    # Every home assist count twice the pilot's is no change to anyone's share.
    assert found.anchors.assists[:3] == pytest.approx(np.ones(3))
    # Only the visitors' first player and the home team were held, and no minutes moved.
    assert found.held.tolist() == [True, True, True, True, False, False]
    assert not found.more_minutes.any()


def test_what_is_held_outright_is_moved_beyond_what_the_usage_moves() -> None:
    found = numbers()
    usage = 0.5
    # The first home player ends half the chances, so his threes, which stage 1 has as the pilot's,
    # need twice the share of his attempts: a weight of 2 x 0.6 / (1 - 2 x 0.4) = 6, held at MOST.
    assert found.anchors.threes[0] == MOST
    # His turnovers, as the pilot's a game, are each twice as likely on half the chances.
    assert found.anchors.turnovers[0] == pytest.approx(1 / usage)
    # His blocks, twice the pilot's, are twice as many for each miss.
    assert found.anchors.blocks[0] == pytest.approx(2.0)
    # The second ends twice the chances and his threes are as the pilot's: half the share.
    assert found.anchors.threes[1] == pytest.approx(0.5 * 0.6 / (1 - 0.5 * 0.4))
    # Nothing outright is moved for a player stage 1 has no line for.
    assert found.anchors.threes[4] == found.anchors.turnovers[4] == found.anchors.blocks[4] == 1.0


def test_the_minutes_and_the_points_are_held_to_a_blend() -> None:
    whole = numbers(points_weight=1.0)
    assert whole.anchors.usage == pytest.approx(np.ones(6))
    half = numbers(points_weight=0.5)
    # 15 a game for each of the first two, from 20 and 10: a ratio of 0.75 and 1.5.
    assert half.anchors.usage[1] / half.anchors.usage[0] == pytest.approx(2**SHARE_POWER)
    # Stage 1 gives the first home player 35 minutes where the pilot gave 25: halfway is 30, which
    # gives him a fifth more of everything, so his blocks, twice the pilot's, need 2 / 1.2 as many
    # for each minute.
    minutes = np.full((2, 3), 25.0)
    minutes[0, 0] = 35.0
    minutes[1, 1:] = np.nan
    longer = numbers(minutes)
    assert longer.more_minutes[0].tolist() == [5.0, 0.0, 0.0]
    assert longer.anchors.blocks[0] == pytest.approx(2 / 1.2)
    # With a count of 50 added to both sides his blocks, 50 to be 100, are 150 over 100.
    padded = numbers(pseudo=50.0)
    assert padded.anchors.blocks[0] == pytest.approx(150 / 100)
    assert (whole.anchors.usage >= LEAST).all() and (whole.anchors.usage <= MOST).all()
    assert numbers().written()["players"] == 4


def test_a_teams_steals_are_held_by_the_other_teams_stolen_turnovers() -> None:
    made, minutes, counts = pilot()
    # Stage 1 has each home player stealing twice what the pilot gave him: as a share of the team's
    # nothing moves, and the visitors' turnovers are stolen twice as often.
    counts[0, :, at("steals")] *= 2
    found = anchor.anchors_of(made, minutes, counts, minutes_weight=0.5, points_weight=0.0, pseudo=TINY)
    assert found.anchors.steals[:3] == pytest.approx(np.ones(3))
    assert found.anchors.live[3:] == pytest.approx(np.full(3, 2.0))
    assert found.anchors.live[:3] == pytest.approx(np.ones(3))


def test_a_second_pilot_moves_each_player_the_rest_of_the_way() -> None:
    made, minutes, counts = pilot()
    found = anchor.anchors_of(made, minutes, counts, minutes_weight=0.5, points_weight=0.5, pseudo=TINY)
    # What he is aimed at a game: stage 1's line, his points halfway.
    assert found.aimed[0, 0, at("points")] == pytest.approx(15.0)
    assert found.aimed[0, 0, at("blocks")] == pytest.approx(1.0)
    assert np.isnan(found.aimed[1, 1]).all()
    # A second pilot that gave each player what he was aimed at moves nothing more.
    landed = np.where(np.isnan(found.aimed), made.counts / 100, found.aimed) * made.entered[..., None]
    again = anchor.refined(found, Pilot(made.entered, made.minutes, landed, made.three_share), pseudo=TINY)
    assert again.anchors.blocks == pytest.approx(found.anchors.blocks)
    assert again.anchors.usage == pytest.approx(found.anchors.usage)
    # One that gave the first home player half his blocks again doubles them, and nobody's minutes move.
    short = landed.copy()
    short[0, 0, at("blocks")] /= 2
    half = anchor.refined(found, Pilot(made.entered, made.minutes, short, made.three_share), pseudo=TINY)
    assert half.anchors.blocks[0] == pytest.approx(2 * found.anchors.blocks[0])
    assert (half.more_minutes == found.more_minutes).all()


def test_the_draws_are_multiplied_by_each_players_numbers() -> None:
    context = stage_2_context()
    prepared = stage2.prepare(context, SMALL, stand_in())
    assert prepared.players is not None
    laid = prepared.players.laid
    players = len(laid.player_ids)
    ones = Anchors.none(players)
    twice = np.where(np.arange(players) == 0, 2.0, 1.0)
    moved = anchor.anchored(
        laid,
        Anchors(twice, twice, ones.turnovers, twice, twice, twice, twice, ones.live),
    )
    assert moved.strength[0] == pytest.approx(2 * laid.strength[0])
    assert (moved.strength[1:] == laid.strength[1:]).all()
    threes = np.array([zone.endswith("three") for zone in ZONES])
    assert moved.mix[0][..., threes] == pytest.approx(2 * laid.mix[0][..., threes])
    assert (moved.mix[0][..., ~threes] == laid.mix[0][..., ~threes]).all()
    assert moved.turnovers == pytest.approx(laid.turnovers)
    assert moved.offensive[0] == pytest.approx(2 * laid.offensive[0])
    assert moved.defensive[0] == pytest.approx(2 * laid.defensive[0])
    assert moved.assists[0] == pytest.approx(2 * laid.assists[0])
    assert moved.steals[0] == pytest.approx(2 * laid.steals[0])
    assert moved.blocks[0] == pytest.approx(2 * laid.blocks[0])
    same = anchor.anchored(laid, ones)
    assert (same.strength == laid.strength).all() and (same.mix == laid.mix).all()
    # The share of a player's turnovers that are stolen moves within them, which stay as they were.
    stolen = anchor.anchored(laid, replace(ones, live=twice))
    assert stolen.turnovers[0, 0] == pytest.approx(min(2 * laid.turnovers[0, 0], laid.turnovers[0].sum()))
    assert stolen.turnovers[0].sum() == pytest.approx(laid.turnovers[0].sum())
    assert stolen.turnovers[1:] == pytest.approx(laid.turnovers[1:])
    # His turnovers twice over are twice as many of each kind.
    more = anchor.anchored(laid, replace(ones, turnovers=twice))
    assert more.turnovers[0] == pytest.approx(2 * laid.turnovers[0])


def run(**settings: Any) -> tuple[Simulations, dict[str, Any]]:
    made = simulate(stage_2_context(), RunSettings(stage=2, **settings), SMALL, league=stand_in())
    assert made.record.checks_passed, made.record.checks
    return made.simulations, made.record.checks


def test_a_run_moves_its_players_toward_stage_1_and_can_be_switched_off() -> None:
    moved, checks = run()
    plain, unmoved = run(layers_off=(ANCHOR,))
    assert "anchor" not in unmoved and checks["anchor"]["players"] > 0
    assert moved.digest() != plain.digest()
    _, lines = anchor.lines_of(stage_2_context(), moved.roster)

    def gap(sims: Simulations, name: str) -> float:
        made = anchor.pilot_of(sims)
        line = made.counts[..., at(name)] / np.maximum(made.entered, 1)
        wanted = lines[..., at(name)]
        known = ~np.isnan(wanted) & (made.entered > 100)
        return float(np.abs(np.log(line[known] / wanted[known])).mean())

    # The pilots play random numbers of their own, so what lands is out of their sample. The test's
    # lines have every statistic but steals and blocks, for the first player of each team. Each held
    # all the way lands within 15 percent of stage 1's, from 30 to 60 percent away; his points,
    # held halfway, land nearer.
    for name in ("rebounds", "assists", "threes", "turnovers"):
        assert gap(plain, name) > 0.25 and gap(moved, name) < 0.15
    assert gap(moved, "points") < 0.6 * gap(plain, "points")
    # At the league's rates there is no player's draw to move.
    _, league = run(layers_off=(PLAYERS,))
    assert "anchor" not in league


def test_stage_1s_lines_are_reshaped_for_the_kind_of_game_as_tonights_minutes_are(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plain = stage_2_context()
    roster = stage2.prepare(plain, SMALL, stand_in()).roster
    # Stage 1 gives each team's players 36 minutes down to 22, and the first 10 points.
    given = [
        PlayerLine(int(team_id), int(player_id), 36.0 - 2 * place, {"points": 10.0}, 1.0)
        for team, team_id in enumerate(roster.team_ids)
        for place, player_id in enumerate(roster.player_ids[team])
        if player_id
    ]
    monkeypatch.setattr(anchor, "player_lines", lambda _: given)
    usual_minutes, _ = anchor.lines_of(plain, roster)
    playoff_minutes, playoff_counts = anchor.lines_of(stage_2_context(*TIGHT, *kind(playoffs=True)), roster)
    assert usual_minutes[0, :3].tolist() == [36.0, 34.0, 32.0]
    for team in range(2):
        held = int((~np.isnan(usual_minutes[team])).sum())
        # The postseason tightens: the most minutes get more, the fewest fewer, and the team's are
        # what they were.
        assert playoff_minutes[team, 0] > usual_minutes[team, 0]
        assert playoff_minutes[team, held - 1] < usual_minutes[team, held - 1]
        assert np.nansum(playoff_minutes[team]) == pytest.approx(np.nansum(usual_minutes[team]))
        # Each count moves with his minutes.
        stretched = playoff_minutes[team, 0] / usual_minutes[team, 0]
        assert playoff_counts[team, 0, at("points")] == pytest.approx(10.0 * stretched)
        assert np.isnan(playoff_counts[team, 0, at("blocks")])
