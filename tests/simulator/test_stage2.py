"""Stage 2: the rotation drawn inside the loop (step S3) and each chance from the players' own rates
(step S4)."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from swish.features import Value, tables
from swish.features.context import make_value
from swish.features.fouls import trouble_table
from swish.models import laid_out
from swish.models.benching import Benching
from swish.models.closing import Closing
from swish.models.foul_trouble import Trouble
from swish.models.game_state import GameState, GarbageTime
from swish.models.rotation import TEMPLATES
from swish.simulator import files, loop, seeds, stage2
from swish.simulator.checks import all_passed, check
from swish.simulator.errors import SimulatorError
from swish.simulator.output import Simulations
from swish.simulator.players import Players, ids_of, players_of
from swish.simulator.rates import DEFENSIVE, stand_in
from swish.simulator.record import (
    ANCHOR,
    BENCHING,
    CRASHING,
    CREATION,
    DRAWN,
    EARLY_EXITS,
    EVENTS,
    FEATURE_SWITCHES,
    FOUL_TROUBLE,
    GAME_STATE,
    GARBAGE_TIME,
    LINEUP_PACE,
    NIGHTS,
    PLAYERS,
    REFEREES,
    SHOT_PROFILE,
    SPACING,
    USAGE_LOAD,
    RunSettings,
)
from swish.simulator.rotation import (
    AWAY,
    HOME,
    ON_THE_FLOOR,
    QUARTER_STEPS,
    REGULATION_STEPS,
    Nights,
    Plan,
    TeamNights,
    made_up,
)
from swish.simulator.run import simulate
from tests.features.helpers import LAKERS, NUGGETS
from tests.helpers import repo_paths
from tests.models.test_laid_out import made_up_models
from tests.simulator.helpers import CONFIG, SEED, library, matchup, stage_1_context, stage_2_context

# A small run in every part: the four trial passes before the run each play ``reconcile_sims``
# games, so at the settings file's 1,000 a run of 300 games would play 4,300.
SMALL = CONFIG.model_copy(update={"block_size": 100, "sims": 300, "reconcile_sims": 100})
# The made-up plan as one template: by step and seat.
TEMPLATE = np.sort(made_up(10).fives[:REGULATION_STEPS, HOME], axis=1)
STARTERS = np.arange(ON_THE_FLOOR)


def run(*more: Value, **settings: Any) -> Simulations:
    context = stage_2_context(*more, rotations=settings.pop("rotations", None))
    made = simulate(context, RunSettings(stage=2, **settings), SMALL, league=stand_in())
    assert made.record.checks_passed, made.record.checks
    return made.simulations


# The run, from a game's context.


def test_a_game_is_played_from_its_context_and_repeats_on_its_seed() -> None:
    sims = run()
    assert sims.stage == 2 and sims.games == 300 and all_passed(check(sims))
    assert sims.emptied_at is not None and sims.emptied_at.shape == (300, 2)
    # Who starts is each team's five who start in its templates: the first five of each.
    assert (sims.started.sum(axis=2) == ON_THE_FLOOR).all()
    assert sims.started[:, :, :5].all()
    again, short = run(), run(sims=100)
    assert again.digest() == sims.digest()
    assert (short.lines == sims.lines[:100]).all() and (short.points == sims.points[:100]).all()
    assert run(seed=5).digest() != sims.digest()


def test_a_kept_game_of_stage_2_reads_back_with_when_each_bench_was_emptied(home: Path) -> None:
    sims = run(sims=100)
    made = simulate(stage_2_context(), RunSettings(stage=2, sims=100), SMALL, league=stand_in())
    folder = files.keep(repo_paths(home), made.simulations, made.record)
    back = files.read_simulations(folder)
    assert back.digest() == sims.digest() and back.emptied_at is not None
    assert (back.emptied_at == made.simulations.emptied_at).all()


def test_the_players_minutes_come_to_stage_1s() -> None:
    context = stage_2_context()
    prepared = stage2.prepare(context, SMALL, stand_in())
    sims = stage2.draw(prepared, 400, SEED, 0)
    regulation = sims.overtimes == 0
    played = sims.stat("seconds")[regulation].mean(axis=0)
    # Every player of both teams is expected to play 30 minutes, and each team's 240 are shared out
    # to the second, a template's budget less a step or two of rounding.
    assert stage2.expected_seconds(prepared) == pytest.approx(np.where(sims.roster.held, 1800.0, 0.0))
    assert np.abs(played - stage2.expected_seconds(prepared)).max() < 60
    assert (sims.stat("seconds")[regulation].sum(axis=2) == 14_400).all()
    # Each game's template gave its players regulation's 240 minutes before the game changed them.
    assert sims.planned is not None and (sims.planned.sum(axis=2) == 14_400).all()


def test_a_player_out_never_plays_and_one_in_doubt_plays_when_he_is_in_uniform() -> None:
    sims = run(Value("A2", "chance", team_id=LAKERS, player_id=8, number=0.5),
               Value("A2", "chance", team_id=LAKERS, player_id=7, number=0.0))  # fmt: skip
    lakers = sims.roster.team_ids.index(LAKERS)
    place_of = {int(player_id): place for place, player_id in enumerate(sims.roster.player_ids[lakers])}
    seconds = sims.stat("seconds")[:, lakers]
    assert not sims.active[:, lakers, place_of[7]].any() and (seconds[:, place_of[7]] == 0).all()
    dressed = sims.active[:, lakers, place_of[8]]
    assert 0.4 < dressed.mean() < 0.6
    assert (seconds[~dressed, place_of[8]] == 0).all() and (seconds[dressed, place_of[8]] > 0).mean() > 0.9


def test_a_minutes_cap_entered_by_hand_holds_in_every_game() -> None:
    sims = run(Value("B12", "cap", team_id=LAKERS, player_id=1, number=12.0))
    lakers = sims.roster.team_ids.index(LAKERS)
    place_of = {int(player_id): place for place, player_id in enumerate(sims.roster.player_ids[lakers])}
    seconds = sims.stat("seconds")[:, lakers]
    assert seconds[:, place_of[1]].max() == 720
    assert seconds[:, place_of[2]].max() > 720
    caps = stage2.caps_of(
        stage_2_context(Value("B12", "cap", team_id=LAKERS, player_id=1, number=12.0)), sims.roster
    )
    assert caps is not None and np.isfinite(caps).sum() == 1
    assert stage2.caps_of(stage_2_context(), sims.roster) is None


def test_who_the_user_has_starting_opens_every_game_he_is_in_uniform_for() -> None:
    def said(player_id: int, name: str, number: float) -> Value:
        return Value("A6", name, team_id=LAKERS, player_id=player_id, number=number)

    usual = [
        Value("B2", "started_share", team_id=LAKERS, player_id=player_id, number=float(player_id <= 5))
        for player_id in range(1, 9)
    ]
    # The seventh man starts if he plays, which is half the time, and the first comes off the bench.
    sims = run(*usual, said(7, "starts", 1.0), said(7, "chance", 0.5), said(1, "starts", 0.0))
    lakers = sims.roster.team_ids.index(LAKERS)
    place_of = {int(player_id): place for place, player_id in enumerate(sims.roster.player_ids[lakers])}
    started, dressed = sims.started[:, lakers], sims.active[:, lakers, place_of[7]]
    assert (started.sum(axis=1) == ON_THE_FLOOR).all() and 0.4 < dressed.mean() < 0.6
    assert (started[:, place_of[7]] == dressed).all() and not started[:, place_of[1]].any()
    assert (sims.stat("seconds")[:, lakers, place_of[1]] > 0).mean() > 0.9
    # The four others start every game, and the sixth man the ones the seventh isn't there for.
    assert started[:, [place_of[one] for one in (2, 3, 4, 5)]].all()
    assert (started[:, place_of[6]] == ~dressed).all()


def test_a_runs_rosters_give_each_player_his_chance_and_its_templates_dont_grow_with_its_games() -> None:
    # Three of eight in doubt, so no roster is ever short of five and drawn again.
    chances = {6: 0.9, 7: 0.97, 8: 0.5}
    context = stage_2_context(*(Value("A2", "chance", team_id=LAKERS, player_id=player_id, number=chance)
                                for player_id, chance in chances.items()))  # fmt: skip
    prepared = stage2.prepare(context, SMALL, stand_in())
    scenarios = stage2.scenarios_of(prepared, SEED)
    lakers = prepared.roster.team_ids.index(LAKERS)
    count = SMALL.roster_scenarios
    assert scenarios.active.shape[0] == count and (scenarios.active.sum(axis=2) >= ON_THE_FLOOR).all()
    # Each Laker is in uniform in his chance's share of the rosters, to within one of them.
    shares = scenarios.active[:, lakers].mean(axis=0)
    for place, player_id in enumerate(prepared.roster.player_ids[lakers]):
        if player_id:
            assert abs(shares[place] - chances.get(int(player_id), 1.0)) <= 1 / count
    # The most common set is given every template it may have and the rest fewer.
    slots = scenarios.slots[lakers]
    assert slots.max() == TEMPLATES and slots.min() >= stage2.LEAST_SLOTS
    # Every game plays one of the rosters, each as often as the others, and a template is edited
    # once for the run, whichever block draws it first.
    first = stage2.draw(prepared, 640, SEED, 1)
    edited = len(prepared.templates)
    assert edited <= sum(int(one.sum()) for one in scenarios.slots)
    second = stage2.draw(prepared, 640, SEED, 0)
    assert len(prepared.templates) <= sum(int(one.sum()) for one in scenarios.slots)
    again = stage2.prepare(context, SMALL, stand_in())
    assert stage2.draw(again, 640, SEED, 0).digest() == second.digest()
    assert stage2.draw(again, 640, SEED, 1).digest() == first.digest()
    played = np.unique(second.active[:, lakers], axis=0, return_counts=True)[1]
    assert played.sum() == 640 and edited > 0


def test_a_team_with_no_rotation_of_its_own_plays_the_stock_one_fitted_to_its_minutes() -> None:
    context = stage_2_context(rotations=library(nuggets=False))
    made = simulate(context, RunSettings(stage=2), SMALL, league=stand_in())
    assert made.record.checks_passed and made.record.checks["stock_rotation"] == [NUGGETS]
    sims = made.simulations
    nuggets = sims.roster.team_ids.index(NUGGETS)
    regulation = sims.overtimes == 0
    played = sims.stat("seconds")[regulation, nuggets].mean(axis=0) / 60
    assert np.abs(played - 30.0).max() < 1.5
    # The stock rotation starts each half with its five starters.
    stock = stage2.stock_rotation(context, NUGGETS, dict.fromkeys(range(101, 109), True))
    fives = stock.fives()
    assert fives[0] == fives[REGULATION_STEPS // 2] == [101, 102, 103, 104, 105]
    assert all(len(set(five)) == ON_THE_FLOOR for five in fives)


def test_a_run_of_stage_2_needs_a_context_built_for_it_and_the_leagues_rates() -> None:
    with pytest.raises(SimulatorError, match="no rates of a chance"):
        simulate(stage_1_context(), RunSettings(stage=2), SMALL, league=stand_in())
    with pytest.raises(SimulatorError, match="needs the league's rates"):
        simulate(stage_2_context(), RunSettings(stage=2), SMALL)
    with pytest.raises(SimulatorError, match="actual_roster isn't built"):
        simulate(
            stage_2_context(), RunSettings(stage=2, roster_mode="actual_roster"), SMALL, league=stand_in()
        )
    with pytest.raises(SimulatorError, match="no layer lineups"):
        RunSettings(stage=2, layers_off=("lineups",))


def test_with_the_players_switched_off_only_the_rotation_is_the_games_own() -> None:
    sims = run(layers_off=(PLAYERS,), roster_mode=DRAWN)
    assert all_passed(check(sims)) and sims.digest() != run().digest()


def test_each_of_the_games_events_can_be_switched_off() -> None:
    whole = run()
    assert whole.planned is not None
    without = {event: run(layers_off=(event,)) for event in EVENTS}
    # The templates are the same either way: only what the game does to them changes.
    for event, sims in without.items():
        assert sims.planned is not None and all_passed(check(sims)), event
        assert np.array_equal(sims.planned, whole.planned), event
    emptied = without[BENCHING].emptied_at
    assert emptied is not None and bool(np.all(emptied < 0))
    prepared = stage2.prepare(stage_2_context(), SMALL, stand_in(), off=EVENTS)
    assert prepared.benching is None and prepared.trouble is None and not prepared.closes
    nights = stage2.nights_of(prepared, 10, SEED, 0)
    assert all(night.rule is None for night in nights.teams) and nights.empties is None


# The rotation inside the loop, from nights made by hand.


def nights(
    games: int,
    *,
    closing: np.ndarray | None = None,
    holds: bool = True,
    rule: Closing | None = None,
    benching: Benching | None = None,
    trouble: Trouble | None = None,
    stand_ins: np.ndarray | None = None,
    caps: np.ndarray | None = None,
    exits: np.ndarray | None = None,
) -> Nights:
    """Both teams playing the made-up plan as their one template, everyone in uniform."""
    places = 10
    team = TeamNights(
        templates=TEMPLATE[None],
        template=np.zeros(games, dtype=np.int64),
        closing=np.tile(STARTERS if closing is None else closing, (games, 1)),
        bench=np.tile(np.arange(5, 10), (games, 1)),
        holds=np.full(games, holds),
        rule=rule,
        stand_ins=stand_ins,
    )
    empties = np.random.default_rng(3).random((games, 2, REGULATION_STEPS))
    return Nights(
        np.ones((games, 2, places), dtype=bool), (team, team), benching, trouble, empties, caps=caps,
        exits=exits,
    )  # fmt: skip


def played(rotation: Plan | Nights, games: int, **how: Any) -> Simulations:
    roster, _, rates = matchup()
    return loop.play(
        "made_up", rates, roster, rotation, games,
        seeds.stream(SEED, 0, seeds.TIP), seeds.stream(SEED, 0, seeds.FLOOR), **how,
    )  # fmt: skip


def test_the_nights_of_one_template_play_as_its_plan_does() -> None:
    by_nights = played(nights(200), 200, fouls_out=False)
    assert all_passed(check(by_nights))
    regulation = by_nights.overtimes == 0
    planned = made_up(10).seconds(10)
    assert (by_nights.stat("seconds")[regulation] == planned).all()
    assert by_nights.emptied_at is not None and (by_nights.emptied_at == -1).all()


def test_overtime_is_the_closing_fives_and_a_close_finish_is_held_by_them() -> None:
    late = np.array([5, 6, 7, 8, 9])
    rule = Closing((), late[None], np.ones(1), 1000.0, 86, 1.0)
    sims = played(nights(200, closing=late, rule=rule), 200, traced=200, fouls_out=False)
    assert all_passed(check(sims)) and sims.trace is not None
    fives = sims.trace.fives  # type: ignore[attr-defined]
    # Every finish is close at this margin: from step 86 the closing five is on in every game.
    assert (np.sort(fives[86:], axis=3) == late).all()
    assert (np.sort(fives[:86], axis=3) == TEMPLATE[:86, None, None]).all()
    # In overtime they play every step.
    went = sims.overtimes > 0
    assert went.any()
    overtime = sims.on_floor[:, :, REGULATION_STEPS:]  # type: ignore[index]
    assert overtime[:, :5].sum() == 0 and (overtime[:, 5:] > 0).all()
    # Where a game doesn't hold its closing five, the template plays on.
    loose = played(nights(50, closing=late, rule=rule, holds=False), 50, traced=50, fouls_out=False)
    assert (np.sort(loose.trace.fives[86:], axis=3) == TEMPLATE[86:, None, None]).all()  # type: ignore[attr-defined]


def test_a_player_with_a_minutes_cap_is_done_once_he_has_played_it() -> None:
    caps = np.full((2, 10), np.inf)
    # The home team's first starter may play 10 minutes, and the visitors' second 20. The home
    # team's third may play a quarter minute past 10, which falls inside a step: he is stopped at
    # the step before it, never past it.
    caps[HOME, 0], caps[AWAY, 1], caps[HOME, 2] = 600.0, 1200.0, 615.0
    sims = played(nights(100, caps=caps), 100, fouls_out=False)
    assert all_passed(check(sims)) and sims.caps is not None
    seconds = sims.stat("seconds")
    assert (seconds[:, HOME, 0] == 600).all() and (seconds[:, AWAY, 1] == 1200).all()
    assert (seconds[:, HOME, 2] == 600).all()
    # Nobody else is held, and the team still plays five at every step.
    planned = made_up(10).seconds(10)
    regulation = sims.overtimes == 0
    assert (seconds[regulation][:, HOME, 0] < planned[HOME, 0]).all()
    assert (seconds[regulation].sum(axis=2) == 5 * 48 * 60).all()
    with pytest.raises(SimulatorError, match="by team and place"):
        nights(2, caps=np.full((2, 9), np.inf))


def test_a_player_leaves_for_good_once_he_has_been_on_the_floor_as_long_as_his_exit() -> None:
    games = 100
    exits = np.full((games, 2, 10), np.inf)
    # In the first half of the games the home team's first starter leaves after 5 minutes on the
    # floor; in the rest nobody leaves.
    exits[: games // 2, HOME, 0] = 300.0
    sims = played(nights(games, exits=exits), games, fouls_out=False)
    assert all_passed(check(sims))
    seconds = sims.stat("seconds")
    assert (seconds[: games // 2, HOME, 0] == 300).all()
    planned = made_up(10).seconds(10)
    regulation = sims.overtimes == 0
    later = regulation & (np.arange(games) >= games // 2)
    assert (seconds[later][:, HOME, 0] == planned[HOME, 0]).all()
    assert (seconds[regulation].sum(axis=2) == 5 * 48 * 60).all()
    with pytest.raises(SimulatorError, match="each game, team and place"):
        nights(2, exits=np.full((2, 10), np.inf))


def test_early_exits_are_drawn_from_the_context_and_can_be_switched_off() -> None:
    context = stage_2_context(make_value("B14", "per_minute", number=0.0012, sample=800_000.0))
    prepared = stage2.prepare(context, CONFIG, stand_in())
    assert prepared.exit_rate == pytest.approx(0.0012 / 60)
    drawn = stage2.nights_of(prepared, 400, SEED, 0)
    assert drawn.exits is not None and drawn.exits.shape == drawn.active.shape
    # An exponential draw: about 1 - exp(-0.0012 x 30) of players leave within 30 minutes.
    within = float((drawn.exits < 30 * 60).mean())
    assert within == pytest.approx(1 - np.exp(-0.0012 * 30), abs=0.01)
    assert stage2.prepare(context, CONFIG, stand_in(), off=(EARLY_EXITS,)).exit_rate == 0.0
    plain = stage2.prepare(stage_2_context(), CONFIG, stand_in())
    assert plain.exit_rate == 0.0 and stage2.nights_of(plain, 10, SEED, 0).exits is None


def test_a_bench_emptied_plays_its_bench_five_until_the_margin_closes() -> None:
    chances = np.zeros((2, 1, REGULATION_STEPS))
    chances[:, :, 60:] = 1.0
    always = Benching(chances, np.array([0]), 0.0)
    sims = played(nights(100, benching=always), 100, traced=100, fouls_out=False)
    assert all_passed(check(sims)) and sims.emptied_at is not None
    assert (sims.emptied_at == 60).all()
    fives = np.sort(sims.trace.fives, axis=3)  # type: ignore[attr-defined]
    assert (fives[60:] == np.arange(5, 10)).all() and (fives[:60] == TEMPLATE[:60, None, None]).all()
    # With the regulars back under a margin of 100, a bench is never left emptied.
    closes = played(nights(100, benching=Benching(chances, np.array([0]), 100.0)), 100, fouls_out=False)
    assert closes.emptied_at is not None and (closes.emptied_at == -1).all()


def test_a_player_sat_for_a_foul_is_replaced_by_his_first_stand_in_until_he_may_be_back() -> None:
    roster, _plan, rates = matchup()
    always = np.zeros((7, REGULATION_STEPS))
    always[2:6] = 1.0
    back = np.array([QUARTER_STEPS * (step // QUARTER_STEPS + 1) for step in range(REGULATION_STEPS)])
    order = np.array([[*[other for other in (9, 8, 7, 6, 5, 4, 3, 2, 1, 0) if other != place], place]
                      for place in range(10)])  # fmt: skip
    drawn = nights(2, trouble=Trouble(always, back), stand_ins=order)
    tip, floor = seeds.stream(1, 0, seeds.TIP), seeds.stream(1, 0, seeds.FLOOR)
    block = loop._Block(rates, roster, drawn, 2, tip, floor, traced=0, fouls_out=True)
    alive = np.arange(2)
    block.at = 10
    # His first foul sits nobody. His second, at step 10, sits him until the second quarter.
    block._foul(np.array([0, 1]), np.array([HOME, HOME]), np.array([1, 1]), np.array([0.0, 0.0]))
    assert (block.sits_until[:, HOME, 1] == 0).all()
    block._foul(np.array([0]), np.array([HOME]), np.array([1]), np.array([0.0]))
    assert block.sits_until[0, HOME, 1] == QUARTER_STEPS
    block.lineup[alive, HOME] = block._planned(alive, HOME, 11)
    block._replace(alive, HOME, 11)
    # Of his stand-ins, 9, 8 and 7 are on the floor at step 11, and 6 is the first who isn't. Nobody
    # has played yet, so whoever had played most would have been 2.
    assert block.lineup[0, HOME].tolist() == [0, 6, 7, 8, 9]
    assert 1 in block.lineup[1, HOME]
    block.lineup[alive, HOME] = block._planned(alive, HOME, QUARTER_STEPS)
    block._replace(alive, HOME, QUARTER_STEPS)
    assert 1 in block.lineup[0, HOME]
    # While a team's bench is emptied nobody is sat for a foul.
    block.emptied[1, HOME] = True
    block._foul(np.array([1]), np.array([HOME]), np.array([2]), np.array([0.0]))
    block._foul(np.array([1]), np.array([HOME]), np.array([2]), np.array([0.0]))
    assert block.sits_until[1, HOME, 2] == 0


def test_foul_trouble_takes_minutes_from_the_players_who_foul() -> None:
    always = np.zeros((7, REGULATION_STEPS))
    always[2:6] = 1.0
    back = np.array([QUARTER_STEPS * (step // QUARTER_STEPS + 1) for step in range(REGULATION_STEPS)])
    calm, troubled = played(nights(200), 200), played(nights(200, trouble=Trouble(always, back)), 200)
    assert all_passed(check(troubled))
    fouls = troubled.stat("pf")
    assert (calm.stat("seconds")[:, :, :5].mean() - troubled.stat("seconds")[:, :, :5].mean()) > 60
    assert fouls.max() <= 6


def test_a_player_in_foul_trouble_is_charged_less_and_fouls_out_less() -> None:
    never = np.zeros((7, REGULATION_STEPS))
    back = np.full(REGULATION_STEPS, REGULATION_STEPS)
    careless = played(nights(400, trouble=Trouble(never, back)), 400)
    careful = played(
        nights(400, trouble=Trouble(never, back, np.array([1.0, 1.0, 1.0, 0.5, 0.2, 0.1, 1.0]))), 400
    )
    assert all_passed(check(careful))
    assert careless.fouled_out_at is not None and careful.fouled_out_at is not None
    out = [int((np.asarray(sims.fouled_out_at) >= 0).sum()) for sims in (careless, careful)]
    assert out[1] < 0.6 * out[0]
    # The five's fouls are as many: those a careful player isn't charged with go to his teammates.
    fouls = [float(sims.stat("pf").sum()) for sims in (careless, careful)]
    assert fouls[1] == pytest.approx(fouls[0], rel=0.03)


def test_nights_that_dont_fit_the_block_are_refused() -> None:
    drawn = nights(10)
    with pytest.raises(SimulatorError, match="fewer than five"):
        Nights(np.zeros((10, 2, 10), dtype=bool), drawn.teams)
    with pytest.raises(SimulatorError, match="isn't in uniform"):
        active = np.ones((10, 2, 10), dtype=bool)
        active[:, :, 0] = False
        Nights(active, drawn.teams)
    with pytest.raises(SimulatorError, match="this block's games"):
        played(drawn, 11)


# Each chance from the players' own rates.


def own(
    games: int, more_shots: np.ndarray | None = None, state: GameState | None = None
) -> tuple[Simulations, Players]:
    """The made-up matchup with every chance drawn from made-up players' own rates, and the same
    five of each team on the floor at every step. ``more_shots`` is the shot profile each defense
    allows, by the team with the ball, and ``state`` the game state."""
    roster, _, rates = matchup()
    offense, credits, _ = made_up_models()
    ids = ids_of(roster)
    # Twelve made-up players: the first ten places of each team are some of them.
    laid = laid_out.of(offense, credits, None, [1 + place % 12 for place, _ in enumerate(ids)])
    laid = replace(laid, player_ids=ids)
    players = Players(roster.team_ids, roster.places, laid)
    if more_shots is not None:
        players = replace(players, more_shots=more_shots)
    if state is not None:
        players = replace(players, state=state)
    same = Plan(np.tile(np.arange(5), (REGULATION_STEPS, 2, 1)))
    sims = loop.play(
        "made_up", rates, roster, same, games,
        seeds.stream(SEED, 0, seeds.TIP), seeds.stream(SEED, 0, seeds.FLOOR),
        players=players, traced=games,
    )  # fmt: skip
    return sims, players


def test_each_chance_is_drawn_from_the_players_own_rates() -> None:
    sims, players = own(300)
    assert all_passed(check(sims))
    trace = sims.trace
    assert trace is not None
    offense, player = trace.column("offense"), trace.column("player")  # type: ignore[attr-defined]
    zone, made = trace.column("zone"), trace.column("is_made")  # type: ignore[attr-defined]
    fouled = trace.column("is_shooting_foul")  # type: ignore[attr-defined]
    laid = players.laid
    for team in (HOME, AWAY):
        ended = np.bincount(player[(offense == team) & (player >= 0)], minlength=5)[:5]
        strengths = laid.strength[team * players.places + np.arange(5)]
        # Who ends a chance, the trips to the line aside, is each one's strength over the five's.
        assert ended / ended.sum() == pytest.approx(strengths / strengths.sum(), abs=0.03)
        # And his attempts that draw no foul go in at his own accuracy.
        for place in range(5):
            mine = (offense == team) & (player == place) & (zone >= 0) & ~fouled
            for where in range(5):
                tried = mine & (zone == where)
                if tried.sum() > 400:
                    expected = laid.accuracy[team * players.places + place, where]
                    assert made[tried].mean() == pytest.approx(expected, abs=0.05)


def test_the_shot_profile_a_defense_allows_is_read_for_the_team_with_the_ball() -> None:
    context = stage_2_context(
        make_value("E4", "weight", number=1.0),
        make_value("E4", "league_threes_beyond", number=0.0),
        make_value("E4", "league_rim_beyond", number=0.0),
        make_value("E4", "threes_beyond", NUGGETS, None, 0.3),
        make_value("E4", "rim_beyond", LAKERS, None, -0.2),
    )
    roster = stage2.prepare(context, CONFIG, stand_in()).roster
    side = {team_id: at for at, team_id in enumerate(roster.team_ids)}
    players = players_of(context, roster)
    # Against the Nuggets' defense more of the Lakers' attempts are threes, and against the Lakers'
    # fewer of the Nuggets' twos are at the rim.
    assert players.more_shots[side[LAKERS]] == pytest.approx([0.3, 0.0])
    assert players.more_shots[side[NUGGETS]] == pytest.approx([0.0, -0.2])
    # A context without the shot profile moves nothing, nor does a run with it switched off.
    assert not players_of(stage_2_context(), roster).more_shots.any()
    assert not players_of(context, roster, (SHOT_PROFILE,)).more_shots.any()
    off = stage2.prepare(context, CONFIG, stand_in(), off=(SHOT_PROFILE,)).players
    assert off is not None and not off.more_shots.any()


FEATURE_VALUES = (
    make_value("E3", "weight", number=1.0),
    make_value("E3", "league_rebounds_beyond", number=0.0),
    make_value("E3", "offense_rebounds_beyond", LAKERS, None, 0.5),
    make_value("G5", "weight", number=1.0),
    make_value("G5", "crew_shooting_fouls", number=0.4),
    make_value("G5", "crew_other_fouls", number=0.3),
    make_value("F1", "lineup_weight", number=1.0),
    make_value("F1", "load_effect_on_turnover", number=0.6),
    make_value("F2", "lineup_weight", number=1.0),
    make_value("F2", "league_spacing", number=0.1),
    make_value("F2", "spacing_effect_on_three", number=2.0),
    make_value("F3", "lineup_weight", number=1.0),
    make_value("F3", "league_creation", number=0.1),
    make_value("F3", "creation_effect_on_turnover", number=-2.0),
    make_value("F8", "lineup_weight", number=1.0),
    make_value("F8", "usual_lineup_pace", LAKERS, None, 3.0),
)


def test_the_backward_pass_switches_each_feature_of_a_chance_and_nothing_else() -> None:
    context = stage_2_context(*FEATURE_VALUES)
    roster = stage2.prepare(context, CONFIG, stand_in()).roster

    def moved(*off: str) -> dict[str, bool]:
        """What each feature still moves with some switched off."""
        players = stage2.prepare(context, CONFIG, stand_in(), off=off).players
        assert players is not None
        five = players.lineups
        return {
            CRASHING: bool(players.more_offensive.any()),
            USAGE_LOAD: five is not None and bool(five.load.any()),
            SPACING: five is not None and bool(five.room.any()),
            CREATION: players.created is not None and players.created.turnover != 0,
            LINEUP_PACE: players.paced is not None and players.paced.weight != 0,
            REFEREES: bool(players.more_shooting_fouls.any() and players.more_other_fouls.any()),
        }

    everything = dict.fromkeys(FEATURE_SWITCHES, True)
    assert moved() == everything
    for one in FEATURE_SWITCHES:
        assert moved(one) == everything | {one: False}, one
    assert moved(*FEATURE_SWITCHES) == dict.fromkeys(FEATURE_SWITCHES, False)
    assert players_of(context, roster, FEATURE_SWITCHES).lineups is None
    # With them all off a run is the one of a context without them, number for number.
    settings = RunSettings(stage=2, layers_off=(*FEATURE_SWITCHES, ANCHOR))
    without, plain = (
        simulate(given, settings, SMALL, league=stand_in()).simulations
        for given in (context, stage_2_context())
    )
    np.testing.assert_array_equal(without.lines, plain.lines)
    np.testing.assert_array_equal(without.points, plain.points)


def threes_of(sims: Simulations, team: int) -> float:
    """The share of a team's attempts in the traced games that were threes."""
    trace = sims.trace
    assert trace is not None
    offense, zone = trace.column("offense"), trace.column("zone")  # type: ignore[attr-defined]
    tried = (offense == team) & (zone >= 0)
    return float((zone[tried] >= 3).mean())


