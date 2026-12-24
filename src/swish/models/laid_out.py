"""The draws of a chance for many chances at once: what the simulator's loop reads.

``swish.models.draws``, ``swish.models.shares`` and ``swish.models.against`` each give one chance
of one draw, from players named by id, which is what the backtests score. The simulator advances
every game of a block together, two million chances to a run, and can't ask for them one at a
time. This module says the same rules once more for arrays.

``lay_out`` reads a context once and lays every number the draws read out by place: a row for
each player, in the order the caller names them, so a place is a row of each array. Each draw
then takes arrays of places, one row for each chance, and gives an array of chances with a row
for each. A draw here gives exactly what its namesake gives for the same players, and the tests
hold each to it, so a rule is changed in both or in neither. ``of`` lays out what the three
modules read of a context, for a caller who holds them.

**Places.** ``shooter`` is an array of n places, ``five`` and ``defenders`` are n by 5, and
``teammates`` n by 4. A zone is its place in ``ZONES``. What comes back has a column for each
option of the draw, in the order each function says, and its rows add up to 1 where the options
are the whole of the draw.

A context with no rate for a defender, as one built without D4 and D7, lays out five average
defenders: every chance is then the player's own. One with no rate for the offense or no share
gives nothing to lay out.

**The five on offense.** ``turnover``, ``zones``, ``tries`` and ``makes`` take as their last
argument what the shooter's teammates add to his log odds: what ``swish.models.lineups.shifts``
gives for the same chances, n by 5 in the order of ``swish.features.lineups.OUTCOMES``. Without
it a draw is its namesake's. With it the defenders move the player's own chance first and the
teammates what comes of that, and a chance in transition keeps its zones.

**Who is guarding him.** The five on defense count alike: a sum over the five is what the slopes were
fitted on. ``Guarding``, where it is given, says how many times each of them counts on each chance
instead, for each thing they do, as ``swish.models.matchups.guarding`` works it out from who guards
whom (D8). A row of it adds up to 5, so the five between them keep the size of their effect and the
one on the shooter has more of it. What it leaves at None is stage 2's.
"""

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from swish.features import Context
from swish.features.lineups import OTHER_MAKE, OUTCOMES, RIM_MAKE, THREE, TURNOVER
from swish.features.lineups import RIM as RIM_OF_TWOS
from swish.features.offense import RIM, ZONES
from swish.models import against, draws, shares
from swish.models.against import Defense
from swish.models.draws import Offense, value_of
from swish.models.errors import ModelError
from swish.models.shares import Shares

__all__ = [
    "Guarding",
    "LaidOut",
    "assist",
    "block",
    "fouled",
    "fouler",
    "lay_out",
    "makes",
    "moved_zones",
    "of",
    "rebound",
    "stealer",
    "tries",
    "turnover",
    "who_ends",
    "zones",
]

_RIM = ZONES.index(RIM)
_THREES = np.array([value_of(zone) == 3 for zone in ZONES])
_OTHER_TWOS = ~_THREES & (np.arange(len(ZONES)) != _RIM)
# No miss is taken to be blocked more often than this, as ``swish.models.shares`` has it.
_MOST_BLOCKS = 0.95


