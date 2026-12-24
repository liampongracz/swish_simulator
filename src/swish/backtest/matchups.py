"""Scoring who guards whom and the size mismatch: the candidates D8 and F6 of step 3.4 of the possession
model, on games held out.

The design is in the Possession model tab, under "Build steps and tests". Each game's context is built
from what was known at the run's cutoff, and the game's own chances and its matchup box score are then
read and scored twice: as stage 2 has them, with everything it knows of the ten on the floor and the
two teams, and with a candidate in. A candidate has a higher bar than the rest of stage 3: it is kept
where it is better in 99 percent of resamples of the game dates, in at least two seasons of three, and
with the sign its purpose says. What was found is in docs/decisions/2026-12-22-the-stage-3-candidates.md.

**Who guards whom** (D8), by log loss over the possessions of the matchup box score: ``WHO``, which
defender was on each player, against any of the five on the floor alike. A player's defenders of a game
are given the average, over the chances he was on the floor for, of each one's chance of being on him.
It is scored under each value of D8's ``meeting_k``, and as ``WHO_SHARES`` under each value of its k.

**What a defender does to the player he guards** (D8), by log loss, each under several leans
(``swish.models.matchups.times``): how far the five's effect is the one guarding the shooter's.

- ``STEALS``: whether a chance was a turnover with a steal, one without, or neither (D4), and
  ``STEALER``, which of the five stole the ball.
- ``FOULS``: whether a try drew a shooting foul (D7), and ``FOULER``, which of the five was charged.
- ``THREES``: whether an attempt was a three (D5).
- ``RIM`` and ``RIM_MAKE``: whether a two was at the rim (D1), and whether a shot there that drew no
  foul went in (D2). Those may be help more than the man on him, so they are judged by themselves.

**The size mismatch** (F6), by log loss under each value of its k: ``SIZE_ZONE``, the zone of an attempt,
``SIZE_MAKE``, whether one that drew no foul went in, and ``SIZE``, the two together. ``SIZE_IN_THE_BOX`` is
the two together with the edge set against the player's usual one in the matchup box score, in place of
the one D8 would expect.

What was expected and what happened are counted by the chance a defender was given, and by how many
inches the shooter's edge was above his usual one. Heaves and garbage time are in none of it but the
matchup box score, which has the whole game.
"""

from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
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
from swish.common import FeaturesSettings
from swish.features import Context, Registry, context_from, read_registry
from swish.features.known import Known
from swish.features.matchups import MEETING_K, SLOPES
from swish.features.offense import RIM as AT_THE_RIM
from swish.features.offense import ZONES, garbage_time_rule
from swish.models import laid_out, matchups
from swish.models.draws import value_of
from swish.models.laid_out import Guarding
from swish.models.matchups import Leans, Matchups
from swish.simulator.players import Players, ids_of, players_of
from swish.simulator.rotation import AWAY, HOME, Roster

WHO, WHO_SHARES = "who guards each player", "who guards each player, by his defenders' k"
STEALS, STEALER = "a turnover, by who guards him", "who stole the ball"
FOULS, FOULER = "a shooting foul, by who guards him", "who fouled the shooter"
THREES = "a three, by who guards him"
RIM, RIM_MAKE = "a two at the rim, by who guards him", "a make at the rim, by who guards him"
SIZE_ZONE, SIZE_MAKE = "shot zone, by the size mismatch", "make or miss, by the size mismatch"
SIZE, SIZE_IN_THE_BOX = "the size mismatch", "the size mismatch, from the box score's usual edge"
LEANING = (STEALS, STEALER, FOULS, FOULER, THREES, RIM, RIM_MAKE)
SIZED = (SIZE_ZONE, SIZE_MAKE)
SCORED = (WHO, WHO_SHARES, *LEANING, *SIZED, SIZE, SIZE_IN_THE_BOX)
# How far a defender's effect is put on the player he guards. Stage 2 is a lean of 0.
LEANS = (0.25, 0.5, 1.0)
MEETING_KS = (200.0, 500.0, 1000.0)
SHARES_KS = (30.0, 100.0, 300.0)
SIZE_KS = (1000.0, 10000.0, 30000.0)
K = "k"
STAGE = 3
WHO_READS = ("D8", "P3")
SIZE_READS = ("F6", "D8", "P2", "P3")
_THREES = np.array([value_of(zone) == 3 for zone in ZONES])
_RIM_AT = ZONES.index(AT_THE_RIM)
# The bands of the chance a defender was given, and of the inches of an edge above the usual.
_CHANCES = (0.1, 0.2, 0.3, 0.4, 0.6)
_INCHES = (-3.0, -1.0, 1.0, 3.0)


