"""Scoring the penalty: step 3.2 of the possession model, on games held out.

The design is in the Possession model tab, under "Build steps and tests": the step is judged by free
throws by quarter. Each game's context is built from what was known at the run's cutoff, and the
game's own chances are then read, each with the defense's standing toward the penalty as it began. At
stage 2 a chance has a foul not on a shot by the five on the floor, the two teams and the crew, and
one share of such fouls ends at the line, whatever the standing. H3 has both by the standing
(``swish.models.penalty``). What was found is in
docs/decisions/2026-12-22-the-penalty-and-the-late-game.md.

- ``PENALTY``, by which the step is judged with the next: what each chance's foul not on a shot was,
  by log loss: none, one that the chance went on after, or one that ended it at the line.
- ``FREE_THROWS``: the free throws such fouls gave each team in each quarter, by absolute error, an
  overtime with the fourth.
- ``FOUL``, whether a chance had one at all, and ``LINE``, whether one that did ended at the line:
  the two that ``PENALTY`` is made of.
- ``SHOOTING`` and ``OTHERS``, what the clock adds, by log loss: whether a try drew a shooting foul
  against stage 2, and whether a chance had one not on a shot against the standing alone.

What was expected and what happened are counted by the standing and by the quarter. The league's rates of
a period's last two minutes hold the fouls on purpose of the ends of games, so by themselves they
expect too many free throws in the first three quarters and too few in the fourth. ``REST`` counts the
free throws by the quarter again as the simulator has them with the late game (E7) drawn too: the
first three quarters' last two minutes at rates of their own, the fourth's and an overtime's at those of
the rest of a period, and the spots a defense may foul on purpose in left out, which
``swish.backtest.late_game`` scores. A heave and garbage time are left out, as H3 leaves them out. H3's
k is scored under each value of it.
"""

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.draws import only
from swish.backtest.flow import (
    STAGE_2,
    Flowed,
    add_rows,
    beside_of,
    by_game,
    chance_given,
    day_after,
    expect,
    games_to_score,
    laid_fives,
    losses_of,
    registries,
)
from swish.backtest.matchups import Ended, fouled_on, laid_ended
from swish.common import FeaturesSettings
from swish.features import Context, Registry, context_from, read_registry
from swish.features.known import Known
from swish.features.late_game import FOUL_MARGINS, FOUL_SECONDS
from swish.features.offense import garbage_time_rule
from swish.models import laid_out, other_fouls, penalty, referees, team_fouls
from swish.models.flow import START_TYPES
from swish.models.other_fouls import PENALTY_FREE_THROWS, OtherFouls
from swish.models.penalty import Standings
from swish.simulator.players import Players, ids_of, players_of
from swish.simulator.rotation import AWAY, HOME, QUARTERS, Roster

FOUL, LINE = "a foul not on a shot", "at the line after one"
PENALTY, FREE_THROWS = "the penalty", "free throws from one, by the quarter"
SHOOTING, OTHERS = "a shooting foul, by the clock", "a foul not on a shot, by the clock"
SCORED = (FOUL, LINE, PENALTY, FREE_THROWS, SHOOTING, OTHERS)
REST = "the same with the late game drawn apart"
# What stage 2 draws a foul not on a shot from: the players' rates (C6, D7), the team's (E5) and the
# crew's (G5).
FOULS_FROM = ("C6", "D7", "E5", "G5")
STAGE = 3
KS = (200.0, 500.0, 1000.0)
K = "k"


@dataclass
class Standing:
    """One game's chances as arrays, a row for each of ``queries.STANDINGS_PLAYED``: which side had the
    ball, the fives by the models' places, the margin, the clock, how the chance began and ended, and
    the fouls before it and in it. ``fouled`` says whether it had a foul not on a shot, ``sent`` whether
    one ended it at the line, ``quick`` how many seconds after its start the first came, and ``spent`` how
    many seconds after it the next chance began or the horn went."""

    period: np.ndarray
    offense: np.ndarray
    five: np.ndarray
    against: np.ndarray
    placed: np.ndarray
    margin: np.ndarray
    left: np.ndarray
    left_after: np.ndarray
    first: np.ndarray
    start: np.ndarray
    horn: np.ndarray
    heave: np.ndarray
    garbage: np.ndarray
    sent: np.ndarray
    shots: np.ndarray
    fouls: np.ndarray
    late: np.ndarray
    fouled: np.ndarray
    quick: np.ndarray
    spent: np.ndarray