@dataclass(frozen=True)
class LaidOut:
    """Every number the draws read, for some players, by place. Each array has a row for each of
    ``player_ids``, in their order.

    Of the player with the ball: ``strength`` is his usage strength, ``turnovers`` the chance that
    a chance he ends is a turnover with a steal and without one, ``mix`` his field goal attempts by
    zone in the half court and then in transition, ``fouled`` the chance that his try from each
    zone draws a shooting foul, ``through`` the chance that a fouled try from each zone goes in,
    ``accuracy`` the chance that an attempt from each zone that draws no foul does, and
    ``free_throws`` the chance that each of his free throws does. ``team_share`` is the share of
    ended chances charged to a team.

    Of who is credited beside the shooter: ``assisted`` is the share of his makes from each zone
    that are assisted, ``assists`` his assist rate, ``offensive`` and ``defensive`` his rebounding
    shares, and ``blocks`` his blocks for each miss from each zone of ``ZONES``. ``team_offensive``
    and ``team_defensive`` are the shares of rebounds credited to each side as a team.

    Of a defender: ``steals`` and ``fouls_committed`` are his rates, with the league's for one
    defender beside them, and ``rim_deterrence``, ``rim_accuracy`` and ``three_deterrence`` his
    effects in log odds. The five weights say how much of a five's rates and effects moves each
    draw, and ``rim_rest`` and ``rim_make_rest`` how much each rim protector after the strongest
    counts (F4).
    """

    player_ids: tuple[int, ...]
    strength: np.ndarray
    turnovers: np.ndarray
    mix: np.ndarray
    fouled: np.ndarray
    through: np.ndarray
    accuracy: np.ndarray
    free_throws: np.ndarray
    team_share: float
    assisted: np.ndarray
    assists: np.ndarray
    offensive: np.ndarray
    defensive: np.ndarray
    blocks: np.ndarray
    team_offensive: float
    team_defensive: float
    steals: np.ndarray
    fouls_committed: np.ndarray
    rim_deterrence: np.ndarray
    rim_accuracy: np.ndarray
    three_deterrence: np.ndarray
    league_steals: float
    league_fouls: float
    steal_weight: float
    foul_weight: float
    rim_weight: float
    rim_make_weight: float
    three_weight: float
    rim_rest: float = 1.0
    rim_make_rest: float = 1.0


@dataclass(frozen=True)
class Guarding:
    """How many times each of the five defenders counts on each chance, n by 5 in the order of
    ``defenders``, each row adding up to 5: for their steals (D4), the chance of one and whose it is;
    for their shooting fouls (D7), the chance of one, and apart from it who of the five is charged
    (``fouler``); and for what they do to a three (D5), to a two at the rim (D1) and to a make there
    (D2). Where one is None each defender counts once."""

    steals: np.ndarray | None = None
    fouls: np.ndarray | None = None
    fouler: np.ndarray | None = None
    threes: np.ndarray | None = None
    rim: np.ndarray | None = None
    rim_makes: np.ndarray | None = None


_ALIKE = Guarding()


def _of_the_five(numbers: np.ndarray, defenders: np.ndarray, times: np.ndarray | None) -> np.ndarray:
    """A number of each of the five defenders, n by 5, counted as many times as each counts."""
    each: np.ndarray = numbers[defenders]
    return each if times is None else each * times


def protection(effects: np.ndarray, rest: float) -> np.ndarray:
    """What each row of a five's effects at the rim comes to, as ``against.protection`` has it: the
    strongest protector in full, each other one below 0 times ``rest``, and each above 0 in full."""
    kept_out = np.minimum(effects, 0.0)
    strongest = kept_out.min(axis=1)
    let_in: np.ndarray = (
        np.maximum(effects, 0.0).sum(axis=1) + strongest + rest * (kept_out.sum(axis=1) - strongest)
    )
    return let_in


def lay_out(context: Context, player_ids: Sequence[int]) -> LaidOut | None:
    """Every number the draws read for these players, by place, from a game's context. A player
    the context says nothing of has the league's numbers, as he has in each draw. None where the
    context has no rate for the offense or no share to draw the credits from."""
    rates, given = draws.offense(context), shares.shares(context)
    if rates is None or given is None:
        return None
    return of(rates, given, against.defense(context), player_ids)


