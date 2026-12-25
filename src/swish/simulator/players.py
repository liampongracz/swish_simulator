"""What stage 2's models say of tonight's players and teams, laid out as the loop reads it.

The design is in the Simulator tab, under "A run from start to finish": the preparation step
"evaluates the models on the context once", and the loop "only reads those tables". What was
chosen here is in docs/decisions/2026-12-13-stage-2-in-the-loop.md.

The simulator fits nothing and holds no rule of the possession model. Each draw of a chance is
asked of ``swish.models``: the array draws of ``swish.models.laid_out``, the fouls that aren't on
a shot of ``swish.models.other_fouls``, and what the five on offense, the two teams and the crew
add to them. ``Players`` is what those modules read of one game's context, held for the run, and
``players_of`` reads it.

**One order of players.** The models lay their numbers out by place in a list of players the
caller names. The simulator names both teams' players in one list, the home team's places and then
the visitor's, so a player's place there is his team times the roster's places plus his own.
``Players.places_of`` turns the loop's places into those.

**What is in, and what isn't.** In: each player's own rates (C1 to C10), the five on defense (D1
to D7), the fouls not on a shot (C6, D7), the team's fouls (E5) and the crew's (G5), crashing the
glass (E3), the shot profile a defense allows (E4), pace and transition (E1, E2), lineup pace (F8),
rim protection (F4, inside the defenders' rim deterrence), the five on offense: the usage
load, spacing and creation (F1 to F3), and the game state (H1, H2), which moves the makes of the
team with the ball by its margin and the time left. Ball handling (C11), rebounding size (F5)
and the game-to-game swing (C13) were dropped on 2024-25 and are not asked for. The team's night
and the game's pace (2.6b) aren't sized yet.
"""

from collections.abc import Collection
from dataclasses import dataclass, field

import numpy as np

from swish.features import Context
from swish.models import (
    crashing,
    game_state,
    laid_out,
    lineup_pace,
    lineups,
    other_fouls,
    referees,
    shot_profile,
    team_fouls,
    tempo,
)
from swish.models.game_state import GameState, GarbageTime
from swish.models.laid_out import LaidOut
from swish.models.lineup_pace import LineupPace
from swish.models.lineups import Created, Lineups
from swish.models.other_fouls import OtherFouls
from swish.models.tempo import Tempo
from swish.simulator.errors import SimulatorError
from swish.simulator.record import (
    CRASHING,
    CREATION,
    GAME_STATE,
    GARBAGE_TIME,
    LINEUP_PACE,
    REFEREES,
    SHOT_PROFILE,
    SPACING,
    USAGE_LOAD,
)
from swish.simulator.rotation import AWAY, HOME, Roster


def _nothing() -> np.ndarray:
    return np.zeros(2)


def _no_shots() -> np.ndarray:
    return np.zeros((2, 2))


def _as_long() -> np.ndarray:
    return np.ones(2)


@dataclass(frozen=True)
class Players:
    """One game's players and teams as stage 2's models have them.

    ``laid`` and the four beside it are by place in one list of both teams' players, the home
    team's and then the visitor's. An array by team is by the team with the ball: what is added to
    the log odds of a shooting foul on its try and of a foul not on a shot in its chance by the
    team defending and the crew, what the two teams add to the log odds that its miss is rebounded
    by the offense, and the chance that a possession it wins in play is in transition.
    ``more_shots`` is by the team with the ball too, two to a team: what the team defending adds to
    the log odds that an attempt is a three and that a two is at the rim (E4). ``state`` is the
    game state (H1, H2), which the loop asks what the margin adds to the log odds of a make, and
    ``garbage`` garbage time's adjustment to the makes and the lengths once both benches are
    emptied. A part that is None moves nothing.

    ``more_makes`` and ``longer`` are the reconciliation's (S5, ``swish.simulator.reconcile``), by
    the team with the ball: what is added to the log odds of each of its attempts going in, and
    what the length of each of its chances is multiplied by. They are 0 and 1 until a run
    reconciles.
    """

    team_ids: tuple[int, int]
    places: int
    laid: LaidOut
    other: OtherFouls | None = None
    lineups: Lineups | None = None
    created: Created | None = None
    paced: LineupPace | None = None
    tempo: Tempo | None = None
    more_shooting_fouls: np.ndarray = field(default_factory=_nothing)
    more_other_fouls: np.ndarray = field(default_factory=_nothing)
    more_offensive: np.ndarray = field(default_factory=_nothing)
    runs: np.ndarray = field(default_factory=_nothing)
    more_shots: np.ndarray = field(default_factory=_no_shots)
    state: GameState | None = None
    garbage: GarbageTime | None = None
    more_makes: np.ndarray = field(default_factory=_nothing)
    longer: np.ndarray = field(default_factory=_as_long)

    def __post_init__(self) -> None:
        if len(self.laid.player_ids) != 2 * self.places:
            raise SimulatorError(
                f"The players are laid out in {len(self.laid.player_ids)} places, and two teams of "
                f"{self.places} places need {2 * self.places}."
            )

    def places_of(self, team: np.ndarray, places: np.ndarray) -> np.ndarray:
        """The loop's places as places in the models' one list: ``team`` has a team for each row
        and ``places`` any number of its places beside it."""
        team = np.asarray(team)
        shaped = team.reshape(team.shape + (1,) * (np.ndim(places) - team.ndim))
        found: np.ndarray = shaped * self.places + places
        return found