def laid_standings(
    played: Sequence[Sequence[Any]], home_team: int, away_team: int
) -> tuple[Standing, Roster]:
    """A game's rows as arrays, and the roster of everyone in them."""
    roster, five, against, _, placed = laid_fives(
        [(int(row[2]), row[3], row[4], None) for row in played], home_team, away_team
    )

    def numbers(column: int) -> np.ndarray:
        return np.array([float(row[column]) for row in played])

    def counts(column: int) -> np.ndarray:
        return np.array([int(row[column]) for row in played], dtype=np.int64)

    def flags(column: int) -> np.ndarray:
        return np.array([bool(row[column]) for row in played], dtype=bool)

    sent = flags(13)
    return Standing(
        period=counts(1),
        offense=np.array([AWAY if int(row[2]) == away_team else HOME for row in played], dtype=np.intp),
        five=five, against=against, placed=placed, margin=counts(5), left=numbers(6),
        left_after=numbers(7), first=counts(8) == 1,
        start=np.array([START_TYPES.index(row[9]) for row in played], dtype=np.intp),
        horn=np.array([row[10] == "period_end" for row in played], dtype=bool), heave=flags(11),
        garbage=flags(12), sent=sent, shots=np.where(sent, counts(14), 0), fouls=counts(15),
        late=counts(16), fouled=(counts(17) > 0) | sent,
        quick=np.array([np.inf if row[18] is None else float(row[18]) for row in played]),
        spent=numbers(19),
    ), roster  # fmt: skip


@dataclass(frozen=True)
class Fouling:
    """What stage 2 draws a foul not on a shot from in one game: the players' rates by place, what the
    defense and the crew add to the log odds of one by the side with the ball, and the share of them
    that end at the line."""

    given: OtherFouls
    more: np.ndarray
    line: float

    def chances(self, rows: Standing, at: np.ndarray, more: np.ndarray | float = 0.0) -> np.ndarray:
        """The chance that each chance of ``at`` has one, with ``more`` added to its log odds."""
        added = self.more[rows.offense[at]] + more
        return other_fouls.foul_chance(self.given, rows.five[at], rows.against[at], added)


def fouling_of(context: Context, roster: Roster) -> Fouling | None:
    """What a game's context has of the fouls not on a shot, or None where it has no league rate."""
    given = other_fouls.other_fouls_of(context, ids_of(roster))
    if given is None:
        return None
    more = np.zeros(2)
    teams, crew = team_fouls.team_fouls(context), referees.crew(context)
    for side in (HOME, AWAY):
        if teams is not None:
            more[side] += team_fouls.more_other_fouls(teams, roster.team_ids[1 - side])
        if crew is not None:
            more[side] += referees.more_other_fouls(crew)
    return Fouling(given, more, other_fouls.to_the_line(given))