def of(rates: Offense, given: Shares, defended: Defense | None, player_ids: Sequence[int]) -> LaidOut:
    """The same from what the three modules read of a context, for a caller who holds them: one
    who wants every player at the league's, say, from each module's ``of_the_league``. With no
    defense every chance is the player's own."""
    mine = [rates.of(player_id) for player_id in player_ids]
    credit = [given.of(player_id) for player_id in player_ids]
    block_at = [shares.BLOCK_ZONES.index(shares.BLOCK_ZONE_OF[zone]) for zone in ZONES]
    # With no defender's rate every defender is the same, and no draw is moved.
    average = against.Defender(1.0, 1.0)
    defenders = [defended.of(player_id) if defended is not None else average for player_id in player_ids]
    league = defended.league if defended is not None else average

    def rows(numbers: Sequence[Sequence[float]], width: int) -> np.ndarray:
        return np.array(numbers, dtype=float).reshape(len(player_ids), width)

    return LaidOut(
        tuple(player_ids),
        np.array([one.strength for one in mine], dtype=float),
        rows([(one.live, one.dead) for one in mine], 2),
        np.array([(one.mix, one.mix_in_transition) for one in mine], dtype=float).reshape(
            len(player_ids), 2, len(ZONES)
        ),
        rows([draws.foul_by_zone(one, rates.rim_ratio) for one in mine], len(ZONES)),
        rows(
            [[one.and_ones[draws.VALUES.index(value_of(zone))] for zone in ZONES] for one in mine], len(ZONES)
        ),
        rows([one.accuracy for one in mine], len(ZONES)),
        np.array([one.free_throws for one in mine], dtype=float),
        rates.team_share,
        rows([one.assisted for one in credit], len(ZONES)),
        np.array([one.assists for one in credit], dtype=float),
        np.array([one.offensive for one in credit], dtype=float),
        np.array([one.defensive for one in credit], dtype=float),
        rows([[one.blocks[at] for at in block_at] for one in credit], len(ZONES)),
        given.team_offensive,
        given.team_defensive,
        np.array([one.steals for one in defenders], dtype=float),
        np.array([one.fouls for one in defenders], dtype=float),
        np.array([one.rim_deterrence for one in defenders], dtype=float),
        np.array([one.rim_accuracy for one in defenders], dtype=float),
        np.array([one.three_deterrence for one in defenders], dtype=float),
        league.steals,
        league.fouls,
        *(
            (
                defended.steal_weight,
                defended.foul_weight,
                defended.rim_weight,
                defended.rim_make_weight,
                defended.three_weight,
                defended.rim_rest,
                defended.rim_make_rest,
            )
            if defended is not None
            else (0.0,) * 5 + (1.0,) * 2
        ),
    )


def shifted(chance: np.ndarray, shift: np.ndarray) -> np.ndarray:
    """Each chance with a number added to its log odds. Nothing and certain stay as they are."""
    times = np.exp(shift)
    inside = (chance > 0) & (chance < 1)
    held = np.where(inside, chance, 0.5)
    moved: np.ndarray = np.where(inside, held * times / (1 - held + held * times), chance)
    return moved


def _log_ratio(
    rates: np.ndarray, defenders: np.ndarray, league: float, times: np.ndarray | None = None
) -> tuple[np.ndarray, np.ndarray]:
    """How often each five does something as a multiple of what five average defenders do, as a
    log, and whether it does it at all: a five that never does moves nothing."""
    ratio = _of_the_five(rates, defenders, times).sum(axis=1) / (defenders.shape[1] * league)
    some = ratio > 0
    return np.log(np.where(some, ratio, 1.0)), some


def _among(rates: np.ndarray) -> np.ndarray:
    """Each row's rates as shares of the row, and even shares where the row has none."""
    total = rates.sum(axis=1, keepdims=True)
    width = rates.shape[1]
    shared: np.ndarray = np.where(total > 0, rates / np.where(total > 0, total, 1.0), 1.0 / width)
    return shared


def who_ends(
    laid: LaidOut,
    five: np.ndarray,
    leans: np.ndarray | None = None,
    team_share: np.ndarray | None = None,
) -> np.ndarray:
    """The chance that each of the five on offense ends the chance, and in the last column that it
    is a turnover charged to the team: n by 6. ``team_share`` is that chance for each row, as
    ``swish.models.flow.team_share`` gives it, and without it every row has the league's.

    ``leans`` is what is added to the log of each player's strength, n by 5 in the order of
    ``five``, as ``swish.models.handling.leans`` gives it. Without it the strengths stand alone.
    """
    strengths = laid.strength[five]
    if leans is not None:
        strengths = strengths * np.exp(leans)
    if team_share is not None:
        players = (1 - team_share)[:, None] * strengths / strengths.sum(axis=1, keepdims=True)
        return np.column_stack([players, team_share])
    players = (1 - laid.team_share) * strengths / strengths.sum(axis=1, keepdims=True)
    return np.column_stack([players, np.full(len(five), laid.team_share)])


