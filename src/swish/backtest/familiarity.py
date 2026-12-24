"""Scoring familiarity: the candidate F7 of step 3.4 of the possession model, on games held out.

The design is in the Possession model tab, under "Lineup effects" and "Build steps and tests": what a
lineup's time together does is judged on the lineups that have seldom played together. Each game's
context is built from what was known at the run's cutoff, and the game's own chances are then read and
scored by log loss twice: as stage 2 has them, with everything it knows of the ten on the floor, the
usage load, spacing and creation among it, and with the five's familiarity in. It is a candidate, so it
is kept only where it is better in 99 percent of resamples of the game dates, in at least two seasons of
three, and with the sign its purpose says. What was found is in
docs/decisions/2026-12-22-the-stage-3-candidates.md.

Five things are scored, the five the slopes are fitted for: whether a chance was a turnover (``LOST``),
whether an attempt in the half court was a three (``THREES``), whether a two there was at the rim
(``RIM``), and whether a shot that drew no foul went in, at the rim (``RIM_MAKE``) and elsewhere
(``OTHER_MAKE``). ``ALL`` is the five together, a row a chance. Each is scored on every five, and by the
names of ``NEW`` on the fives that had played fewer than ``NEW_TOGETHER`` possessions together this
season, which is what the candidate is judged by. Each is scored under every value of F7's k.

How often each was expected and how often it happened is counted by how long the five had played
together.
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
    STAGE_2,
    Flowed,
    add_rows,
    beside_of,
    by_game,
    chance_given,
    day_after,
    expect,
    games_to_score,
    losses_of,
    registries,
)
from swish.backtest.matchups import Ended, laid_ended
from swish.common import FeaturesSettings
from swish.features import Context, Registry, context_from, read_registry
from swish.features.familiarity import five_effect_on, pairs_effect_on
from swish.features.known import Known
from swish.features.lineups import OUTCOMES
from swish.features.offense import RIM as AT_THE_RIM
from swish.features.offense import ZONES, garbage_time_rule
from swish.models import familiarity, laid_out
from swish.models.draws import value_of
from swish.models.familiarity import Familiar
from swish.simulator.players import Players, ids_of, players_of

LOST, THREES, RIM = "a turnover", "a three in the half court", "a two at the rim in the half court"
RIM_MAKE, OTHER_MAKE, ALL = "a make at the rim", "a make elsewhere", "a chance as a whole"
EVERY_FIVE = (LOST, THREES, RIM, RIM_MAKE, OTHER_MAKE, ALL)
# A five that has played fewer possessions together than this, at both ends, is a new one.
NEW_TOGETHER = 50
NEW = {scored: f"{scored}, new fives" for scored in EVERY_FIVE}
SCORED = (*(NEW[scored] for scored in EVERY_FIVE), *EVERY_FIVE)
KS = (1000.0, 30000.0, 100000.0)
K = "k"
STAGE = 3
READS = ("F7", "F1", "F2")
_THREES_AT = np.array([value_of(zone) == 3 for zone in ZONES])
_RIM_AT = ZONES.index(AT_THE_RIM)
# The bands of the possessions a five had played together.
_TOGETHER = (1, 50, 200, 600)
_BANDS = ("0: none", "1: 1 to 49", "2: 50 to 199", "3: 200 to 599", "4: 600 or more")


@dataclass(frozen=True)
class FamiliarSettings:
    """The registries a walk builds: ``stage_2`` with everything stage 2's draws read, and F7 under each
    value of its k. ``own`` is the registry's own."""

    stage_2: Registry
    familiar: Mapping[float, Registry]
    own: float


def familiar_settings(features: FeaturesSettings, ks: Sequence[float] = KS) -> FamiliarSettings:
    """What to walk: every value of F7's k, with the registry's own among them."""
    familiar, own = registries(features, READS, K, ks)
    return FamiliarSettings(read_registry(only(features, STAGE_2)), familiar, own)


