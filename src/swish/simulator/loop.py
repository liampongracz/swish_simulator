"""The loop: one block of simulated games, played chance by chance on the half-minute grid.

The design is in the Simulator tab, under "One simulated game", "The state it carries" and "Speed",
and the draws are the Possession model tab's. What was chosen here is in
docs/decisions/2026-12-11-the-loop-at-league-rates.md.

Every simulated game of a block is at the same step at the same moment, so each operation below
advances all of them. A period goes like this:

1. **The ball.** The first quarter starts with the team that won the tip, the second and third
   with the other, the fourth with the first again, and each overtime with a tip of its own.
2. **A step.** The plan sets the ten players for the half minute, anyone who has fouled out is
   replaced, and each of the ten is given the half minute. Then every game draws chances one
   after another until its next chance ends past the step. A chance is credited to the players on
   the floor when it ends, so one still running when a step ends finishes in the next.
3. **A chance.** Its length is drawn when it starts. When it ends, the draws of
   ``swish.simulator.rates`` say what happened, the box score and the score are added to, and the
   ball changes hands or stays after an offensive rebound.
4. **The horn.** The chance still running when the period ends counts for nothing, as in the
   play-by-play, where the chance the horn ends has no shot in it. Games tied after the fourth
   quarter play an overtime, and only those keep running.

**Fouls.** A foul is charged to a defender by the foul strengths, and the offense's own foul to the
player who lost the ball with it. His sixth is his last: he is charged no more, and from the next
step the teammate off the floor who has played the most takes his place. A team with nobody left to
send on keeps him out there, as the rule has it, and the game is marked short-handed. A replay is
the exception. Its rotation is the one a real game had, and a sixth foul would take a player off the
floor whom that game kept on it, so in a replay a player with five fouls is charged no more and the
foul goes to a teammate.

**What step S2 leaves for later steps.** The plan is the same in every simulated game: the rotation
model, game events and garbage time come at step S3. Every player's rates are the league's: his own,
the lineup tables and the swings of a night come at step S4. Nothing here depends on the score or
the clock within a period: that is stage 3.
"""

from dataclasses import dataclass, field

import numpy as np

from swish.simulator import output
from swish.simulator.errors import SimulatorError
from swish.simulator.output import COUNT, LOOP_STATS, TEAM_STATS, Simulations
from swish.simulator.rates import (
    DEAD_KEPT,
    DEFENSIVE,
    FREE_THROW_CASE,
    OFFENSIVE,
    TEAM_DEFENSIVE,
    TEAM_OFFENSIVE,
    TENTHS,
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
    STEP_SECONDS,
    Plan,
    Roster,
    fits,
)

_SEC, _PTS, _FGM, _FGA, _FG3M, _FG3A, _FTM, _FTA, _OREB, _DREB, _AST, _STL, _BLK, _TOV, _PF = range(
    len(LOOP_STATS)
)
_TEAM_OREB, _TEAM_DREB, _TEAM_TOV, _IN_PLAY = range(len(TEAM_STATS))

# The random numbers one chance uses, by their place among those drawn for it.
(
    _U_TEAM, _U_WHO, _U_TURNOVER, _U_LIVE, _U_OWN_FOUL, _U_STEALER, _U_TRIP, _U_TRIP_SHOTS, _U_KEEPS,
    _U_ZONE, _U_FOULED, _U_MAKE, _U_HELPED, _U_HELPER, _U_FIRST_SHOT, _, _, _U_REBOUND, _U_REBOUNDER,
    _U_FOULER, _U_OTHER_FOUL, _U_OTHER_FOULER, _U_TECHNICAL, _U_TECHNICAL_SHOOTER, _U_TECHNICAL_MADE,
) = range(25)  # fmt: skip
_DRAWS = 25

