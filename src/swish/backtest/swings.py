"""The player's night scored: are a player's nights as far apart as the ranges say?

Step 2.6b of the possession model, its first part. The design is in the Possession model tab,
under "Ranges": "the 50 and 80 percent ranges for player statistics, margins and totals must
contain the result at those rates", and the player's night is "kept only if coverage improves".
What was chosen is in docs/decisions/2026-12-11-the-players-night.md.

Whole lines wait for simulated games. This scores the two counts the swing (C13) moves, each
where everything else is given:

- **Usage**: the chances a player ended in a game, given the fives he was on the floor with and
  how many chances each of them ended. What is expected is his share of each five's strengths
  (C1), and chance alone spreads the count as a binomial's.
- **Accuracy**: the shots he made, given his attempts from each zone that drew no foul. What is
  expected is his accuracy from each zone (C3).

Each count's miss is set against four widths, each adding to the one before:

1. ``ALONE``: the binomial spread, which is all the draws of a simulated game give.
2. ``UNSURE``: and the uncertainty of the rate itself, from the sample behind it, the second
   layer of the design's ranges.
3. ``LEAGUE``: and the league's swing, the same for every player.
4. ``OWN``: and the player's own swing in place of the league's.

For each width there is the mean of the squared miss over the squared miss expected, which is 1
for a range of the right width and above 1 for one too narrow, and how often the middle half and
the middle four fifths of the range held the count. A count is a whole number, spread evenly from
half below it to half above, as ``swish.models.ranges`` has it, and the range is a normal curve's,
so only a night with a binomial spread of ``LEAST_SPREAD`` or more is counted for the coverage.

Two comparisons are scored by the log loss of a normal curve with each width, the dates
resampled: the league's swing against none, which says whether the layer is kept, and the
player's own against the league's, which says whether a player's own swing is worth having.

Each game's context is built at the run's cutoff, and its chances are read through the feature
builder's reader opened the day after.
"""

import math
from collections import defaultdict
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb

from swish.backtest import queries
from swish.backtest.draws import RATE_FEATURES, Draw, registry_of
from swish.backtest.errors import BacktestError
from swish.backtest.walk import HOLDOUT_SEASON, REGULAR_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Context, Registry, context_from
from swish.features.known import Known
from swish.features.offense import ON_THE_FLOOR, ZONES, accuracy_of, garbage_time_rule
from swish.models import draws
from swish.models.swings import swings_of

USAGE, ACCURACY = "usage", "accuracy"
COUNTS = (USAGE, ACCURACY)
ALONE, UNSURE, LEAGUE, OWN = "chance alone", "the rate's uncertainty", "the league's swing", "his own swing"
WIDTHS = (ALONE, UNSURE, LEAGUE, OWN)
# The two comparisons: the new width and the one it is set against.
KEPT, PERSONAL = (LEAGUE, UNSURE), (OWN, LEAGUE)
COMPARED = (KEPT, PERSONAL)
# The ranges a width is held to, and how many standard deviations each side of the middle a normal
# curve's reaches.
RANGES = (0.5, 0.8)
_REACH = (0.6744897501960817, 1.2815515655446004)
# A night is counted for the coverage only with a binomial spread of this much: under it a count
# has too few values for a normal curve's range.
LEAST_SPREAD = 1.0
FEATURES = (*RATE_FEATURES, "C13")
STAGE = 2
_READ_AT = time(12)

# What a five ended: the five, the player and how many. And a player's attempts and makes by zone.
Ended = tuple[Sequence[int], int, int]
Shots = tuple[int, Sequence[int]]


def swings_registry(features: FeaturesSettings) -> Registry:
    """The registry with only the players' own rates and the swing (C13) built."""
    return registry_of(features, FEATURES)