def test_the_shot_profile_a_defense_allows_moves_the_attempts_against_it() -> None:
    alone, _ = own(300)
    moved, _ = own(300, more_shots=np.array([[1.0, 0.0], [0.0, 0.0]]))
    assert all_passed(check(moved))
    assert threes_of(moved, HOME) > threes_of(alone, HOME) + 0.1
    assert threes_of(moved, AWAY) == pytest.approx(threes_of(alone, AWAY), abs=0.02)


GAME_STATE_VALUES = (
    make_value("H1", "weight", number=1.0),
    make_value("H1", "margin_cap", number=20),
    make_value("H1", "points_per_log_odds", number=0.5),
    make_value("H1", "per_point_first_half", number=-0.2),
    make_value("H1", "per_point_last_four_minutes", number=-0.6),
)


def test_the_game_state_is_read_from_the_context_and_can_be_switched_off() -> None:
    context = stage_2_context(*GAME_STATE_VALUES)
    prepared = stage2.prepare(context, CONFIG, stand_in())
    assert prepared.players is not None and prepared.players.state is not None
    assert prepared.players.state.per_point == pytest.approx([-0.004, 0.0, 0.0, -0.012])
    off = stage2.prepare(context, CONFIG, stand_in(), off=(GAME_STATE,))
    assert off.players is not None and off.players.state is None
    # A context without it moves nothing.
    plain = stage2.prepare(stage_2_context(), CONFIG, stand_in())
    assert plain.players is not None and plain.players.state is None


