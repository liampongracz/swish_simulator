"""Stage 2: a game played chance by chance, with its rotation drawn for each simulated game.

The design is in the Simulator tab, under "A run from start to finish", "What is drawn before the
tip" and "One simulated game", and steps S3 and S4. What was chosen here is in
docs/decisions/2026-12-13-stage-2-in-the-loop.md.

``prepare`` reads a game's context once (the design's step 2): its roster and each player's
chance of being in uniform from stage 1, the players' own rates of a chance
(``swish.simulator.players``), when a bench is emptied, what a foul does to a player's night, and
who comes on for whom. ``draw`` then plays one block of simulated games:

1. **Who is in uniform.** Each player with his chance of playing, drawn by himself. A team left
   with fewer than five is drawn again, for that game alone.
2. **The rotation.** For each set of players in uniform a team has in the block, its templates
   (``swish.models.rotation.templates_for``), each given a night's budget of its own, its closing
   fives (``swish.models.closing``) and its bench five (``swish.models.benching``). Each game
   draws one template and one closing five by their weights, and whether it holds that five
   through a close finish.
3. **Play.** The loop (``swish.simulator.loop``) plays the block from those nights, with the
   players' own rates.

**A team with no rotation of its own.** ``templates_for`` starts from the team's rotations of this
season and last (B13), and a team with none, as in the first games of a new team, has nothing to
start from. It is given one **stock rotation**: tonight's five starters play two thirds of each
quarter, each spelled by one of the next five by minutes at a time of his own, as a coach's first
rotation might be. The template is edited for who is in uniform and fitted to each player's
budget, as the team's own would be, so the minutes are its players' own. Where the design's
step-by-step model would answer this, the decision note says why it isn't built.

All of a block's draws before the tip are from its streams: who is in uniform from ``roster``, the
rest from ``budgets``. Play is from ``tip`` and ``floor``, as at the league's rates.
"""

from dataclasses import dataclass, field

import numpy as np

from swish.common import SimulatorSettings
from swish.features import Context
from swish.features.rotations import STEPS, Rotation, spells_of
from swish.models import player_minutes
from swish.models.benching import Benching, bench_five, benching_of
from swish.models.closing import Closing, closing_for
from swish.models.errors import RotationError
from swish.models.foul_trouble import Trouble, stand_ins, trouble_of
from swish.models.rotation import TEMPLATES, templates_for, tonight
from swish.simulator import loop, seeds, stage1
from swish.simulator.errors import SimulatorError
from swish.simulator.output import Simulations
from swish.simulator.players import Players, players_of
from swish.simulator.rates import LeagueRates, Rates, at_league_rates
from swish.simulator.rotation import (
    AWAY,
    HOME,
    ON_THE_FLOOR,
    QUARTER_STEPS,
    REGULATION_STEPS,
    Nights,
    Roster,
    TeamNights,
)

# How many times a game's roster is drawn again for a team left with fewer than five, at most.
REDRAWS = 100
# The stock rotation: each starter is spelled for a third of each quarter, the first at its end
# and each after him this many steps earlier.
_SPELL = QUARTER_STEPS // 3
_STAGGER = 3
STOCK = "stock"


@dataclass(frozen=True)
class Prepared:
    """What stage 2 reads of a context, worked out once before the first game is played.
    ``playing`` is by team and place, a player's chance of being in uniform. ``stand_ins`` is, by
    team, the order each player's teammates come on for him, as ``TeamNights`` takes it."""

    context: Context
    roster: Roster
    playing: np.ndarray
    rates: Rates
    players: Players | None
    benching: Benching | None
    trouble: Trouble | None
    stand_ins: tuple[np.ndarray, np.ndarray]
    # What a set of players in uniform gives a team, worked out once for the run: its closing fives
    # and its bench five, by team and set.
    closings: dict[tuple[int, tuple[bool, ...]], Closing] = field(default_factory=dict, compare=False)
    benches: dict[tuple[int, tuple[bool, ...]], np.ndarray] = field(default_factory=dict, compare=False)
    # The teams given the stock rotation, for the run record.
    stocked: set[int] = field(default_factory=set, compare=False)

    @property
    def game_id(self) -> str:
        return self.context.game.game_id


