"""Stage 2: a game played chance by chance, with its rotation drawn for each simulated game.

The design is in the Simulator tab, under "A run from start to finish", "What is drawn before the
tip" and "One simulated game", and steps S3 and S4. What was chosen here is in
docs/decisions/2026-12-13-stage-2-in-the-loop.md.

``prepare`` reads a game's context once (the design's step 2): its roster and each player's
chance of being in uniform from stage 1, the players' own rates of a chance
(``swish.simulator.players``), when a bench is emptied, what a foul does to a player's night, and
who comes on for whom. ``draw`` then plays one block of simulated games:

1. **Who is in uniform.** A run draws its rosters once, ``roster_scenarios`` of them for each
   team in ``config/simulator.toml``: each player is in uniform in his chance's share of them, to
   within one, and in which ones is drawn by himself. A roster with fewer than five is drawn again.
   Each game of a block plays one of each team's rosters, every roster as often as the others.
2. **The rotation.** Each set of players in uniform the rosters have is given its templates' choices
   (``swish.models.rotation.choices_for``), its closing fives (``swish.models.closing``) and its
   bench five (``swish.models.benching``), once for the run. It is given ``TEMPLATES`` templates if
   it is the rosters' most common set, and fewer, down to ``LEAST_SLOTS``, as it is less common. Each
   template is a rotation drawn by the choices' weights, given a night's budget of its own and
   edited for it (``template_of``), with numbers of its own from the run's seed, and is edited only
   when a game first draws it. Each game draws one template of its set, one closing five by their
   weights, and whether it holds that five through a close finish.
3. **The team's night, the game's pace and the game's night** (step 2.6b). For each game, from
   the block's ``nights`` stream: what each team's night adds to the log odds of its makes, what
   the game's pace multiplies the length of every chance by, and what the game's night adds to the
   log odds of the makes of both teams alike, each from a normal draw as wide as
   ``team_night_spread``, ``game_pace_spread`` and ``game_night_spread`` in
   ``config/simulator.toml`` say.
   **Early exits** (B14): from the block's ``exits`` stream, for each player of each game, how long
   he may be on the floor before he leaves the game for good, an exponential draw at the league's
   chance each minute (``swish.models.exits``).
4. **Play.** The loop (``swish.simulator.loop``) plays the block from those nights, with the
   players' own rates. A player with a minutes cap entered by hand (B12) is done for the night once
   he has played it, as is one who reaches his early exit, and the teammate who would come on for
   him takes his place.

**Why the rosters are drawn once.** Editing a template is most of a run's time before the tip. A
player who is all but sure to play still sits now and then, so ten thousand games drawn one by one
turn up hundreds of sets of players in uniform, each wanting its own templates: the first stage 2
run of a real game took twenty minutes for 10,000 games. Sixty-four rosters a team give a few dozen
sets at most, each player's share of games in uniform is his chance to within one roster in 64,
and the time no longer grows with the number of games.

**A team with no rotation of its own.** ``templates_for`` starts from the team's rotations of this
season and last (B13), and a team with none, as in the first games of a new team, has nothing to
start from. It is given one **stock rotation**: tonight's five starters play two thirds of each
quarter, each spelled by one of the next five by minutes at a time of his own, as a coach's first
rotation might be. The template is edited for who is in uniform and fitted to each player's
budget, as the team's own would be, so the minutes are its players' own. Where the design's
step-by-step model would answer this, the decision note says why it isn't built.

**Stage 3** is the same preparation and the same loop with its own layers on (step S6,
``record.STAGE3_LAYERS``). One is held substitutions: a change of the five waits for a dead ball. The
others are read from the context by ``swish.simulator.stage3``. Every draw they add comes from the
block's ``stage3`` stream and nothing else does, so with all of the layers off a stage 3 run is stage
2's, number for number.

The rosters and each template are drawn from the run's ``scenarios`` stream, so a 2,000 run plays
the rosters and templates of a 10,000 run. A block draws which roster each game plays from its
``roster`` stream, and its template, closing five and hold from ``budgets``. Play is from ``tip`` and
``floor``, as at the league's rates.
"""

from collections.abc import Collection
from dataclasses import dataclass, field, replace

import numpy as np