def test_the_game_state_brings_the_margins_in() -> None:
    alone, _ = own(600)
    # A lead of 10 takes 0.2 off the log odds of each of the leader's attempts: far more than the
    # league's, to be seen in a few hundred games.
    state = GameState(np.array([0.0]), np.array([-0.02]), 20.0)
    held, _ = own(600, state=state)
    assert all_passed(check(held))
    apart = [float(np.std(sims.points[:, HOME] - sims.points[:, AWAY])) for sims in (alone, held)]
    assert apart[1] < 0.8 * apart[0]
    # Both teams' scoring is moved only by the margin, so the total stays near where it was.
    totals = [float(sims.points.sum(axis=1).mean()) for sims in (alone, held)]
    assert totals[1] == pytest.approx(totals[0], rel=0.03)


GARBAGE_TIME_VALUES = (
    make_value("H1", "points_per_log_odds", number=0.5),
    make_value("H1", "garbage_time_points", number=-5.0, sample=50.0),
    make_value("H1", "garbage_time_pace", number=0.95, sample=50.0),
)


def test_garbage_time_is_read_from_the_context_and_can_be_switched_off() -> None:
    context = stage_2_context(*GARBAGE_TIME_VALUES)
    prepared = stage2.prepare(context, CONFIG, stand_in())
    assert prepared.players is not None and prepared.players.garbage == GarbageTime(-0.1, 0.95)
    off = stage2.prepare(context, CONFIG, stand_in(), off=(GARBAGE_TIME,))
    assert off.players is not None and off.players.garbage is None
    plain = stage2.prepare(stage_2_context(), CONFIG, stand_in())
    assert plain.players is not None and plain.players.garbage is None