def _beside(beside: np.ndarray | None, outcome: str, chances: int) -> np.ndarray:
    """What the five on offense add to one outcome's log odds on each chance, and 0 with no
    five given."""
    if beside is None:
        return np.zeros(chances)
    if beside.shape != (chances, len(OUTCOMES)):
        raise ModelError(
            f"A draw was handed shifts of shape {beside.shape} for {chances} chances. It takes a row for "
            f"each chance and a column for each of {', '.join(OUTCOMES)}."
        )
    column: np.ndarray = beside[:, OUTCOMES.index(outcome)]
    return column


def turnover(
    laid: LaidOut,
    shooter: np.ndarray,
    defenders: np.ndarray,
    beside: np.ndarray | None = None,
    guarding: Guarding = _ALIKE,
) -> np.ndarray:
    """The chance that a chance each player ends is a turnover with a steal, and without one,
    against these defenders: n by 2. With the five on offense given, the chance of a turnover of
    either kind is moved, and the two keep their shares of it."""
    live, dead = laid.turnovers[shooter, 0], laid.turnovers[shooter, 1]
    log_ratio, some = _log_ratio(laid.steals, defenders, laid.league_steals, guarding.steals)
    stolen = np.where(some, shifted(live, laid.steal_weight * log_ratio), live)
    rest = np.where(live < 1, dead * (1 - stolen) / np.where(live < 1, 1 - live, 1.0), 0.0)
    if beside is not None:
        either = stolen + rest
        times = shifted(either, _beside(beside, TURNOVER, len(either))) / np.where(either > 0, either, 1.0)
        stolen, rest = stolen * times, rest * times
    return np.column_stack([stolen, rest])


def stealer(laid: LaidOut, defenders: np.ndarray, guarding: Guarding = _ALIKE) -> np.ndarray:
    """The chance that each of the five defenders is the one who stole the ball, on a turnover
    with a steal: n by 5."""
    return _among(_of_the_five(laid.steals, defenders, guarding.steals))


def fouler(laid: LaidOut, defenders: np.ndarray, guarding: Guarding = _ALIKE) -> np.ndarray:
    """The chance that each of the five defenders is the one charged with a shooting foul: n by
    5."""
    return _among(_of_the_five(laid.fouls_committed, defenders, guarding.fouler))


def _team_shots(more_shots: np.ndarray | tuple[float, float] | None, chances: int) -> np.ndarray:
    """What the defending team adds to the threes and to the twos at the rim, n by 2: nothing
    where it isn't given."""
    if more_shots is None:
        return np.zeros((chances, 2))
    held = np.asarray(more_shots, dtype=float)
    if held.shape not in ((2,), (chances, 2)):
        raise ModelError(
            f"A zone draw was handed a shot profile of shape {held.shape} for {chances} attempts. It takes "
            "one pair, the threes and the twos at the rim, or a pair for each attempt."
        )
    return np.broadcast_to(held, (chances, 2))


def zones(
    laid: LaidOut,
    shooter: np.ndarray,
    defenders: np.ndarray,
    in_transition: np.ndarray,
    beside: np.ndarray | None = None,
    more_shots: np.ndarray | tuple[float, float] | None = None,
    guarding: Guarding = _ALIKE,
) -> np.ndarray:
    """The chance that each player's field goal attempt comes from each zone, against these
    defenders: n by 5, in the order of ``ZONES``. With the five on offense given, an attempt in
    the half court is moved by them too.

    ``more_shots`` is what the defending team adds beyond its defenders to the log odds that an
    attempt is a three and that a two is at the rim, as ``swish.models.shot_profile`` gives them:
    one pair, or a pair for each attempt, n by 2. It moves every attempt, in transition too.
    Without it the players stand alone.
    """
    slow = ~np.asarray(in_transition).astype(bool)
    team = _team_shots(more_shots, len(slow))
    more_threes = slow * _beside(beside, THREE, len(slow)) + team[:, 0]
    more_at_rim = slow * _beside(beside, RIM_OF_TWOS, len(slow)) + team[:, 1]
    return moved_zones(
        laid.mix[shooter, np.asarray(in_transition).astype(int)],
        laid.three_weight * _of_the_five(laid.three_deterrence, defenders, guarding.threes).sum(axis=1)
        + more_threes,
        laid.rim_weight
        * protection(_of_the_five(laid.rim_deterrence, defenders, guarding.rim), laid.rim_rest)
        + more_at_rim,
    )