def _held(roster: Roster, team: int) -> tuple[int, ...]:
    """A team's players, who hold its first places."""
    return tuple(int(player_id) for player_id in roster.player_ids[team] if player_id)


def _stand_ins(context: Context, roster: Roster, team: int) -> np.ndarray:
    """The order each of a team's places is replaced in, over all its places: the models' order
    among its players, and the empty places after them, never used."""
    ids = _held(roster, team)
    order = stand_ins(context, roster.team_ids[team], ids)
    places = roster.places
    whole = np.tile(np.arange(places), (places, 1))
    for place in range(len(ids)):
        whole[place] = [*order[place], *range(len(ids), places)]
    return whole


def prepare(
    context: Context, config: SimulatorSettings, league: LeagueRates, *, players: bool = True
) -> Prepared:
    """Read a game's context for stage 2. ``league`` is the league's rates, which the loop reads
    for what no model of a player gives: the lengths of a chance, the periods that end with one
    unfinished, a miss that goes dead and the technical fouls. Without ``players`` every chance is
    drawn at the league's rates, and only the rotation is the game's own.

    Raises SimulatorError where the context lacks what stage 1 or the players' rates need, or a
    team has fewer than five players who may play.
    """
    first = stage1.prepare(context, config)
    roster = first.roster
    may_play = ((first.playing > 0) & roster.held).sum(axis=1)
    for team in (HOME, AWAY):
        if may_play[team] < ON_THE_FLOOR:
            raise SimulatorError(
                f"Team {roster.team_ids[team]} has {may_play[team]} players who may play in game "
                f"{context.game.game_id}, and a team plays five."
            )
    return Prepared(
        context=context,
        roster=roster,
        playing=first.playing,
        rates=at_league_rates(league, roster.places),
        players=players_of(context, roster) if players else None,
        benching=benching_of(context),
        trouble=trouble_of(context),
        stand_ins=(_stand_ins(context, roster, HOME), _stand_ins(context, roster, AWAY)),
    )


def drawn_active(prepared: Prepared, games: int, random: np.random.Generator) -> np.ndarray:
    """By game, team and place: who is in uniform. A team left with fewer than five in a game has
    that game's roster drawn again.

    Raises SimulatorError where a roster still falls short after ``REDRAWS`` draws.
    """
    held = prepared.roster.held
    active = (random.random((games, *held.shape)) < prepared.playing) & held
    for _ in range(REDRAWS):
        short = (active.sum(axis=2) < ON_THE_FLOOR).any(axis=1)
        if not short.any():
            return active
        active[short] = (random.random((int(short.sum()), *held.shape)) < prepared.playing) & held
    raise SimulatorError(
        f"Game {prepared.game_id} keeps drawing a team with fewer than five players in uniform: its "
        "players' chances of playing are too low to play it."
    )


def stock_rotation(context: Context, team_id: int, in_uniform: dict[int, bool]) -> Rotation:
    """A rotation for a team that has none of its own: tonight's starters for two thirds of each
    quarter, each spelled by one of the next five by minutes, the first at the quarter's end and
    each after him a little earlier. ``templates_for`` edits it as it would one of the team's.

    Raises RotationError where fewer than five are in uniform.
    """
    night = tonight(context, team_id, in_uniform)
    by_minutes = sorted(night.minutes, key=lambda player_id: (-night.minutes[player_id], player_id))
    starters = sorted(night.starters, key=by_minutes.index)
    rest = [player_id for player_id in by_minutes if player_id not in night.starters][:ON_THE_FLOOR]
    fives = []
    for step in range(STEPS):
        within = step % QUARTER_STEPS
        five = [
            rest[spot]
            if spot < len(rest) and (within + _STAGGER * spot) % QUARTER_STEPS >= QUARTER_STEPS - _SPELL
            else starter
            for spot, starter in enumerate(starters)
        ]
        fives.append(sorted(five))
    game = context.game
    return Rotation(STOCK, game.game_date, game.season, 0, spells_of(fives), tuple(sorted(night.minutes)))