def score_five(
    flowed: Flowed, day: date, rows: Ended, players: Players, beside: np.ndarray, given: Familiar,
    value: float, own: bool,
) -> None:  # fmt: skip
    """Score what the five's time together adds to a chance, on every five and on the new ones."""
    if not len(rows.shooter):
        return
    laid, each = players.laid, np.arange(len(rows.shooter))
    more_shots = players.more_shots[rows.offense]
    zone = np.maximum(rows.zone, 0)
    shot = rows.zone >= 0
    three, rim, slow = shot & _THREES_AT[zone], shot & (zone == _RIM_AT), shot & ~rows.running
    clean = shot & ~rows.fouled

    def chances(five: np.ndarray) -> dict[str, np.ndarray]:
        mix = laid_out.zones(laid, rows.shooter, rows.against, rows.running, five, more_shots)
        threes = mix[:, _THREES_AT].sum(axis=1)
        made = laid_out.makes(laid, rows.shooter, rows.against, five)[each, zone]
        return {
            LOST: laid_out.turnover(laid, rows.shooter, rows.against, five).sum(axis=1),
            THREES: threes,
            RIM: mix[:, _RIM_AT] / np.where(threes < 1, 1 - threes, 1.0),
            RIM_MAKE: made,
            OTHER_MAKE: made,
        }

    happened = {
        LOST: (np.ones(len(each), dtype=bool), rows.turned),
        THREES: (slow, three),
        RIM: (slow & ~three, rim),
        RIM_MAKE: (clean & rim, rows.made),
        OTHER_MAKE: (clean & ~rim, rows.made),
    }
    with_it = chances(beside + familiarity.shifts(given, rows.shooter, rows.five))
    before = chances(beside)
    played = familiarity.together(given, rows.five)
    new = played < NEW_TOGETHER
    whole = np.zeros((len(each), 2))
    for scored, (which, did) in happened.items():
        both = np.column_stack(
            [losses_of(chance_given(one[scored], did)) for one in (with_it, before)]
        ) * which[:, None]  # fmt: skip
        whole += both
        for name, among in ((scored, which), (NEW[scored], which & new)):
            if among.any():
                add_rows(flowed.draws[name, value], day, both[among], int(among.sum()))
        if own:
            at = np.searchsorted(_TOGETHER, played, side="right")
            for band, words in enumerate(_BANDS):
                inside = which & (at == band)
                if inside.any():
                    expect(
                        flowed, scored, f"possessions together {words}", with_it[scored][inside],
                        before[scored][inside], did[inside],
                    )  # fmt: skip
    add_rows(flowed.draws[ALL, value], day, whole, len(each))
    if new.any():
        add_rows(flowed.draws[NEW[ALL], value], day, whole[new], int(new.sum()))


def walk_familiarity(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    settings: FamiliarSettings,
    *,
    every: int = 1,
    holdout: bool = False,
) -> Flowed:
    """Score F7 on every ``every``-th finished regular season game from ``first`` to ``last``, date by
    date, each from its context at the run's cutoff. ``db`` is a connection from
    ``swish.db.read_copy``. A date's chances are read only once its contexts are built.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``.
    """
    flowed = Flowed(run)
    fits: dict[Hashable, Any] = {}
    for game_date, by_cutoff in sorted(games_to_score(db, first, last, flowed, every, holdout).items()):
        given: dict[str, tuple[Context, dict[float, Context]]] = {}
        for cutoff, game_ids in sorted(by_cutoff.items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    given[game_id] = (
                        context_from(known, settings.stage_2, game_id, stage=STAGE),
                        {
                            value: context_from(known, registry, game_id, stage=STAGE)
                            for value, registry in settings.familiar.items()
                        },
                    )
        # Only now is the date's truth read.
        with Known(db, day_after(game_date)) as known:
            played = by_game(known.rows(queries.GUARDED_PLAYED, [sorted(given), *garbage_time_rule()]))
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
            found = {
                value: one
                for value, given_so in tried.items()
                if (one := familiarity.familiar_of(given_so, ids_of(roster))) is not None
            }
            if not found or laid_out.lay_out(context, (0,)) is None:
                flowed.without_numbers += 1
                continue
            players = players_of(context, roster)
            beside = beside_of(players, rows.shooter, rows.five)
            for value, one in found.items():
                score_five(flowed, game_date, rows, players, beside, one, value, value == settings.own)
            for outcome in OUTCOMES:
                for words, name_of in (
                    ("a five's pairs", pairs_effect_on),
                    ("the five's own", five_effect_on),
                ):
                    slope = tried[settings.own].number("F7", name_of(outcome))
                    if slope is not None:
                        flowed.slope(f"{outcome}, {words}", context.game.season, slope)
    return flowed