# How a chance starts and ends, as ref.codes has them, for the trace.
START_TYPES = (
    "period_start", "made_shot", "defensive_rebound", "live_turnover", "dead_ball", "offensive_rebound",
)  # fmt: skip
_PERIOD_START, _MADE_SHOT, _DEFENSIVE_REBOUND, _LIVE_TURNOVER, _DEAD_BALL, _OFFENSIVE_REBOUND = range(6)
END_TYPES = ("made_fg", "missed_fg", "turnover", "free_throws", "jump_ball", "period_end")
_MADE_FG, _MISSED_FG, _TURNOVER, _FREE_THROWS, _JUMP_BALL, _PERIOD_END = range(6)
NOBODY = -1
# No game has gone past six overtimes. A block still playing after this many was handed rates under
# which nobody scores, and is stopped.
MOST_OVERTIMES = 20


def _pick(strengths: np.ndarray, drawn: np.ndarray) -> np.ndarray:
    """One of five for each row, by the strengths in the row. A row with no strength at all gives
    the last: whoever asks must look at the row's total first."""
    below = np.cumsum(strengths, axis=1)
    return np.minimum((drawn[:, None] * below[:, -1:] >= below).sum(axis=1), ON_THE_FLOOR - 1)


@dataclass
class Trace:
    """The chances of the games traced, in the order they ended: one row for each, in the columns
    of core.chances, with a place where the table has a player and whole numbers where it has
    words. ``START_TYPES`` and ``END_TYPES`` name the two kinds, a rebound is one of
    ``swish.simulator.rates.REBOUND_OUTCOMES``, and ``NOBODY`` stands where there is none."""

    columns: tuple[str, ...] = (
        "game", "period", "offense", "start_seconds", "end_seconds", "start_type", "end_type",
        "starts_possession", "player", "zone", "shot_value", "is_made", "is_shooting_foul",
        "is_live_turnover", "assist_player", "block_player", "steal_player", "foul_player",
        "other_fouls", "fta", "ftm", "rebound", "rebound_player", "home_five", "away_five",
    )  # fmt: skip
    rows: dict[str, list[np.ndarray]] = field(default_factory=dict)

    def add(self, **columns: np.ndarray) -> None:
        for name in self.columns:
            self.rows.setdefault(name, []).append(np.asarray(columns[name]))

    def column(self, name: str) -> np.ndarray:
        """One column, over every chance traced."""
        parts = self.rows.get(name, [])
        return np.concatenate(parts) if parts else np.zeros(0)

    def __len__(self) -> int:
        return sum(len(part) for part in self.rows.get("game", []))


