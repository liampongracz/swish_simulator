"""The scored runs of games the user entered an override for, beside the same runs made without it.

The design is in the UI and overrides tab, under "Scored both ways", and in the Backtest and scoring
tab, under "Live tracking": "each game with an override is run both ways, which measures whether manual
input helps". What was chosen is in docs/decisions/2026-12-21-overrides-and-the-ui.md.

A scored run with an override in it is made a second time with the overrides left out, from the same
features and the same seed: its shadow run. ``swish.backtest.live`` scores the two the next morning, on
the same games, against the same prices and the same close:

- **The bets.** The flagged bets of each. A pair is counted only where both runs were priced, so that
  neither side has a game the other lacks.
- **The projections** of the game's margin and total, and of each player an override is about. What a
  run expects of a player here is his mean if he plays times his chance of playing, against what he
  did, which is nothing if he didn't play. The usual scores take the mean if he plays, of the players
  who did, and an override that rules a player out would then never be scored at all.

Scores are written under ``overrides=with`` and ``overrides=without``. How much each override helped is
written by its type and by its source as well (``override_scores``), which the Overrides page shows. An
override the lineups file had
overtaken by the cutoff did nothing in either run and isn't scored, and a run with no other has no pair:
its bets and its shadow's would be the same bets twice. A run whose inputs were out of date has its pair
left out, as its bets are left out of everything but ``stale``.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.bets import GROUPS, RESAMPLES, SEED, Results, Score, Table, resampled, segment_scores
from swish.common.runs import RUNS
from swish.overrides import ActiveOverride, for_game
from swish.pricer.compare import FLAGGED
from swish.pricer.stats import PLAYER_STATS

__all__ = [
    "GAME",
    "GAME_STATS",
    "SCORED_STATS",
    "Pair",
    "bet_scores",
    "override_scores",
    "pair_columns",
    "pair_rows",
    "projection_scores",
    "read_pair",
]

WITH, WITHOUT = "overrides=with", "overrides=without"
# What a pair's rows call the game itself, beside the players' IDs.
GAME = "game"
# The statistics of a game its projection is scored on, by their names in output.projections.
GAME_STATS = ("margin", "total")
# What an override is scored on: its player's line, and the game's margin and total.
SCORED_STATS = ("minutes", "points", "rebounds", "assists", "threes_made", *GAME_STATS)

# What each run expects: by a player's ID or ``GAME``, and by statistic.
Expected = Mapping[tuple[str, str], float]


@dataclass(frozen=True)
class Pair:
    """One scored run's shadow as a day's scoring reads it: its run, its stored edges against the
    snapshots that decide the scored run's flags, the overrides it was made without, and what each
    of the two runs expects of the game and of the players those overrides are about."""

    run_id: str
    edges: list[tuple]
    overrides: tuple[ActiveOverride, ...]
    with_overrides: Expected
    without: Expected


def _expected(
    db: duckdb.DuckDBPyConnection, run_id: str, players: Sequence[str]
) -> dict[tuple[str, str], float]:
    found: dict[tuple[str, str], float] = {}
    named = set()
    for entity_type, entity, stat, mean, p_plays in db.execute(
        queries.EXPECTED, [run_id, list(players)]
    ).fetchall():
        if entity_type == GAME:
            if stat in GAME_STATS:
                found[GAME, str(stat)] = float(mean)
            continue
        named.add(str(entity))
        if stat in PLAYER_STATS:
            found[str(entity), str(stat)] = float(mean) * (1.0 if p_plays is None else float(p_plays))
    # A player with no row at all never took the floor in the run's games: it expects nothing of him.
    for entity in players:
        if entity not in named:
            found.update({(entity, stat): 0.0 for stat in PLAYER_STATS})
    return found


def read_pair(
    db: duckdb.DuckDBPyConnection, run_id: str, snapshot_ids: Sequence[int], *, projections: bool
) -> Pair | None:
    """The shadow of a scored run, or None where it has none that passed its checks, or where no
    override did anything in the run, so that there is nothing to compare. ``projections`` asks for what
    the two runs expect as well, which a game with no result yet has no use for."""
    found = db.execute(queries.SHADOW_OF, [run_id]).fetchone()
    if found is None:
        return None
    shadow_id, game_id, cutoff_at, override_ids = found
    applied = set(override_ids or ())
    overrides = tuple(
        one for one in for_game(db, game_id, cutoff_at) if one.override_id in applied and not one.is_overtaken
    )
    if not overrides:
        return None
    players = sorted({str(one.player_id) for one in overrides if one.player_id is not None})
    return Pair(
        run_id=str(shadow_id),
        edges=db.execute(queries.STORED_EDGES, [shadow_id, list(snapshot_ids)]).fetchall(),
        overrides=overrides,
        with_overrides=_expected(db, run_id, players) if projections else {},
        without=_expected(db, str(shadow_id), players) if projections else {},
    )


def _line_of(player_id: int | None, results: Results) -> dict[tuple[str, str], float]:
    """What a player did: his line, or nothing of everything if he didn't play. Empty where no box
    score has been loaded, since he may have played."""
    if player_id is None or not results.players:
        return {}
    line = results.players.get(player_id)
    if line is None:
        return {(str(player_id), stat): 0.0 for stat in PLAYER_STATS}
    return {(str(player_id), stat): line[stat] for stat in PLAYER_STATS if stat in line}


def pair_rows(day: date, game_id: str, cutoff: str, pair: Pair, results: Results) -> list[tuple]:
    """A pair's projections set against what happened: a row for each override and each statistic of
    its player, and of the game. A game with two overrides has its margin under both, and
    ``projection_scores`` counts it once."""
    real = {(GAME, "margin"): results.margin, (GAME, "total"): results.total}
    rows: list[tuple] = []
    for override in pair.overrides:
        for (who, stat), actual in {**_line_of(override.player_id, results), **real}.items():
            given, without = pair.with_overrides.get((who, stat)), pair.without.get((who, stat))
            if given is None or without is None:
                continue
            rows.append(
                (day, game_id, cutoff, who, stat, override.override_id, override.override_type,
                 override.source, given, without, float(actual))
            )  # fmt: skip
    return rows


_COLUMNS: tuple[tuple[str, Any], ...] = (
    ("game_date", "datetime64[D]"), ("game_id", object), ("cutoff", object), ("entity", object),
    ("stat", object), ("override_id", np.int64), ("override_type", object), ("source", object),
    ("projected_with", float), ("projected_without", float), ("actual", float),
)  # fmt: skip


def pair_columns(rows: Sequence[tuple]) -> dict[str, np.ndarray]:
    return {name: np.array([row[at] for row in rows], dtype=kind) for at, (name, kind) in enumerate(_COLUMNS)}


def projection_scores(rows: Mapping[str, np.ndarray]) -> list[Score]:
    """How far each side's projections were from what happened, by statistic: the absolute miss
    (``mae``) and the signed one (``bias``, above zero where it ran high)."""
    if not rows or not len(rows["actual"]):
        return []
    whose = list(zip(rows["game_id"], rows["cutoff"], rows["entity"], rows["stat"], strict=True))
    # One row of each, however many overrides it is under.
    once = np.array(sorted({key: at for at, key in enumerate(whose)}.values()), dtype=np.int64)
    found: list[Score] = []
    for side, column in ((WITH, "projected_with"), (WITHOUT, "projected_without")):
        apart = (rows[column] - rows["actual"])[once]
        for stat in (*PLAYER_STATS, *GAME_STATS):
            missed = apart[rows["stat"][once] == stat]
            if len(missed):
                found.append(Score(f"{side}|stat={stat}", "mae", float(np.abs(missed).mean()), len(missed)))
                found.append(Score(f"{side}|stat={stat}", "bias", float(missed.mean()), len(missed)))
    return found


def override_scores(
    rows: Mapping[str, np.ndarray], *, resamples: int = RESAMPLES, seed: int = SEED
) -> list[Score]:
    """How much the overrides helped, all of them (``override=all``), by type (``override_type=...``) and by
    source (``override_source=...``), each by statistic.

    An override's gain is how much closer to what happened the run with it was than the run without, in
    the statistic's own units and below zero where it was further off. ``scored`` is how many overrides
    there are, ``gain`` the average with the middle 90 percent of it over resamples of the dates, and
    ``win_rate`` the share of the overrides that moved the projection that moved it closer. A player's
    game counts once, at the last cutoff an override was in, since a morning's override is in all three
    runs, and so does a game's margin under two overrides. One until a date is scored in each game of
    his it covered."""
    if not rows or not len(rows["actual"]):
        return []
    gain = np.abs(rows["projected_without"] - rows["actual"]) - np.abs(
        rows["projected_with"] - rows["actual"]
    )
    place = np.array([RUNS.index(cutoff) for cutoff in rows["cutoff"]])
    named = [("override=all", np.ones(len(gain), dtype=bool))]
    for column, word in (("override_type", "override_type"), ("source", "override_source")):
        kinds = sorted({str(one) for one in rows[column]})
        named += [(f"{word}={one}", rows[column] == one) for one in kinds]
    found: list[Score] = []
    for name, mine in named:
        for stat in SCORED_STATS:
            chosen = np.flatnonzero(mine & (rows["stat"] == stat))
            if not len(chosen):
                continue
            last: dict[tuple[str, str], int] = {}
            for at in sorted(chosen.tolist(), key=lambda one: int(place[one])):
                last[str(rows["game_id"][at]), str(rows["entity"][at])] = at
            once = np.array(sorted(last.values()), dtype=np.int64)
            segment = f"{name}|stat={stat}"
            scored = len(np.unique(rows["override_id"][chosen]))
            found.append(Score(segment, "scored", float(scored), scored))
            count, _, mean, low, high, _ = resampled(gain[once], rows["game_date"][once], resamples, seed)
            assert mean is not None
            found.append(Score(segment, "gain", mean, count, low, high))
            moved = gain[once][gain[once] != 0]
            if len(moved):
                found.append(Score(segment, "win_rate", float(np.mean(moved > 0)), len(moved)))
    return found


def _runs_in(table: Table) -> np.ndarray:
    """Each bet's game and cutoff, as one word. The cutoff is kept as its place in ``RUNS``."""
    found: np.ndarray = np.char.add(
        np.char.add(table.columns["game_id"], "|"), table.columns["cutoff"].astype(str)
    )
    return found


def _segments(table: Table, side: str) -> list[tuple[str, np.ndarray]]:
    flagged = table.word("status", FLAGGED) & ~table.columns["stale"]
    named = [(side, flagged)]
    named += [(f"{side}|group={group}", flagged & table.group(group)) for group in GROUPS]
    named += [(f"{side}|cutoff={cutoff}", flagged & table.word("cutoff", cutoff)) for cutoff in RUNS]
    return [(name, mask) for name, mask in named if mask.any()]


def bet_scores(live: Table | None, shadow: Table | None) -> list[Score]:
    """The flagged bets of the runs with overrides, out of all the ``live`` runs' bets, and those of
    their ``shadow`` runs. A game and cutoff counts only where both runs have a priced side."""
    if live is None or shadow is None or not len(live) or not len(shadow):
        return []
    of_live, of_shadow = _runs_in(live), _runs_in(shadow)
    both = np.intersect1d(of_live, of_shadow)
    found: list[Score] = []
    for side, table, runs in ((WITH, live, of_live), (WITHOUT, shadow, of_shadow)):
        mine = table.where(np.isin(runs, both))
        found += segment_scores(mine, _segments(mine, side))
    return found
