"""Scoring the late game: step 3.3 of the possession model, on games held out.

The design is in the Possession model tab, under "Build steps and tests": the step is judged by the
scoring of the end of close games. Each game's context is built from what was known at the run's cutoff,
and the game's own chances are then read and scored twice: with step 3.3 (E7) in, and with what the
simulator has without it. What was found is in
docs/decisions/2026-12-22-the-penalty-and-the-late-game.md.

- ``FOULS``: what the foul not on a shot was in each chance of a game's last two minutes that a defense
  may foul on purpose, by log loss: none, one the chance went on after, or one that ended it at the
  line. Without the step it is the penalty's (H3), whose rates of the last two minutes hold the
  fouls on purpose whatever the margin.
- ``PACE``: the seconds each team's first chances of the last five minutes took, on average over the
  game, by absolute error, those with more than a shot clock left. Without it they are the
  league's usual ones for how the chance began, at the two teams' pace (H6), as the simulator draws
  them.
- ``REST``: the same of the rest of the game, by the quarter, and in the fourth by the margin.
- ``TWO``: whether a possession that began with 28 to 48 seconds left in one of the first three quarters
  ended its first chance with 26 or more left, by log loss. Without it that is how often the league's
  chances are over by then, at the two teams' pace.
- ``ENDS``: how a game's last chances ended, those that began with less than a shot clock left and
  weren't fouled on purpose, by log loss: cut by the horn, in a heave, or in play. The end of a
  period (H7) has it by the seconds left alone, and with the late game drawn by the margin too.

Each is the league's table, scored alone (a value of None). ``FOULS``, ``PACE`` and ``TWO`` are also
scored with each team's ratio, its coach's habit, under each value of E7's k and with the whole of the
ratio used, whatever the registry's ``coach_weight``. ``COACHED`` sets the second against the first,
over the chances a coach has a say in. The parts are judged apart, and so is the coach.

What was expected and what happened are counted by the margin and the seconds left, with how much of the
seconds left the last chances that ended in play used, up to the start of the next chance as H7 has it,
and the free throws of the last two minutes, all by the league's tables alone, and the fouls on purpose
by the coach's ratio too. Garbage time is in none of it.
"""

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.draws import only
from swish.backtest.flow import (
    Flowed,
    add_rows,
    by_game,
    chance_given,
    day_after,
    expect,
    games_to_score,
    losses_of,
    past_the_horn,
    registries,
)
from swish.backtest.penalty import STAGE_2 as FOULS_FROM
from swish.backtest.penalty import (
    Fouling,
    Standing,
    fouling_of,
    laid_standings,
    of_three,
    quarter_of,
    standing_of,
)
from swish.common import FeaturesSettings
from swish.features import Context, Registry, context_from, read_registry
from swish.features.known import Known
from swish.features.late_game import EARLY_QUARTERS, SHOT_CLOCK
from swish.features.late_game import LateGame as LateGameTable
from swish.features.offense import garbage_time_rule
from swish.models import flow, late_game, penalty
from swish.models.flow import START_TYPES, Ends, Flow
from swish.models.late_game import LateGame
from swish.models.other_fouls import PENALTY_FREE_THROWS
from swish.models.penalty import Standings
from swish.simulator.league import count_rates
from swish.simulator.rotation import AWAY, HOME, QUARTERS

FOULS, PACE = "fouls in the last two minutes", "the pace of the last five minutes"
REST = "the pace of the rest of the game"
TWO, ENDS = "two-for-ones", "how a game's last chances end"
JUDGED = (FOULS, PACE, REST, TWO, ENDS)
# Those the coach has no say in, which are scored with the league's table alone.
OF_THE_LEAGUE = (REST, ENDS)
# Each with the coach's ratio, against the league's table alone.
COACHED = {
    FOULS: "fouls on purpose, by the coach",
    PACE: "the pace of a team ahead, by the coach",
    TWO: "two-for-ones, by the coach",
}
SCORED = (*JUDGED, *COACHED.values())
STAGE = 3
KS = (3.0, 5.0, 10.0, 20.0)
K = "k"
_FREE_THROWS, _USED = "free throws of the last two minutes", "share of the seconds left used"


@dataclass(frozen=True)
class LateSettings:
    """The registries a walk builds: ``others`` with everything the step is scored on top of, and E7
    under each value of its k. ``own`` is the registry's own k."""

    others: Registry
    tactics: Mapping[float, Registry]
    own: float


def late_settings(features: FeaturesSettings, ks: Sequence[float] = KS) -> LateSettings:
    """What to walk: every value of E7's k, with the registry's own among them."""
    tactics, own = registries(features, ("E7",), K, ks)
    return LateSettings(read_registry(only(features, (*FOULS_FROM, "H3", "H6", "H7"))), tactics, own)