def moved_zones(alone: np.ndarray, more_threes: np.ndarray, more_at_rim: np.ndarray) -> np.ndarray:
    """Mixes of zones, n by 5, with a number added to the log odds that each one's attempt is a three
    and another to those that a two is at the rim. The threes keep their shares of each other, and so
    do the twos away from the rim."""
    whole = alone.sum(axis=1, keepdims=True)
    mix = alone / np.where(whole > 0, whole, 1.0)
    threes = mix[:, _THREES].sum(axis=1)
    at_rim = mix[:, _RIM]
    twos = 1 - threes
    others = twos - at_rim
    from_three = shifted(threes, more_threes)
    rim_of_twos = np.where(twos > 0, shifted(at_rim / np.where(twos > 0, twos, 1.0), more_at_rim), 0.0)
    moved = np.empty_like(mix)
    moved[:, _THREES] = np.where(
        (threes > 0)[:, None],
        mix[:, _THREES] * (from_three / np.where(threes > 0, threes, 1.0))[:, None],
        0.0,
    )
    moved[:, _RIM] = (1 - from_three) * rim_of_twos
    moved[:, _OTHER_TWOS] = np.where(
        (others > 0)[:, None],
        mix[:, _OTHER_TWOS]
        * ((1 - from_three) * (1 - rim_of_twos) / np.where(others > 0, others, 1.0))[:, None],
        0.0,
    )
    unmoved: np.ndarray = np.where(whole > 0, moved, alone)
    return unmoved


def fouled(
    laid: LaidOut,
    shooter: np.ndarray,
    defenders: np.ndarray,
    more_fouls: np.ndarray | float | None = None,
    guarding: Guarding = _ALIKE,
) -> np.ndarray:
    """The chance that each player's try from each zone draws a shooting foul, against these
    defenders: n by 5.

    ``more_fouls`` is what the defending team adds to the log odds of one beyond its defenders'
    rates, one number or one for each try, as ``swish.models.team_fouls.more_shooting_fouls``
    gives it. Without it the players' rates stand alone.
    """
    alone = laid.fouled[shooter]
    log_ratio, some = _log_ratio(laid.fouls_committed, defenders, laid.league_fouls, guarding.fouls)
    moved: np.ndarray = np.where(
        some[:, None], shifted(alone, (laid.foul_weight * log_ratio)[:, None]), alone
    )
    if more_fouls is None:
        return moved
    more = np.broadcast_to(np.asarray(more_fouls, dtype=float), (len(moved),))
    with_the_team: np.ndarray = shifted(moved, more[:, None])
    return with_the_team


def tries(
    laid: LaidOut,
    shooter: np.ndarray,
    defenders: np.ndarray,
    in_transition: np.ndarray,
    beside: np.ndarray | None = None,
    more_fouls: np.ndarray | float | None = None,
    more_shots: np.ndarray | tuple[float, float] | None = None,
    guarding: Guarding = _ALIKE,
) -> np.ndarray:
    """The chance that each player's try comes from each zone, against these defenders: his
    attempts against them with the fouled misses put back. n by 5. The five on offense, where
    given, are in as they are in ``zones``, the defending team's fouls beyond its defenders as
    they are in ``fouled``, and its shot profile as it is in ``zones``."""
    mix = zones(laid, shooter, defenders, in_transition, beside, more_shots, guarding)
    back = mix / (1 - fouled(laid, shooter, defenders, more_fouls, guarding) * (1 - laid.through[shooter]))
    total = back.sum(axis=1, keepdims=True)
    whole: np.ndarray = np.where(total > 0, back / np.where(total > 0, total, 1.0), mix)
    return whole