from swish.common import SimulatorSettings
from swish.features import Context
from swish.features.rotations import STEPS, Rotation, spells_of
from swish.models import player_minutes
from swish.models.benching import Benching, bench_five, benching_of
from swish.models.closing import Closing, closing_for
from swish.models.errors import RotationError
from swish.models.exits import exit_rate
from swish.models.foul_trouble import Trouble, from_foul, stand_ins, trouble_of
from swish.models.rotation import TEMPLATES, Choices, Night, choices_for, template_of, tonight
from swish.simulator import loop, seeds, stage1
from swish.simulator.errors import SimulatorError
from swish.simulator.output import Simulations
from swish.simulator.players import Players, ids_of, players_of
from swish.simulator.rates import LeagueRates, Rates, at_league_rates
from swish.simulator.record import (
    BENCHING,
    CLOSING,
    EARLY_EXITS,
    FOUL_TROUBLE,
    GAME_STATE,
    GARBAGE_TIME,
    HELD_SUBS,
    NIGHTS,
    SHOT_PROFILE,
)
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
from swish.simulator.stage3 import Stage3, stage3_of

SECONDS_A_MINUTE = 60
# How many times a roster is drawn again for a team left with fewer than five, at most.
REDRAWS = 100
# The templates the least common set of players in uniform is given. The most common is given
# TEMPLATES, and every other set its share of them by how many rosters have it, no fewer than this.
LEAST_SLOTS = 6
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
    # How many rosters a run draws for each team, and whether a close finish is played by the
    # closing five.
    roster_scenarios: int = 64
    closes: bool = True
    # Step 2.6b's spreads: of a team's night, in the log odds of its makes, of the game's pace, as
    # the log of what the length of every chance is multiplied by, and of the game's night, in the
    # log odds of the makes of both teams alike. 0 draws none.
    night_spread: float = 0.0
    pace_spread: float = 0.0
    shared_spread: float = 0.0
    # The most seconds each player may play, by team and place, from a minutes cap entered by hand
    # (B12): infinite with none, and None where nobody has one.
    caps: np.ndarray | None = None
    # The league's chance each second on the floor that a player leaves the game for good (B14). 0
    # draws no exit.
    exit_rate: float = 0.0
    # The spread of a player's usage and of his rebounding on the night, as the standard deviation of
    # the log of his usage strength and of his rebounding shares. 0 draws none.
    usage_spread: float = 0.0
    boards_spread: float = 0.0
    # The minutes the players' anchor adds to each player's in tonight's templates, by team and
    # place (``swish.simulator.anchor``). None adds none.
    more_minutes: np.ndarray | None = None
    # The stage played, 2 or 3, and whether a change of the five waits for a dead ball, as only
    # stage 3 has it.
    stage: int = 2
    held_subs: bool = False
    # What stage 3's models say of the game (``swish.simulator.stage3``): nothing at stage 2.
    later: Stage3 = field(default_factory=Stage3)
    # What a set of players in uniform gives a team, worked out once for the run: its templates'
    # choices, its closing fives and its bench five, by team and set.
    choices: dict[tuple[int, tuple[bool, ...]], Choices] = field(default_factory=dict, compare=False)
    closings: dict[tuple[int, tuple[bool, ...]], Closing] = field(default_factory=dict, compare=False)
    benches: dict[tuple[int, tuple[bool, ...]], np.ndarray] = field(default_factory=dict, compare=False)
    # A run's rosters, by its seed, and each template edited so far, by the seed, the team, the set
    # of players in uniform among the rosters' and the template's number.
    scenarios: dict[int, "Scenarios"] = field(default_factory=dict, compare=False)
    templates: dict[tuple[int, int, int, int], np.ndarray] = field(default_factory=dict, compare=False)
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
    context: Context,
    config: SimulatorSettings,
    league: LeagueRates,
    *,
    players: bool = True,
    off: Collection[str] = (),
    stage: int = 2,
) -> Prepared:
    """Read a game's context for stage 2, or for stage 3 with ``stage``. ``league`` is the league's
    rates, which the loop reads for what no model of a player gives: the lengths of a chance, the
    periods that end with one unfinished, a miss that goes dead and the technical fouls. Without
    ``players`` every chance is drawn at the league's rates, and only the rotation is the game's
    own. ``off`` names what is switched off, of ``record.SWITCHES``: the game state, which then
    moves no make, the shot profile a defense allows, which then moves no attempt's zone, the game's
    events, which then don't change a team's rotation, the nights, which are then not drawn, and
    stage 3's own layers, which stage 2 never has. A player is sat for his fouls only from the foul
    ``config.foul_trouble_from`` says.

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
        players=(
            players_of(
                context,
                roster,
                state=GAME_STATE not in off,
                garbage=GARBAGE_TIME not in off,
                profile=SHOT_PROFILE not in off,
            )
            if players
            else None
        ),
        benching=None if BENCHING in off else benching_of(context),
        trouble=_trouble(context, config.foul_trouble_from) if FOUL_TROUBLE not in off else None,
        closes=CLOSING not in off,
        stand_ins=(_stand_ins(context, roster, HOME), _stand_ins(context, roster, AWAY)),
        roster_scenarios=config.roster_scenarios,
        night_spread=0.0
        if NIGHTS in off or not players
        else config.team_night_spread / 100 / config.reconcile_points_per_log_odds,
        pace_spread=0.0 if NIGHTS in off or not players else config.game_pace_spread,
        shared_spread=0.0
        if NIGHTS in off or not players
        else config.game_night_spread / 100 / config.reconcile_points_per_log_odds,
        caps=caps_of(context, roster),
        exit_rate=0.0 if EARLY_EXITS in off else exit_rate(context),
        usage_spread=0.0 if NIGHTS in off or not players else config.usage_night_spread,
        boards_spread=0.0 if NIGHTS in off or not players else config.rebounding_night_spread,
        stage=stage,
        held_subs=stage == 3 and HELD_SUBS not in off,
        later=(
            stage3_of(context, roster.team_ids, league, off, ids_of(roster))
            if stage == 3 and players
            else Stage3()
        ),
    )


def caps_of(context: Context, roster: Roster) -> np.ndarray | None:
    """By team and place, the most seconds each player may play: his minutes cap entered by hand
    (B12), and infinite for a player with none. None where nobody has one."""
    caps = {
        (value.team_id, value.player_id): value.number
        for value in context.of("B12")
        if value.name == "cap" and value.number is not None
    }
    if not caps:
        return None
    seconds = np.full(roster.player_ids.shape, np.inf)
    for team in (HOME, AWAY):
        for place, player_id in enumerate(roster.player_ids[team]):
            cap = caps.get((roster.team_ids[team], int(player_id)))
            if player_id and cap is not None:
                seconds[team, place] = SECONDS_A_MINUTE * cap
    return seconds


def _trouble(context: Context, first: int) -> Trouble | None:
    """What a foul does, a player sat for one only from his ``first`` on, and a player in foul
    trouble careful either way. None where the context has no table of E6."""
    whole = trouble_of(context)
    return None if whole is None else from_foul(whole, first)


@dataclass(frozen=True)
class Scenarios:
    """A run's rosters, drawn once for the run. ``active`` is by roster, team and place: who is in
    uniform. ``sets`` is by team, each set of its players in uniform the rosters have, by set and
    player, and ``which`` by roster and team the set it is. ``slots`` is by team and set, how many
    templates the set is given."""

    active: np.ndarray
    sets: tuple[np.ndarray, np.ndarray]
    which: np.ndarray
    slots: tuple[np.ndarray, np.ndarray]


def _stratified(playing: np.ndarray, held: np.ndarray, count: int, random: np.random.Generator) -> np.ndarray:
    """``count`` rosters of one team, by roster and place: each player in uniform in his chance's
    share of them, the whole number of rosters it comes to and one more by what is left over, and
    in which drawn by himself."""
    active = np.zeros((count, len(playing)), dtype=bool)
    for place in np.flatnonzero(held):
        exact = count * float(playing[place])
        times = int(exact) + int(random.random() < exact - int(exact))
        active[random.permutation(count)[:times], place] = True
    return active


def _filled(prepared: Prepared, active: np.ndarray, random: np.random.Generator) -> np.ndarray:
    """The rosters with each one that leaves a team fewer than five drawn again, each player by his
    chance.

    Raises SimulatorError where a roster still falls short after ``REDRAWS`` draws.
    """
    held = prepared.roster.held
    for _ in range(REDRAWS):
        short = active.sum(axis=2) < ON_THE_FLOOR
        if not short.any():
            return active
        for roster, team in zip(*np.nonzero(short), strict=True):
            active[roster, team] = (random.random(held.shape[1]) < prepared.playing[team]) & held[team]
    raise SimulatorError(
        f"Game {prepared.game_id} keeps drawing a team with fewer than five players in uniform: its "
        "players' chances of playing are too low to play it."
    )


def scenarios_of(prepared: Prepared, seed: int) -> Scenarios:
    """A run's rosters, drawn once for the run from its seed and kept.

    Raises SimulatorError where a team can't be drawn five players in uniform.
    """
    found = prepared.scenarios.get(seed)
    if found is not None:
        return found
    random = seeds.whole_run(seed, seeds.SCENARIOS)
    count, held = prepared.roster_scenarios, prepared.roster.held
    active = _filled(
        prepared,
        np.stack(
            [_stratified(prepared.playing[team], held[team], count, random) for team in (HOME, AWAY)], axis=1
        ),
        random,
    )
    sets, which, slots = [], [], []
    for team in (HOME, AWAY):
        players = len(_held(prepared.roster, team))
        unique, inverse, counts = np.unique(
            active[:, team, :players], axis=0, return_inverse=True, return_counts=True
        )
        sets.append(unique)
        which.append(np.asarray(inverse).reshape(count))
        slots.append(
            np.clip(np.ceil(TEMPLATES * counts / counts.max()), LEAST_SLOTS, TEMPLATES).astype(np.int64)
        )
    found = Scenarios(active, (sets[HOME], sets[AWAY]), np.stack(which, axis=1), (slots[HOME], slots[AWAY]))
    prepared.scenarios[seed] = found
    return found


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


def _choices(prepared: Prepared, team: int, in_uniform: tuple[bool, ...]) -> Choices:
    """What a team's templates for one set of players in uniform are made from, with its closing
    fives and its bench five, worked out once for the run."""
    key = (team, in_uniform)
    found = prepared.choices.get(key)
    if found is not None:
        return found
    context, team_id = prepared.context, prepared.roster.team_ids[team]
    ids = _held(prepared.roster, team)
    try:
        found = choices_for(context, team_id, ids, in_uniform, most=TEMPLATES)
    except RotationError:
        # A team with no rotation of its own is given the stock one, edited as its own would be.
        stock = stock_rotation(context, team_id, dict(zip(ids, in_uniform, strict=True)))
        found = choices_for(context, team_id, ids, in_uniform, most=TEMPLATES, borrowed=[stock])
        prepared.stocked.add(team_id)
    if prepared.more_minutes is not None:
        found = replace(found, night=_moved(found.night, ids, prepared.more_minutes[team]))
    prepared.choices[key] = found
    prepared.closings[key] = closing_for(context, team_id, ids, in_uniform)
    prepared.benches[key] = bench_five(context, team_id, ids, in_uniform)
    return found


def _moved(night: Night, ids: tuple[int, ...], more: np.ndarray) -> Night:
    """Tonight's night with the anchor's minutes added to each player's, by his place in ``ids``,
    each held between 0 and his ceiling."""
    minutes = dict(night.minutes)
    for place, player_id in enumerate(ids):
        if player_id in minutes and more[place] != 0:
            moved = minutes[player_id] + float(more[place])
            minutes[player_id] = min(max(moved, 0.0), night.ceilings.get(player_id, moved))
    return replace(night, minutes=minutes)


def _template(
    prepared: Prepared, seed: int, team: int, scenarios: Scenarios, at: int, slot: int
) -> np.ndarray:
    """One template of a team's set of players in uniform, the ``at``-th of the rosters', by step
    and seat: a rotation drawn by the choices' weights, edited for a night's budget of its own.
    Each is drawn from numbers of its own, so it is the same whichever block asks first."""
    key = (seed, team, at, slot)
    found = prepared.templates.get(key)
    if found is None:
        choices = _choices(prepared, team, tuple(bool(one) for one in scenarios.sets[team][at]))
        random = seeds.whole_run(seed, seeds.SCENARIOS, team, at, slot)
        drawn = int(np.searchsorted(np.cumsum(choices.weights), random.random(), side="right"))
        found, _ = template_of(choices, min(drawn, len(choices.weights) - 1), random)
        prepared.templates[key] = found
    return found


def _team_nights(
    prepared: Prepared,
    seed: int,
    team: int,
    scenarios: Scenarios,
    rosters: np.ndarray,
    budgets: np.random.Generator,
) -> TeamNights:
    """One team's rotation in each game of a block, from the roster each plays: by game."""
    games = len(rosters)
    sets = scenarios.which[rosters, team]
    slots = np.minimum((budgets.random(games) * scenarios.slots[team][sets]).astype(np.int64), TEMPLATES - 1)
    used, template = np.unique(sets * TEMPLATES + slots, return_inverse=True)
    templates = np.stack(
        [
            _template(prepared, seed, team, scenarios, int(one // TEMPLATES), int(one % TEMPLATES))
            for one in used
        ]
    )
    closing = np.zeros((games, ON_THE_FLOOR), dtype=np.int64)
    bench = np.zeros((games, ON_THE_FLOOR), dtype=np.int64)
    rule: Closing | None = None
    for at in np.unique(sets):
        key = (team, tuple(bool(one) for one in scenarios.sets[team][at]))
        _choices(prepared, team, key[1])
        closes = rule = prepared.closings[key]
        rows = np.flatnonzero(sets == at)
        chosen = np.minimum(
            np.searchsorted(np.cumsum(closes.weights), budgets.random(rows.size), side="right"),
            len(closes.weights) - 1,
        )
        closing[rows] = closes.fives[chosen]
        bench[rows] = prepared.benches[key]
    hold = rule.hold if rule is not None else 0.0
    return TeamNights(
        templates=templates,
        template=np.asarray(template).reshape(games),
        closing=closing,
        bench=bench,
        holds=budgets.random(games) < hold,
        rule=rule if prepared.closes and rule is not None and rule.close_margin >= 0 else None,
        stand_ins=prepared.stand_ins[team],
    )


def nights_of(prepared: Prepared, games: int, seed: int, block: int) -> Nights:
    """What is drawn before the tip for each game of a block: which of the run's rosters each team
    plays, every roster as often as the others, and the rotation each roster is given."""
    scenarios = scenarios_of(prepared, seed)
    random = seeds.stream(seed, block, seeds.ROSTER)
    count = len(scenarios.active)
    rosters = np.stack([random.permutation(np.arange(games) % count) for _ in (HOME, AWAY)], axis=1)
    active = np.stack([scenarios.active[rosters[:, team], team] for team in (HOME, AWAY)], axis=1)
    budgets = seeds.stream(seed, block, seeds.BUDGETS)
    teams = (
        _team_nights(prepared, seed, HOME, scenarios, rosters[:, HOME], budgets),
        _team_nights(prepared, seed, AWAY, scenarios, rosters[:, AWAY], budgets),
    )
    empties = budgets.random((games, 2, REGULATION_STEPS)) if prepared.benching is not None else None
    makes, paces = None, None
    if prepared.night_spread > 0 or prepared.pace_spread > 0 or prepared.shared_spread > 0:
        drawn = seeds.stream(seed, block, seeds.NIGHTS)
        # The game's night is drawn last, so the others are what they were without it.
        nightly, paced = drawn.standard_normal((games, 2)), drawn.standard_normal(games)
        shared = drawn.standard_normal(games)
        if prepared.night_spread > 0 or prepared.shared_spread > 0:
            makes = nightly * prepared.night_spread + shared[:, None] * prepared.shared_spread
        paces = np.exp(paced * prepared.pace_spread) if prepared.pace_spread > 0 else None
    exits = None
    if prepared.exit_rate > 0:
        drawn_exits = seeds.stream(seed, block, seeds.EXITS)
        exits = drawn_exits.exponential(1 / prepared.exit_rate, active.shape)
    # Multipliers whose average is 1, so a player's average strength and shares don't move.
    usage, boards = None, None
    if prepared.usage_spread > 0:
        spread = prepared.usage_spread
        usage = seeds.stream(seed, block, seeds.USAGE).standard_normal(active.shape) * spread - spread**2 / 2
    if prepared.boards_spread > 0:
        spread = prepared.boards_spread
        boards = (
            seeds.stream(seed, block, seeds.BOARDS).standard_normal(active.shape) * spread - spread**2 / 2
        )
    return Nights(
        active, teams, prepared.benching, prepared.trouble, empties, makes, paces, prepared.caps, exits,
        usage, boards,
    )  # fmt: skip


def draw(prepared: Prepared, games: int, seed: int, block: int, *, traced: int = 0) -> Simulations:
    """One block of stage 2's simulated games, or of stage 3's."""
    return loop.play(
        prepared.game_id,
        prepared.rates,
        prepared.roster,
        nights_of(prepared, games, seed, block),
        games,
        seeds.stream(seed, block, seeds.TIP),
        seeds.stream(seed, block, seeds.FLOOR),
        players=prepared.players,
        stage=prepared.stage,
        traced=traced,
        held_subs=prepared.held_subs,
        later=prepared.later,
        stage3=seeds.stream(seed, block, seeds.STAGE3) if prepared.stage == 3 else None,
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
