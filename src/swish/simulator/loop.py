"""The loop: one block of simulated games, played chance by chance on the half-minute grid.

The design is in the Simulator tab, under "One simulated game", "The state it carries" and "Speed",
and the draws are the Possession model tab's. What was chosen here is in
docs/decisions/2026-12-11-the-loop-at-league-rates.md and
docs/decisions/2026-12-13-stage-2-in-the-loop.md.

Every simulated game of a block is at the same step at the same moment, so each operation below
advances all of them. A period goes like this:

1. **The ball.** The first quarter starts with the team that won the tip, the second and third
   with the other, the fourth with the first again, and each overtime with a tip of its own.
2. **A step.** The rotation sets the ten players for the half minute, and each of the ten is given
   the half minute. Then every game draws chances one after another until its next chance ends
   past the step. A chance is credited to the players on the floor when it ends, so one still
   running when a step ends finishes in the next.
3. **A chance.** Its length is drawn when it starts. When it ends, the draws say what happened, the
   box score and the score are added to, and the ball changes hands or stays after an offensive
   rebound.
4. **The horn.** The chance still running when the period ends counts for nothing, as in the
   play-by-play, where the chance the horn ends has no shot in it. Games tied after the fourth
   quarter play an overtime, and only those keep running.

**The rotation** is a ``Plan``, the same in every game, or the ``Nights`` drawn for the block (step
S3). With nights, each team's five at a step of regulation is its template's, and then, each
rule over the one before it:

- *A close finish.* From the first step of the last five minutes at which the team is within the
  closing margin (``swish.models.closing.closes``), a team that holds its closing five in this game
  plays them, to the end of regulation.
- *A bench emptied.* A team far ahead or behind in the second half takes its regulars off with the
  chance ``swish.models.benching`` gives for the margin and the step, and plays its bench five
  until the margin closes.
- *Foul trouble.* A player charged with a foul sits with the chance ``swish.models.foul_trouble``
  gives for which of his fouls it is and the step, from the next step until the step it says he
  may be back. Nobody is sat for a foul while his team's bench is emptied. One who stays on in
  foul trouble is charged with the five's fouls less often, by its ``caution`` for the fouls he
  holds, and his teammates more.
- *Fouled out.* A player with six fouls is done.
- *A minutes cap.* A player with a cap entered by hand (B12) is done once he has played it.
- *An early exit.* A player leaves the game for good once he has been on the floor as long as the
  exit drawn for him before the tip (B14), which for most is longer than the game.

A player who sits or is done has his place taken by the first of his stand-ins who is in uniform,
off the floor and free to play. In overtime each team plays its closing five, and a player sat for
foul trouble late in the fourth quarter is back.

**Held substitutions** (step S6). At stage 2 the five change on the half minute, whatever the ball is
doing. At stage 3 the rules above say, at each half minute, the five a team wants, and where that
isn't the five it has the change waits for the ball to be dead: a foul, a violation or another
turnover nobody stole, a ball lost with nothing charged, a miss that goes out of bounds or to a team,
or a technical foul. The ball is live after a made shot, a steal and a player's rebound. Three things
don't wait: the five that starts a period, a player who would pass his minutes cap, for whom the coach
calls time, and a player who fouls out or is sat for a foul, as the foul is itself a whistle. And
three waits end on the half minute, which stands in for a timeout: a change that has waited
``LONGEST_WAIT`` seconds, one for the last half minute of a period, and one that was to send on
somebody the rotation already wants off again. His short spell would never be played otherwise, and
is played for the next half minute, unless the period is in its last half minute or a close finish or
an emptied bench calls for a five of its own. Everyone's seconds are then counted to the second he
comes on and goes off, and each team's still add up to five players for every second played.

**A chance** is drawn from one of two sets of numbers:

- *The league's rates* (``swish.simulator.rates``), the same for every player: step S2's, which the
  replays of a season are played at.
- *The players' own* (``swish.simulator.players``, step S4): each draw is asked of
  ``swish.models``, for the five on offense and the five on defense. In the order they are drawn:
  the offense's own foul; a foul by the defense that isn't on a shot, who is charged and who drew
  it, and whether it ends the chance at the line; who ends the chance; a turnover, and whether it
  was stolen or his offensive foul; the zone of his try, in transition or not; a shooting foul;
  the make; the assist or the block; the free throws; and the rebound. What no model has is the
  league's: the lengths, the periods that end with a chance unfinished, a ball lost with nothing
  charged, a miss that goes dead, the rebound of a missed free throw and the technical fouls.

**Fouls.** A foul is charged to one of those who can still be charged one. A player's sixth is his
last: from the next step a teammate has his place. A team with nobody left to send on keeps him out
there, as the rule has it, and the game is marked short-handed. A replay is the exception. Its
rotation is the one a real game had, and a sixth foul would take a player off the floor whom that
game kept on it, so in a replay a player with five fouls is charged no more and the foul goes to a
teammate.

**Who guards whom** (step S6). At stage 2 the five on defense count alike in every draw. At stage 3 a
shooting foul is charged more often to the one likelier to be guarding the shooter (D8), of the five on
the floor, so a substitution changes it. How many fouls there are, and everything else the five do, is
still theirs together.

**The game state.** At stage 2 the score moves the rotation and, through the game state (H1, H2),
the makes of the team with the ball: by its margin as the chance ends and the half minute it is
in, as ``swish.models.game_state`` gives it, on every attempt, fouled or not.

**Garbage time.** Once both teams have emptied their benches, the league's adjustment for those
stretches (H1's garbage time) is added to the log odds of every attempt going in, beside the game
state's, and multiplies the length of every chance, until either team's regulars come back.

**The reconciliation.** A reconciled run (S5, ``swish.simulator.reconcile``) adds one number for
each team to the log odds of its every attempt going in, beside the game state's, and multiplies
the length of each of its chances by another, the same in every game of the run.

**The team's night, the game's pace and the game's night** (step 2.6b) are drawn before the tip,
once for each simulated game: what each team's night adds to the log odds of its every attempt
going in, what the game's pace multiplies the length of every chance by, for both teams, and what
the game's night adds to the log odds of every attempt of both teams alike.

**What is left for later steps.** Nothing else depends on the clock within a period or on the
score: the rest is stage 3, whose draws will come from a stream of their own. A minutes cap
entered by hand (B12) is in the budgets the templates are fitted to and is enforced step by step:
a player who has played it is done for the night.
"""

from dataclasses import dataclass, field, replace

import numpy as np

from swish.features.lineups import OUTCOMES, TURNOVER
from swish.models import (
    benching,
    closing,
    flow,
    foul_trouble,
    game_state,
    laid_out,
    late_game,
    lineup_pace,
    lineups,
    matchups,
    other_fouls,
    penalty,
    tempo,
)
from swish.models.late_game import LateGame
from swish.models.other_fouls import PENALTY_FREE_THROWS
from swish.simulator import output
from swish.simulator.errors import SimulatorError
from swish.simulator.output import COUNT, LOOP_STATS, TEAM_STATS, Simulations
from swish.simulator.players import Players
from swish.simulator.rates import (
    DEAD_KEPT,
    DEAD_LOST,
    DEFENSIVE,
    FREE_THROW_CASE,
    OFFENSIVE,
    TEAM_DEFENSIVE,
    TEAM_OFFENSIVE,
    TENTHS,
    ZONES,
    Rates,
)
from swish.simulator.rotation import (
    AWAY,
    FOULS_OUT,
    HOME,
    ON_THE_FLOOR,
    OVERTIME_STEPS,
    QUARTER_STEPS,
    QUARTERS,
    REGULATION_STEPS,
    STEP_SECONDS,
    Nights,
    Plan,
    Roster,
    fits,
)
from swish.simulator.stage3 import IN_FLOW, WON_IN_PLAY, Flowing, Stage3, halves_of

_SEC, _PTS, _FGM, _FGA, _FG3M, _FG3A, _FTM, _FTA, _OREB, _DREB, _AST, _STL, _BLK, _TOV, _PF = range(
    len(LOOP_STATS)
)
_TEAM_OREB, _TEAM_DREB, _TEAM_TOV, _IN_PLAY = range(len(TEAM_STATS))

# The random numbers one chance uses, by their place among those drawn for it. At the league's
# rates:
(
    _U_TEAM, _U_WHO, _U_TURNOVER, _U_LIVE, _U_OWN_FOUL, _U_STEALER, _U_TRIP, _U_TRIP_SHOTS, _U_KEEPS,
    _U_ZONE, _U_FOULED, _U_MAKE, _U_HELPED, _U_HELPER, _U_FIRST_SHOT, _, _, _U_REBOUND, _U_REBOUNDER,
    _U_FOULER, _U_OTHER_FOUL, _U_OTHER_FOULER, _U_TECHNICAL, _U_TECHNICAL_SHOOTER, _U_TECHNICAL_MADE,
) = range(25)  # fmt: skip
# And from the players' own, which has other draws and the same three for a technical foul:
(
    _P_NOBODY, _P_OWN_FOULER, _P_OTHER_FOUL, _P_CHARGED, _P_DRAWER, _P_TRIP, _P_KEEPS, _P_WHO,
    _P_TURNOVER, _P_OFFENSIVE_FOUL, _P_STEALER, _P_ZONE, _P_FOULED, _P_MAKE, _P_HELPER, _P_FIRST_SHOT,
    _, _, _P_REBOUND, _P_REBOUNDER, _P_FOULER, _P_RUNS,
) = range(22)  # fmt: skip
_DRAWS = 25
# With a rotation drawn for each game, three more say whether a player sits for a foul: one on a
# shot or one that sent a player to the line, another by the defense, and the offense's own.
_U_SITS = _DRAWS
_WITH_SITS = _DRAWS + 3

# How a chance starts and ends, as ref.codes has them, for the trace. The start types are the
# league rates' order (``swish.simulator.rates.START_TYPES``).
_PERIOD_START, _MADE_SHOT, _DEFENSIVE_REBOUND, _LIVE_TURNOVER, _DEAD_BALL, _OFFENSIVE_REBOUND = range(6)
END_TYPES = ("made_fg", "missed_fg", "turnover", "free_throws", "jump_ball", "period_end")
_MADE_FG, _MISSED_FG, _TURNOVER, _FREE_THROWS, _JUMP_BALL, _PERIOD_END = range(6)
NOBODY = -1
# The longest a change of the five waits for a dead ball at stage 3, in seconds, before the coach
# calls time for it.
LONGEST_WAIT = 60
# In place of the second a change began to wait, where none does.
_NOT_WAITING = -1
# No game has gone past six overtimes. A block still playing after this many was handed rates under
# which nobody scores, and is stopped.
MOST_OVERTIMES = 20
# Where a chance that ends in a heave comes from.
_HEAVE_ZONE = ZONES.index("above_break_three")
_TURNS = OUTCOMES.index(TURNOVER)
# No share something is divided by is less.
_FEWEST = 1e-9
# How long past the horn a chance that the horn ends is set to run. Any time does.
_PAST = 1.0
# By the seat of a player among his five, the seats of his four teammates.
_OTHERS = np.array([[seat for seat in range(ON_THE_FLOOR) if seat != mine] for mine in range(ON_THE_FLOOR)])