@dataclass(frozen=True)
class MatchupSettings:
    """The registries a walk builds: ``stage_2`` with everything stage 2's draws read and both
    candidates as the registry has them, and D8 under
    each value of ``meeting_k`` and of its k, and F6 under each value of its k. ``own`` is the
    registry's own value of each, by what it is judged by."""

    stage_2: Registry
    meetings: Mapping[float, Registry]
    shares: Mapping[float, Registry]
    sizes: Mapping[float, Registry]
    own: Mapping[str, float]


def matchup_settings(
    features: FeaturesSettings,
    meeting_ks: Sequence[float] = MEETING_KS,
    shares_ks: Sequence[float] = SHARES_KS,
    size_ks: Sequence[float] = SIZE_KS,
) -> MatchupSettings:
    """What to walk: every value of each number, one at a time, with the registry's own among them."""
    meetings, meeting_k = registries(features, WHO_READS, MEETING_K, meeting_ks)
    shares, shares_k = registries(features, WHO_READS, K, shares_ks)
    sizes, size_k = registries(features, SIZE_READS, K, size_ks)
    return MatchupSettings(
        read_registry(only(features, (*STAGE_2, *SIZE_READS))), meetings, shares, sizes,
        {WHO: meeting_k, WHO_SHARES: shares_k, **dict.fromkeys((*SIZED, SIZE, SIZE_IN_THE_BOX), size_k)},
    )  # fmt: skip


@dataclass(frozen=True)
class Ended:
    """One game's chances that somebody ended, a row for each of ``queries.GUARDED_PLAYED`` with five
    on each side and its player among his: the places of the player, his five and the five defenders,
    and what became of the chance. ``value`` is what a try was worth and 0 where it wasn't one,
    ``zone`` an attempt's and -1 where it wasn't one, and ``thief`` and ``whistled`` the place among
    the five defenders of the one credited, -1 where nobody or none of them was."""

    home: np.ndarray
    shooter: np.ndarray
    five: np.ndarray
    against: np.ndarray
    turned: np.ndarray
    stolen: np.ndarray
    value: np.ndarray
    fouled: np.ndarray
    zone: np.ndarray
    made: np.ndarray
    running: np.ndarray
    thief: np.ndarray
    whistled: np.ndarray

    @property
    def offense(self) -> np.ndarray:
        """The team with the ball, as the simulator numbers them."""
        return np.where(self.home, HOME, AWAY)


def laid_ended(played: Sequence[Sequence[Any]], home_team: int, away_team: int) -> tuple[Ended, Roster, int]:
    """A game's rows as arrays, the roster of everyone in them, and how many rows were left out."""
    roster, five, against, seat, placed = laid_fives(
        [(int(row[1]), row[2], row[3], row[4]) for row in played], home_team, away_team
    )
    placed &= np.array([row[4] is not None for row in played], dtype=bool)
    ids = np.array(ids_of(roster))
    shot = np.array([row[5] in ("made_fg", "missed_fg") for row in played], dtype=bool)

    def flag(column: int) -> np.ndarray:
        return np.array([bool(row[column]) for row in played], dtype=bool)

    def among(column: int) -> np.ndarray:
        """Where a credited defender is among the five."""
        credited = np.array([row[column] or 0 for row in played])
        found = (ids[against] == credited[:, None]) & (credited > 0)[:, None]
        return np.where(found.any(axis=1), found.argmax(axis=1), -1)

    turned = np.array([row[5] == "turnover" for row in played], dtype=bool)
    fouled = flag(9) & ~turned
    zone = np.array([ZONES.index(row[7]) if row[7] in ZONES else -1 for row in played], dtype=np.intp)
    rows = Ended(
        home=np.array([int(row[1]) == home_team for row in played], dtype=bool),
        shooter=five[np.arange(len(played)), seat], five=five, against=against, turned=turned,
        stolen=turned & np.array([row[6] == "live" for row in played], dtype=bool),
        value=np.where(shot | fouled, np.array([row[13] or 0 for row in played]), 0),
        fouled=fouled, zone=np.where(shot, zone, -1),
        made=np.array([row[5] == "made_fg" for row in played], dtype=bool), running=flag(10),
        thief=np.where(turned, among(11), -1), whistled=np.where(fouled, among(12), -1),
    )  # fmt: skip
    kept = {name: getattr(rows, name)[placed] for name in rows.__dataclass_fields__}
    return Ended(**kept), roster, int((~placed).sum())


