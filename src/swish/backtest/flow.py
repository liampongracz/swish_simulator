"""Scoring how a possession flows: step 3.1 of the possession model, on games held out.

The design is in the Possession model tab, under "Build steps and tests". Each game's context is
built from what was known at the run's cutoff, and the game's own chances are then read and each
draw of them scored twice: as stage 2 has it, and with one part of step 3.1 in. A part is kept where
it is better in 95 percent of resamples of the game dates and in at least two seasons of three. What
was found is in docs/decisions/2026-12-22-the-flow-in-the-loop.md.

**How long a chance takes, by how it began** (H6):

- ``PACE``: the seconds each team's chances of each start took, on average over the game, by absolute
  error, each start counted by its chances. Stage 2 takes the league's seconds for the start and
  multiplies them by the two teams' one pace (E1 and F8), and H6 has the teams' own for the start.
- ``TRANSITION``: whether each possession won in play was in transition, by log loss. Stage 2 has one
  chance for both starts (E2), and H6 one for each.

**What the start and the shot clock do to a chance** (H6's shifts), by log loss, on top of all that
stage 2 has of the five on the floor and the two teams:

- ``TEAM_TURNOVER``: whether a chance ended in a turnover charged to no player.
- ``TURNOVER``: whether one a player ended was a turnover with a steal, one without, or neither.
- ``ZONE``: the zone of a field goal attempt.
- ``MAKE``: whether an attempt that drew no foul went in.
- ``ASSISTED``: whether a make was assisted.
- ``SHIFTS``: the five together, a row a chance.

**Second chances** (E8), by log loss, on top of the same and of H6's shifts: ``SECOND_ZONE``,
``SECOND_MAKE`` and ``SECOND``, over the attempts after an offensive rebound. The first two have all of
what the teams add, and ``SECOND`` is what the simulator draws from: the zone, with as much of the make
as the registry's ``make_weight`` leaves in.

**The end of a period** (H7): ``HORN``, whether the horn ended a chance that began with less than a
shot clock left with no shot, by log loss. Stage 2 cuts a chance whose length is past the horn, and
H7 has the league's share by the seconds left. How often each was expected and happened is counted
by the seconds left, with the heaves, which stage 2 has none of, and with how much of the seconds
left a chance that ended in play took, up to the start of the next one: its average, and how often it was
0.8 or more.

A part with a number to tune is scored under each setting of it, the others as the registry has
them. The simulator reads the same numbers through the same functions, so what is scored is what it
would draw from.
"""

from collections import defaultdict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.draws import FEATURES as DRAW_FEATURES
from swish.backtest.draws import Draw, Expected, only
from swish.backtest.scoring import PROBABILITY_FLOOR
from swish.backtest.simulator import hold_back
from swish.backtest.tune import settings_to_try
from swish.backtest.walk import cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Context, Registry, context_from, read_registry
from swish.features.flow import SECOND_CHANCE, SHIFT_K, START_K, WINDOW_SECONDS, WON_IN_PLAY
from swish.features.known import Known
from swish.features.lineups import OUTCOMES
from swish.features.lineups import TURNOVER as BESIDE_TURNOVER
from swish.features.offense import garbage_time_rule
from swish.models import flow, laid_out, lineup_pace, lineups, tempo
from swish.models.flow import BANDS, START_TYPES, Ends, Flow, SecondChance, Shifts
from swish.simulator.league import count_rates
from swish.simulator.players import Players, players_of
from swish.simulator.rates import START_TYPES as LOOP_STARTS
from swish.simulator.rates import ZONES, LeagueRates, length_scale
from swish.simulator.rotation import AWAY, HOME, ON_THE_FLOOR, Roster, roster_of