def _pick(strengths: np.ndarray, drawn: np.ndarray) -> np.ndarray:
    """One of five for each row, by the strengths in the row. A row with no strength at all gives
    the last: whoever asks must look at the row's total first."""
    below = np.cumsum(strengths, axis=1)
    return np.minimum((drawn[:, None] * below[:, -1:] >= below).sum(axis=1), ON_THE_FLOOR - 1)


def _choose(chances: np.ndarray, drawn: np.ndarray) -> np.ndarray:
    """One of a row's options for each row, by their chances, which add up to 1: its place."""
    below = np.cumsum(chances[:, :-1], axis=1)
    found: np.ndarray = (drawn[:, None] >= below).sum(axis=1)
    return found


@dataclass
class Trace:
    """The chances of the games traced, in the order they ended: one row for each, in the columns
    of core.chances, with a place where the table has a player and whole numbers where it has
    words. ``START_TYPES`` and ``END_TYPES`` name the two kinds, a rebound is one of
    ``swish.simulator.rates.REBOUND_OUTCOMES``, and ``NOBODY`` stands where there is none.

    ``fives`` is who was on the floor in each game traced, by step of regulation, game, team and
    seat, and ``planned`` the same in the template each game drew, before its events changed it,
    where the rotation was drawn."""

    columns: tuple[str, ...] = (
        "game", "period", "offense", "start_seconds", "end_seconds", "start_type", "end_type",
        "starts_possession", "player", "zone", "shot_value", "is_made", "is_shooting_foul",
        "is_live_turnover", "assist_player", "block_player", "steal_player", "foul_player",
        "other_fouls", "fta", "ftm", "rebound", "rebound_player", "is_heave", "home_five", "away_five",
    )  # fmt: skip
    rows: dict[str, list[np.ndarray]] = field(default_factory=dict)
    steps: list[np.ndarray] = field(default_factory=list)
    planned: np.ndarray | None = None

    def add(self, **columns: np.ndarray) -> None:
        for name in self.columns:
            self.rows.setdefault(name, []).append(np.asarray(columns[name]))

    def column(self, name: str) -> np.ndarray:
        """One column, over every chance traced."""
        parts = self.rows.get(name, [])
        return np.concatenate(parts) if parts else np.zeros(0)

    @property
    def fives(self) -> np.ndarray:
        """Who was on the floor: by step of regulation, game traced, team and seat."""
        return np.stack(self.steps) if self.steps else np.zeros((0, 0, 2, ON_THE_FLOOR), dtype=np.intp)

    def __len__(self) -> int:
        return sum(len(part) for part in self.rows.get("game", []))


@dataclass
class _Chance:
    """What happened in the chance that just ended in each of some games, however it was drawn. An
    array has a row for each game. A player is his place on his team."""

    offense: np.ndarray
    defense: np.ndarray
    attackers: np.ndarray
    defenders: np.ndarray
    # Whether a player ended it, and who: the one who lost the ball, shot, or was sent to the line.
    his: np.ndarray
    who: np.ndarray
    team_turnover: np.ndarray
    turned: np.ndarray
    stolen: np.ndarray
    stealer: np.ndarray
    # Sent to the line by a foul that wasn't on a shot.
    trip: np.ndarray
    # A try: its zone, whether it was fouled and made, and whether the box score counts it.
    shot: np.ndarray
    zone: np.ndarray
    fouled: np.ndarray
    made: np.ndarray
    assisted: np.ndarray
    assister: np.ndarray
    blocked: np.ndarray
    blocker: np.ndarray
    # Free throws: how many, how many went in, and whether the last one missed.
    shots: np.ndarray
    free_throws_made: np.ndarray
    last_missed: np.ndarray
    # A try thrown up at the horn, and whether it is one the box score charges to nobody.
    heave: np.ndarray
    uncharged: np.ndarray
    # A miss that came loose: how it fell, one of ``swish.simulator.rates.REBOUND_OUTCOMES``, and
    # who got it. And whether the offense keeps the ball.
    loose: np.ndarray
    fell: np.ndarray
    rebounder: np.ndarray
    kept: np.ndarray
    # The fouls. The first is the one on the shot or the one that sent a player to the line, and
    # the second another by the defense: whether there was one, and the strength with which each
    # of the five defenders is charged with it. The third is the offense's own: whether, and whose.
    whistled: np.ndarray
    whistled_on: np.ndarray
    # Whether the chance only stops for a foul on purpose that gives no free throws, and goes on.
    stopped: np.ndarray
    another: np.ndarray
    another_on: np.ndarray
    own: np.ndarray
    own_fouler: np.ndarray
    # The three random numbers of a technical foul, and the one that charges each foul.
    technical: np.ndarray
    charges: np.ndarray