def standing_of(
    given: Standings, rows: Standing, at: np.ndarray, *, apart: bool = False
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The fouls each defense had to give in the chances of ``at``, what that adds to the log odds of a
    foul not on a shot, and the chance that one ends at the line, as the loop reads them."""
    give, more, line = np.zeros(at.size, dtype=np.int64), np.zeros(at.size), np.zeros(at.size)
    for period in np.unique(rows.period[at]):
        mine = rows.period[at] == period
        here = at[mine]
        left = rows.left[here]
        give[mine] = penalty.to_give(given, int(period), left, rows.fouls[here], rows.late[here])
        more[mine] = penalty.more_fouls(given, int(period), left, give[mine], apart)
        line[mine] = penalty.to_the_line(given, int(period), left, give[mine], apart)
    return give, more, line


def of_three(fouled: np.ndarray, sent: np.ndarray, has_one: np.ndarray, at_line: np.ndarray) -> np.ndarray:
    """The chance given to what each chance's foul was: none, one it went on after or one that ended it
    at the line. ``has_one`` is the chance of any and ``at_line`` of the last."""
    found: np.ndarray = np.where(sent, at_line, np.where(fouled, has_one - at_line, 1 - has_one))
    return found


def quarter_of(period: int) -> str:
    """How the tables name a period."""
    return ("first", "second", "third", "fourth and overtime")[min(period, QUARTERS) - 1] + " quarter"


def stretch_named(period: int, stretch: int) -> str:
    """How the tables name four minutes of a quarter, or an overtime."""
    if period > QUARTERS:
        return "an overtime"
    quarter = ("first", "second", "third", "fourth")[period - 1]
    return f"{period}: {quarter} quarter, minutes {4 * stretch + 1} to {4 * stretch + 4}"


def _by_stretch(period: np.ndarray, left: np.ndarray) -> list[tuple[str, np.ndarray]]:
    """The chances of each stretch of the clock, by its name."""
    found = []
    for one in np.unique(period):
        mine = period == one
        stretch = penalty.stretch_of(int(one), left)
        found += [
            (stretch_named(int(one), int(at)), mine & (stretch == at)) for at in np.unique(stretch[mine])
        ]
    return found


def score_clock(flowed: Flowed, day: date, rows: Ended, players: Players, given: Standings) -> None:
    """Score what the clock adds to the shooting fouls on one game's tries, against stage 2's."""
    at = np.flatnonzero(rows.value > 0)
    if not at.size:
        return
    period, left, fouled = rows.period[at], rows.left[at], rows.fouled[at]
    more = np.zeros(at.size)
    for one in np.unique(period):
        mine = period == one
        more[mine] = penalty.more_shooting(given, int(one), left[mine])
    beside = beside_of(players, rows.shooter, rows.five)
    usual = fouled_on(rows, at, players, beside)
    moved = fouled_on(rows, at, players, beside, more=more)
    losses = [losses_of(chance_given(one, fouled)) for one in (moved, usual)]
    add_rows(flowed.draws[SHOOTING, None], day, np.column_stack(losses), at.size)
    for shown, which in _by_stretch(period, left):
        expect(flowed, SHOOTING, shown, moved[which], usual[which], fouled[which])


def _score_others(
    flowed: Flowed, day: date, rows: Standing, at: np.ndarray, fouling: Fouling, given: Standings
) -> None:
    """Score what the clock adds to the fouls not on a shot, against the standing alone."""
    alone = replace(given, by_clock=np.zeros_like(given.by_clock))
    moved, usual = (fouling.chances(rows, at, standing_of(one, rows, at)[1]) for one in (given, alone))
    fouled = rows.fouled[at]
    losses = [losses_of(chance_given(one, fouled)) for one in (moved, usual)]
    add_rows(flowed.draws[OTHERS, None], day, np.column_stack(losses), at.size)
    for shown, which in _by_stretch(rows.period[at], rows.left[at]):
        expect(flowed, OTHERS, shown, moved[which], usual[which], fouled[which])


def _spot(give: int, late: bool) -> str:
    fouls = "in it" if give == 0 else f"{give} to give"
    return f"{'last two minutes' if late else 'before them'}, {fouls}"


def score_penalty(
    flowed: Flowed, day: date, rows: Standing, fouling: Fouling, given: Standings, value: float, own: bool
) -> None:
    """Score the fouls not on a shot of one game by the defense's standing, against stage 2's."""
    at = np.flatnonzero(rows.placed & ~rows.heave & ~rows.garbage)
    if not at.size:
        return
    give, more, line = standing_of(given, rows, at)
    usual, moved = fouling.chances(rows, at), fouling.chances(rows, at, more)
    fouled, sent = rows.fouled[at], rows.sent[at]
    add_rows(
        flowed.draws[FOUL, value],
        day,
        np.column_stack([losses_of(chance_given(one, fouled)) for one in (moved, usual)]),
        at.size,
    )
    flat = np.full(at.size, fouling.line)
    if fouled.any():
        both = [losses_of(chance_given(one, sent)[fouled]) for one in (line, flat)]
        add_rows(flowed.draws[LINE, value], day, np.column_stack(both), int(fouled.sum()))
    whole = [
        losses_of(of_three(fouled, sent, has_one, has_one * share))
        for has_one, share in ((moved, line), (usual, flat))
    ]
    add_rows(flowed.draws[PENALTY, value], day, np.column_stack(whole), at.size)
    # The free throws by the quarter: two for each such trip, but a few.
    shots = [PENALTY_FREE_THROWS * has_one * share for has_one, share in ((moved, line), (usual, flat))]
    quarters = np.minimum(rows.period[at], QUARTERS)
    for side in (HOME, AWAY):
        for quarter in range(1, QUARTERS + 1):
            mine = (rows.offense[at] == side) & (quarters == quarter)
            if not mine.any():
                continue
            taken = float(rows.shots[at][mine].sum())
            expected = [float(one[mine].sum()) for one in shots]
            flowed.draws[FREE_THROWS, value].add_losses(
                day, abs(expected[0] - taken), abs(expected[1] - taken), 1
            )
            if own:
                kept = flowed.by[FREE_THROWS, quarter_of(quarter)]
                kept.rows += 1
                kept.players += expected[0]
                kept.league += expected[1]
                kept.happened += int(taken)
    if own:
        _score_others(flowed, day, rows, at, fouling, given)
        _count_the_rest(flowed, rows, fouling, given, at)
        late = rows.left[at] <= given.late_seconds
        for is_late in (False, True):
            for to_give in range(penalty.MOST_TO_GIVE + 1):
                mine = (late == is_late) & (give == to_give)
                if mine.any():
                    shown = _spot(to_give, is_late)
                    expect(flowed, FOUL, shown, moved[mine], usual[mine], fouled[mine])
                    if (mine & fouled).any():
                        mine = mine & fouled
                        expect(flowed, LINE, shown, line[mine], flat[mine], sent[mine])


def _count_the_rest(
    flowed: Flowed, rows: Standing, fouling: Fouling, given: Standings, at: np.ndarray
) -> None:
    """Count the free throws by the quarter as the simulator has them with the late game on."""
    margin = rows.margin[at]
    chased = np.any([(margin >= low) & (margin <= high) for low, high in FOUL_MARGINS], axis=0)
    chased &= (rows.period[at] >= QUARTERS) & (rows.left[at] <= FOUL_SECONDS)
    at = at[~chased]
    _, more, line = standing_of(given, rows, at, apart=True)
    moved, usual = fouling.chances(rows, at, more) * line, fouling.chances(rows, at) * fouling.line
    quarters = np.minimum(rows.period[at], QUARTERS)
    for side in (HOME, AWAY):
        for quarter in range(1, QUARTERS + 1):
            mine = (rows.offense[at] == side) & (quarters == quarter)
            if mine.any():
                kept = flowed.by[REST, quarter_of(quarter)]
                kept.rows += 1
                kept.players += PENALTY_FREE_THROWS * float(moved[mine].sum())
                kept.league += PENALTY_FREE_THROWS * float(usual[mine].sum())
                kept.happened += int(rows.shots[at][mine].sum())


@dataclass(frozen=True)
class PenaltySettings:
    """The registries a walk builds: ``stage_2`` with everything stage 2's draws read, and H3 under each
    value of its k. ``own`` is the registry's own k."""

    stage_2: Registry
    penalties: Mapping[float, Registry]
    own: float


def penalty_settings(features: FeaturesSettings, ks: Sequence[float] = KS) -> PenaltySettings:
    """What to walk: every value of H3's k, with the registry's own among them."""
    penalties, own = registries(features, ("H3",), K, ks)
    return PenaltySettings(read_registry(only(features, STAGE_2)), penalties, own)


def walk_penalty(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    settings: PenaltySettings,
    *,
    every: int = 1,
    holdout: bool = False,
) -> Flowed:
    """Score step 3.2 on every ``every``-th finished regular season game from ``first`` to ``last``,
    date by date, each from its context at the run's cutoff. ``db`` is a connection from
    ``swish.db.read_copy``. A date's chances are read only once its contexts are built.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``.
    """
    flowed = Flowed(run)
    fits: dict[Hashable, Any] = {}
    for game_date, by_cutoff in sorted(games_to_score(db, first, last, flowed, every, holdout).items()):
        given: dict[str, tuple[Context, dict[float, Standings | None]]] = {}
        for cutoff, game_ids in sorted(by_cutoff.items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    given[game_id] = (
                        context_from(known, settings.stage_2, game_id, stage=STAGE),
                        {
                            value: penalty.standings_of(context_from(known, registry, game_id, stage=STAGE))
                            for value, registry in settings.penalties.items()
                        },
                    )
        with Known(db, day_after(game_date)) as known:
            asks = [sorted(given), *garbage_time_rule()]
            played = by_game(known.rows(queries.STANDINGS_PLAYED, asks))
            ended = by_game(known.rows(queries.GUARDED_PLAYED, asks))
        flowed.dates += 1
        for game_id, (context, penalties) in sorted(given.items()):
            flowed.games += 1
            if game_id not in played:
                flowed.without_chances += 1
                continue
            rows, roster = laid_standings(
                played[game_id], context.game.home_team_id, context.game.away_team_id
            )
            flowed.short_handed += int((~rows.placed).sum())
            fouling = fouling_of(context, roster)
            if fouling is None or None in penalties.values():
                flowed.without_numbers += 1
                continue
            for value, one in penalties.items():
                if one is not None:
                    score_penalty(flowed, game_date, rows, fouling, one, value, value == settings.own)
            own = penalties[settings.own]
            if own is not None and game_id in ended and laid_out.lay_out(context, (0,)) is not None:
                tries, everyone, _ = laid_ended(
                    ended[game_id], context.game.home_team_id, context.game.away_team_id
                )
                score_clock(flowed, game_date, tries, players_of(context, everyone), own)
    return flowed