@dataclass(frozen=True)
class Known4:
    """What one game's contexts gave before it was played. ``tactics`` has the late game under each
    value of its k, and the league's alone under None. ``usual`` are the seconds of the league's first
    chances by how each began."""

    context: Context
    standings: Standings
    flow: Flow
    ends: Ends
    tactics: dict[float | None, LateGame]
    usual: Mapping[str, float]


def _known(known: Known, settings: LateSettings, game_id: str) -> tuple[Context, Known4 | None]:
    """Everything one game's scores start from, or None beside its context where a part is missing."""
    context = context_from(known, settings.others, game_id, stage=STAGE)
    teams = context.game.home_team_id, context.game.away_team_id
    standings, flowing, ends = penalty.standings_of(context), flow.flow(context), flow.ends_of(context)
    tactics: dict[float | None, LateGame] = {}
    usual: Mapping[str, float] = {}
    for value, registry in settings.tactics.items():
        late = context_from(known, registry, game_id, stage=STAGE)
        one, table = late_game.late_game_of(late, teams, coach_weight=1.0), late.table("E7", LateGameTable)
        if one is not None and table is not None:
            tactics[value] = one
            tactics[None] = late_game.of_the_league(one)
            usual = table.usual_seconds
    if standings is None or flowing is None or ends is None or not tactics:
        return context, None
    return context, Known4(context, standings, flowing, ends, tactics, usual)


def _band(numbers: tuple[int, int]) -> str:
    """How the tables name a band of margins."""
    low, high = numbers
    if low == high:
        return "tied" if low == 0 else f"{'ahead' if low > 0 else 'behind'} by {abs(low)}"
    ends = f"{min(abs(low), abs(high))} to {max(abs(low), abs(high))}"
    return f"{'ahead' if low > 0 else 'behind'} by {ends}"


def _within(margins: np.ndarray, bands: np.ndarray) -> list[tuple[str, np.ndarray]]:
    """Which margins are in each band, by its name."""
    return [(_band((int(low), int(high))), (margins >= low) & (margins <= high)) for low, high in bands]


def score_fouls(
    flowed: Flowed, day: date, rows: Standing, fouling: Fouling, given: Known4, own: float
) -> None:
    """Score the fouls of a game's last two minutes, on purpose and not."""
    league = given.tactics[None]
    near = (rows.period >= QUARTERS) & (rows.left <= league.foul_seconds) & rows.placed & ~rows.garbage
    at = np.flatnonzero(near & (late_game.on_purpose(league, 1 - rows.offense, rows.margin, rows.left) > 0))
    if not at.size:
        return
    defense, margin, left = 1 - rows.offense[at], rows.margin[at], rows.left[at]
    fouled, sent = rows.fouled[at], rows.sent[at]
    give, more, line = standing_of(given.standings, rows, at)
    alone = fouling.chances(rows, at, more)
    before = losses_of(of_three(fouled, sent, alone, alone * line))
    # A chance that isn't fouled on purpose has the league's fouls of the spot, and one that is goes on
    # after a foul that gives no free throws, with the defense in the penalty from then on.
    _, _, apart = standing_of(given.standings, rows, at, apart=True)
    chased, _ = late_game.more_fouls(league, margin, left, fouling.given.fouls)
    later = fouling.chances(rows, at, chased)
    again = late_game.again(league, left)
    into = again + (1 - again) * later * given.standings.apart_line[0, 0]
    after = np.where(give == 0, 1.0, into)
    quick = rows.quick[at] <= league.quick_seconds
    usual = late_game.on_purpose(league, defense, margin, left)
    for value, one in given.tactics.items():
        does = late_game.on_purpose(one, defense, margin, left)
        has_one, at_line = does + (1 - does) * later, does * after + (1 - does) * later * apart
        losses = losses_of(of_three(fouled, sent, has_one, at_line))
        add_rows(flowed.draws[FOULS, value], day, np.column_stack([losses, before]), at.size)
        if value is not None:
            both = [losses_of(chance_given(each, quick)) for each in (does, usual)]
            add_rows(flowed.draws[COACHED[FOULS], value], day, np.column_stack(both), at.size)
        if value in (None, own):
            for name, inside in _within(margin, one.foul_margins):
                for low, high in zip(one.foul_left, (*one.foul_left[1:], one.foul_seconds + 1), strict=True):
                    mine = inside & (left >= low) & (left < high)
                    if not mine.any():
                        continue
                    shown = f"{name}, from {low:g} left"
                    if value is None:
                        expect(flowed, FOULS, shown, has_one[mine], alone[mine], fouled[mine])
                    else:
                        expect(flowed, COACHED[FOULS], shown, does[mine], usual[mine], quick[mine])
        if value is None:
            kept = flowed.by[_FREE_THROWS, "a game"]
            kept.rows += 1
            kept.players += PENALTY_FREE_THROWS * float(at_line.sum())
            kept.league += PENALTY_FREE_THROWS * float((alone * line).sum())
            kept.happened += int(rows.shots[at].sum())