class _Block:
    """The state of a block of simulated games, as the Simulator tab lists it."""

    def __init__(
        self,
        rates: Rates,
        roster: Roster,
        rotation: Plan | Nights,
        games: int,
        tip: np.random.Generator,
        floor: np.random.Generator,
        traced: int,
        fouls_out: bool,
        players: Players | None = None,
        held_subs: bool = False,
        stage3: np.random.Generator | None = None,
        later: Stage3 | None = None,
    ) -> None:
        places = roster.places
        self.rates, self.roster, self.games, self.players = rates, roster, games, players
        self.plan = rotation if isinstance(rotation, Plan) else None
        self.nights = rotation if isinstance(rotation, Nights) else None
        self.tip, self.floor = tip, floor
        # What stage 3's models say of the game, and the stream of every draw stage 3 adds. Held
        # substitutions draw nothing.
        self.later = later if later is not None else Stage3()
        self.stage3 = stage3
        if self.later.draws and stage3 is None:
            raise SimulatorError("Stage 3's layers draw from a stream of their own, and none was given.")
        if self.later.scale is not None:
            rates = self.rates = replace(rates, scale=self.later.scale)
        if self.later.early is not None:
            rates = self.rates = replace(
                rates,
                lengths_below=self.later.early.below,
                lengths_below_by_start=self.later.early.below_by_start,
            )
        self.halves = halves_of(rates) if self.later.flow is not None else None
        # The box score so far, by game, team, place and statistic. A player's seconds and fouls
        # are in it.
        self.box = np.zeros((games, 2, places, len(LOOP_STATS)), dtype=COUNT)
        self.team_lines = np.zeros((games, 2, len(TEAM_STATS)), dtype=COUNT)
        # In uniform and on the floor, by game and team, and who is done for the night.
        self.active = (
            self.nights.active
            if self.nights is not None
            else np.broadcast_to(roster.held, (games, 2, places))
        )
        self.lineup = np.zeros((games, 2, ON_THE_FLOOR), dtype=np.intp)
        self.started = np.zeros((games, 2, places), dtype=bool)
        self.done = np.zeros((games, 2, places), dtype=bool)
        # Who can be charged no further foul: with his sixth, or in a replay with his fifth.
        self.fouls_out = fouls_out
        self.most_fouls = FOULS_OUT if fouls_out else FOULS_OUT - 1
        self.closed = np.zeros((games, 2, places), dtype=bool)
        self.fouled_out_at = np.full((games, 2, places), -1, dtype=COUNT)
        self.short_handed = np.zeros((games, 2), dtype=bool)
        # The events in force, with a rotation drawn for each game: the step each player sat for a
        # foul may be back at, whether each team is closing and has its bench emptied, and the step
        # it first emptied it at.
        self.sits_until = np.zeros((games, 2, places), dtype=np.int16)
        self.closing = np.zeros((games, 2), dtype=bool)
        self.emptied = np.zeros((games, 2), dtype=bool)
        self.emptied_at = np.full((games, 2), -1, dtype=np.int16)
        self.ranks = [self._ranks(team) for team in (HOME, AWAY)]
        # Held substitutions, by game and team, in whole seconds of the period: the five a team
        # wants, the second its change began to wait at, the second its five's time is counted to,
        # and whether a foul in the chance just played took one of its five off. ``middle`` is the
        # five it had at the middle of the step, which is the step's five on the half-minute grid.
        self.held_subs = held_subs
        self.wanted = self.lineup.copy()
        self.waiting = np.full((games, 2), _NOT_WAITING, dtype=np.int64)
        self.counted_to = np.zeros((games, 2), dtype=np.int64)
        self.called_off = np.zeros((games, 2), dtype=bool)
        self.middle = self.lineup.copy()
        self.step_began = 0
        # The possession: who has the ball, when the chance in play started and ends, in seconds
        # of the period, whether it is the first chance of its possession, how it began and
        # whether it is in transition.
        self.ball = np.zeros(games, dtype=np.intp)
        self.starts = np.zeros(games)
        self.ends = np.zeros(games)
        self.fresh = np.ones(games, dtype=bool)
        self.began = np.zeros(games, dtype=np.int8)
        self.running = np.zeros(games, dtype=bool)
        # At stage 3, the band of the shot clock the chance in play ends in, whether it ends in a
        # heave, and the second its period ends at.
        self.band = np.zeros(games, dtype=np.intp)
        self.heaving = np.zeros(games, dtype=bool)
        self.horn = 0.0
        # The defenses' fouls toward the penalty in the period, and those of them in its last two
        # minutes, by game and team (H3).
        self.team_fouls = np.zeros((games, 2), dtype=np.int64)
        self.late_fouls = np.zeros((games, 2), dtype=np.int64)
        # Fouls on purpose (E7): whether the chance in play ends in one, and whether it goes on after
        # one that gave no free throws. For the trace, the second such a chance began at, how it did,
        # whether it was its possession's first and the fouls it has had.
        self.on_purpose = np.zeros(games, dtype=bool)
        self.goes_on = np.zeros(games, dtype=bool)
        self.opened = np.zeros(games)
        self.opened_by = np.zeros(games, dtype=np.int8)
        self.opened_fresh = np.ones(games, dtype=bool)
        self.fouls_before = np.zeros(games, dtype=np.int64)
        # Of the league's chances, the share that end at the line for a foul not on a shot, and the
        # share with any such foul, those they go on after too.
        trips = (1 - rates.league.team_turnover - rates.league.lost) * (1 - rates.league.turnover)
        self.trips = trips * rates.league.trip
        self.not_on_a_shot = min(rates.league.other_fouls + self.trips, 1.0)
        # The score, and the period's points and possessions so far, by game and team.
        self.score = np.zeros((games, 2), dtype=np.int64)
        self.points = np.zeros((games, 2), dtype=COUNT)
        self.possessions = np.zeros((games, 2), dtype=COUNT)
        self.on_floor: list[np.ndarray] = []
        self.traced = min(traced, games)
        self.trace = Trace() if self.traced else None
        self.period = 0
        self.at = 0
        self.width = _DRAWS if self.nights is None else _WITH_SITS
        # The league's shares of the misses from each zone that go dead with the offense keeping
        # the ball, and with the defense given it.
        self.dead = np.asarray(rates.league.rebounds, dtype=float)[:, DEAD_KEPT:]

    def _ranks(self, team: int) -> np.ndarray | None:
        """By the place of a player taken off and a teammate's, how far down his stand-ins the
        teammate is."""
        order = self.nights.teams[team].stand_ins if self.nights is not None else None
        if order is None:
            return None
        ranks = np.empty_like(order)
        np.put_along_axis(ranks, order, np.arange(order.shape[1])[None, :], axis=1)
        return ranks

    def _garbage_time(self, games: np.ndarray) -> np.ndarray:
        """Whether each of ``games`` is in garbage time: both its benches emptied."""
        found: np.ndarray = self.emptied[games, HOME] & self.emptied[games, AWAY]
        return found

    # --- the clock

    def begin(self, games: np.ndarray) -> None:
        """The next chance of each of ``games`` starts: it is given the second it ends at. With the
        end of a period (H7) on, one that starts with less than a shot clock left ends as
        ``_at_the_end`` has it, and with the late game (E7) on, one the defense fouls on purpose ends
        in that foul (``_foul_on_purpose``)."""
        drawn = self.floor.random(games.size)
        late = self.later.late
        if self.trace is not None:
            new = games[~self.goes_on[games]]
            self.opened[new], self.opened_by[new] = self.starts[new], self.began[new]
            self.opened_fresh[new], self.fouls_before[new] = self.fresh[new], 0
        if late is not None and self.period < QUARTERS:
            drawn = self._go_for_two(games, drawn, late)
        self.ends[games] = self.starts[games] + self.lengths(games, drawn)
        if self.later.ends is not None:
            self._at_the_end(games, drawn, self.later.ends)
        if late is not None:
            self._foul_on_purpose(games, late)

    def lengths(self, games: np.ndarray, drawn: np.ndarray) -> np.ndarray:
        """How long the chance starting in each of ``games`` takes, in seconds, by the number drawn
        for each: one of the league's lengths, scaled to the league's count of chances and, with the
        players' own rates, by the reconciliation's scale for the team with the ball, the game's
        pace drawn for it, garbage time's pace where both benches are emptied, and the pace of the
        two teams and of the five with the ball. At stage 3 that last pace is the one for how the
        chance started (``_by_start``). Then a possession's first chance is moved by the quarter and,
        in the fourth, by the margin (E7). That comes after the transition and the band of the shot
        clock are read off the length, as they do off the night's pace: the league's shares of both,
        and what a chance is worth in them, are over whole games."""
        players, flowing = self.players, self.later.flow
        if flowing is not None:
            seconds = self._by_start(games, drawn, flowing)
        else:
            below = self.rates.lengths_below
            by_start = self.rates.lengths_below_by_start
            if by_start is None:
                tenths = np.minimum(np.searchsorted(below, drawn, side="right"), len(below) - 1)
            else:
                # One of the league's lengths for a chance started the way this one was.
                tenths = np.empty(games.size, dtype=np.int64)
                began = self.began[games]
                for start, starting in enumerate(by_start):
                    rows = began == start
                    if rows.any():
                        tenths[rows] = np.minimum(
                            np.searchsorted(starting, drawn[rows], side="right"), len(starting) - 1
                        )
            seconds = tenths * (self.rates.scale / TENTHS)
        slower = self._game_pace(games)
        if slower is not None:
            seconds *= slower
        if players is None:
            return seconds
        offense = self.ball[games]
        seconds *= players.longer[offense]
        if self.nights is not None and self.nights.paces is not None:
            seconds *= self.nights.paces[games]
        if players.garbage is not None:
            seconds *= np.where(self._garbage_time(games), players.garbage.pace, 1.0)
        if players.tempo is None or flowing is not None:
            return seconds
        more = self._more_seconds(games, offense)
        for side in (HOME, AWAY):
            rows = np.flatnonzero(offense == side)
            if rows.size:
                seconds[rows] *= tempo.length_scales(
                    players.tempo, players.team_ids[side], players.team_ids[1 - side], more[rows]
                )
        return seconds

    def _more_seconds(self, games: np.ndarray, offense: np.ndarray) -> np.ndarray:
        """What the five with the ball add to the seconds of the chance starting in each of ``games``
        (F8)."""
        more, players = np.zeros(games.size), self.players
        if players is None or players.paced is None:
            return more
        for side in (HOME, AWAY):
            rows = np.flatnonzero(offense == side)
            if rows.size:
                five = players.places_of(offense[rows], self.lineup[games[rows], side])
                more[rows] = lineup_pace.more_seconds(players.paced, players.team_ids[side], five)
        return more

    def _game_pace(self, games: np.ndarray) -> np.ndarray | None:
        """What the quarter and the late game's margin (E7) multiply the length of the chance starting in
        each of ``games`` by, or None where the late game is off. It moves a possession's first
        chance only, and none in garbage time, whose pace is its own."""
        late = self.later.late
        if late is None:
            return None
        offense = self.ball[games]
        margin = self.score[games, offense] - self.score[games, 1 - offense]
        times = late_game.pace(late, self.period, offense, margin, self.horn - self.starts[games])
        found: np.ndarray = np.where(self.fresh[games] & ~self._garbage_time(games), times, 1.0)
        return found

    def _by_start(self, games: np.ndarray, drawn: np.ndarray, flowing: Flowing) -> np.ndarray:
        """The same by how each chance started (H6), before anything of the night moves it. Whether a
        chance won in play is in transition is known by now, and its length is one of the league's
        within 8 seconds or past them, as it is or isn't: the first is kept, and the others are
        scaled for the two teams' chances to take what they do on average. The band of the shot
        clock it ends in is read off this length, so the two always agree. Both are in the league's own
        seconds, which the features count bands and transition in. The scale that fits the league's
        chances to a quarter comes last: on 2024-25 it is 1.09, and read off the scaled length a
        chance of 19 seconds would count as late in the clock."""
        halves = self.halves
        assert halves is not None
        offense, began, running = self.ball[games], self.began[games], self.running[games]
        won = WON_IN_PLAY[began]
        # The five's own pace was fitted on the first chances of possessions, and is theirs alone.
        more = np.where(self.fresh[games], self._more_seconds(games, offense), 0.0)
        scales = flowing.scales(offense, began, more)
        within = halves.within[began]
        place = np.where(won, np.where(running, drawn * within, within + drawn * (1 - within)), drawn)
        below = self.rates.lengths_below_by_start
        tenths = np.empty(games.size, dtype=np.int64)
        for start in range(len(WON_IN_PLAY)):
            rows = began == start
            if rows.any():
                starting = self.rates.lengths_below if below is None else below[start]
                tenths[rows] = np.minimum(
                    np.searchsorted(starting, place[rows], side="right"), len(starting) - 1
                )
        tenths = np.where(won & running, np.minimum(tenths, halves.last[began]), tenths)
        seconds = tenths / TENTHS
        beyond = flow.beyond_scale(
            scales * halves.whole[began], flowing.runs[offense, began], halves.quick[began],
            halves.slow[began],
        )  # fmt: skip
        seconds = np.where(
            won,
            np.where(running, seconds, flow.QUICK + (seconds - flow.QUICK) * beyond),
            seconds * scales,
        )
        if flowing.shifts is not None:
            self.band[games] = flow.bands_of(flowing.shifts, IN_FLOW[began], seconds)
        scaled: np.ndarray = seconds * self.rates.scale
        return scaled

    def _at_the_end(self, games: np.ndarray, drawn: np.ndarray, ends: flow.Ends) -> None:
        """How each chance that starts with less than a shot clock left in its period ends (H7): cut
        by the horn, in a heave at the horn, or in play before it. One in play takes its share of the
        seconds left, up to the start of the next chance. The chance itself is shorter by what the rest
        of the period's are, the scale that fits them to a quarter, and it is in transition and in its
        band of the shot clock by that. With the late game (E7) on, how a game's last chances end goes by
        the margin."""
        assert self.stage3 is not None
        self.heaving[games] = False
        left = self.horn - self.starts[games]
        rows = np.flatnonzero(left < ends.window)
        if not rows.size:
            return
        near, left = games[rows], left[rows]
        kind = self._ending(near, ends)
        band = flow.band_of_left(ends, left)
        how = self.stage3.random(rows.size)
        horn, heave = ends.horn[kind, band], ends.heave[kind, band]
        # A chance that would start at the horn itself, after a heave or a try at the buzzer, isn't one.
        cut = (left <= 0) | (how < horn)
        thrown = ~cut & (how < horn + heave)
        used = np.minimum(flow.seconds_used(ends, kind, band, left, drawn[rows]), left)
        seconds = np.where(thrown, left, used)
        self.heaving[near] = thrown
        self.ends[near] = np.select(
            [cut, thrown], [self.horn + _PAST, self.horn], default=self.starts[near] + seconds
        )
        flowing = self.later.flow
        if flowing is not None:
            began, own = self.began[near], seconds / self.rates.scale
            self.running[near] = WON_IN_PLAY[began] & (own <= flow.QUICK)
            if flowing.shifts is not None:
                self.band[near] = flow.bands_of(flowing.shifts, IN_FLOW[began], own)

    def _ending(self, games: np.ndarray, ends: flow.Ends) -> np.ndarray | int:
        """Which of H7's kinds of ending the chance of each of ``games`` has."""
        if self.period < QUARTERS or self.later.late is None:
            return int(self.period >= QUARTERS)
        offense = self.ball[games]
        return flow.kind_of(ends, self.score[games, offense] - self.score[games, 1 - offense])

    # --- the late game

    def _go_for_two(self, games: np.ndarray, drawn: np.ndarray, late: LateGame) -> np.ndarray:
        """The numbers the lengths of the chances starting in ``games`` are drawn by, moved for the
        possessions that start with the seconds left to get the ball back before the quarter ends
        (E7): as many of them as the league and the team go for two are over by then. Whether a
        chance won in play is in transition moves with them, since that goes with its length."""
        rows = np.flatnonzero(
            self.fresh[games] & late_game.may_go_for_two(late, self.horn - self.starts[games])
        )
        if not rows.size:
            return drawn
        going, given = games[rows], drawn[rows]
        offense, began = self.ball[going], self.began[going]
        left = self.horn - self.starts[going]
        share = late_game.goes_for_two(late, offense, left)
        # The league's own seconds a chance may take, before the scale and the night's paces multiply them.
        paces = self._night_paces(going, offense) * late.quarter_pace[self.period - 1]
        within = (left - late.taken_left) / (paces * self.rates.scale)
        by_start = self.rates.lengths_below_by_start
        below = by_start if by_start is not None else self.rates.lengths_below[None]

        def no_longer(seconds: np.ndarray) -> np.ndarray:
            """The share of the league's lengths for each chance's start that are no longer."""
            reach = np.clip(np.floor(seconds * TENTHS + 1e-9).astype(np.intp), 0, below.shape[1] - 1)
            found: np.ndarray = below[began if by_start is not None else 0, reach]
            return found

        moved = drawn.copy()
        flowing, halves = self.later.flow, self.halves
        more = self._more_seconds(going, offense)
        if flowing is None or halves is None:
            scales = np.ones(rows.size)
            if self.players is not None and self.players.tempo is not None:
                for side in (HOME, AWAY):
                    his = offense == side
                    scales[his] = tempo.length_scales(
                        self.players.tempo, self.players.team_ids[side], self.players.team_ids[1 - side],
                        more[his],
                    )  # fmt: skip
            moved[rows] = late_game.aimed(given, no_longer(within / scales), share)
            return moved
        scales = flowing.scales(offense, began, more)
        won, running = WON_IN_PLAY[began], self.running[going]
        runs, quick = flowing.runs[offense, began], halves.within[began]
        beyond = flow.beyond_scale(
            scales * halves.whole[began], runs, halves.quick[began], halves.slow[began]
        )
        # For one won in play, its place among all of its start's lengths, those in transition first.
        place = np.where(won, np.where(running, given * runs, runs + given * (1 - runs)), given)
        inside = np.where(quick > 0, runs * no_longer(within) / np.where(quick > 0, quick, 1.0), 0.0)
        past = no_longer(flow.QUICK + (within - flow.QUICK) / beyond) - quick
        outside = runs + (1 - runs) * past / np.where(quick < 1, 1 - quick, 1.0)
        reached = np.where(
            won, np.where(within <= flow.QUICK, np.minimum(inside, runs), outside), no_longer(within / scales)
        )
        place = late_game.aimed(place, reached, share)
        runs_now = won & (place < runs)
        self.running[going] = np.where(won, runs_now, running)
        # And back to its place among those in transition or the others.
        among = np.where(runs > 0, place / np.where(runs > 0, runs, 1.0), 0.0)
        rest = np.where(runs < 1, (place - runs) / np.where(runs < 1, 1 - runs, 1.0), 0.0)
        moved[rows] = np.where(won, np.where(runs_now, among, rest), place)
        return moved

    def _night_paces(self, games: np.ndarray, offense: np.ndarray) -> np.ndarray:
        """What the reconciliation, the game's own pace and garbage time multiply a length by."""
        paces = np.ones(games.size)
        if self.players is None:
            return paces
        paces *= self.players.longer[offense]
        if self.nights is not None and self.nights.paces is not None:
            paces *= self.nights.paces[games]
        if self.players.garbage is not None:
            paces *= np.where(self._garbage_time(games), self.players.garbage.pace, 1.0)
        return paces

    def _foul_on_purpose(self, games: np.ndarray, late: LateGame) -> None:
        """Whether the defense fouls on purpose as the chance of each of ``games`` starts (E7), and
        when: in the last two minutes of the fourth quarter and of overtime, by the margin and the
        seconds left. A defense that has just done so with a foul to give does it again as often as
        the league's do. Nobody does in garbage time, or where the players' context has no foul that
        isn't on a shot."""
        assert self.stage3 is not None
        self.on_purpose[games] = False
        if self.period >= QUARTERS and (self.players is None or self.players.other is not None):
            left = self.horn - self.starts[games]
            rows = np.flatnonzero((left > 0) & (left <= late.foul_seconds) & ~self._garbage_time(games))
            if rows.size:
                near, left = games[rows], left[rows]
                offense = self.ball[near]
                margin = self.score[near, offense] - self.score[near, 1 - offense]
                chance = late_game.on_purpose(late, 1 - offense, margin, left)
                chance = np.where(self.goes_on[near], late_game.again(late, left), chance)
                draws = self.stage3.random((rows.size, 2))
                does = draws[:, 0] < chance
                fouled = near[does]
                self.on_purpose[fouled] = True
                self.ends[fouled] = self.starts[fouled] + late_game.seconds_to_foul(
                    late, left[does], draws[does, 1]
                )
                self.running[fouled] = self.heaving[fouled] = False
        self.goes_on[games] = False

    def start_period(self, alive: np.ndarray, starts_with: np.ndarray) -> None:
        self.period += 1
        self.team_fouls[:] = self.late_fouls[:] = 0
        self.goes_on[:] = False
        self.points[:] = 0
        self.possessions[:] = 0
        self.ball[alive] = starts_with[alive]
        self.possessions[alive, self.ball[alive]] += 1
        self.fresh[alive] = True
        self.began[alive] = _PERIOD_START
        self.running[alive] = False
        self.starts[alive] = 0.0
        steps = QUARTER_STEPS if self.period <= QUARTERS else OVERTIME_STEPS
        self.horn = float(steps * STEP_SECONDS)

    def step(self, alive: np.ndarray, step: int, horn: float, opens: bool = False) -> None:
        """One half minute of every game still running: the ten players, then the chances that end
        before ``horn``, which is the step's end in seconds of the period. ``opens`` says that the
        step is its period's first, whose first chance starts with it."""
        self.at = step
        if self.held_subs:
            self._want(alive, step, int(horn) - STEP_SECONDS, opens)
        else:
            for team in (HOME, AWAY):
                self._time_up(alive, team)
                self.lineup[alive, team] = self._planned(alive, team, step)
                self._replace(alive, team, step)
                self.box[alive[:, None], team, self.lineup[alive, team], _SEC] += STEP_SECONDS
        if step == 0:
            for team in (HOME, AWAY):
                self.started[alive[:, None], team, self.lineup[alive, team]] = True
        if opens:
            self.begin(alive)
        ending = alive[self.ends[alive] <= horn]
        while ending.size:
            self._chance(ending)
            self.starts[ending] = self.ends[ending]
            self.begin(ending)
            ending = ending[self.ends[ending] <= horn]
        fives = self.middle if self.held_subs else self.lineup
        self.on_floor.append(
            np.stack(
                [
                    np.bincount(fives[alive, team].ravel(), minlength=self.roster.places) / self.games
                    for team in (HOME, AWAY)
                ]
            )
        )
        if self.trace is not None and step < REGULATION_STEPS:
            self.trace.steps.append(fives[: self.traced].copy())

    def end_period(self, alive: np.ndarray, seconds: float) -> None:
        """The horn. In the league's share of periods a chance is left unfinished, and it counts
        for nothing. In the rest the period ended on a play, so the possession that play would
        have started never was. With the end of a period (H7) on there is no such share: a chance
        that started before the horn is unfinished, and one that would start with it never was."""
        unfinished = self.floor.random(alive.size) < self.rates.league.leftover
        if self.later.ends is not None:
            unfinished = self.starts[alive] < seconds
        never = alive[~unfinished & self.fresh[alive]]
        self.possessions[never, self.ball[never]] -= 1
        if self.trace is not None:
            # One that stopped for a foul on purpose and never went on is unfinished too.
            cut = alive[unfinished | (self.opened[alive] < self.starts[alive])]
            cut = cut[cut < self.traced]
            nobody = np.full(cut.size, NOBODY)
            none = np.zeros(cut.size, dtype=np.int64)
            self.trace.add(
                game=cut, period=np.full(cut.size, self.period), offense=self.ball[cut],
                start_seconds=self.opened[cut], end_seconds=np.full(cut.size, seconds),
                start_type=self.opened_by[cut], end_type=np.full(cut.size, _PERIOD_END),
                starts_possession=self.opened_fresh[cut], player=nobody, zone=nobody, shot_value=none,
                is_made=none.astype(bool), is_shooting_foul=none.astype(bool),
                is_live_turnover=none.astype(bool), assist_player=nobody, block_player=nobody,
                steal_player=nobody, foul_player=nobody, other_fouls=self.fouls_before[cut], fta=none,
                ftm=none,
                rebound=nobody, rebound_player=nobody, is_heave=none.astype(bool),
                home_five=self.lineup[cut, HOME], away_five=self.lineup[cut, AWAY],
            )  # fmt: skip
        if self.held_subs:
            # The time of the five on the floor at the horn. The next period starts its count, and
            # its five, afresh.
            for team in (HOME, AWAY):
                self._count(alive, team, int(seconds))
            self.counted_to[alive] = 0
            self.waiting[alive] = _NOT_WAITING

    # --- the rotation

    def _time_up(self, alive: np.ndarray, team: int) -> np.ndarray | None:
        """Mark who is done for the night by his time on the floor, at the start of a step. It gives
        who would pass his minutes cap, by game and place, or None where nobody has one."""
        caps = self.nights.caps if self.nights is not None else None
        exits = self.nights.exits if self.nights is not None else None
        capped: np.ndarray | None = None
        if caps is not None:
            # A player who would pass his cap in another step is done for the night, as one who has
            # fouled out: the steps are whole, so a cap between two of them is met short.
            capped = self.box[alive, team, :, _SEC] + STEP_SECONDS > caps[team]
            self.done[alive, team] |= capped
        if exits is not None:
            # And one who has been on the floor as long as the exit drawn for him has left.
            self.done[alive, team] |= self.box[alive, team, :, _SEC] >= exits[alive, team]
        return capped

    def _planned(self, alive: np.ndarray, team: int, step: int) -> np.ndarray:
        """The five a team means to have on the floor at a step in each game still running: its
        plan's, or its template's as the game's events have changed it."""
        if self.plan is not None:
            return np.broadcast_to(self.plan.at(step)[team], (alive.size, ON_THE_FLOOR))
        assert self.nights is not None
        night = self.nights.teams[team]
        if step >= REGULATION_STEPS:
            # Overtime is the closing five's, and a game level after regulation has no bench emptied.
            self.emptied[alive, team] = False
            return night.closing[alive]
        five = night.templates[night.template[alive], step]
        margins = self.score[alive, team] - self.score[alive, 1 - team]
        if night.rule is not None:
            self.closing[alive, team] = closing.closes(night.rule, self.closing[alive, team], margins, step)
            closes = self.closing[alive, team] & night.holds[alive]
            five = np.where(closes[:, None], night.closing[alive], five)
        if self.nights.benching is not None and self.nights.empties is not None:
            emptied = benching.stepped(
                self.nights.benching, self.emptied[alive, team], margins, step,
                self.nights.empties[alive, team, step],
            )  # fmt: skip
            first = emptied & (self.emptied_at[alive, team] < 0)
            self.emptied_at[alive[first], team] = step
            self.emptied[alive, team] = emptied
            five = np.where(emptied[:, None], night.bench[alive], five)
        return five

    def _replace(self, alive: np.ndarray, team: int, step: int) -> None:
        """Put each team's five on the floor as ``_replaced`` has it."""
        self.lineup[alive, team] = self._replaced(alive, team, self.lineup[alive, team], step)

    def _replaced(self, alive: np.ndarray, team: int, whole: np.ndarray, step: int) -> np.ndarray:
        """The fives in ``whole``, one for each game, with the place of anyone who has fouled out, or
        is sat for a foul, given to a teammate in uniform who isn't in the five and is free to play:
        the first of his stand-ins, or with nothing to say who that is, whoever has played the
        most."""
        sat = self.sits_until[alive, team] > step
        gone = self.done[alive, team]
        each_alive = np.arange(alive.size)[:, None]
        out = gone[each_alive, whole] | sat[each_alive, whole]
        rows = np.flatnonzero(out.any(axis=1))
        if not rows.size:
            return whole
        games = alive[rows]
        five, out, sat, gone = whole[rows], out[rows], sat[rows], gone[rows]
        each = np.arange(rows.size)
        free = self.active[games, team] & ~gone & ~sat
        free[each[:, None], five] = False
        ranks = self.ranks[team]
        seconds = self.box[games, team, :, _SEC].astype(np.int64)
        for spot in range(ON_THE_FLOOR):
            # The first of his stand-ins, or whoever has played the most, and the lowest place
            # among those level.
            wanted = seconds if ranks is None else self.roster.places - ranks[five[:, spot]]
            order = np.where(free, wanted, -1)
            best = order.argmax(axis=1)
            found = out[:, spot] & (order[each, best] >= 0)
            # A player who has fouled out and has nobody to come on for him stays, and one who
            # is only sat plays on.
            self.short_handed[games[out[:, spot] & ~found & gone[each, five[:, spot]]], team] = True
            five[found, spot] = best[found]
            free[each[found], best[found]] = False
        whole = whole.copy()
        whole[rows] = five
        return whole

    # --- held substitutions

    def _count(self, games: np.ndarray, team: int | np.ndarray, now: int | np.ndarray) -> None:
        """Give a team's five in each of ``games`` its time up to ``now``, in whole seconds of the
        period. Each second is counted from the last one counted to, so a team's add up to five
        players for every second of the period however often its five changes."""
        seconds = now - self.counted_to[games, team]
        five = self.lineup[games, team]
        self.box[games[:, None], np.reshape(team, (-1, 1)), five, _SEC] += np.reshape(seconds, (-1, 1))
        self.counted_to[games, team] = now

    def _now(self, games: np.ndarray) -> np.ndarray:
        """The whole second nearest the end of the chance just played in each of ``games``, never
        before a second either five's time is counted to and never past the horn. A chance ends after
        the one before it and by the horn as it is, so the limits hold only against a later layer that
        moves the clock."""
        nearest = np.rint(self.ends[games]).astype(np.int64)
        horn = self._steps_of_the_period() * STEP_SECONDS
        return np.asarray(np.clip(nearest, self.counted_to[games].max(axis=1), horn))

    def _steps_of_the_period(self) -> int:
        """How many half minutes the period being played has."""
        return QUARTER_STEPS if self.period <= QUARTERS else OVERTIME_STEPS

    def _want(self, alive: np.ndarray, step: int, now: int, opens: bool) -> None:
        """The start of a step with changes held. Each team wants the five its rotation and the
        game's events give it. It has it at once where the step opens a period or is its last, where
        one of the five it has would pass his minutes cap, and where the change has waited its
        longest. Otherwise a change waits for the ball to be dead. One that waits is made now, and its
        five plays the half minute, where the rotation already wants another without somebody it was
        to send on, who would never play the spell he was meant to. The period's last half minute and
        a five the game's events call for come before a spell like that."""
        self.step_began = now
        each = np.arange(alive.size)[:, None]
        ends = now >= (self._steps_of_the_period() - 1) * STEP_SECONDS
        for team in (HOME, AWAY):
            self._count(alive, team, now)
            capped = self._time_up(alive, team)
            called = self._called_for(alive, team)
            wanted = self._replaced(alive, team, self._planned(alive, team, step), step)
            called |= self._called_for(alive, team)
            if not opens and not ends:
                skipped = self._skipped(alive, team, wanted, step) & ~called
                self._change(alive[skipped], team, now)
                wanted = np.where(skipped[:, None], self.lineup[alive, team], wanted)
            self.wanted[alive, team] = wanted
            if opens:
                self._change(alive, team, now)
                continue
            has = self.lineup[alive, team]
            changes = (np.sort(has, axis=1) != np.sort(wanted, axis=1)).any(axis=1)
            waiting = self.waiting[alive, team]
            waiting = np.where(changes, np.where(waiting == _NOT_WAITING, now, waiting), _NOT_WAITING)
            self.waiting[alive, team] = waiting
            due = changes & (ends | (now - waiting >= LONGEST_WAIT))
            if capped is not None:
                due |= changes & capped[each, has].any(axis=1)
            self._change(alive[due], team, now)
        self.middle[alive] = self.lineup[alive]

    def _called_for(self, alive: np.ndarray, team: int) -> np.ndarray:
        """Whether the game's events, and not the team's rotation, say which five it wants, as they
        stand at the last step ``_planned`` was asked about: its closing five plays out a close
        finish, or its bench is emptied."""
        if self.nights is None:
            return np.zeros(alive.size, dtype=bool)
        closes = self.closing[alive, team] & self.nights.teams[team].holds[alive]
        return np.asarray(closes | self.emptied[alive, team])

    def _skipped(self, alive: np.ndarray, team: int, wanted: np.ndarray, step: int) -> np.ndarray:
        """Whether a change that waits was to send on somebody who isn't in the five the team wants
        now. Its five must all still be free to play: with one of them sat or done since then, the
        change is no longer to be made."""
        before, has = self.wanted[alive, team], self.lineup[alive, team]
        comes_on = ~(before[:, :, None] == has[:, None, :]).any(axis=2)
        stays_off = ~(before[:, :, None] == wanted[:, None, :]).any(axis=2)
        each = alive[:, None]
        free = ~self.done[each, team, before] & (self.sits_until[each, team, before] <= step)
        found: np.ndarray = (
            (self.waiting[alive, team] != _NOT_WAITING)
            & (comes_on & stays_off).any(axis=1)
            & free.all(axis=1)
        )
        return found

    def _change(self, games: np.ndarray, team: int, now: int | np.ndarray) -> None:
        """Send on the five a team wants in each of ``games``."""
        self._count(games, team, now)
        self.lineup[games, team] = self.wanted[games, team]
        self.waiting[games, team] = _NOT_WAITING

    def _whistle(self, games: np.ndarray) -> None:
        """The ball is dead in each of ``games`` as its chance ends: the changes that wait are made,
        and a player who fouled out or is sat for a foul in that chance goes off."""
        now = self._now(games)
        for team in (HOME, AWAY):
            called_off = self.called_off[games, team]
            rows = np.flatnonzero(called_off | (self.waiting[games, team] != _NOT_WAITING))
            if not rows.size:
                continue
            off = np.flatnonzero(called_off)
            if off.size:
                again = games[off]
                # His stand-in may be whoever has played the most, so the time is counted first.
                self._count(again, team, now[off])
                waits = self.waiting[again, team] != _NOT_WAITING
                five = np.where(waits[:, None], self.wanted[again, team], self.lineup[again, team])
                self.wanted[again, team] = self._replaced(again, team, five, self.at)
                self.called_off[again, team] = False
            self._change(games[rows], team, now[rows])
            early = games[rows[now[rows] - self.step_began <= STEP_SECONDS // 2]]
            self.middle[early, team] = self.lineup[early, team]

    def _is_dead(self, chance: _Chance) -> np.ndarray:
        """Whether the ball is dead as each chance ends, so that the five may change: a foul of any
        kind, a turnover nobody stole, a ball lost with nothing charged, a miss that no player
        rebounded, or a technical foul."""
        nobodys = ~chance.his & ~chance.team_turnover
        caught = (chance.fell == OFFENSIVE) | (chance.fell == DEFENSIVE)
        found: np.ndarray = (
            chance.whistled
            | chance.another
            | chance.own
            | (chance.turned & ~chance.stolen)
            | chance.team_turnover
            | nobodys
            | (chance.loose & ~caught)
            | (chance.technical[:, 0] < self.rates.league.technicals)
        )
        return found

    # --- the fouls

    def _charge(
        self,
        games: np.ndarray,
        team: np.ndarray,
        five: np.ndarray,
        strengths: np.ndarray,
        drawn: np.ndarray,
        sits: np.ndarray | None,
    ) -> np.ndarray:
        """Charge a foul to one of each row's five, by the strengths given, among those who can
        still be charged one. It gives the place charged, or ``NOBODY`` where none of the five
        could be."""
        strengths = strengths * ~self.closed[games[:, None], team[:, None], five]
        trouble = self.nights.trouble if self.nights is not None else None
        if trouble is not None:
            held = self.box[games[:, None], team[:, None], five, _PF]
            strengths = strengths * trouble.caution[np.clip(held, 0, FOULS_OUT)]
        charged = strengths.sum(axis=1) > 0
        place = five[np.arange(games.size), _pick(strengths, drawn)]
        self._foul(games[charged], team[charged], place[charged], None if sits is None else sits[charged])
        return np.where(charged, place, NOBODY)

    def _foul(self, games: np.ndarray, team: np.ndarray, place: np.ndarray, sits: np.ndarray | None) -> None:
        """A personal foul for each of some players, each in a game of his own. His last closes
        him, and short of it his coach may sit him: ``sits`` has the draw that says."""
        self.box[games, team, place, _PF] += 1
        fouls = self.box[games, team, place, _PF]
        last = fouls >= self.most_fouls
        trouble = self.nights.trouble if self.nights is not None else None
        if trouble is not None and sits is not None and self.at < REGULATION_STEPS and self.fouls_out:
            chances = foul_trouble.chances_of_sitting(trouble, fouls, self.at)
            sat = ~last & ~self.emptied[games, team] & (sits < chances)
            self.sits_until[games[sat], team[sat], place[sat]] = trouble.back[self.at]
            self.called_off[games[sat], team[sat]] = True
        games, team, place = games[last], team[last], place[last]
        self.closed[games, team, place] = True
        if self.fouls_out:
            if self.held_subs:
                self._count(games, team, self._now(games))
            self.done[games, team, place] = True
            self.called_off[games, team] = True
            self.fouled_out_at[games, team, place] = self.box[games, team, place, _SEC]

    # --- one chance

    def _chance(self, games: np.ndarray) -> None:
        """What happened in the chance that just ended in each of ``games``."""
        drawn = self.floor.random((games.size, self.width))
        offense = self.ball[games]
        if self.players is None:
            chance = self._at_league_rates(games, offense, drawn)
        else:
            chance = self._of_the_players(self.players, games, offense, drawn)
        self._book(games, chance, drawn)
        if self.held_subs:
            self._whistle(games[self._is_dead(chance)])

    def _clock(self, games: np.ndarray) -> tuple[flow.Shifts, np.ndarray, np.ndarray] | None:
        """What the start and the shot clock do to a chance (H6), with how the chance that just ended
        in each of ``games`` began and the band it ended in. None where nothing does."""
        flowing = self.later.flow
        if flowing is None or flowing.shifts is None:
            return None
        return flowing.shifts, IN_FLOW[self.began[games]], self.band[games]

    def _heaves(self, games: np.ndarray) -> np.ndarray | None:
        """The chance that each chance that ends in a heave goes in, and nothing elsewhere: H7's. None
        where no game has one."""
        ends = self.later.ends
        if ends is None or not self.heaving[games].any():
            return None
        left = self.horn - self.starts[games]
        band = flow.band_of_left(ends, left)
        found: np.ndarray = ends.heave_made[self._ending(games, ends), band]
        return found

    def _standing(
        self, games: np.ndarray, offense: np.ndarray, usual: float, at_the_line: float
    ) -> tuple[np.ndarray, np.ndarray] | None:
        """What a defense's standing toward the penalty (H3) and the late game (E7) do to the fouls not
        on a shot of the chance that just ended in each of ``games``: what is added to the log odds
        that it has one, over the league's ``usual`` share, and the chance that such a foul ends it
        at the line. A foul on purpose does so by the rule alone. The last is ``at_the_line``, stage
        2's, for the other fouls with the penalty off. None where neither layer is on."""
        rule, late = self.later.rule, self.later.late
        if rule is None:
            return None
        defense = 1 - offense
        left = self.horn - self.starts[games]
        give = penalty.to_give(
            rule, self.period, left, self.team_fouls[games, defense], self.late_fouls[games, defense]
        )
        more, line = np.zeros(games.size), np.full(games.size, at_the_line)
        if self.later.penalty is not None:
            more = penalty.more_fouls(rule, self.period, left, give, late is not None)
            line = penalty.to_the_line(rule, self.period, left, give, late is not None)
        if late is not None and self.period >= QUARTERS:
            margin = self.score[games, offense] - self.score[games, defense]
            chased, there = late_game.more_fouls(late, margin, left, usual)
            more = np.where(there & ~self._garbage_time(games), chased, more)
            line = np.where(self.on_purpose[games], give == 0, line)
        return more, line

    def _at_league_rates(self, games: np.ndarray, offense: np.ndarray, drawn: np.ndarray) -> _Chance:
        """A chance at the league's rates, the same for every player."""
        rates, league = self.rates, self.rates.league
        count = games.size
        each = np.arange(count)
        defense = 1 - offense
        attackers = self.lineup[games, offense]
        defenders = self.lineup[games, defense]
        of_offense, of_defense = offense[:, None], defense[:, None]

        # Who ends it: nobody, for a turnover charged to the team or a ball lost with nothing
        # charged, or one of the five.
        clock, heaves = self._clock(games), self._heaves(games)
        heave = self.heaving[games] if heaves is not None else np.zeros(count, dtype=bool)
        by_team = flow.team_share(*clock) if clock is not None else league.team_turnover
        team_turnover = ~heave & (drawn[:, _U_TEAM] < by_team)
        lost = ~heave & ~team_turnover & (drawn[:, _U_TEAM] < by_team + league.lost)
        # Or it is fouled on purpose, which ends it at the line or, with a foul to give, stops it.
        purpose = self.on_purpose[games]
        team_turnover, lost = team_turnover & ~purpose, lost & ~purpose
        his = ~(team_turnover | lost)
        spot = _pick(rates.usage[of_offense, attackers], drawn[:, _U_WHO])
        who = attackers[each, spot]

        # A turnover, and how: stolen, his own foul, or another dead ball.
        running = self.running[games]
        loses = rates.turnover[offense, who]
        if clock is not None:
            loses = laid_out.shifted(loses, flow.more_turnovers(*clock, running))
        turned = his & ~heave & ~purpose & (drawn[:, _U_TURNOVER] < loses)
        stolen = turned & (drawn[:, _U_LIVE] < league.live)
        own_foul = (
            turned
            & ~stolen
            & (drawn[:, _U_OWN_FOUL] < league.offensive_foul)
            & ~self.closed[games, offense, who]
        )
        stealer = defenders[each, _pick(rates.stealing[of_defense, defenders], drawn[:, _U_STEALER])]

        # Sent to the line by a foul that wasn't on a shot. The league's rates have those apart from
        # the fouls a chance goes on after, and a defense's standing moves the two together.
        left = his & ~turned
        sent, others = rates.trip[offense, who], np.full(count, league.other_fouls)
        usual, at_the_line = self.not_on_a_shot, self.trips / max(self.not_on_a_shot, _FEWEST)
        standing = self._standing(games, offense, usual, at_the_line)
        if standing is not None:
            has_one = laid_out.shifted(np.full(count, usual), standing[0])
            sent = sent * has_one * standing[1] / max(self.trips, _FEWEST)
            others = has_one * (1 - standing[1])
            sent, others = np.where(purpose, standing[1], sent), np.where(purpose, 1 - standing[1], others)
        trip = left & ~heave & (drawn[:, _U_TRIP] < sent)
        another = ~heave & (drawn[:, _U_OTHER_FOUL] < others)
        stopped = purpose & ~trip
        trip_shots = 1 + (drawn[:, _U_TRIP_SHOTS, None] >= rates.trip_shots_below[None, :-1]).sum(axis=1)
        trip_shots = np.where(purpose, PENALTY_FREE_THROWS, trip_shots)
        keeps = trip & ~purpose & (drawn[:, _U_KEEPS] < league.trip_keeps)

        # A shot: the zone, a foul on it, and whether it goes in.
        his &= ~stopped
        shot = left & ~trip & ~stopped
        zones_below = rates.zones_below[offense, who]
        if clock is not None:
            mix = np.diff(zones_below, axis=1, prepend=0.0)
            more_shots = flow.more_shots(*clock)
            zones_below = np.cumsum(laid_out.moved_zones(mix, more_shots[:, 0], more_shots[:, 1]), axis=1)
        zone = np.minimum(
            (drawn[:, _U_ZONE, None] >= zones_below).sum(axis=1), rates.zones_below.shape[-1] - 1
        )
        zone = np.where(heave, _HEAVE_ZONE, zone)
        three = zone >= 3
        shooting = rates.shooting_foul[offense, who, zone]
        if self.later.penalty is not None:
            left_then = self.horn - self.starts[games]
            by_clock = penalty.more_shooting(self.later.penalty, self.period, left_then)
            shooting = laid_out.shifted(shooting, by_clock)
        fouled = shot & ~heave & (drawn[:, _U_FOULED] < shooting)
        clean, helped = rates.make[offense, who, zone], rates.assisted[offense, who, zone]
        if clock is not None:
            clean = laid_out.shifted(clean, flow.more_makes(*clock, running)[each, zone])
            helped = laid_out.shifted(helped, flow.more_assisted(*clock, running)[each, zone])
        if heaves is not None:
            clean = np.where(heave, heaves, clean)
        goes_in = np.where(fouled, rates.make_fouled[offense, who, three.astype(np.intp)], clean)
        made = shot & (drawn[:, _U_MAKE] < goes_in)
        missed = shot & ~fouled & ~made & ~heave

        # An assist on a make, a block on a clean miss.
        assisted = made & (drawn[:, _U_HELPED] < helped)
        blocked = missed & (drawn[:, _U_HELPED] < rates.blocked[zone])
        passing = rates.assisting[of_offense, attackers].copy()
        passing[each, spot] = 0.0
        assister = attackers[each, _pick(passing, drawn[:, _U_HELPER])]
        blocker = defenders[each, _pick(rates.blocking[of_defense, defenders], drawn[:, _U_HELPER])]

        # Free throws: two or three for a foul on a miss, one after a make, and the trip's own.
        shots = np.where(fouled, np.where(made, 1, np.where(three, 3, 2)), np.where(trip, trip_shots, 0))
        good = drawn[:, _U_FIRST_SHOT : _U_FIRST_SHOT + 3] < rates.free_throw[offense, who][:, None]
        free_throws_made = (good & (np.arange(3)[None, :] < shots[:, None])).sum(axis=1)
        last_missed = (shots > 0) & ~good[each, np.maximum(shots, 1) - 1]

        # The rebound of a clean miss or a missed last free throw. After a foul that gives the
        # ball back with the free throws, a miss is dead and the offense has it.
        loose = missed | (last_missed & ~keeps)
        fell = np.minimum(
            (drawn[:, _U_REBOUND, None] >= rates.rebounds_below[np.where(missed, zone, FREE_THROW_CASE)]).sum(
                axis=1
            ),
            rates.rebounds_below.shape[-1] - 1,
        )
        rebounder = np.where(
            fell == OFFENSIVE,
            attackers[each, _pick(rates.offensive_rebounding[of_offense, attackers], drawn[:, _U_REBOUNDER])],
            defenders[each, _pick(rates.defensive_rebounding[of_defense, defenders], drawn[:, _U_REBOUNDER])],
        )
        kept = keeps | stopped
        kept |= loose & ((fell == OFFENSIVE) | (fell == TEAM_OFFENSIVE) | (fell == DEAD_KEPT))
        fouling = rates.fouling[of_defense, defenders]
        return _Chance(
            offense=offense, defense=defense, attackers=attackers, defenders=defenders, his=his, who=who,
            team_turnover=team_turnover, turned=turned, stolen=stolen, stealer=stealer, trip=trip,
            shot=shot, zone=zone, fouled=fouled, made=made, assisted=assisted, assister=assister,
            blocked=blocked, blocker=blocker, shots=shots, free_throws_made=free_throws_made,
            last_missed=last_missed, heave=heave, uncharged=self._uncharged(heave, made), loose=loose,
            fell=fell, rebounder=rebounder, kept=kept, whistled=fouled | trip, whistled_on=fouling,
            stopped=stopped, another=another, another_on=fouling, own=own_foul, own_fouler=who,
            technical=drawn[:, _U_TECHNICAL : _U_TECHNICAL + 3],
            charges=drawn[:, (_U_FOULER, _U_OTHER_FOULER)],
        )  # fmt: skip

    def _uncharged(self, heave: np.ndarray, made: np.ndarray) -> np.ndarray:
        """Which tries the box score charges to nobody: a missed heave, by the rule of 2025-26 on."""
        ends = self.later.ends
        if ends is None or not ends.after_change:
            return np.zeros(len(heave), dtype=bool)
        found: np.ndarray = heave & ~made
        return found

    def _of_the_players(
        self, players: Players, games: np.ndarray, offense: np.ndarray, drawn: np.ndarray
    ) -> _Chance:
        """A chance from the players' own rates: each draw as ``swish.models`` gives it for the
        five on offense and the five on defense."""
        league, laid, other = self.rates.league, players.laid, players.other
        count = games.size
        each = np.arange(count)
        defense = 1 - offense
        attackers = self.lineup[games, offense]
        defenders = self.lineup[games, defense]
        # The same players by their places in the models' one list.
        five, against = players.places_of(offense, attackers), players.places_of(defense, defenders)

        # Ended by nobody: the offense's own foul with no turnover charged, or the ball lost with
        # nothing charged, a jump ball among them. The league's count of the second holds the first.
        clock, heaves = self._clock(games), self._heaves(games)
        heave = self.heaving[games] if heaves is not None else np.zeros(count, dtype=bool)
        own_fouls = other_fouls.own_foul(other) if other is not None else 0.0
        # A foul on purpose comes before any of it.
        purpose = self.on_purpose[games]
        own = ~heave & ~purpose & (drawn[:, _P_NOBODY] < own_fouls)
        lost = ~heave & ~purpose & ~own & (drawn[:, _P_NOBODY] < max(league.lost, own_fouls))
        still = ~(own | lost)
        open_to_a_foul = ~self.closed[games[:, None], offense[:, None], attackers]
        own_fouler = attackers[each, _pick(open_to_a_foul.astype(float), drawn[:, _P_OWN_FOULER])]
        own &= open_to_a_foul.any(axis=1)

        # A foul by the defense that isn't on a shot. In the league's share of them, or the share its
        # standing toward the penalty gives, it ends the chance at the line, for the player who drew
        # it. Otherwise the chance goes on, though one on purpose stops it first.
        another = np.zeros(count, dtype=bool)
        another_on = np.ones((count, ON_THE_FLOOR))
        trip = np.zeros(count, dtype=bool)
        drawer = np.zeros(count, dtype=np.intp)
        if other is not None:
            more_others = players.more_other_fouls[offense]
            to_the_line: float | np.ndarray = other_fouls.to_the_line(other)
            standing = self._standing(games, offense, other.fouls, other_fouls.to_the_line(other))
            if standing is not None:
                more_others, to_the_line = more_others + standing[0], standing[1]
            has_one = other_fouls.foul_chance(other, five, against, more_others)
            another = still & ~heave & ((drawn[:, _P_OTHER_FOUL] < has_one) | purpose)
            another_on = other_fouls.charged(other, against)
            trip = another & (drawn[:, _P_TRIP] < to_the_line)
            drawer = _pick(other_fouls.drawer(other, five), drawn[:, _P_DRAWER])
        keeps = trip & ~purpose & (drawn[:, _P_KEEPS] < league.trip_keeps)
        stopped = purpose & ~trip

        # Who ends it: one of the five, or the team with a turnover. A heave is always somebody's.
        usage = self.nights.usage if self.nights is not None else None
        leans = usage[games[:, None], offense[:, None], attackers] if usage is not None else None
        by_team = flow.team_share(*clock) if clock is not None else None
        if heaves is not None:
            by_team = np.where(heave, 0.0, laid.team_share if by_team is None else by_team)
        ender = _choose(laid_out.who_ends(laid, five, leans, by_team), drawn[:, _P_WHO])
        played = still & ~trip & ~stopped
        team_turnover = played & (ender == ON_THE_FLOOR)
        seat = np.where(trip, drawer, np.minimum(ender, ON_THE_FLOOR - 1))
        who = attackers[each, seat]
        shooter = five[each, seat]
        his = played & ~team_turnover

        # What his teammates add to his chances.
        beside = None
        if players.lineups is not None:
            beside = lineups.shifts(players.lineups, shooter, five)
        if players.created is not None:
            creation = lineups.creation_shifts(players.created, shooter, five)
            beside = creation if beside is None else beside + creation

        # What the start and the shot clock add to his turnovers.
        running = self.running[games]
        if clock is not None:
            beside = np.zeros((count, len(OUTCOMES))) if beside is None else beside.copy()
            beside[:, _TURNS] += flow.more_turnovers(*clock, running)

        # A turnover, and how: stolen, his own offensive foul, or another dead ball.
        loses = laid_out.turnover(laid, shooter, against, beside)
        stolen = his & ~heave & (drawn[:, _P_TURNOVER] < loses[:, 0])
        turned = his & ~heave & (drawn[:, _P_TURNOVER] < loses[:, 0] + loses[:, 1])
        stealer = defenders[each, _pick(laid_out.stealer(laid, against), drawn[:, _P_STEALER])]
        # His own offensive foul, from his share of his dead-ball turnovers, or the league's.
        charge = other_fouls.offensive_foul(other, shooter) if other is not None else league.offensive_foul
        offensive_foul = (
            turned & ~stolen & (drawn[:, _P_OFFENSIVE_FOUL] < charge) & ~self.closed[games, offense, who]
        )

        # A try: its zone, a foul on it, and whether it goes in.
        shot = his & ~turned
        more_fouls = players.more_shooting_fouls[offense]
        if self.later.penalty is not None:
            left_then = self.horn - self.starts[games]
            more_fouls = more_fouls + penalty.more_shooting(self.later.penalty, self.period, left_then)
        more_shots = players.more_shots[offense]
        second = self.later.second
        again = self.began[games] == _OFFENSIVE_REBOUND
        if clock is not None:
            more_shots = more_shots + flow.more_shots(*clock)
        if second is not None:
            more_shots = more_shots + np.where(again[:, None], second.shots[offense], 0.0)
        zone = _choose(
            laid_out.tries(laid, shooter, against, running, beside, more_fouls, more_shots),
            drawn[:, _P_ZONE],
        )
        zone = np.where(heave, _HEAVE_ZONE, zone)
        three = zone >= 3
        fouled = (
            shot
            & ~heave
            & (drawn[:, _P_FOULED] < laid_out.fouled(laid, shooter, against, more_fouls)[each, zone])
        )
        clean = laid_out.makes(laid, shooter, against, beside)[each, zone]
        if clock is not None:
            clean = laid_out.shifted(clean, flow.more_makes(*clock, running)[each, zone])
        if second is not None:
            clean = laid_out.shifted(clean, np.where(again, second.makes[offense], 0.0))
        goes_in = np.where(fouled, laid.through[shooter, zone], clean)
        more_makes = players.more_makes[offense]
        nightly = self.nights.makes if self.nights is not None else None
        if nightly is not None:
            more_makes = more_makes + nightly[games, offense]
        if players.state is not None:
            margins = self.score[games, offense] - self.score[games, defense]
            more_makes = more_makes + game_state.more_makes(players.state, margins, self.at * STEP_SECONDS)
        if players.garbage is not None:
            more_makes = more_makes + np.where(self._garbage_time(games), players.garbage.makes, 0.0)
        if (
            players.state is not None
            or players.garbage is not None
            or nightly is not None
            or players.more_makes.any()
        ):
            goes_in = laid_out.shifted(goes_in, more_makes)
        if heaves is not None:
            goes_in = np.where(heave, heaves, goes_in)
        made = shot & (drawn[:, _P_MAKE] < goes_in)
        missed = shot & ~fouled & ~made & ~heave

        # An assist on a make, by one of his four teammates, and a block on a clean miss.
        teammates = _OTHERS[seat]
        more_assisted = None
        if players.created is not None:
            more_assisted = lineups.assisted_shift(players.created, shooter, five)
        if clock is not None:
            by_clock = flow.more_assisted(*clock, running)[each, zone]
            more_assisted = by_clock if more_assisted is None else more_assisted + by_clock
        passer = _choose(
            laid_out.assist(laid, shooter, five[each[:, None], teammates], zone, more_assisted),
            drawn[:, _P_HELPER],
        )
        assisted = made & (passer < ON_THE_FLOOR - 1)
        assister = attackers[each, teammates[each, np.minimum(passer, ON_THE_FLOOR - 2)]]
        swatter = _choose(laid_out.block(laid, against, zone), drawn[:, _P_HELPER])
        blocked = missed & (swatter < ON_THE_FLOOR)
        blocker = defenders[each, np.minimum(swatter, ON_THE_FLOOR - 1)]

        # Free throws: two or three for a foul on a miss, one after a make, and two for a foul
        # that wasn't on a shot.
        shots = np.where(
            fouled, np.where(made, 1, np.where(three, 3, 2)), np.where(trip, PENALTY_FREE_THROWS, 0)
        )
        good = drawn[:, _P_FIRST_SHOT : _P_FIRST_SHOT + 3] < laid.free_throws[shooter][:, None]
        free_throws_made = (good & (np.arange(3)[None, :] < shots[:, None])).sum(axis=1)
        last_missed = (shots > 0) & ~good[each, np.maximum(shots, 1) - 1]

        # The rebound. A miss from the field goes dead in the league's share of them, and is
        # otherwise one of the ten's or a team's by the models' shares. A missed last free throw
        # falls to a side as the league's do, and to one of its five by his share.
        from_the_line = last_missed & ~keeps
        loose = missed | from_the_line
        boards = self.nights.boards if self.nights is not None else None
        on_the_boards = (
            np.concatenate(
                [
                    boards[games[:, None], offense[:, None], attackers],
                    boards[games[:, None], defense[:, None], defenders],
                ],
                axis=1,
            )
            if boards is not None
            else None
        )
        shares = laid_out.rebound(laid, five, against, players.more_offensive[offense], on_the_boards)
        got = _choose(shares, drawn[:, _P_REBOUNDER])
        dead = self.dead[zone]
        fell = np.select(
            [
                drawn[:, _P_REBOUND] < dead[:, 0],
                drawn[:, _P_REBOUND] < dead[:, 0] + dead[:, 1],
                got < ON_THE_FLOOR,
                got < 2 * ON_THE_FLOOR,
                got == 2 * ON_THE_FLOOR,
            ],
            [DEAD_KEPT, DEAD_LOST, OFFENSIVE, DEFENSIVE, TEAM_OFFENSIVE],
            default=TEAM_DEFENSIVE,
        )
        rebounder = np.where(
            got < ON_THE_FLOOR,
            attackers[each, np.minimum(got, ON_THE_FLOOR - 1)],
            defenders[each, np.clip(got - ON_THE_FLOOR, 0, ON_THE_FLOOR - 1)],
        )
        if from_the_line.any():
            rows = np.flatnonzero(from_the_line)
            below = self.rates.rebounds_below[FREE_THROW_CASE]
            fell[rows] = np.minimum((drawn[rows, _P_REBOUND, None] >= below).sum(axis=1), len(below) - 1)
            ours, others = laid.offensive[five[rows]], laid.defensive[against[rows]]
            if on_the_boards is not None:
                # Each player's rebounding on the night moves his share here too.
                ours = ours * np.exp(on_the_boards[rows, :ON_THE_FLOOR])
                others = others * np.exp(on_the_boards[rows, ON_THE_FLOOR:])
            mine = _pick(ours, drawn[rows, _P_REBOUNDER])
            theirs = _pick(others, drawn[rows, _P_REBOUNDER])
            rebounder[rows] = np.where(
                fell[rows] == OFFENSIVE, attackers[rows, mine], defenders[rows, theirs]
            )
        kept = keeps | stopped
        kept |= loose & ((fell == OFFENSIVE) | (fell == TEAM_OFFENSIVE) | (fell == DEAD_KEPT))

        # Whose foul it is, which leans to whoever is on the shooter (D8) where there is one.
        whistled_on = laid_out.fouler(laid, against)
        guards = self.later.guards
        if guards is not None:
            rows = np.flatnonzero(fouled)
            on_him = matchups.on_him(guards, shooter[rows], against[rows])
            whistled_on[rows] = laid_out.fouler(laid, against[rows], matchups.guarding(on_him, guards.leans))
        return _Chance(
            offense=offense, defense=defense, attackers=attackers, defenders=defenders, his=his | trip,
            who=who, team_turnover=team_turnover, turned=turned, stolen=stolen, stealer=stealer, trip=trip,
            shot=shot, zone=zone, fouled=fouled, made=made, assisted=assisted, assister=assister,
            blocked=blocked, blocker=blocker, shots=shots, free_throws_made=free_throws_made,
            last_missed=last_missed, heave=heave, uncharged=self._uncharged(heave, made), loose=loose,
            fell=fell, rebounder=rebounder, kept=kept,
            whistled=fouled, whistled_on=whistled_on,
            stopped=stopped, another=another, another_on=another_on,
            own=own | offensive_foul, own_fouler=np.where(own, own_fouler, who),
            technical=drawn[:, _U_TECHNICAL : _U_TECHNICAL + 3],
            charges=drawn[:, (_P_FOULER, _P_CHARGED)],
        )  # fmt: skip

    def _book(self, games: np.ndarray, chance: _Chance, drawn: np.ndarray) -> None:
        """Add a chance to the box score and the score, charge its fouls, and give the ball to
        whoever has it next."""
        league = self.rates.league
        count = games.size
        offense, defense, who, zone = chance.offense, chance.defense, chance.who, chance.zone
        made, fouled, shot, loose, fell = chance.made, chance.fouled, chance.shot, chance.loose, chance.fell
        three = zone >= 3
        # A fouled attempt that misses is no field goal attempt.
        attempt = shot & ~(fouled & ~made) & ~chance.uncharged
        missed = (attempt | chance.uncharged) & ~made
        offensive, defensive = loose & (fell == OFFENSIVE), loose & (fell == DEFENSIVE)
        team_offensive, team_defensive = loose & (fell == TEAM_OFFENSIVE), loose & (fell == TEAM_DEFENSIVE)

        # The box score.
        box = self.box
        points = np.where(made, np.where(three, 3, 2), 0) + chance.free_throws_made
        box[games, offense, who, _FGA] += attempt
        box[games, offense, who, _FGM] += made
        box[games, offense, who, _FG3A] += attempt & three
        box[games, offense, who, _FG3M] += made & three
        box[games, offense, who, _FTA] += chance.shots
        box[games, offense, who, _FTM] += chance.free_throws_made
        box[games, offense, who, _TOV] += chance.turned
        box[games, offense, who, _PTS] += points
        box[games, offense, chance.assister, _AST] += chance.assisted
        box[games, defense, chance.blocker, _BLK] += chance.blocked
        box[games, defense, chance.stealer, _STL] += chance.stolen
        box[games, offense, chance.rebounder, _OREB] += offensive
        box[games, defense, chance.rebounder, _DREB] += defensive
        self.points[games, offense] += points
        self.score[games, offense] += points
        self.team_lines[games, offense, _TEAM_TOV] += chance.team_turnover
        self.team_lines[games, offense, _TEAM_OREB] += team_offensive
        self.team_lines[games, defense, _TEAM_DREB] += team_defensive
        self.team_lines[games, offense, _IN_PLAY] += loose & (fell < DEAD_KEPT)

        # Fouls: the one that sent him to the line, the defense's others, and the offense's own.
        sits = drawn[:, _U_SITS : _U_SITS + 3] if self.width > _U_SITS else None
        fouler = np.full(count, NOBODY)
        fouls = ((chance.whistled, chance.whistled_on), (chance.another, chance.another_on))
        for which, (called, strengths) in enumerate(fouls):
            rows = np.flatnonzero(called)
            if rows.size:
                charged = self._charge(
                    games[rows], defense[rows], chance.defenders[rows], strengths[rows],
                    chance.charges[rows, which], None if sits is None else sits[rows, which],
                )  # fmt: skip
                if which == 0:
                    fouler[rows] = charged
                else:
                    # Where the foul that sent a player to the line with no shot is this one, it
                    # is the trace's foul.
                    sent = chance.trip[rows] & ~chance.whistled[rows]
                    fouler[rows] = np.where(sent, charged, fouler[rows])
        own = chance.own
        self._foul(games[own], offense[own], chance.own_fouler[own], None if sits is None else sits[own, 2])

        # A technical foul's free throw, for either team with even odds and any of its five.
        technical = np.flatnonzero(chance.technical[:, 0] < league.technicals)
        if technical.size:
            tenth = (chance.technical[technical, 1] * 2 * ON_THE_FLOOR).astype(np.intp)
            side = np.where(tenth < ON_THE_FLOOR, offense[technical], defense[technical])
            shooter = self.lineup[games[technical], side, tenth % ON_THE_FLOOR]
            went_in = chance.technical[technical, 2] < league.technical_made
            box[games[technical], side, shooter, _FTA] += 1
            box[games[technical], side, shooter, _FTM] += went_in
            box[games[technical], side, shooter, _PTS] += went_in
            self.points[games[technical], side] += went_in
            self.score[games[technical], side] += went_in

        if self.trace is not None:
            rows = np.flatnonzero((games < self.traced) & ~chance.stopped)
            if rows.size:
                end_type = np.select(
                    [made, missed, chance.turned | chance.team_turnover, chance.trip | (fouled & ~made)],
                    [_MADE_FG, _MISSED_FG, _TURNOVER, _FREE_THROWS],
                    default=_JUMP_BALL,
                )
                credited = loose & (fell < DEAD_KEPT)
                self.trace.add(
                    game=games[rows], period=np.full(rows.size, self.period), offense=offense[rows],
                    start_seconds=self.opened[games[rows]], end_seconds=self.ends[games[rows]],
                    start_type=self.opened_by[games[rows]], end_type=end_type[rows],
                    starts_possession=self.opened_fresh[games[rows]],
                    player=np.where(chance.his & ~chance.uncharged, who, NOBODY)[rows],
                    zone=np.where(shot, zone, NOBODY)[rows],
                    shot_value=np.where(shot, np.where(three, 3, 2), 0)[rows], is_made=made[rows],
                    is_shooting_foul=fouled[rows], is_live_turnover=chance.stolen[rows],
                    assist_player=np.where(chance.assisted, chance.assister, NOBODY)[rows],
                    block_player=np.where(chance.blocked, chance.blocker, NOBODY)[rows],
                    steal_player=np.where(chance.stolen, chance.stealer, NOBODY)[rows],
                    foul_player=fouler[rows],
                    other_fouls=self.fouls_before[games[rows]] + chance.another[rows],
                    fta=chance.shots[rows], ftm=chance.free_throws_made[rows],
                    rebound=np.where(credited, fell, NOBODY)[rows],
                    rebound_player=np.where(offensive | defensive, chance.rebounder, NOBODY)[rows],
                    is_heave=chance.heave[rows],
                    home_five=self.lineup[games[rows], HOME], away_five=self.lineup[games[rows], AWAY],
                )  # fmt: skip
            self.fouls_before[games[chance.stopped]] += 1
        self.goes_on[games] = chance.stopped
        if self.later.rule is not None:
            self._count_fouls(self.later.rule, games, chance)

        # The ball stays with the offense or changes hands, which starts the other team's
        # possession: in transition, by the two teams' chance, where it was won in play.
        kept = chance.kept
        passed = ~kept
        self.began[games] = np.select(
            [
                offensive | team_offensive,
                kept,
                made | ((chance.shots > 0) & ~chance.last_missed),
                defensive,
                chance.stolen,
            ],
            [_OFFENSIVE_REBOUND, _DEAD_BALL, _MADE_SHOT, _DEFENSIVE_REBOUND, _LIVE_TURNOVER],
            default=_DEAD_BALL,
        )
        self.ball[games] = np.where(kept, offense, defense)
        self.fresh[games] = passed
        self.possessions[games[passed], defense[passed]] += 1
        flowing = self.later.flow
        if flowing is not None:
            # By how the possession began (H6), in place of one chance for both ways.
            assert self.stage3 is not None
            runs = drawn[:, _P_RUNS] if self.players is not None else self.stage3.random(count)
            self.running[games] = passed & (runs < flowing.runs[defense, self.began[games]])
        elif self.players is not None:
            self.running[games] = (
                passed & (defensive | chance.stolen) & (drawn[:, _P_RUNS] < self.players.runs[defense])
            )

    def _count_fouls(self, rule: penalty.Standings, games: np.ndarray, chance: _Chance) -> None:
        """Add a chance's fouls to the teams' toward the penalty: the defense's on a shot and off one,
        and a loose-ball foul by the offense. An offensive foul, which is a turnover, and a technical
        foul are no part of it, as ``swish.parsers.game_state`` counts them."""
        defense = chance.whistled.astype(np.int64) + chance.another
        offense = (chance.own & ~chance.turned).astype(np.int64)
        late = self.horn - self.ends[games] <= rule.late_seconds
        for team, fouls in ((chance.defense, defense), (chance.offense, offense)):
            self.team_fouls[games, team] += fouls
            self.late_fouls[games, team] += fouls * late


def play(
    game_id: str,
    rates: Rates,
    roster: Roster,
    rotation: Plan | Nights,
    games: int,
    tip: np.random.Generator,
    floor: np.random.Generator,
    *,
    players: Players | None = None,
    stage: int = 2,
    traced: int = 0,
    fouls_out: bool = True,
    held_subs: bool = False,
    stage3: np.random.Generator | None = None,
    later: Stage3 | None = None,
) -> Simulations:
    """One block of simulated games of a matchup.

    ``rotation`` is a plan every game follows, or the nights drawn for the block's games. With
    ``players`` each chance is drawn from the players' own rates, and without them from the
    league's, which ``rates`` holds either way. ``tip`` and ``floor`` are the block's streams of
    those names (``swish.simulator.seeds``). ``traced`` is how many of the block's first games have
    every chance written to a trace. With ``fouls_out`` off the plan is a real game's and is kept
    to: nobody is charged a sixth foul. With ``held_subs`` a change of the five waits for a dead
    ball. ``later`` is what stage 3's models say of the game (``swish.simulator.stage3``), and
    ``stage3`` the block's stream of that name, for the draws stage 3 adds.

    Raises SimulatorError where the rotation, the roster, the rates and the players don't fit each
    other, and where stage 3 is to draw and has no stream.
    """
    if games < 1:
        raise SimulatorError(f"A block has at least one game, and {games} were asked for.")
    if isinstance(rotation, Plan):
        fits(rotation, roster)
    elif rotation.games != games or rotation.active.shape[2] != roster.places:
        raise SimulatorError("The nights drawn aren't for this block's games and this roster's places.")
    elif (rotation.active & ~roster.held).any():
        raise SimulatorError("A place nobody has is in uniform in a game.")
    if rates.usage.shape != (2, roster.places):
        raise SimulatorError("The rates have a different number of places than the roster.")
    if players is not None and (players.places != roster.places or players.team_ids != roster.team_ids):
        raise SimulatorError("The players were laid out for another roster.")
    block = _Block(
        rates, roster, rotation, games, tip, floor, traced, fouls_out, players, held_subs, stage3, later
    )  # fmt: skip
    alive = np.arange(games)
    won_tip = tip.integers(0, 2, games)
    points: list[np.ndarray] = []
    possessions: list[np.ndarray] = []
    overtimes = np.zeros(games, dtype=np.int8)
    step = 0
    while alive.size:
        period = len(points) + 1
        if period <= QUARTERS:
            # The team that lost the tip has the ball to start the second and third quarters.
            starts_with = 1 - won_tip if period in (2, 3) else won_tip
        else:
            if period - QUARTERS > MOST_OVERTIMES:
                raise SimulatorError(
                    f"{alive.size} of the {games} simulated games of {game_id} are still tied after "
                    f"{MOST_OVERTIMES} overtimes. Under rates like these no game ends."
                )
            starts_with = tip.integers(0, 2, games)
            overtimes[alive] += 1
        steps = QUARTER_STEPS if period <= QUARTERS else OVERTIME_STEPS
        block.start_period(alive, starts_with)
        for within in range(steps):
            block.step(alive, step, float((within + 1) * STEP_SECONDS), opens=within == 0)
            step += 1
        block.end_period(alive, float(steps * STEP_SECONDS))
        points.append(block.points.copy())
        possessions.append(block.possessions.copy())
        if period >= QUARTERS:
            alive = alive[block.score[alive, HOME] == block.score[alive, AWAY]]
    if block.trace is not None and block.nights is not None:
        nights = block.nights.teams
        block.trace.planned = np.stack(
            [night.templates[night.template[:traced]] for night in nights], axis=2
        ).transpose(1, 0, 2, 3)
    return Simulations(
        game_id=game_id,
        stage=stage,
        roster=roster,
        stats=LOOP_STATS,
        lines=block.box,
        active=np.array(block.active, dtype=bool),
        started=block.started,
        points=block.score.astype(output.COUNT),
        overtimes=overtimes,
        periods=np.stack(points, axis=2),
        possessions=np.stack(possessions, axis=2),
        team_lines=block.team_lines,
        on_floor=np.stack(block.on_floor, axis=2),
        fouled_out_at=block.fouled_out_at,
        short_handed=block.short_handed,
        caps=block.nights.caps if block.nights is not None else None,
        emptied_at=block.emptied_at if block.nights is not None else None,
        planned=block.nights.planned() if block.nights is not None else None,
        trace=block.trace,
    )