def test_garbage_time_moves_every_make_and_length_once_both_benches_are_emptied() -> None:
    # Both teams empty their benches at step 60, 30 minutes in, in every game.
    chances = np.zeros((2, 1, REGULATION_STEPS))
    chances[:, :, 60:] = 1.0
    always = Benching(chances, np.array([0]), 0.0)
    _, players = own(1)
    # Far more than the league's, to be seen in a few hundred games.
    garbage = GarbageTime(-1.0, 0.5)
    games = 300
    runs = [
        played(nights(games, benching=always), games, players=one, traced=games, fouls_out=False)
        for one in (players, replace(players, garbage=garbage))
    ]
    before, late, points = [], [], []
    for sims in runs:
        assert all_passed(check(sims)) and sims.trace is not None
        trace = sims.trace
        period = trace.column("period")  # type: ignore[attr-defined]
        tip = (period - 1) * 720 + trace.column("start_seconds")  # type: ignore[attr-defined]
        made = trace.column("is_made").astype(bool)  # type: ignore[attr-defined]
        scored = np.where(made, trace.column("shot_value"), 0) + trace.column("ftm")  # type: ignore[attr-defined]
        ended = (period - 1) * 720 + trace.column("end_seconds")  # type: ignore[attr-defined]
        after = (tip >= 60 * 30) & (period <= 4)
        before.append(scored[ended < 60 * 30])
        late.append(int(after.sum()))
        points.append(float(scored[after].mean()))
    # What ends before both benches are emptied is drawn alike in the two runs.
    assert np.array_equal(before[0], before[1])
    # Chances half as long: about twice as many of them. And fewer points in each.
    assert late[1] > 1.8 * late[0]
    assert points[1] < 0.85 * points[0]
    # With the plan's rotation no bench is emptied, and garbage time moves nothing.
    plain = [
        played(made_up(10), 50, players=one, fouls_out=False).digest()
        for one in (players, replace(players, garbage=garbage))
    ]
    assert plain[0] == plain[1]