def score_who(
    flowed: Flowed, day: date, rows: Ended, given: Matchups, guarded: np.ndarray, scored: str, value: float,
    own: bool,
) -> None:  # fmt: skip
    """Score which defenders were on each player, over the possessions of ``guarded``, a square of them
    by the player on offense and the defender. A pair that wasn't on the floor together in the chances
    read is left out."""
    if not len(rows.shooter):
        return
    attackers = rows.five.ravel()
    defenders = np.repeat(rows.against, rows.five.shape[1], axis=0)
    count = len(given.player_ids)
    pairs = (attackers[:, None] * count + defenders).ravel()
    on = matchups.on_him(given, attackers, defenders)
    expected, alike = (
        np.bincount(pairs, each.ravel(), count * count).reshape(count, count)
        for each in (on, np.full(on.shape, 1.0 / on.shape[1]))
    )
    floor = alike.sum(axis=1, keepdims=True)
    floor = np.where(floor > 0, floor, 1.0)
    expected, alike = expected / floor, alike / floor
    met = (guarded > 0) & (alike > 0)
    if not met.any():
        return
    times = guarded[met]
    losses = np.column_stack([losses_of(expected[met]), losses_of(alike[met])]) * times[:, None]
    add_rows(flowed.draws[scored, value], day, losses, round(float(times.sum())))
    if own:
        his = guarded.sum(axis=1, where=alike > 0)
        for attacker, defender in zip(*np.nonzero(alike > 0), strict=True):
            chance = float(expected[attacker, defender])
            kept = flowed.by[scored, _band(chance, _CHANCES, "a chance of")]
            weight = float(his[attacker])
            kept.rows += round(weight)
            kept.players += weight * chance
            kept.league += weight * float(alike[attacker, defender])
            kept.happened += float(guarded[attacker, defender])  # type: ignore[assignment]


def _band(number: float, edges: Sequence[float], words: str) -> str:
    """The band a number falls in, in words, numbered so that the bands sort."""
    at = sum(number >= edge for edge in edges)
    if at == 0:
        return f"{words} {at}: under {edges[0]:g}"
    if at == len(edges):
        return f"{words} {at}: {edges[-1]:g} or more"
    return f"{words} {at}: {edges[at - 1]:g} to {edges[at]:g}"


def _shown(numbers: np.ndarray, edges: Sequence[float], words: str) -> Iterable[tuple[str, np.ndarray]]:
    """Which rows are in each band, by its name."""
    at = np.searchsorted(np.asarray(edges), numbers, side="right")
    for one in np.unique(at):
        middle = edges[one] - 1e-9 if one < len(edges) else edges[-1]
        yield _band(float(middle), edges, words), at == one


def _of_twos(mix: np.ndarray) -> np.ndarray:
    """The chance that each two is at the rim, from the chance that an attempt is from each zone."""
    threes = mix[:, _THREES].sum(axis=1)
    found: np.ndarray = mix[:, _RIM_AT] / np.where(threes < 1, 1 - threes, 1.0)
    return found


def fouled_on(
    rows: Ended, at: np.ndarray, players: Players, beside: np.ndarray, guarding: Guarding
) -> np.ndarray:
    """The chance that each try draws a shooting foul, by what it was worth: a fouled miss has no
    zone on file, so it is each zone's chance by how often a try worth that comes from it."""
    laid, offense = players.laid, rows.offense[at]
    who = (laid, rows.shooter[at], rows.against[at])
    more_fouls, more_shots = players.more_shooting_fouls[offense], players.more_shots[offense]
    tries = laid_out.tries(*who, rows.running[at], beside[at], more_fouls, more_shots, guarding)
    worth = tries * ((rows.value[at] == 3)[:, None] == _THREES)
    total = worth.sum(axis=1)
    fouled = laid_out.fouled(*who, more_fouls, guarding)
    found: np.ndarray = (worth * fouled).sum(axis=1) / np.where(total > 0, total, 1.0)
    return found