PACE, TRANSITION = "chance length by start", "transition by start"
TEAM_TURNOVER, TURNOVER, ZONE = "a turnover by the team", "a turnover by a player", "shot zone"
MAKE, ASSISTED, SHIFTS = "make or miss", "assisted or not", "the start and the shot clock"
SECOND_ZONE, SECOND_MAKE = "zone of a second chance", "make of a second chance"
SECOND, HORN = "second chances", "ended by the horn"
# What each of the five parts is judged by.
JUDGED = (PACE, TRANSITION, SHIFTS, SECOND, HORN)
SHIFTED = (TEAM_TURNOVER, TURNOVER, ZONE, MAKE, ASSISTED)
SECONDS = (SECOND_ZONE, SECOND_MAKE)
SCORED = (PACE, TRANSITION, *SHIFTED, SHIFTS, *SECONDS, SECOND, HORN)
# Which part each score is of, for the number it is tuned by.
PART_OF = {
    **{one: one for one in JUDGED},
    **dict.fromkeys(SHIFTED, SHIFTS),
    **dict.fromkeys(SECONDS, SECOND),
}
# The features stage 2's draws read, all of which are in what a part is scored on top of.
STAGE_2 = (*DRAW_FEATURES, "C6", "E1", "E2", "E3", "E4", "E5", "F1", "F2", "F3", "F8", "G5")
FEATURES = (*STAGE_2, "E8", "H6", "H7")
STAGE = 3
# The values tried of each part's number when none are given.
START_KS = (1.0, 3.0, 5.0, 10.0)
SHIFT_KS = (50.0, 100.0, 300.0)
SECOND_KS = (200.0, 500.0, 1000.0, 2000.0)
K = "k"
_READ_AT = time(12)
_HEAVE, _HEAVE_MADE, _USED = "heave", "heave made", "share of the seconds left used"
# How much of the seconds left a chance that holds for the last shot takes, at least.
_HELD_FOR, _HELD = 0.8, "takes 0.8 of the seconds left"
_SECOND = START_TYPES.index(SECOND_CHANCE)


@dataclass
class Flowed:
    """What a walk of step 3.1 gives.

    ``draws`` has the scores, by what is scored and the value of its part's number, or None where
    there is none to tune: the part in under ``players`` and stage 2 under ``league``. ``by`` has how
    often each thing was expected under each and how often it happened, by what is scored and the
    start and band of the chance, or the period and the seconds left, under the registry's own
    setting. ``seasons`` has which season each date is in.

    ``slopes`` has the numbers a part was fitted at, where it is a slope, by its name and the season:
    each one's sum over the games and how many games had it.

    ``games`` counts the games walked, ``without_numbers`` those whose context lacked what stage 2 or
    a part reads, ``without_chances`` those with no chance loaded, and ``short_handed`` the chances
    left out for other than five listed on a side, or a player who wasn't among them.
    """

    run: str
    draws: defaultdict[tuple[str, float | None], Draw] = field(default_factory=lambda: defaultdict(Draw))
    by: defaultdict[tuple[str, str], Expected] = field(default_factory=lambda: defaultdict(Expected))
    seasons: dict[date, int] = field(default_factory=dict)
    slopes: dict[tuple[str, int], tuple[float, float]] = field(default_factory=dict)
    games: int = 0
    dates: int = 0
    without_numbers: int = 0
    without_chances: int = 0
    short_handed: int = 0

    def add(self, other: "Flowed") -> None:
        """Take in a walk of other dates."""
        for key, draw in other.draws.items():
            mine = self.draws[key]
            for day, rows in draw.rows.items():
                mine.add_losses(day, draw.players[day], draw.league[day], rows)
        for shown, one in other.by.items():
            kept = self.by[shown]
            kept.rows += one.rows
            kept.players += one.players
            kept.league += one.league
            kept.happened += one.happened
        for (name, season), (summed, games) in other.slopes.items():
            self.slope(name, season, summed, games)
        self.seasons |= other.seasons
        self.games += other.games
        self.dates += other.dates
        self.without_numbers += other.without_numbers
        self.without_chances += other.without_chances
        self.short_handed += other.short_handed

    def slope(self, name: str, season: int, summed: float, games: float = 1.0) -> None:
        """Take in a slope of one game, or the sum of it over several of a season."""
        before = self.slopes.get((name, season), (0.0, 0.0))
        self.slopes[name, season] = (before[0] + summed, before[1] + games)

    def of_season(self, scored: str, value: float | None, season: int) -> Draw:
        """One score over the dates of one season."""
        whole, part = self.draws[scored, value], Draw()
        for day, rows in whole.rows.items():
            if self.seasons[day] == season:
                part.add_losses(day, whole.players[day], whole.league[day], rows)
        return part


@dataclass(frozen=True)
class Settings:
    """The registries a walk builds: ``stage_2`` with all that stage 2's draws read and the end of a
    period, and for each part with a number to tune, one for each value of it. ``own`` has the value
    the registry has of each part's number now, by the part it is judged by."""

    stage_2: Registry
    starts: Mapping[float, Registry]
    shifts: Mapping[float, Registry]
    seconds: Mapping[float, Registry]
    own: Mapping[str, float]