def test_a_run_with_the_game_state_switched_off_plays_without_it() -> None:
    whole = run(*GAME_STATE_VALUES)
    without = run(*GAME_STATE_VALUES, layers_off=(GAME_STATE,))
    assert whole.digest() != without.digest()
    assert without.digest() == run().digest()


def test_a_player_is_sat_for_his_fouls_only_from_the_foul_the_settings_say() -> None:
    # A second foul in the first quarter and a fifth in the fourth each sit a player most times.
    counted = {(0, 0, 2): (100, 10), (1, 0, 2): (100, 82), (0, 3, 2): (100, 10), (4, 3, 2): (100, 91)}
    context = stage_2_context(tables.given("E6", trouble_table(counted, 0)))
    fifth = stage2.prepare(context, CONFIG, stand_in()).trouble
    assert CONFIG.foul_trouble_from == 5 and fifth is not None
    assert not fifth.chances[:5].any() and fifth.chances[5].any()
    every = stage2.prepare(context, CONFIG.model_copy(update={"foul_trouble_from": 2}), stand_in()).trouble
    assert every is not None and every.chances[2].any() and every.chances[5].any()
    # From the sixth, nobody is sat, and a player in foul trouble is still careful.
    sixth = stage2.prepare(context, CONFIG.model_copy(update={"foul_trouble_from": 6}), stand_in()).trouble
    assert sixth is not None and not sixth.chances.any()
    assert stage2.prepare(context, CONFIG, stand_in(), off=(FOUL_TROUBLE,)).trouble is None