def score_leans(
    flowed: Flowed, day: date, rows: Ended, players: Players, beside: np.ndarray, given: Matchups,
    leans: Sequence[float],
) -> None:  # fmt: skip
    """Score what each defender does to the player he guards, under each lean, against the five's sum."""
    laid, offense = players.laid, rows.offense
    on = matchups.on_him(given, rows.shooter, rows.against)
    each, shot = np.arange(len(rows.shooter)), rows.zone >= 0
    three = shot & _THREES[np.maximum(rows.zone, 0)]
    two, rim = shot & ~three, rows.zone == _RIM_AT
    clean, tried = rim & ~rows.fouled, rows.value > 0
    stole, charged = rows.stolen & (rows.thief >= 0), rows.fouled & tried & (rows.whistled >= 0)
    what = np.where(rows.stolen, 0, np.where(rows.turned, 1, 2))

    def chances(guarding: Guarding) -> dict[str, tuple[np.ndarray, np.ndarray]]:
        """For each score its rows and the chance given to what happened on each of them."""
        lost = laid_out.turnover(laid, rows.shooter, rows.against, beside, guarding)
        mix = laid_out.zones(
            laid, rows.shooter, rows.against, rows.running, beside, players.more_shots[offense], guarding
        )
        threes = mix[:, _THREES].sum(axis=1)
        goes_in = laid_out.makes(laid, rows.shooter, rows.against, beside, guarding)[:, _RIM_AT]
        thief = laid_out.stealer(laid, rows.against, guarding)
        fouler = laid_out.fouler(laid, rows.against, guarding)
        fouls = fouled_on(rows, tried, players, beside, _of(guarding, tried))
        return {
            STEALS: (
                np.ones(len(each), dtype=bool),
                np.column_stack([lost, 1 - lost.sum(axis=1)])[each, what],
            ),
            STEALER: (stole, thief[each, rows.thief][stole]),
            FOULS: (tried, chance_given(fouls, rows.fouled[tried])),
            FOULER: (charged, fouler[each, rows.whistled][charged]),
            THREES: (shot, chance_given(threes, three)[shot]),
            RIM: (two, chance_given(_of_twos(mix), rim)[two]),
            RIM_MAKE: (clean, chance_given(goes_in, rows.made)[clean]),
        }

    before = chances(Guarding())
    for lean in leans:
        after = chances(matchups.guarding(on, Leans(lean, lean, lean, lean, lean, lean)))
        for scored, (which, happened) in after.items():
            if which.any():
                losses = np.column_stack([losses_of(happened), losses_of(before[scored][1])])
                add_rows(flowed.draws[scored, lean], day, losses, int(which.sum()))
    # Who was credited, by the chance that he was the one guarding the player with the ball.
    for scored, which, credited, rates in (
        (STEALER, stole, rows.thief, laid_out.stealer),
        (FOULER, charged, rows.whistled, laid_out.fouler),
    ):
        if which.any():
            leaning = matchups.guarding(on, Leans(steals=1.0, fouler=1.0))
            whole = rates(laid, rows.against, leaning)[which].ravel()
            usual = rates(laid, rows.against)[which].ravel()
            was = (np.arange(on.shape[1]) == credited[which][:, None]).ravel()
            for shown, inside in _shown(on[which].ravel(), _CHANCES, "guards him with a chance of"):
                expect(flowed, scored, shown, whole[inside], usual[inside], was[inside])


def _of(guarding: Guarding, which: np.ndarray) -> Guarding:
    """The same for some of the chances."""

    def some(times: np.ndarray | None) -> np.ndarray | None:
        return None if times is None else times[which]

    return Guarding(
        some(guarding.steals), some(guarding.fouls), some(guarding.fouler), some(guarding.threes),
        some(guarding.rim), some(guarding.rim_makes),
    )  # fmt: skip


def score_size(
    flowed: Flowed, day: date, rows: Ended, players: Players, beside: np.ndarray, given: Matchups,
    value: float, own: bool, whole: str = SIZE,
) -> None:  # fmt: skip
    """Score what the shooter's size against the five adds to his zone and his makes. ``whole`` is what the
    two together are scored as, and by another name than ``SIZE`` nothing else of it is."""
    at = np.flatnonzero(rows.zone >= 0)
    if not at.size:
        return
    who = (players.laid, rows.shooter[at], rows.against[at])
    zone, each, more_shots = rows.zone[at], np.arange(at.size), players.more_shots[rows.offense[at]]
    clean, made = ~rows.fouled[at], rows.made[at]
    sized = beside[at] + matchups.size_shifts(given, rows.shooter[at], rows.against[at])
    mixes = [laid_out.zones(*who, rows.running[at], one, more_shots) for one in (sized, beside[at])]
    makes = [laid_out.makes(*who, one)[each, zone] for one in (sized, beside[at])]
    from_there = np.column_stack([losses_of(mix[each, zone]) for mix in mixes])
    went_in = np.column_stack([losses_of(chance_given(one, made)) for one in makes])[clean]
    # An attempt is one row of the two together, whichever of them it has.
    add_rows(flowed.draws[whole, value], day, from_there, at.size)
    if clean.any():
        add_rows(flowed.draws[whole, value], day, went_in, 0)
    if whole != SIZE:
        return
    add_rows(flowed.draws[SIZE_ZONE, value], day, from_there, at.size)
    if clean.any():
        add_rows(flowed.draws[SIZE_MAKE, value], day, went_in, int(clean.sum()))
    if not own:
        return
    edge = matchups.edges(given, rows.shooter[at], rows.against[at])
    sizable = np.isfinite(edge)
    rim = zone == _RIM_AT
    for shown, inside in _shown(np.where(sizable, edge, 0.0), _INCHES, "inches above his usual"):
        among = inside & sizable
        twos = among & ~_THREES[zone]
        for words, which, ours, before, happened in (
            (
                "a three",
                among,
                mixes[0][:, _THREES].sum(axis=1),
                mixes[1][:, _THREES].sum(axis=1),
                _THREES[zone],
            ),
            ("a two at the rim", twos, _of_twos(mixes[0]), _of_twos(mixes[1]), rim),
            ("a make at the rim", among & rim & clean, makes[0], makes[1], made),
        ):
            if which.any():
                expect(flowed, words, shown, ours[which], before[which], happened[which])