def registries(
    features: FeaturesSettings, built: Sequence[str], name: str, values: Sequence[float]
) -> tuple[dict[float, Registry], float]:
    """A registry for each value of the number called ``name`` of the first feature of ``built``, the
    registry's own among them, with only those features in it, and which value is its own."""
    settings = settings_to_try(only(features, built), built[0], {name: list(values)})
    found = {float(dict(one.numbers)[name] or 0.0): one for one in settings}
    [own] = [value for value, one in found.items() if one.is_registered]
    return {value: one.registry for value, one in found.items()}, own


def flow_settings(
    features: FeaturesSettings,
    start_ks: Sequence[float] = START_KS,
    shift_ks: Sequence[float] = SHIFT_KS,
    second_ks: Sequence[float] = SECOND_KS,
) -> Settings:
    """What to walk: every value of each part's number, one part at a time, with the registry's own
    among them."""

    starts, start_k = registries(features, ("H6",), START_K, start_ks)
    # The shifts read the league's shot mixes (C2) for how many of a zone's attempts are in transition.
    shifts, shift_k = registries(features, ("H6", "C2"), SHIFT_K, shift_ks)
    seconds, second_k = registries(features, ("E8",), K, second_ks)
    return Settings(
        read_registry(only(features, (*STAGE_2, "H7"))), starts, shifts, seconds,
        {PACE: start_k, TRANSITION: start_k, SHIFTS: shift_k, SECOND: second_k},
    )  # fmt: skip


@dataclass(frozen=True)
class Known3:
    """What one game's contexts gave before it was played: stage 2's context, the end of a period,
    and each part under each value of its number."""

    context: Context
    ends: Ends | None
    starts: dict[float, Flow | None]
    shifts: dict[float, Shifts | None]
    seconds: dict[float, SecondChance | None]


def losses_of(chances: np.ndarray) -> np.ndarray:
    """The penalty for the chance given to each thing that happened, as
    ``swish.backtest.scoring`` holds it off 0 and 1."""
    found: np.ndarray = -np.log(np.clip(chances, PROBABILITY_FLOOR, 1 - PROBABILITY_FLOOR))
    return found


def chance_given(chances: np.ndarray, happened: np.ndarray) -> np.ndarray:
    """The chance given to what happened, of something that did or didn't."""
    return np.where(happened, chances, 1 - chances)


def add_rows(draw: Draw, day: date, losses: np.ndarray, rows: int) -> None:
    """Add some rows' penalties to a score: a row for each, the part's and stage 2's."""
    part, before = losses.sum(axis=0)
    draw.add_losses(day, float(part), float(before), rows)


@dataclass
class Chances:
    """One game's chances as arrays, a row for each of ``queries.FLOW_PLAYED``."""

    home: np.ndarray
    start: np.ndarray
    first: np.ndarray
    seconds: np.ndarray
    running: np.ndarray
    ended: np.ndarray
    counted: np.ndarray
    placed: np.ndarray
    shooter: np.ndarray
    five: np.ndarray
    against: np.ndarray
    seat: np.ndarray
    turned: np.ndarray
    stolen: np.ndarray
    zone: np.ndarray
    made: np.ndarray
    fouled: np.ndarray
    assisted: np.ndarray