# The team's night and the game's pace (step 2.6b).


def test_the_team_night_and_the_game_pace_are_drawn_for_each_game_when_the_settings_size_them() -> None:
    context = stage_2_context()
    plain = stage2.prepare(context, CONFIG, stand_in())
    assert plain.night_spread == 0.0 and plain.pace_spread == 0.0
    nothing = stage2.nights_of(plain, 50, SEED, 0)
    assert nothing.makes is None and nothing.paces is None
    sized = CONFIG.model_copy(update={"team_night_spread": 4.4, "game_pace_spread": 0.03})
    prepared = stage2.prepare(context, sized, stand_in())
    # 4.4 points for each 100 possessions at 0.44 points a possession for each 1 of log odds.
    assert prepared.night_spread == pytest.approx(0.1) and prepared.pace_spread == 0.03
    drawn = stage2.nights_of(prepared, 2000, SEED, 0)
    assert drawn.makes is not None and drawn.paces is not None
    assert drawn.makes.shape == (2000, 2) and drawn.paces.shape == (2000,)
    assert float(drawn.makes.std()) == pytest.approx(0.1, rel=0.1)
    assert float(np.log(drawn.paces).std()) == pytest.approx(0.03, rel=0.1)
    # The two teams' nights are drawn by themselves.
    assert abs(float(np.corrcoef(drawn.makes.T)[0, 1])) < 0.1
    assert stage2.prepare(context, sized, stand_in(), off=(NIGHTS,)).night_spread == 0.0