def squared(met: Sequence[Sequence[Any]], player_ids: Sequence[int]) -> np.ndarray:
    """The possessions of a game's matchup box score as a square, by the places of the player on
    offense and of the defender. A row of a player not among them is left out."""
    place = {player_id: at for at, player_id in enumerate(player_ids) if player_id}
    found = np.zeros((len(player_ids), len(player_ids)))
    for _, attacker, defender, possessions in met:
        if int(attacker) in place and int(defender) in place:
            found[place[int(attacker)], place[int(defender)]] += float(possessions)
    return found


def walk_matchups(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    settings: MatchupSettings,
    *,
    every: int = 1,
    holdout: bool = False,
) -> Flowed:
    """Score D8 and F6 on every ``every``-th finished regular season game from ``first`` to ``last``,
    date by date, each from its context at the run's cutoff. ``db`` is a connection from
    ``swish.db.read_copy``. A date's chances and matchups are read only once its contexts are built.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``.
    """
    flowed = Flowed(run)
    fits: dict[Hashable, Any] = {}
    named = (
        *((WHO, value, registry) for value, registry in settings.meetings.items()),
        *((WHO_SHARES, value, registry) for value, registry in settings.shares.items()),
        *((SIZE, value, registry) for value, registry in settings.sizes.items()),
    )
    for game_date, by_cutoff in sorted(games_to_score(db, first, last, flowed, every, holdout).items()):
        given: dict[str, tuple[Context, dict[tuple[str, float], Context]]] = {}
        for cutoff, game_ids in sorted(by_cutoff.items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    given[game_id] = (
                        context_from(known, settings.stage_2, game_id, stage=STAGE),
                        {
                            (scored, value): context_from(known, registry, game_id, stage=STAGE)
                            for scored, value, registry in named
                        },
                    )
        # Only now is the date's truth read.
        with Known(db, day_after(game_date)) as known:
            played = by_game(known.rows(queries.GUARDED_PLAYED, [sorted(given), *garbage_time_rule()]))
            met = by_game(known.rows(queries.MATCHUPS_PLAYED, [sorted(given)]))
        flowed.dates += 1
        for game_id, (context, tried) in sorted(given.items()):
            flowed.games += 1
            if game_id not in played:
                flowed.without_chances += 1
                continue
            rows, roster, left_out = laid_ended(
                played[game_id], context.game.home_team_id, context.game.away_team_id
            )
            flowed.short_handed += left_out
            ids = ids_of(roster)
            usual = matchups.matchups_of(context, ids)
            if usual is None or laid_out.lay_out(context, (0,)) is None:
                flowed.without_numbers += 1
                continue
            players = players_of(context, roster)
            beside = beside_of(players, rows.shooter, rows.five)
            score_leans(flowed, game_date, rows, players, beside, usual, LEANS)
            guarded = squared(met.get(game_id, []), ids)
            for (scored, value), one in tried.items():
                found = matchups.matchups_of(one, ids)
                if found is None:
                    continue
                own = value == settings.own[scored]
                if scored == SIZE:
                    score_size(flowed, game_date, rows, players, beside, found, value, own)
                    in_the_box = matchups.matchups_of(one, ids, matchups.IN_THE_BOX) if own else None
                    if in_the_box is not None:
                        score_size(
                            flowed, game_date, rows, players, beside, in_the_box, value, own, SIZE_IN_THE_BOX
                        )
                else:
                    score_who(flowed, game_date, rows, found, guarded, scored, value, own and scored == WHO)
            for outcome in SLOPES:
                slope = context.number("F6", f"{outcome}_per_inch")
                if slope is not None:
                    flowed.slope(f"{outcome} for each inch", context.game.season, slope)
    return flowed