def laid_fives(
    played: Sequence[tuple[int, Sequence[int], Sequence[int], int | None]], home_team: int, away_team: int
) -> tuple[Roster, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """The fives of some chances by the models' places, and the roster of everyone in them. A chance
    is the team with the ball, the five on offense, the five on defense and the player who ended it,
    or None. With the roster come each chance's five on offense and on defense, that player's seat
    among his five, and whether the chance is placed. One with other than five on a side, or ended
    by a player who wasn't one of his five, isn't, and its players are the first five, to be left
    out."""
    sides: tuple[dict[int, int], dict[int, int]] = ({}, {})
    for team, attacking, defending, _ in played:
        offense = AWAY if team == away_team else HOME
        for side, one_five in ((offense, attacking), (1 - offense, defending)):
            for one in one_five:
                sides[side].setdefault(int(one), len(sides[side]))
    roster = roster_of(home_team, away_team, list(sides[HOME]), list(sides[AWAY]))
    count, places = len(played), roster.places
    five, against = np.zeros((count, 5), dtype=np.intp), np.zeros((count, 5), dtype=np.intp)
    five[:], against[:] = np.arange(5), np.arange(5)
    seat, placed = np.zeros(count, dtype=np.intp), np.zeros(count, dtype=bool)
    for at, (team, attacking, defending, player) in enumerate(played):
        offense = AWAY if team == away_team else HOME
        attackers, defenders = [int(one) for one in attacking], [int(one) for one in defending]
        if len(set(attackers)) != ON_THE_FLOOR or len(set(defenders)) != ON_THE_FLOOR:
            continue
        if len(attackers) != ON_THE_FLOOR or len(defenders) != ON_THE_FLOOR:
            continue
        five[at] = [offense * places + sides[offense][one] for one in attackers]
        against[at] = [(1 - offense) * places + sides[1 - offense][one] for one in defenders]
        if player is None or int(player) in attackers:
            placed[at] = True
            seat[at] = attackers.index(int(player)) if player is not None else 0
    return roster, five, against, seat, placed


def laid_chances(played: Sequence[Sequence[Any]], home_team: int, away_team: int) -> tuple[Chances, Roster]:
    """A game's rows as arrays, and the roster of everyone in them, its fives as ``laid_fives`` has
    them."""
    roster, five, against, seat, placed = laid_fives(
        [(int(row[1]), row[3], row[4], row[11]) for row in played], home_team, away_team
    )
    count = len(played)
    start = np.array([START_TYPES.index(row[5]) for row in played], dtype=np.intp)
    each = np.arange(count)

    def flag(column: int) -> np.ndarray:
        return np.array([bool(row[column]) for row in played], dtype=bool)

    by_somebody = np.array([row[11] is not None for row in played], dtype=bool)
    turned = np.array([row[12] == "turnover" for row in played], dtype=bool)
    shot = np.array([row[12] in ("made_fg", "missed_fg") for row in played], dtype=bool)
    return Chances(
        home=np.array([int(row[1]) == home_team for row in played], dtype=bool), start=start, first=flag(6),
        seconds=np.array([float(row[7]) for row in played]), running=flag(8), ended=flag(9), counted=flag(10),
        placed=placed, shooter=five[each, seat], five=five, against=against,
        seat=np.where(by_somebody, seat, -1), turned=turned,
        stolen=turned & np.array([row[13] == "live" for row in played], dtype=bool),
        zone=np.array(
            [ZONES.index(row[14]) if ok and row[14] in ZONES else -1
             for row, ok in zip(played, shot & by_somebody, strict=True)], dtype=np.intp,
        ),
        made=np.array([row[12] == "made_fg" for row in played], dtype=bool), fouled=flag(16),
        assisted=flag(17),
    ), roster  # fmt: skip


def beside_of(players: Players, shooter: np.ndarray, five: np.ndarray) -> np.ndarray:
    """What the five on offense add to a chance, as the loop adds it up."""
    beside = np.zeros((len(shooter), len(OUTCOMES)))
    if players.lineups is not None:
        beside = beside + lineups.shifts(players.lineups, shooter, five)
    if players.created is not None:
        beside = beside + lineups.creation_shifts(players.created, shooter, five)
    return beside


def score_lengths(
    flowed: Flowed, day: date, rows: Chances, players: Players, given: Flow, usual: Flow, value: float,
    own: bool,
) -> None:  # fmt: skip
    """Score how long the game's chances took and which of those won in play were in transition, by
    how each began. ``usual`` has the league's seconds for each start that stage 2 is scored with,
    the same under every value of the part's number."""
    for side in (HOME, AWAY):
        mine = rows.home == (side == HOME)
        offense, defense = players.team_ids[side], players.team_ids[1 - side]
        more = np.zeros(len(mine))
        known = mine & rows.placed
        if players.paced is not None and known.any():
            more[known] = lineup_pace.more_seconds(players.paced, offense, rows.five[known])
        for place, start in enumerate(START_TYPES):
            here = mine & (rows.start == place)
            count = int(here.sum())
            league = usual.league_seconds.get(start)
            if not count or league is None:
                continue
            took = float(rows.seconds[here].mean())
            scale = (
                tempo.length_scales(players.tempo, offense, defense, more[here])
                if players.tempo is not None
                else np.ones(count)
            )
            # Lineup pace is fitted on first chances, and stage 2 adds it to every one.
            added = float(more[here].mean()) if start != SECOND_CHANCE else 0.0
            expected = flow.first_chance_seconds(given, offense, defense, start, added)
            assert expected is not None  # The league has its seconds for a start under any value.
            before = league * float(scale.mean())
            flowed.draws[PACE, value].add_losses(
                day, count * abs(expected - took), count * abs(before - took), count
            )
            if own:
                kept = flowed.by[PACE, start]
                kept.rows += count
                kept.players += count * expected
                kept.league += count * before
                kept.happened += count * took  # type: ignore[assignment]
            if start in WON_IN_PLAY and start in given.league_transition:
                ran = rows.running[here]
                mine_runs = flow.runs(given, offense, defense, start)
                pooled = float(players.runs[side])
                flowed.draws[TRANSITION, value].add_losses(
                    day,
                    float(losses_of(chance_given(np.full(count, mine_runs), ran)).sum()),
                    float(losses_of(chance_given(np.full(count, pooled), ran)).sum()),
                    count,
                )
                if own:
                    expect(flowed, TRANSITION, start, np.full(count, mine_runs), np.full(count, pooled), ran)


def expect(
    flowed: Flowed, scored: str, shown: str, part: np.ndarray, before: np.ndarray, happened: np.ndarray
) -> None:
    kept = flowed.by[scored, shown]
    kept.rows += len(happened)
    kept.players += float(part.sum())
    kept.league += float(before.sum())
    kept.happened += int(happened.sum())


def score_shifts(
    flowed: Flowed, day: date, rows: Chances, players: Players, given: Shifts, value: float, own: bool
) -> None:
    """Score what the start and the shot clock do to a chance somebody ended, garbage time left out."""
    at = np.flatnonzero(rows.ended & rows.counted & rows.placed)
    if not at.size:
        return
    laid = players.laid
    start, running = rows.start[at], rows.running[at]
    band = flow.bands_of(given, start, rows.seconds[at])
    shooter, five, against = rows.shooter[at], rows.five[at], rows.against[at]
    offense = np.where(rows.home[at], HOME, AWAY)
    his = rows.seat[at] >= 0
    whole = np.zeros((at.size, 2))
    groups = [f"{START_TYPES[one]}, {BANDS[two]}" for one, two in zip(start, band, strict=True)]
    named = {name: np.array([group == name for group in groups]) for name in set(groups)}

    def score(scored: str, which: np.ndarray, part: np.ndarray, before: np.ndarray) -> None:
        """The chance each gave to what happened, over some of the rows."""
        both = np.column_stack([losses_of(part), losses_of(before)])
        whole[which] += both
        add_rows(flowed.draws[scored, value], day, both, int(which.sum()))

    def shown(
        scored: str, which: np.ndarray, part: np.ndarray, before: np.ndarray, happened: np.ndarray
    ) -> None:
        if own:
            for name, inside in named.items():
                mine = inside[which]
                if mine.any():
                    expect(flowed, scored, name, part[mine], before[mine], happened[mine])

    # A turnover charged to the team.
    everyone = np.ones(at.size, dtype=bool)
    team, usual = flow.team_share(given, start, band), np.full(at.size, laid.team_share)
    score(TEAM_TURNOVER, everyone, chance_given(team, ~his), chance_given(usual, ~his))
    shown(TEAM_TURNOVER, everyone, team, usual, ~his)
    if not his.any():
        add_rows(flowed.draws[SHIFTS, value], day, whole, at.size)
        return

    # A turnover by the player with the ball.
    beside = beside_of(players, shooter[his], five[his])
    moved = beside.copy()
    moved[:, OUTCOMES.index(BESIDE_TURNOVER)] += flow.more_turnovers(
        given, start[his], band[his], running[his]
    )
    turned, stolen = rows.turned[at][his], rows.stolen[at][his]
    lost = [laid_out.turnover(laid, shooter[his], against[his], each) for each in (moved, beside)]
    what = np.where(stolen, 0, np.where(turned, 1, 2))
    each = np.arange(what.size)
    given_to = [np.column_stack([one, 1 - one.sum(axis=1)])[each, what] for one in lost]
    score(TURNOVER, his, given_to[0], given_to[1])
    shown(TURNOVER, his, lost[0].sum(axis=1), lost[1].sum(axis=1), turned)

    # Where an attempt came from.
    zone = rows.zone[at]
    shot = his & (zone >= 0)
    if shot.any():
        beside_shot = beside_of(players, shooter[shot], five[shot])
        profile = players.more_shots[offense[shot]]
        shifted = profile + flow.more_shots(given, start[shot], band[shot])
        three, places = zone[shot] >= 3, np.arange(int(shot.sum()))
        mixes = [
            laid_out.zones(laid, shooter[shot], against[shot], running[shot], beside_shot, more)
            for more in (shifted, profile)
        ]
        score(ZONE, shot, mixes[0][places, zone[shot]], mixes[1][places, zone[shot]])
        shown(ZONE, shot, mixes[0][:, 3:].sum(axis=1), mixes[1][:, 3:].sum(axis=1), three)
        # Whether it went in, where it drew no foul.
        clean = shot & ~rows.fouled[at]
        made = rows.made[at]
        if clean.any():
            places = np.arange(int(clean.sum()))
            alone = laid_out.makes(
                laid, shooter[clean], against[clean], beside_of(players, shooter[clean], five[clean])
            )[places, zone[clean]]
            more = flow.more_makes(given, start[clean], band[clean], running[clean])[places, zone[clean]]
            goes_in = laid_out.shifted(alone, more)
            score(MAKE, clean, chance_given(goes_in, made[clean]), chance_given(alone, made[clean]))
            shown(MAKE, clean, goes_in, alone, made[clean])
        # And whether a make was assisted.
        makes = shot & made
        if makes.any():
            helped = None
            if players.created is not None:
                helped = lineups.assisted_shift(players.created, shooter[makes], five[makes])
            more = flow.more_assisted(given, start[makes], band[makes], running[makes])[
                np.arange(int(makes.sum())), zone[makes]
            ]
            alone = laid.assisted[shooter[makes], zone[makes]]
            without = alone if helped is None else laid_out.shifted(alone, helped)
            with_it = laid_out.shifted(alone, more if helped is None else more + helped)
            happened = rows.assisted[at][makes]
            score(ASSISTED, makes, chance_given(with_it, happened), chance_given(without, happened))
            shown(ASSISTED, makes, with_it, without, happened)
    add_rows(flowed.draws[SHIFTS, value], day, whole, at.size)


def score_seconds(
    flowed: Flowed, day: date, rows: Chances, players: Players, shifts: Shifts, given: SecondChance,
    value: float, own: bool,
) -> None:  # fmt: skip
    """Score what the two teams add to an attempt after an offensive rebound, on top of the league's
    shifts for one."""
    at = np.flatnonzero(
        rows.ended
        & rows.counted
        & rows.placed
        & (rows.start == _SECOND)
        & (rows.seat >= 0)
        & (rows.zone >= 0)
    )
    if not at.size:
        return
    laid = players.laid
    start, running = rows.start[at], rows.running[at]
    band = flow.bands_of(shifts, start, rows.seconds[at])
    shooter, five, against, zone = rows.shooter[at], rows.five[at], rows.against[at], rows.zone[at]
    offense = np.where(rows.home[at], HOME, AWAY)
    shots, makes, used = np.zeros((2, 2)), np.zeros(2), np.zeros(2)
    whole_make = replace(given, make_weight=1.0)
    for side in (HOME, AWAY):
        teams = players.team_ids[side], players.team_ids[1 - side]
        shots[side], makes[side] = flow.second_shots(given, *teams), flow.second_makes(whole_make, *teams)
        used[side] = flow.second_makes(given, *teams)
    each = np.arange(at.size)
    beside = beside_of(players, shooter, five)
    league = players.more_shots[offense] + flow.more_shots(shifts, start, band)
    part, usual = (
        laid_out.zones(laid, shooter, against, running, beside, more)
        for more in (league + shots[offense], league)
    )
    whole = np.column_stack([losses_of(mix[each, zone]) for mix in (part, usual)])
    add_rows(flowed.draws[SECOND_ZONE, value], day, whole, at.size)
    if own:
        expect(flowed, SECOND_ZONE, "threes", part[:, 3:].sum(axis=1), usual[:, 3:].sum(axis=1), zone >= 3)
        expect(flowed, SECOND_ZONE, "at the rim", part[:, 0], usual[:, 0], zone == 0)
    clean = ~rows.fouled[at]
    if clean.any():
        alone = laid_out.shifted(
            laid_out.makes(laid, shooter, against, beside)[each, zone],
            flow.more_makes(shifts, start, band, running)[each, zone],
        )[clean]
        made = rows.made[at][clean]
        goes_in, drawn = (laid_out.shifted(alone, one[offense][clean]) for one in (makes, used))
        lost, wired, before = (losses_of(chance_given(one, made)) for one in (goes_in, drawn, alone))
        whole[clean] += np.column_stack([wired, before])
        add_rows(flowed.draws[SECOND_MAKE, value], day, np.column_stack([lost, before]), int(clean.sum()))
        if own:
            expect(flowed, SECOND_MAKE, "every attempt", goes_in, alone, made)
    add_rows(flowed.draws[SECOND, value], day, whole, at.size)


def past_the_horn(league: LeagueRates) -> np.ndarray:
    """How often stage 2 has a chance of each start run past each tenth of a second, by the loop's
    lengths: a row for each of ``START_TYPES`` and a column for each tenth up to the shot clock."""
    lengths = np.asarray(league.lengths_by_start or [league.lengths] * len(LOOP_STARTS), dtype=float)
    tenths = np.arange(lengths.shape[1]) * length_scale(league)
    left = np.arange(round(WINDOW_SECONDS * 10) + 1)
    return np.array(
        [[lengths[LOOP_STARTS.index(start), tenths > one].sum() for one in left] for start in START_TYPES]
    )


def score_ends(
    flowed: Flowed, day: date, played: Sequence[Sequence[Any]], given: Ends, past: np.ndarray
) -> None:
    """Score whether the horn ended each chance that began with less than a shot clock left, and count
    the heaves."""
    if not played:
        return
    last = np.array([int(row[1]) >= 4 for row in played]).astype(int)
    start = np.array([START_TYPES.index(row[2]) for row in played])
    left, took = (np.array([float(row[column]) for row in played]) for column in (3, 4))
    horn, heave, went_in = (np.array([bool(row[column]) for row in played]) for column in (5, 6, 7))
    band = flow.band_of_left(given, left)
    ended = given.horn[last, band]
    before = past[start, np.minimum(np.rint(left * 10).astype(int), past.shape[1] - 1)]
    flowed.draws[HORN, None].add_losses(
        day,
        float(losses_of(chance_given(ended, horn)).sum()),
        float(losses_of(chance_given(before, horn)).sum()),
        len(played),
    )
    none = np.zeros(len(played))
    for is_last in (0, 1):
        for place, edge in enumerate(given.edges):
            mine = (last == is_last) & (band == place)
            if not mine.any():
                continue
            shown = f"{'fourth and overtime' if is_last else 'first three'}, from {edge:g}"
            expect(flowed, HORN, shown, ended[mine], before[mine], horn[mine])
            expect(flowed, _HEAVE, shown, given.heave[last, band][mine], none[mine], heave[mine])
            thrown = mine & heave
            if thrown.any():
                expect(
                    flowed, _HEAVE_MADE, shown, given.heave_made[last, band][thrown], none[thrown],
                    went_in[thrown],
                )  # fmt: skip
            other = mine & ~horn & ~heave & (left > 0)
            if other.any():
                kept = flowed.by[_USED, shown]
                kept.rows += int(other.sum())
                kept.players += float(given.share_used[last, band][other].sum())
                kept.happened += float((took[other] / left[other]).sum())  # type: ignore[assignment]
                held = flow.share_past(given, last, band, _HELD_FOR)[other]
                expect(
                    flowed, _HELD, shown, held, none[other], (took / np.maximum(left, 0.1))[other] > _HELD_FOR
                )


def _known(known: Known, settings: Settings, game_id: str) -> Known3:
    """Everything one game's scores start from, as known at the reader's cutoff."""
    context = context_from(known, settings.stage_2, game_id, stage=STAGE)
    return Known3(
        context,
        flow.ends_of(context),
        {
            value: flow.flow(context_from(known, registry, game_id, stage=STAGE))
            for value, registry in settings.starts.items()
        },
        {
            value: flow.shifts_of(context_from(known, registry, game_id, stage=STAGE))
            for value, registry in settings.shifts.items()
        },
        {
            value: flow.second_chance(context_from(known, registry, game_id, stage=STAGE))
            for value, registry in settings.seconds.items()
        },
    )


def score_game(
    flowed: Flowed,
    day: date,
    given: Known3,
    settings: Settings,
    played: Sequence[Sequence[Any]],
    endings: Sequence[Sequence[Any]],
    past: np.ndarray,
) -> None:
    """Score one game: each part under each value of its number."""
    teams = given.context.game.home_team_id, given.context.game.away_team_id
    rows, roster = laid_chances(played, *teams)
    flowed.short_handed += int((~rows.placed).sum())
    players = players_of(given.context, roster)
    usual = given.starts[settings.own[PACE]]
    for value, one in given.starts.items():
        if one is not None and usual is not None:
            score_lengths(flowed, day, rows, players, one, usual, value, value == settings.own[PACE])
    for value, shifts in given.shifts.items():
        if shifts is not None:
            score_shifts(flowed, day, rows, players, shifts, value, value == settings.own[SHIFTS])
    shifts = given.shifts[settings.own[SHIFTS]]
    for value, second in given.seconds.items():
        if second is not None and shifts is not None:
            score_seconds(flowed, day, rows, players, shifts, second, value, value == settings.own[SECOND])
    if given.ends is not None:
        score_ends(flowed, day, endings, given.ends, past)


def games_to_score(
    db: duckdb.DuckDBPyConnection, first: date, last: date, flowed: Flowed, every: int, holdout: bool
) -> dict[date, dict[datetime, list[str]]]:
    """Every ``every``-th finished regular season game from ``first`` to ``last``, by its date and the
    cutoff of the run ``flowed`` is for, which takes the season of each date. Raises BacktestError if
    the dates reach into the holdout season without ``holdout``."""
    found = db.execute(queries.SIMULATED_GAMES, [first, last]).fetchall()
    hold_back(found, first, last, holdout)
    by_date: defaultdict[date, defaultdict[datetime, list[str]]] = defaultdict(lambda: defaultdict(list))
    for game_date, game_id, tip_at, season in found[::every]:
        by_date[game_date][cutoff_of(flowed.run, game_date, tip_at)].append(game_id)
        flowed.seasons[game_date] = int(season)
    return {day: dict(by_cutoff) for day, by_cutoff in by_date.items()}


def day_after(game_date: date) -> datetime:
    """When a date's games are read back: noon in the East the day after, once they are loaded."""
    return datetime.combine(game_date + timedelta(days=1), _READ_AT, tzinfo=EASTERN)


def walk_flow(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    settings: Settings,
    *,
    every: int = 1,
    holdout: bool = False,
) -> Flowed:
    """Score step 3.1 on every ``every``-th finished regular season game from ``first`` to ``last``,
    date by date, each from its context at the run's cutoff.

    ``db`` is a connection from ``swish.db.read_copy``. The registries share one reader, so what
    doesn't depend on a part's number is read once for all of them. A date's chances are read only
    once its contexts are built, through the feature builder's reader opened the day after. Stage 2's
    chance lengths are the league's of the season before, as the simulator reads them.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``.
    """
    flowed = Flowed(run)
    by_date = games_to_score(db, first, last, flowed, every, holdout)
    past: dict[int, np.ndarray] = {}
    fits: dict[Hashable, Any] = {}
    for game_date in sorted(by_date):
        season = flowed.seasons[game_date]
        if season not in past:
            past[season] = past_the_horn(count_rates(db, season - 1))
        given: dict[str, Known3] = {}
        for cutoff, game_ids in sorted(by_date[game_date].items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    given[game_id] = _known(known, settings, game_id)
        # Only now is the date's truth read.
        games = sorted(given)
        with Known(db, day_after(game_date)) as known:
            played = by_game(known.rows(queries.FLOW_PLAYED, [games, *garbage_time_rule()]))
            endings = by_game(known.rows(queries.PERIOD_ENDS_PLAYED, [games, WINDOW_SECONDS]))
        flowed.dates += 1
        for game_id in games:
            flowed.games += 1
            one = given[game_id]
            if game_id not in played:
                flowed.without_chances += 1
            elif laid_out.lay_out(one.context, (0,)) is None:
                flowed.without_numbers += 1
            else:
                score_game(
                    flowed, game_date, one, settings, played[game_id], endings.get(game_id, []), past[season]
                )
    return flowed


def by_game(rows: Iterable[tuple[Any, ...]]) -> dict[str, list[tuple[Any, ...]]]:
    """The rows of each game, the game's id being a row's first."""
    found: defaultdict[str, list[tuple[Any, ...]]] = defaultdict(list)
    for row in rows:
        found[str(row[0])].append(row)
    return dict(found)