def ids_of(roster: Roster) -> tuple[int, ...]:
    """Both teams' players in the one order the models are asked in. A place nobody has holds 0,
    whom no context knows: he is laid out at the league's rates and never plays."""
    return tuple(int(player_id) for player_id in roster.player_ids.ravel())


def _five_on_offense(context: Context, ids: tuple[int, ...], off: Collection[str]) -> Lineups | None:
    """The usage load (F1) and the spacing (F2) of the five on offense, without the one switched
    off, and None with both."""
    if USAGE_LOAD in off and SPACING in off:
        return None
    given = lineups.lineups_of(context, ids)
    if USAGE_LOAD in off:
        return lineups.spacing_alone(given)
    return lineups.load_alone(given) if SPACING in off else given


def players_of(context: Context, roster: Roster, off: Collection[str] = ()) -> Players:
    """Read a game's context for the loop. ``off`` names what is switched off, of
    ``record.SWITCHES``, and what isn't about the players is passed over. Without the game state
    the margin moves no make, without garbage time it moves nothing, without the shot profile the
    defense moves no attempt's zone beyond its five on the floor (E4), and without one of
    ``record.FEATURE_SWITCHES`` that feature moves nothing.

    Raises SimulatorError where the context has no rate for the offense or no share to draw the
    credits from, as one built for stage 1 hasn't.
    """
    ids = ids_of(roster)
    laid = laid_out.lay_out(context, ids)
    if laid is None:
        raise SimulatorError(
            f"The context of game {context.game.game_id} has no rates of a chance (C1 to C10), so stage 2 "
            "has nothing to draw one from. It needs a context built for stage 2."
        )
    teams = roster.team_ids
    fouls, crew, crash, pace = (
        team_fouls.team_fouls(context),
        referees.crew(context) if REFEREES not in off else None,
        crashing.crashing(context) if CRASHING not in off else None,
        tempo.tempo(context),
    )
    allowed = shot_profile.shot_profile(context) if SHOT_PROFILE not in off else None
    shooting, others, offensive, runs = _nothing(), _nothing(), _nothing(), _nothing()
    shots = _no_shots()
    for side in (HOME, AWAY):
        offense, defense = teams[side], teams[1 - side]
        if fouls is not None:
            shooting[side] += team_fouls.more_shooting_fouls(fouls, defense)
            others[side] += team_fouls.more_other_fouls(fouls, defense)
        if crew is not None:
            shooting[side] += referees.more_shooting_fouls(crew)
            others[side] += referees.more_other_fouls(crew)
        if crash is not None:
            offensive[side] = crashing.more_offensive(crash, offense, defense)
        if pace is not None:
            runs[side] = tempo.runs(pace, offense, defense)
        if allowed is not None:
            shots[side] = (
                shot_profile.more_threes(allowed, defense),
                shot_profile.more_at_rim(allowed, defense),
            )
    return Players(
        team_ids=teams,
        places=roster.places,
        laid=laid,
        other=other_fouls.other_fouls_of(context, ids),
        lineups=_five_on_offense(context, ids, off),
        created=lineups.created_of(context, ids) if CREATION not in off else None,
        paced=lineup_pace.lineup_pace_of(context, ids) if LINEUP_PACE not in off else None,
        tempo=pace,
        more_shooting_fouls=shooting,
        more_other_fouls=others,
        more_offensive=offensive,
        runs=runs,
        more_shots=shots,
        state=game_state.game_state(context) if GAME_STATE not in off else None,
        garbage=game_state.garbage_time(context) if GARBAGE_TIME not in off else None,
    )