class _Block:
    """The state of a block of simulated games, as the Simulator tab lists it."""

    def __init__(
        self,
        rates: Rates,
        roster: Roster,
        plan: Plan,
        games: int,
        tip: np.random.Generator,
        floor: np.random.Generator,
        traced: int,
        fouls_out: bool,
    ) -> None:
        places = roster.places
        self.rates, self.roster, self.plan, self.games = rates, roster, plan, games
        self.tip, self.floor = tip, floor
        # The box score so far, by game, team, place and statistic. A player's seconds and fouls
        # are in it.
        self.box = np.zeros((games, 2, places, len(LOOP_STATS)), dtype=COUNT)
        self.team_lines = np.zeros((games, 2, len(TEAM_STATS)), dtype=COUNT)
        # On the floor, by game and team, and who is done for the night.
        self.lineup = np.zeros((games, 2, ON_THE_FLOOR), dtype=np.intp)
        self.done = np.zeros((games, 2, places), dtype=bool)
        # Who can be charged no further foul: with his sixth, or in a replay with his fifth.
        self.fouls_out = fouls_out
        self.most_fouls = FOULS_OUT if fouls_out else FOULS_OUT - 1
        self.closed = np.zeros((games, 2, places), dtype=bool)
        self.fouled_out_at = np.full((games, 2, places), -1, dtype=COUNT)
        self.short_handed = np.zeros(games, dtype=bool)
        # The possession: who has the ball, when the chance in play started and ends, in seconds
        # of the period, and whether it is the first chance of its possession.
        self.ball = np.zeros(games, dtype=np.intp)
        self.starts = np.zeros(games)
        self.ends = np.zeros(games)
        self.fresh = np.ones(games, dtype=bool)
        self.began = np.zeros(games, dtype=np.int8)
        # The period's points and possessions so far, by game and team.
        self.points = np.zeros((games, 2), dtype=COUNT)
        self.possessions = np.zeros((games, 2), dtype=COUNT)
        self.on_floor: list[np.ndarray] = []
        self.traced = min(traced, games)
        self.trace = Trace() if self.traced else None
        self.period = 0

    # --- the clock

    def lengths(self, count: int) -> np.ndarray:
        """How long each of ``count`` new chances takes, in seconds."""
        below = self.rates.lengths_below
        tenths = np.minimum(np.searchsorted(below, self.floor.random(count), side="right"), len(below) - 1)
        return tenths * (self.rates.scale / TENTHS)

    def start_period(self, alive: np.ndarray, starts_with: np.ndarray) -> None:
        self.period += 1
        self.points[:] = 0
        self.possessions[:] = 0
        self.ball[alive] = starts_with[alive]
        self.possessions[alive, self.ball[alive]] += 1
        self.fresh[alive] = True
        self.began[alive] = _PERIOD_START
        self.starts[alive] = 0.0
        self.ends[alive] = self.lengths(alive.size)

    def step(self, alive: np.ndarray, step: int, horn: float) -> None:
        """One half minute of every game still running: the ten players, then the chances that end
        before ``horn``, which is the step's end in seconds of the period."""
        fives = self.plan.at(step)
        on_floor = np.zeros((2, self.roster.places))
        for team in (HOME, AWAY):
            self.lineup[alive, team] = fives[team]
            self._replace(alive, team)
            five = self.lineup[alive, team]
            self.box[alive[:, None], team, five, _SEC] += STEP_SECONDS
            on_floor[team] = np.bincount(five.ravel(), minlength=self.roster.places) / self.games
        self.on_floor.append(on_floor)
        ending = alive[self.ends[alive] <= horn]
        while ending.size:
            self._chance(ending)
            self.starts[ending] = self.ends[ending]
            self.ends[ending] += self.lengths(ending.size)
            ending = ending[self.ends[ending] <= horn]

    def end_period(self, alive: np.ndarray, seconds: float) -> None:
        """The horn. In the league's share of periods a chance is left unfinished, and it counts
        for nothing. In the rest the period ended on a play, so the possession that play would
        have started never was."""
        unfinished = self.floor.random(alive.size) < self.rates.league.leftover
        never = alive[~unfinished & self.fresh[alive]]
        self.possessions[never, self.ball[never]] -= 1
        if self.trace is not None:
            cut = alive[unfinished]
            cut = cut[cut < self.traced]
            nobody = np.full(cut.size, NOBODY)
            none = np.zeros(cut.size, dtype=np.int64)
            self.trace.add(
                game=cut, period=np.full(cut.size, self.period), offense=self.ball[cut],
                start_seconds=self.starts[cut], end_seconds=np.full(cut.size, seconds),
                start_type=self.began[cut], end_type=np.full(cut.size, _PERIOD_END),
                starts_possession=self.fresh[cut], player=nobody, zone=nobody, shot_value=none,
                is_made=none.astype(bool), is_shooting_foul=none.astype(bool),
                is_live_turnover=none.astype(bool), assist_player=nobody, block_player=nobody,
                steal_player=nobody, foul_player=nobody, other_fouls=none, fta=none, ftm=none,
                rebound=nobody, rebound_player=nobody, home_five=self.lineup[cut, HOME],
                away_five=self.lineup[cut, AWAY],
            )  # fmt: skip

    # --- the rotation

    def _replace(self, alive: np.ndarray, team: int) -> None:
        """Give the place on the floor of anyone who has fouled out to the teammate off the floor
        who has played the most."""
        five = self.lineup[alive, team]
        out = self.done[alive[:, None], team, five]
        rows = np.flatnonzero(out.any(axis=1))
        if not rows.size:
            return
        games = alive[rows]
        five, out = five[rows], out[rows]
        each = np.arange(rows.size)
        free = (
            np.broadcast_to(self.roster.held[team], (rows.size, self.roster.places)) & ~self.done[games, team]
        )
        free[each[:, None], five] = False
        seconds = self.box[games, team, :, _SEC].astype(np.int64)
        for spot in range(ON_THE_FLOOR):
            # Whoever has played the most, and the lowest place among those level.
            order = np.where(free, seconds, -1)
            best = order.argmax(axis=1)
            found = out[:, spot] & (order[each, best] >= 0)
            five[found, spot] = best[found]
            free[each[found], best[found]] = False
            self.short_handed[games[out[:, spot] & ~found]] = True
        self.lineup[games, team] = five

    def _charge(self, games: np.ndarray, team: np.ndarray, five: np.ndarray, drawn: np.ndarray) -> np.ndarray:
        """Charge a foul to one of each row's five, by the foul strengths of those who can still be
        charged one. It gives the place charged, or ``NOBODY`` where none of the five could be."""
        strengths = (
            self.rates.fouling[team[:, None], five] * ~self.closed[games[:, None], team[:, None], five]
        )
        charged = strengths.sum(axis=1) > 0
        place = five[np.arange(games.size), _pick(strengths, drawn)]
        self._foul(games[charged], team[charged], place[charged])
        return np.where(charged, place, NOBODY)

    def _foul(self, games: np.ndarray, team: np.ndarray, place: np.ndarray) -> None:
        self.box[games, team, place, _PF] += 1
        last = self.box[games, team, place, _PF] >= self.most_fouls
        games, team, place = games[last], team[last], place[last]
        self.closed[games, team, place] = True
        if self.fouls_out:
            self.done[games, team, place] = True
            self.fouled_out_at[games, team, place] = self.box[games, team, place, _SEC]

    # --- one chance

    def _chance(self, games: np.ndarray) -> None:
        """What happened in the chance that just ended in each of ``games``."""
        rates, league = self.rates, self.rates.league
        count = games.size
        each = np.arange(count)
        drawn = self.floor.random((count, _DRAWS))
        offense = self.ball[games]
        defense = 1 - offense
        attackers = self.lineup[games, offense]
        defenders = self.lineup[games, defense]
        of_offense, of_defense = offense[:, None], defense[:, None]

        # Who ends it: nobody, for a turnover charged to the team or a ball lost with nothing
        # charged, or one of the five.
        team_turnover = drawn[:, _U_TEAM] < league.team_turnover
        lost = ~team_turnover & (drawn[:, _U_TEAM] < league.team_turnover + league.lost)
        his = ~(team_turnover | lost)
        spot = _pick(rates.usage[of_offense, attackers], drawn[:, _U_WHO])
        who = attackers[each, spot]

        # A turnover, and how: stolen, his own foul, or another dead ball.
        turned = his & (drawn[:, _U_TURNOVER] < rates.turnover[offense, who])
        stolen = turned & (drawn[:, _U_LIVE] < league.live)
        own_foul = (
            turned
            & ~stolen
            & (drawn[:, _U_OWN_FOUL] < league.offensive_foul)
            & ~self.closed[games, offense, who]
        )
        stealer = defenders[each, _pick(rates.stealing[of_defense, defenders], drawn[:, _U_STEALER])]

        # Sent to the line by a foul that wasn't on a shot.
        left = his & ~turned
        trip = left & (drawn[:, _U_TRIP] < rates.trip[offense, who])
        trip_shots = 1 + (drawn[:, _U_TRIP_SHOTS, None] >= rates.trip_shots_below[None, :-1]).sum(axis=1)
        keeps = trip & (drawn[:, _U_KEEPS] < league.trip_keeps)

        # A shot: the zone, a foul on it, and whether it goes in.
        shot = left & ~trip
        zone = np.minimum(
            (drawn[:, _U_ZONE, None] >= rates.zones_below[offense, who]).sum(axis=1),
            rates.zones_below.shape[-1] - 1,
        )
        three = zone >= 3
        fouled = shot & (drawn[:, _U_FOULED] < rates.shooting_foul[offense, who, zone])
        goes_in = np.where(
            fouled, rates.make_fouled[offense, who, three.astype(np.intp)], rates.make[offense, who, zone]
        )
        made = shot & (drawn[:, _U_MAKE] < goes_in)
        # A fouled attempt that misses is no field goal attempt.
        attempt = shot & ~(fouled & ~made)
        missed = attempt & ~made

        # An assist on a make, a block on a clean miss.
        assisted = made & (drawn[:, _U_HELPED] < rates.assisted[offense, who, zone])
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
        offensive, defensive = loose & (fell == OFFENSIVE), loose & (fell == DEFENSIVE)
        team_offensive, team_defensive = loose & (fell == TEAM_OFFENSIVE), loose & (fell == TEAM_DEFENSIVE)
        rebounder = np.where(
            fell == OFFENSIVE,
            attackers[each, _pick(rates.offensive_rebounding[of_offense, attackers], drawn[:, _U_REBOUNDER])],
            defenders[each, _pick(rates.defensive_rebounding[of_defense, defenders], drawn[:, _U_REBOUNDER])],
        )
        kept = keeps | offensive | team_offensive | (loose & (fell == DEAD_KEPT))

        # The box score.
        box = self.box
        points = np.where(made, np.where(three, 3, 2), 0) + free_throws_made
        box[games, offense, who, _FGA] += attempt
        box[games, offense, who, _FGM] += made
        box[games, offense, who, _FG3A] += attempt & three
        box[games, offense, who, _FG3M] += made & three
        box[games, offense, who, _FTA] += shots
        box[games, offense, who, _FTM] += free_throws_made
        box[games, offense, who, _TOV] += turned
        box[games, offense, who, _PTS] += points
        box[games, offense, assister, _AST] += assisted
        box[games, defense, blocker, _BLK] += blocked
        box[games, defense, stealer, _STL] += stolen
        box[games, offense, rebounder, _OREB] += offensive
        box[games, defense, rebounder, _DREB] += defensive
        self.points[games, offense] += points
        self.team_lines[games, offense, _TEAM_TOV] += team_turnover
        self.team_lines[games, offense, _TEAM_OREB] += team_offensive
        self.team_lines[games, defense, _TEAM_DREB] += team_defensive
        self.team_lines[games, offense, _IN_PLAY] += loose & (fell < DEAD_KEPT)

        # Fouls: the one that sent him to the line, the defense's others, and his own.
        fouler = np.full(count, NOBODY)
        whistled = np.flatnonzero(fouled | trip)
        if whistled.size:
            fouler[whistled] = self._charge(
                games[whistled], defense[whistled], defenders[whistled], drawn[whistled, _U_FOULER]
            )
        others = np.flatnonzero(drawn[:, _U_OTHER_FOUL] < league.other_fouls)
        if others.size:
            self._charge(games[others], defense[others], defenders[others], drawn[others, _U_OTHER_FOULER])
        self._foul(games[own_foul], offense[own_foul], who[own_foul])

        # A technical foul's free throw, for either team with even odds and any of its five.
        technical = np.flatnonzero(drawn[:, _U_TECHNICAL] < league.technicals)
        if technical.size:
            tenth = (drawn[technical, _U_TECHNICAL_SHOOTER] * 2 * ON_THE_FLOOR).astype(np.intp)
            side = np.where(tenth < ON_THE_FLOOR, offense[technical], defense[technical])
            shooter = self.lineup[games[technical], side, tenth % ON_THE_FLOOR]
            went_in = drawn[technical, _U_TECHNICAL_MADE] < league.technical_made
            box[games[technical], side, shooter, _FTA] += 1
            box[games[technical], side, shooter, _FTM] += went_in
            box[games[technical], side, shooter, _PTS] += went_in
            self.points[games[technical], side] += went_in

        if self.trace is not None:
            rows = np.flatnonzero(games < self.traced)
            if rows.size:
                end_type = np.select(
                    [made, missed, turned | team_turnover, trip | (fouled & ~made)],
                    [_MADE_FG, _MISSED_FG, _TURNOVER, _FREE_THROWS],
                    default=_JUMP_BALL,
                )
                credited = loose & (fell < DEAD_KEPT)
                self.trace.add(
                    game=games[rows], period=np.full(rows.size, self.period), offense=offense[rows],
                    start_seconds=self.starts[games[rows]], end_seconds=self.ends[games[rows]],
                    start_type=self.began[games[rows]], end_type=end_type[rows],
                    starts_possession=self.fresh[games[rows]],
                    player=np.where(his, who, NOBODY)[rows], zone=np.where(shot, zone, NOBODY)[rows],
                    shot_value=np.where(shot, np.where(three, 3, 2), 0)[rows], is_made=made[rows],
                    is_shooting_foul=fouled[rows], is_live_turnover=stolen[rows],
                    assist_player=np.where(assisted, assister, NOBODY)[rows],
                    block_player=np.where(blocked, blocker, NOBODY)[rows],
                    steal_player=np.where(stolen, stealer, NOBODY)[rows], foul_player=fouler[rows],
                    other_fouls=(drawn[:, _U_OTHER_FOUL] < league.other_fouls)[rows].astype(np.int64),
                    fta=shots[rows], ftm=free_throws_made[rows],
                    rebound=np.where(credited, fell, NOBODY)[rows],
                    rebound_player=np.where(offensive | defensive, rebounder, NOBODY)[rows],
                    home_five=self.lineup[games[rows], HOME], away_five=self.lineup[games[rows], AWAY],
                )  # fmt: skip
            self.began[games] = np.select(
                [
                    offensive | team_offensive,
                    kept,
                    made | ((shots > 0) & ~last_missed),
                    defensive,
                    stolen,
                ],
                [_OFFENSIVE_REBOUND, _DEAD_BALL, _MADE_SHOT, _DEFENSIVE_REBOUND, _LIVE_TURNOVER],
                default=_DEAD_BALL,
            )

        # The ball stays with the offense or changes hands, which starts the other team's possession.
        passed = ~kept
        self.ball[games] = np.where(kept, offense, defense)
        self.fresh[games] = passed
        self.possessions[games[passed], defense[passed]] += 1