def makes(
    laid: LaidOut,
    shooter: np.ndarray,
    defenders: np.ndarray,
    beside: np.ndarray | None = None,
    guarding: Guarding = _ALIKE,
) -> np.ndarray:
    """The chance that each player's attempt from each zone goes in, where it draws no foul,
    against these defenders: n by 5. The defenders move only the rim's. The five on offense,
    where given, move the rim's by one number and every other zone's by another."""
    chances = len(np.asarray(shooter))
    elsewhere = _beside(beside, OTHER_MAKE, chances)
    made: np.ndarray = (
        shifted(laid.accuracy[shooter], elsewhere[:, None])
        if beside is not None
        else (laid.accuracy[shooter].copy())
    )
    made[:, _RIM] = shifted(
        laid.accuracy[shooter, _RIM],
        laid.rim_make_weight
        * protection(_of_the_five(laid.rim_accuracy, defenders, guarding.rim_makes), laid.rim_make_rest)
        + _beside(beside, RIM_MAKE, chances),
    )
    return made


def assist(
    laid: LaidOut,
    shooter: np.ndarray,
    teammates: np.ndarray,
    zone: np.ndarray,
    more_assisted: np.ndarray | None = None,
) -> np.ndarray:
    """The chance that each of the shooter's four teammates assisted his make from a zone, and in
    the last column that nobody did: n by 5.

    ``more_assisted`` is what the passing around the shooter adds to the log odds that the make
    is assisted, one for each make, as ``swish.models.lineups.assisted_shift`` gives it. Without
    it his own share stands alone. Which teammate it was is by their assist rates either way.
    """
    assisted = laid.assisted[shooter, zone]
    if more_assisted is not None:
        assisted = shifted(assisted, np.asarray(more_assisted, dtype=float))
    return np.column_stack([assisted[:, None] * _among(laid.assists[teammates]), 1 - assisted])


def block(laid: LaidOut, defenders: np.ndarray, zone: np.ndarray) -> np.ndarray:
    """The chance that each of the five defenders blocked a miss from a zone, and in the last
    column that nobody did: n by 6."""
    rates = laid.blocks[defenders, np.asarray(zone)[:, None]]
    total = rates.sum(axis=1, keepdims=True)
    scale = np.where(total > _MOST_BLOCKS, _MOST_BLOCKS / np.where(total > 0, total, 1.0), 1.0)
    return np.column_stack([scale * rates, 1 - scale * total])


def rebound(
    laid: LaidOut,
    offense: np.ndarray,
    defense: np.ndarray,
    more_offensive: np.ndarray | float | None = None,
    leans: np.ndarray | None = None,
) -> np.ndarray:
    """The chance that each of the ten on the floor gets a rebounded miss, or a team: n by 12, the
    five on offense, the five on defense, the offense as a team and then the defense as a team.

    ``more_offensive`` is what the two teams add to the log odds that the miss goes to the offense,
    one number or one for each miss, as ``swish.models.crashing.more_offensive`` gives it. The
    chances of the offense's six are scaled together to it and the defense's six to the rest.
    Without it the players' shares stand alone.

    ``leans`` is what is added to the log of each of the ten players' shares, n by 10, the five on
    offense and then the five on defense, as a player's rebounding on the night moves it.
    """
    players = np.column_stack([laid.offensive[offense], laid.defensive[defense]])
    if leans is not None:
        players = players * np.exp(leans)
    strengths = np.column_stack(
        [
            players,
            np.full(len(offense), laid.team_offensive),
            np.full(len(offense), laid.team_defensive),
        ]
    )
    shared: np.ndarray = strengths / strengths.sum(axis=1, keepdims=True)
    if more_offensive is None:
        return shared
    theirs = np.zeros(shared.shape[1], dtype=bool)
    theirs[: offense.shape[1]] = True
    theirs[-2] = True
    alone = shared[:, theirs].sum(axis=1)
    inside = (alone > 0) & (alone < 1)
    held = np.where(inside, alone, 0.5)
    moved = np.where(inside, 1.0 / (1.0 + (1.0 - held) / held * np.exp(-np.asarray(more_offensive))), alone)
    up = np.where(inside, moved / held, 1.0)
    down = np.where(inside, (1.0 - moved) / (1.0 - held), 1.0)
    scaled: np.ndarray = shared * np.where(theirs[None, :], up[:, None], down[:, None])
    return scaled