def score_pace(flowed: Flowed, day: date, rows: Standing, given: Known4) -> None:
    """Score how long the first chances of a game took, those of the last five minutes and the rest by
    the quarter. One fouled on purpose, one the horn cut and a heave are left out."""
    league = given.tactics[None]
    last = rows.period >= QUARTERS
    counted = rows.first & ~(last & rows.garbage) & ~rows.heave & ~rows.horn & (rows.left > SHOT_CLOCK)
    late = last & (rows.left <= league.late_seconds)
    counted &= ~late | (rows.quick > league.quick_seconds)
    teams = given.context.game.home_team_id, given.context.game.away_team_id
    usual = np.array(
        [
            [
                given.usual.get(start, 0.0)
                * flow.length_scale(given.flow, teams[side], teams[1 - side], start)
                for start in START_TYPES
            ]
            for side in (HOME, AWAY)
        ]
    )[rows.offense, rows.start]
    # The last five minutes are one stretch, and each quarter before them another.
    stretches = [(PACE, late), *((REST, ~late & (rows.period == one)) for one in range(1, QUARTERS + 1))]
    for name, stretch in stretches:
        for side in (HOME, AWAY):
            at = np.flatnonzero(counted & stretch & (rows.offense == side) & (usual > 0))
            if at.size:
                _score_seconds(flowed, day, rows, given, name, at, usual[at])


def _score_seconds(
    flowed: Flowed, day: date, rows: Standing, given: Known4, name: str, at: np.ndarray, base: np.ndarray
) -> None:
    """Score the seconds one team's first chances ``at`` took between them. ``base`` are the usual ones."""
    took, period = (rows.left - rows.left_after)[at], rows.period[at]
    sides, margin, left = rows.offense[at], rows.margin[at], rows.left[at]
    league = given.tactics[None]
    alone = base * late_game.pace(league, period, sides, margin, left)
    ahead = margin > 0
    for value, one in given.tactics.items():
        if name in OF_THE_LEAGUE and value is not None:
            continue
        expected = base * late_game.pace(one, period, sides, margin, left)
        flowed.draws[name, value].add_losses(
            day, abs(float((expected - took).sum())), abs(float((base - took).sum())), at.size
        )
        if value is not None and ahead.any():
            flowed.draws[COACHED[name], value].add_losses(
                day, abs(float((expected - took)[ahead].sum())), abs(float((alone - took)[ahead].sum())),
                int(ahead.sum()),
            )  # fmt: skip
        if value is not None:
            continue
        if name == REST:
            quarter = quarter_of(int(period[0]))
            if period[0] in EARLY_QUARTERS:
                shown = [(quarter, np.ones(at.size, dtype=bool))]
            else:
                bands = one.fourth_margins
                held = np.clip(margin, bands[0, 0], bands[-1, 1])
                shown = [(f"{quarter}, {words}", mine) for words, mine in _within(held, bands)]
                # The bands at either end have every wider margin too.
                for end in (0, -1):
                    shown[end] = (f"{shown[end][0]} or more", shown[end][1])
        else:
            shown = _within(margin, one.pace_margins)
        for words, mine in shown:
            if mine.any():
                kept = flowed.by[name, words]
                kept.rows += int(mine.sum())
                kept.players += float(expected[mine].sum())
                kept.league += float(base[mine].sum())
                kept.happened += float(took[mine].sum())  # type: ignore[assignment]


def score_twos(flowed: Flowed, day: date, rows: Standing, given: Known4, past: np.ndarray) -> None:
    """Score whether each possession that could have gone for two did. ``past`` is how often the
    league's chances of each start run past each tenth of a second."""
    league = given.tactics[None]
    at = np.flatnonzero(
        rows.first & (rows.period < QUARTERS) & ~rows.heave & late_game.may_go_for_two(league, rows.left)
    )
    if not at.size:
        return
    teams = given.context.game.home_team_id, given.context.game.away_team_id
    scales = np.array(
        [[flow.length_scale(given.flow, teams[side], teams[1 - side], start) for start in START_TYPES]
         for side in (HOME, AWAY)]
    )  # fmt: skip
    side, start, left = rows.offense[at], rows.start[at], rows.left[at]
    tenths = np.rint((left - league.taken_left) / scales[side, start] * 10).astype(int)
    before = 1 - past[start, np.clip(tenths, 0, past.shape[1] - 1)]
    went = rows.left_after[at] >= league.taken_left
    alone = late_game.goes_for_two(league, side, left)
    for value, one in given.tactics.items():
        does = late_game.goes_for_two(one, side, left)
        both = [losses_of(chance_given(each, went)) for each in (does, before)]
        add_rows(flowed.draws[TWO, value], day, np.column_stack(both), at.size)
        if value is not None:
            both = [losses_of(chance_given(each, went)) for each in (does, alone)]
            add_rows(flowed.draws[COACHED[TWO], value], day, np.column_stack(both), at.size)
        if value is None:
            edges = one.two_for_one_left
            for low, high in zip(edges, (*edges[1:], np.inf), strict=True):
                mine = (left >= low) & (left < high)
                if mine.any():
                    expect(flowed, TWO, f"from {low:g} left", does[mine], before[mine], went[mine])