def play(
    game_id: str,
    rates: Rates,
    roster: Roster,
    plan: Plan,
    games: int,
    tip: np.random.Generator,
    floor: np.random.Generator,
    *,
    stage: int = 2,
    traced: int = 0,
    fouls_out: bool = True,
) -> Simulations:
    """One block of simulated games of a matchup, every one following the plan.

    ``tip`` and ``floor`` are the block's streams of those names (``swish.simulator.seeds``).
    ``traced`` is how many of the block's first games have every chance written to a trace. With
    ``fouls_out`` off the plan is a real game's and is kept to: nobody is charged a sixth foul.

    Raises SimulatorError where the plan, the roster and the rates don't fit each other.
    """
    if games < 1:
        raise SimulatorError(f"A block has at least one game, and {games} were asked for.")
    fits(plan, roster)
    if rates.usage.shape != (2, roster.places):
        raise SimulatorError("The rates have a different number of places than the roster.")
    block = _Block(rates, roster, plan, games, tip, floor, traced, fouls_out)
    alive = np.arange(games)
    won_tip = tip.integers(0, 2, games)
    score = np.zeros((games, 2), dtype=np.int64)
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
            block.step(alive, step, float((within + 1) * STEP_SECONDS))
            step += 1
        block.end_period(alive, float(steps * STEP_SECONDS))
        points.append(block.points.copy())
        possessions.append(block.possessions.copy())
        score += block.points
        if period >= QUARTERS:
            alive = alive[score[alive, HOME] == score[alive, AWAY]]
    started = np.zeros((2, roster.places), dtype=bool)
    for team in (HOME, AWAY):
        started[team, plan.at(0)[team]] = True
    return Simulations(
        game_id=game_id,
        stage=stage,
        roster=roster,
        stats=LOOP_STATS,
        lines=block.box,
        active=np.broadcast_to(roster.held, (games, 2, roster.places)).copy(),
        started=np.broadcast_to(started, (games, 2, roster.places)).copy(),
        points=score.astype(output.COUNT),
        overtimes=overtimes,
        periods=np.stack(points, axis=2),
        possessions=np.stack(possessions, axis=2),
        team_lines=block.team_lines,
        on_floor=np.stack(block.on_floor, axis=2),
        fouled_out_at=block.fouled_out_at,
        short_handed=block.short_handed,
        trace=block.trace,
    )