def test_a_teams_night_widens_its_scoring_and_the_games_pace_moves_both_teams_together() -> None:
    wide = SMALL.model_copy(update={"team_night_spread": 12.0, "sims": 600, "reconcile_sims": 100})
    paced = SMALL.model_copy(update={"game_pace_spread": 0.1, "sims": 600, "reconcile_sims": 100})
    plain = SMALL.model_copy(update={"sims": 600, "reconcile_sims": 100})
    context = stage_2_context()

    def played_with(config: Any, **settings: Any) -> Simulations:
        made = simulate(context, RunSettings(stage=2, **settings), config, league=stand_in())
        assert made.record.checks_passed, made.record.checks
        return made.simulations

    calm, nightly, quick = played_with(plain), played_with(wide), played_with(paced)
    spread = [float(sims.points[:, HOME].std()) for sims in (calm, nightly)]
    assert spread[1] > 1.1 * spread[0]
    totals = [float(sims.points.sum(axis=1).mean()) for sims in (calm, nightly)]
    assert totals[1] == pytest.approx(totals[0], rel=0.03)
    # The game's pace is shared: the two teams' possessions, and so their points, move together.
    assert calm.possessions is not None and quick.possessions is not None
    possessions = [np.asarray(sims.possessions).sum(axis=2)[:, HOME].astype(float) for sims in (calm, quick)]
    assert possessions[1].std() > 2 * possessions[0].std()
    link = [float(np.corrcoef(sims.points.T.astype(float))[0, 1]) for sims in (calm, quick)]
    assert link[1] > link[0] + 0.1
    # Switched off, a run draws neither.
    assert played_with(wide, layers_off=(NIGHTS,)).digest() == calm.digest()


def test_the_games_night_is_shared_by_both_teams_and_leaves_the_other_draws_as_they_were() -> None:
    context = stage_2_context()
    sized = CONFIG.model_copy(update={"game_night_spread": 4.4})
    prepared = stage2.prepare(context, sized, stand_in())
    assert prepared.shared_spread == pytest.approx(0.1) and prepared.night_spread == 0.0
    drawn = stage2.nights_of(prepared, 2000, SEED, 0)
    assert drawn.makes is not None and drawn.paces is None
    # The same for both teams of a game.
    assert np.array_equal(drawn.makes[:, HOME], drawn.makes[:, AWAY])
    assert float(drawn.makes.std()) == pytest.approx(0.1, rel=0.1)
    # Drawn last, so each team's night and the game's pace are what they were without it.
    others = {"team_night_spread": 4.4, "game_pace_spread": 0.03}
    without = stage2.nights_of(
        stage2.prepare(context, CONFIG.model_copy(update=others), stand_in()), 50, SEED, 0
    )
    both = stage2.nights_of(
        stage2.prepare(context, CONFIG.model_copy(update=others | {"game_night_spread": 4.4}), stand_in()),
        50,
        SEED,
        0,
    )
    assert without.makes is not None and both.makes is not None
    assert without.paces is not None and both.paces is not None
    assert np.array_equal(without.paces, both.paces)
    added = both.makes - without.makes
    assert np.allclose(added[:, HOME], added[:, AWAY]) and float(np.abs(added).max()) > 0
    assert stage2.prepare(context, sized, stand_in(), off=(NIGHTS,)).shared_spread == 0.0