def score_ends(flowed: Flowed, day: date, rows: Standing, given: Known4) -> None:
    """Score how a game's last chances ended by the margin, against every margin's together."""
    ends, league = given.ends, given.tactics[None]
    at = np.flatnonzero(
        (rows.period >= QUARTERS)
        & (rows.left < ends.window)
        & (rows.left > 0)
        & ~rows.garbage
        & (rows.quick > league.quick_seconds)
    )
    if not at.size:
        return
    margin, left = rows.margin[at], rows.left[at]
    band, kind = flow.band_of_left(ends, left), flow.kind_of(ends, margin)
    horn, heave = rows.horn[at], rows.heave[at] & ~rows.horn[at]

    def given_to(which: np.ndarray | int) -> np.ndarray:
        cut, thrown = ends.horn[which, band], ends.heave[which, band]
        found: np.ndarray = np.where(horn, cut, np.where(heave, thrown, 1 - cut - thrown))
        return losses_of(found)

    add_rows(flowed.draws[ENDS, None], day, np.column_stack([given_to(kind), given_to(1)]), at.size)
    in_play = ~horn & ~heave
    used = np.minimum(rows.spent[at] / left, 1.0)
    for name, inside in _within(np.clip(margin, ends.margins[0, 0], ends.margins[-1, 1]), ends.margins):
        for place, edge in enumerate(ends.edges):
            mine = inside & (band == place)
            if not mine.any():
                continue
            shown = f"{name}, from {edge:g} left"
            expect(flowed, ENDS, shown, ends.horn[kind, band][mine], ends.horn[1, band][mine], horn[mine])
            mine &= in_play
            if mine.any():
                kept = flowed.by[_USED, shown]
                kept.rows += int(mine.sum())
                kept.players += float(ends.share_used[kind, band][mine].sum())
                kept.league += float(ends.share_used[1, band][mine].sum())
                kept.happened += float(used[mine].sum())  # type: ignore[assignment]


def walk_late_game(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    settings: LateSettings,
    *,
    every: int = 1,
    holdout: bool = False,
) -> Flowed:
    """Score step 3.3 on every ``every``-th finished regular season game from ``first`` to ``last``,
    date by date, each from its context at the run's cutoff. ``db`` is a connection from
    ``swish.db.read_copy``. A date's chances are read only once its contexts are built. The lengths
    of the league's chances are those of the season before, as the simulator reads them.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``.
    """
    flowed = Flowed(run)
    fits: dict[Hashable, Any] = {}
    past: dict[int, np.ndarray] = {}
    for game_date, by_cutoff in sorted(games_to_score(db, first, last, flowed, every, holdout).items()):
        season = flowed.seasons[game_date]
        if season not in past:
            past[season] = past_the_horn(count_rates(db, season - 1))
        given: dict[str, tuple[Context, Known4 | None]] = {}
        for cutoff, game_ids in sorted(by_cutoff.items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    given[game_id] = _known(known, settings, game_id)
        with Known(db, day_after(game_date)) as known:
            played = by_game(known.rows(queries.STANDINGS_PLAYED, [sorted(given), *garbage_time_rule()]))
        flowed.dates += 1
        for game_id, (context, one) in sorted(given.items()):
            flowed.games += 1
            if game_id not in played:
                flowed.without_chances += 1
                continue
            rows, roster = laid_standings(
                played[game_id], context.game.home_team_id, context.game.away_team_id
            )
            flowed.short_handed += int((~rows.placed).sum())
            fouling = fouling_of(context, roster)
            if fouling is None or one is None:
                flowed.without_numbers += 1
                continue
            score_fouls(flowed, game_date, rows, fouling, one, settings.own)
            score_pace(flowed, game_date, rows, one)
            score_twos(flowed, game_date, rows, one, past[season])
            score_ends(flowed, game_date, rows, one)
    return flowed