def _team_nights(
    prepared: Prepared, team: int, active: np.ndarray, budgets: np.random.Generator
) -> TeamNights:
    """One team's rotation in each game of a block, from who is in uniform in each: by game and
    place."""
    context, roster = prepared.context, prepared.roster
    team_id = roster.team_ids[team]
    ids = _held(roster, team)
    games = len(active)
    masks, which = np.unique(active[:, : len(ids)], axis=0, return_inverse=True)
    which = np.asarray(which).reshape(games)
    templates: list[np.ndarray] = []
    template = np.zeros(games, dtype=np.int64)
    closing = np.zeros((games, ON_THE_FLOOR), dtype=np.int64)
    bench = np.zeros((games, ON_THE_FLOOR), dtype=np.int64)
    rule: Closing | None = None
    offset = 0
    for at, mask in enumerate(masks):
        in_uniform = [bool(one) for one in mask]
        key = (team, tuple(in_uniform))
        try:
            made = templates_for(context, team_id, ids, in_uniform, budgets, most=TEMPLATES)
        except RotationError:
            # A team with no rotation of its own is given the stock one, edited as its own would be.
            stock = stock_rotation(context, team_id, dict(zip(ids, in_uniform, strict=True)))
            made = templates_for(context, team_id, ids, in_uniform, budgets, most=TEMPLATES, borrowed=[stock])
            prepared.stocked.add(team_id)
        if key not in prepared.closings:
            prepared.closings[key] = closing_for(context, team_id, ids, in_uniform)
            prepared.benches[key] = bench_five(context, team_id, ids, in_uniform)
        closes = prepared.closings[key]
        rule = closes
        rows = np.flatnonzero(which == at)
        picked = np.minimum(
            np.searchsorted(np.cumsum(made.weights), budgets.random(rows.size), side="right"),
            len(made.weights) - 1,
        )
        template[rows] = offset + picked
        templates.append(made.fives)
        offset += len(made.fives)
        chosen = np.minimum(
            np.searchsorted(np.cumsum(closes.weights), budgets.random(rows.size), side="right"),
            len(closes.weights) - 1,
        )
        closing[rows] = closes.fives[chosen]
        bench[rows] = prepared.benches[key]
    hold = rule.hold if rule is not None else 0.0
    return TeamNights(
        templates=np.concatenate(templates),
        template=template,
        closing=closing,
        bench=bench,
        holds=budgets.random(games) < hold,
        rule=rule if rule is not None and rule.close_margin >= 0 else None,
        stand_ins=prepared.stand_ins[team],
    )


def nights_of(prepared: Prepared, games: int, seed: int, block: int) -> Nights:
    """What is drawn before the tip for each game of a block."""
    active = drawn_active(prepared, games, seeds.stream(seed, block, seeds.ROSTER))
    budgets = seeds.stream(seed, block, seeds.BUDGETS)
    teams = (
        _team_nights(prepared, HOME, active[:, HOME], budgets),
        _team_nights(prepared, AWAY, active[:, AWAY], budgets),
    )
    empties = budgets.random((games, 2, REGULATION_STEPS)) if prepared.benching is not None else None
    return Nights(active, teams, prepared.benching, prepared.trouble, empties)


def draw(prepared: Prepared, games: int, seed: int, block: int, *, traced: int = 0) -> Simulations:
    """One block of stage 2's simulated games."""
    return loop.play(
        prepared.game_id,
        prepared.rates,
        prepared.roster,
        nights_of(prepared, games, seed, block),
        games,
        seeds.stream(seed, block, seeds.TIP),
        seeds.stream(seed, block, seeds.FLOOR),
        players=prepared.players,
        traced=traced,
    )


def expected_seconds(prepared: Prepared) -> np.ndarray:
    """By team and place, the seconds stage 1 expects each player to play: his minutes if he plays
    times his chance of entering, which is what the stage match holds stage 2's average to."""
    expected = np.zeros(prepared.roster.player_ids.shape)
    minutes = {
        (one.team_id, one.player_id): one.minutes * one.chance for one in player_minutes(prepared.context)
    }
    for team in (HOME, AWAY):
        for place, player_id in enumerate(prepared.roster.player_ids[team]):
            expected[team, place] = 60 * minutes.get((prepared.roster.team_ids[team], int(player_id)), 0.0)
    return expected