def test_the_games_night_moves_both_teams_points_together_and_not_the_margin() -> None:
    shared = SMALL.model_copy(update={"game_night_spread": 12.0, "sims": 600, "reconcile_sims": 100})
    plain = SMALL.model_copy(update={"sims": 600, "reconcile_sims": 100})
    context = stage_2_context()

    def played_with(config: Any) -> Simulations:
        made = simulate(context, RunSettings(stage=2), config, league=stand_in())
        assert made.record.checks_passed, made.record.checks
        return made.simulations

    calm, together = played_with(plain), played_with(shared)
    link = [float(np.corrcoef(sims.points.T.astype(float))[0, 1]) for sims in (calm, together)]
    assert link[1] > link[0] + 0.2
    totals = [float(sims.points.sum(axis=1).std()) for sims in (calm, together)]
    margins = [float((sims.points[:, HOME] - sims.points[:, AWAY]).std()) for sims in (calm, together)]
    assert totals[1] > 1.2 * totals[0]
    assert margins[1] == pytest.approx(margins[0], rel=0.1)


# A player's usage on the night.


def test_a_players_usage_on_the_night_is_drawn_for_each_game_when_the_settings_size_it() -> None:
    context = stage_2_context()
    plain = stage2.prepare(context, CONFIG, stand_in())
    assert plain.usage_spread == 0.0 and stage2.nights_of(plain, 50, SEED, 0).usage is None
    sized = CONFIG.model_copy(update={"usage_night_spread": 0.2})
    prepared = stage2.prepare(context, sized, stand_in())
    drawn = stage2.nights_of(prepared, 2000, SEED, 0)
    assert drawn.usage is not None and drawn.usage.shape == drawn.active.shape
    assert float(drawn.usage.std()) == pytest.approx(0.2, rel=0.05)
    # A multiplier whose average is 1.
    assert float(np.exp(drawn.usage).mean()) == pytest.approx(1.0, abs=0.01)
    assert stage2.prepare(context, sized, stand_in(), off=(NIGHTS,)).usage_spread == 0.0


def test_a_players_rebounding_on_the_night_is_drawn_apart_from_his_usage() -> None:
    context = stage_2_context()
    plain = stage2.prepare(context, CONFIG, stand_in())
    assert plain.boards_spread == 0.0 and stage2.nights_of(plain, 50, SEED, 0).boards is None
    sized = CONFIG.model_copy(update={"usage_night_spread": 0.2, "rebounding_night_spread": 0.3})
    drawn = stage2.nights_of(stage2.prepare(context, sized, stand_in()), 2000, SEED, 0)
    assert drawn.boards is not None and drawn.usage is not None
    assert drawn.boards.shape == drawn.active.shape
    assert float(drawn.boards.std()) == pytest.approx(0.3, rel=0.05)
    assert float(np.exp(drawn.boards).mean()) == pytest.approx(1.0, abs=0.01)
    # Two draws of their own, nearly unrelated.
    assert abs(float(np.corrcoef(drawn.boards.ravel(), drawn.usage.ravel())[0, 1])) < 0.05
    assert stage2.prepare(context, sized, stand_in(), off=(NIGHTS,)).boards_spread == 0.0


def test_a_players_rebounding_on_the_night_widens_his_rebounds() -> None:
    plain = SMALL.model_copy(update={"sims": 600, "reconcile_sims": 100})
    wide = plain.model_copy(update={"rebounding_night_spread": 0.6})
    context = stage_2_context()

    def played_with(config: Any) -> Simulations:
        made = simulate(context, RunSettings(stage=2, layers_off=(ANCHOR,)), config, league=stand_in())
        assert made.record.checks_passed, made.record.checks
        return made.simulations

    calm, nightly = played_with(plain), played_with(wide)
    boards = [(sims.stat("oreb") + sims.stat("dreb"))[:, HOME, 0].astype(float) for sims in (calm, nightly)]
    assert boards[1].std() > 1.1 * boards[0].std()
    assert boards[1].mean() == pytest.approx(boards[0].mean(), rel=0.1)


def test_a_players_usage_on_the_night_widens_his_points_and_leaves_the_teams() -> None:
    plain = SMALL.model_copy(update={"sims": 600, "reconcile_sims": 100})
    wide = plain.model_copy(update={"usage_night_spread": 0.5})
    context = stage_2_context()

    def played_with(config: Any) -> Simulations:
        made = simulate(context, RunSettings(stage=2, layers_off=(ANCHOR,)), config, league=stand_in())
        assert made.record.checks_passed, made.record.checks
        return made.simulations

    calm, nightly = played_with(plain), played_with(wide)
    # The home team's first player, who plays every game.
    points = [sims.stat("points")[:, HOME, 0].astype(float) for sims in (calm, nightly)]
    assert points[1].std() > 1.1 * points[0].std()
    assert points[1].mean() == pytest.approx(points[0].mean(), rel=0.1)
    team = [float(sims.points[:, HOME].std()) for sims in (calm, nightly)]
    assert team[1] == pytest.approx(team[0], rel=0.1)


def test_a_players_rebounding_on_the_night_moves_his_share_of_missed_free_throws_too() -> None:
    _, players = own(1)
    games = 300
    # The visitors' first player has a big night on the boards.
    boards = np.zeros((games, 2, 10))
    boards[:, AWAY, 0] = 3.0
    shares = []
    for drawn in (nights(games), replace(nights(games), boards=boards)):
        sims = played(drawn, games, players=players, traced=games, fouls_out=False)
        assert all_passed(check(sims)) and sims.trace is not None
        column = sims.trace.column  # type: ignore[attr-defined]
        # The home team's missed last free throws the visitors rebounded.
        missed = column("fta") > column("ftm")
        theirs = (column("offense") == HOME) & missed & (column("rebound") == DEFENSIVE)
        assert theirs.sum() > 300
        shares.append(float((column("rebound_player")[theirs] == 0).mean()))
    # About a fifth of them while he is on the floor without it, and several times that with it.
    assert shares[0] < 0.2 and shares[1] > 3 * shares[0]