@dataclass
class Width:
    """One count under one width: the nights, the sum of each night's squared miss over the one
    expected, the nights counted for the coverage, and how much of each of ``RANGES`` held the
    count, summed over them."""

    nights: int = 0
    ratio: float = 0.0
    ranged: int = 0
    held: list[float] = field(default_factory=lambda: [0.0] * len(RANGES))

    def add(self, missed: float, expected: float, spread: float) -> None:
        self.nights += 1
        self.ratio += missed**2 / expected
        if spread >= LEAST_SPREAD:
            self.ranged += 1
            for place, reach in enumerate(_REACH):
                # The count is spread from half below it to half above.
                half = reach * math.sqrt(expected)
                self.held[place] += max(min(missed + 0.5, half) - max(missed - 0.5, -half), 0.0)


def _loss(missed: float, expected: float) -> float:
    """The log loss of a normal curve with a squared miss of ``expected`` on a miss."""
    return 0.5 * (math.log(2 * math.pi * expected) + missed**2 / expected)


@dataclass
class Swung:
    """What a walk of the players' nights gives.

    ``widths`` has each of ``COUNTS`` under each of ``WIDTHS``, and ``draws`` each count's two
    comparisons of ``COMPARED``, the new width as a ``Draw``'s players and the one it is set
    against as its league. ``without_rates`` counts the games whose context had no rate or no
    swing to read, and ``without_chances`` those with no chance loaded.
    """

    run: str
    widths: dict[str, dict[str, Width]] = field(
        default_factory=lambda: {count: {width: Width() for width in WIDTHS} for count in COUNTS}
    )
    draws: dict[str, dict[tuple[str, str], Draw]] = field(
        default_factory=lambda: {count: {pair: Draw() for pair in COMPARED} for count in COUNTS}
    )
    games: int = 0
    dates: int = 0
    without_rates: int = 0
    without_chances: int = 0

    def add(self, count: str, day: date, missed: float, spread: float, wider: Sequence[float]) -> None:
        """One night of one count: how far it fell from what was expected, its binomial spread,
        and what each of the three widths after ``ALONE`` adds to the squared miss expected, each
        on top of the binomial spread."""
        if spread <= 0:
            return
        expected = {ALONE: spread}
        for width, more in zip(WIDTHS[1:], wider, strict=True):
            expected[width] = spread + more
        for width in WIDTHS:
            self.widths[count][width].add(missed, expected[width], spread)
        for new, old in COMPARED:
            self.draws[count][new, old].add_losses(
                day, _loss(missed, expected[new]), _loss(missed, expected[old])
            )


def _samples(context: Context, feature_id: str) -> dict[tuple[int, str], float]:
    """The sample behind each player's value of one feature, by the player and the value's name."""
    return {
        (value.player_id, value.name): value.sample
        for value in context.of(feature_id)
        if value.player_id is not None and value.sample is not None
    }


def score_game(
    swung: Swung, day: date, context: Context, ended: Sequence[Ended], shots: Sequence[Shots]
) -> None:
    """Score one game: each player's chances ended and shots made, against the four widths. A
    player the context has no rate of his own for is left out."""
    rates = draws.offense(context)
    player_ids = sorted(rates.players) if rates is not None else []
    given = swings_of(context, player_ids)
    if rates is None or given is None:
        swung.without_rates += 1
        return
    place_of = {player_id: place for place, player_id in enumerate(player_ids)}

    # Usage: each player's count, what was expected and its binomial spread over the fives.
    counted: defaultdict[tuple[int, ...], dict[int, int]] = defaultdict(dict)
    for five, player_id, count in ended:
        if len(five) == ON_THE_FLOOR:
            counted[tuple(int(one) for one in five)][int(player_id)] = int(count)
    got: defaultdict[int, float] = defaultdict(float)
    expected: defaultdict[int, float] = defaultdict(float)
    spread: defaultdict[int, float] = defaultdict(float)
    for five, counts in counted.items():
        chances = sum(count for player_id, count in counts.items() if player_id in five)
        strengths = [rates.of(player_id).strength for player_id in five]
        total = sum(strengths)
        if chances <= 0 or total <= 0:
            continue
        for player_id, strength in zip(five, strengths, strict=True):
            share = strength / total
            got[player_id] += counts.get(player_id, 0)
            expected[player_id] += chances * share
            spread[player_id] += chances * share * (1 - share)
    behind = _samples(context, "C1")
    for player_id in sorted(expected):
        if player_id not in place_of:
            continue
        place, strength = place_of[player_id], rates.of(player_id).strength
        # The log of a rate counted from n events is unsure by about one over n, squared.
        sample = behind.get((player_id, "strength"), 0.0) * strength
        unsure = 1.0 / sample if sample > 0 else 0.0
        # A swing of the log of his strength moves the count by its binomial spread times it.
        wider = [
            (unsure + swing**2) * spread[player_id] ** 2
            for swing in (0.0, given.league_usage, float(given.usage[place]))
        ]
        swung.add(USAGE, day, got[player_id] - expected[player_id], spread[player_id], wider)

    # Accuracy: each player's makes, against his accuracy from each zone he shot from.
    behind = _samples(context, "C3")
    for player_id, by_zone in shots:
        if player_id not in place_of:
            continue
        place, accuracy = place_of[player_id], rates.of(player_id).accuracy
        tried, made = by_zone[0::2], by_zone[1::2]
        missed = sum(made[at] - tried[at] * accuracy[at] for at in range(len(ZONES)))
        binomial = sum(tried[at] * accuracy[at] * (1 - accuracy[at]) for at in range(len(ZONES)))
        unsure = 0.0
        for at, zone in enumerate(ZONES):
            sample = behind.get((player_id, accuracy_of(zone)), 0.0)
            if sample > 0:
                unsure += tried[at] ** 2 * accuracy[at] * (1 - accuracy[at]) / sample
        wider = [
            unsure + (swing * binomial) ** 2
            for swing in (0.0, given.league_accuracy, float(given.accuracy[place]))
        ]
        swung.add(ACCURACY, day, missed, binomial, wider)


def walk_swings(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Swung:
    """Score the players' nights of the finished games from ``first`` to ``last``, date by date,
    each game from its context at the run's cutoff.

    ``db`` is a connection from ``swish.db.read_copy``, and the registry one from
    ``swings_registry``. A date's chances are read only once its contexts are built, through the
    feature builder's reader opened the day after.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``.
    """
    by_date: defaultdict[date, defaultdict[datetime, list[str]]] = defaultdict(lambda: defaultdict(list))
    for game_date, game_id, tip_at, season in db.execute(
        queries.GAMES_TO_WALK, [first, last, list(season_types)]
    ).fetchall():
        if season == HOLDOUT_SEASON and not holdout:
            raise BacktestError(
                f"{first} to {last} reaches into {season}-{(season + 1) % 100:02d}, the season held back. "
                "It is scored once, when a stage is finished, and never to tune or to choose."
            )
        if tip_at is not None:
            by_date[game_date][cutoff_of(run, game_date, tip_at)].append(game_id)

    swung = Swung(run)
    fits: dict[Hashable, Any] = {}
    for game_date in sorted(by_date):
        contexts: dict[str, Context] = {}
        for cutoff, game_ids in sorted(by_date[game_date].items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    contexts[game_id] = context_from(known, registry, game_id, stage=STAGE)
        # Only now is the date's truth read.
        games = sorted(contexts)
        after = datetime.combine(game_date + timedelta(days=1), _READ_AT, tzinfo=EASTERN)
        ended: defaultdict[str, list[Ended]] = defaultdict(list)
        shots: defaultdict[str, list[Shots]] = defaultdict(list)
        with Known(db, after) as known:
            for game_id, five, player_id, count in known.rows(
                queries.ENDED_BY_FIVES_PLAYED, [games, *garbage_time_rule()]
            ):
                ended[game_id].append((five, int(player_id), int(count)))
            for game_id, player_id, *by_zone in known.rows(
                queries.CLEAN_SHOTS_PLAYED, [games, *garbage_time_rule()]
            ):
                shots[game_id].append((int(player_id), [int(count or 0) for count in by_zone]))
        for game_id in games:
            if game_id in ended:
                score_game(swung, game_date, contexts[game_id], ended[game_id], shots[game_id])
            else:
                swung.without_chances += 1
        swung.games += len(games)
        swung.dates += 1
    return swung
