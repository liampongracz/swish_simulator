"""What the pricer's tests share: the seed files' markets and books, simulated games built by hand or
played by the loop, and odds written into a database."""

import csv
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import duckdb
import numpy as np

from swish.common import PricerSettings
from swish.db import transaction
from swish.pricer.consensus import Book, Price
from swish.pricer.settle import Market
from swish.simulator import loop, seeds
from swish.simulator.output import COUNT, LOOP_STATS, Simulations
from swish.simulator.rates import at_league_rates, stand_in
from swish.simulator.rotation import made_up, roster_of
from tests.helpers import REPO_ROOT

CONFIG = PricerSettings()
GAME_ID = "0022500100"
HOME_TEAM, AWAY_TEAM = 1610612743, 1610612747
HOME_PLAYERS = tuple(range(101, 111))
AWAY_PLAYERS = tuple(range(201, 211))
# Stage 1's statistics as it names them (swish.simulator.stage1.STAGE_1_STATS).
STAGE_1_STATS = ("seconds", "points", "rebounds", "assists", "threes", "steals", "blocks", "turnovers")
CUTOFF = datetime(2025, 11, 20, 22, 0, tzinfo=UTC)
LOADED = datetime(2025, 11, 21, 12, tzinfo=UTC)


def _seed(name: str) -> list[dict[str, str]]:
    with (REPO_ROOT / "database" / "seeds" / name).open(newline="") as file:
        return list(csv.DictReader(file))


MARKETS = {
    row["market_key"]: Market(
        row["market_key"],
        row["scope"],
        row["period"],
        row["stat_name"],
        row["settle_rule"],
        row["collect_group"],
    )
    for row in _seed("market.markets.csv")
}
BOOKS = {
    row["book_key"]: Book(row["book_key"], row["is_sharp"] == "true", row["is_bettable"] == "true")
    for row in _seed("market.books.csv")
}
# The nine US books, all bettable, in the seed file's order.
US_BOOKS = tuple(key for key, book in BOOKS.items() if book.is_bettable)
# Settings whose blend of every market is the model alone, a weight of 1. A flag is read on the
# blend, and a market with no weight has none, so these show the flag and what holds it back on
# the model's own numbers.
MODEL_ALONE = PricerSettings(blend=dict.fromkeys(MARKETS, 1.0))


def built(
    lines: dict[str, np.ndarray],
    points: np.ndarray,
    stage: int = 2,
    stats: Sequence[str] = LOOP_STATS,
    active: np.ndarray | None = None,
    periods: np.ndarray | None = None,
    possessions: np.ndarray | None = None,
    overtimes: np.ndarray | None = None,
) -> Simulations:
    """Simulated games made by hand: ``lines`` by statistic, each by game, team and place, the
    statistics not given left at zero."""
    games, places = points.shape[0], len(HOME_PLAYERS)
    held = np.zeros((games, 2, places, len(stats)), dtype=COUNT)
    for column, stat in enumerate(stats):
        if stat in lines:
            held[..., column] = lines[stat]
    seconds = held[..., stats.index("seconds")]
    played = seconds > 0
    return Simulations(
        game_id=GAME_ID,
        stage=stage,
        roster=roster_of(HOME_TEAM, AWAY_TEAM, HOME_PLAYERS, AWAY_PLAYERS),
        stats=tuple(stats),
        lines=held,
        active=played if active is None else active,
        started=np.zeros((games, 2, places), dtype=bool),
        points=points.astype(COUNT),
        overtimes=np.zeros(games, dtype=np.int8) if overtimes is None else overtimes,
        periods=periods,
        possessions=possessions,
    )


def by_margin(margins: Sequence[int], total: int = 220) -> Simulations:
    """Games with these home margins, at this total where the margin is even and one less where it
    is odd, and every player sitting."""
    margin = np.asarray(margins, dtype=np.int64)
    home = (total + margin) // 2
    points = np.stack([home, home - margin], axis=1)
    games = len(margin)
    zero = np.zeros((games, 2, len(HOME_PLAYERS)), dtype=np.int64)
    return built({"seconds": zero}, points)


def played(games: int = 400, seed: int = 7) -> Simulations:
    """A made-up matchup played by the loop at the stand-in league's rates."""
    roster = roster_of(HOME_TEAM, AWAY_TEAM, HOME_PLAYERS, AWAY_PLAYERS)
    rates = at_league_rates(stand_in(), roster.places)
    return loop.play(
        GAME_ID, rates, roster, made_up(roster.places), games,
        seeds.stream(seed, 0, seeds.TIP), seeds.stream(seed, 0, seeds.FLOOR),
    )  # fmt: skip


def stage_one(games: int = 2000, seed: int = 3) -> Simulations:
    """Stage 1's form: each player's line drawn by himself, the scores apart from them. The
    visitors' last player has no rate for steals, so stage 1 marks every game he enters."""
    random = np.random.default_rng(seed)
    places = len(HOME_PLAYERS)
    shape = (games, 2, places)
    entered = random.random(shape) < np.linspace(1.0, 0.3, places)
    minutes = np.where(entered, random.normal(np.linspace(34, 8, places), 4, shape).clip(1, 48), 0)
    lines = {"seconds": np.rint(minutes * 60).astype(np.int64)}
    for stat, rate in zip(STAGE_1_STATS[1:], (0.5, 0.2, 0.12, 0.06, 0.03, 0.02, 0.05), strict=True):
        lines[stat] = np.where(entered, random.poisson(rate * minutes), 0)
    lines["steals"][:, 1, places - 1] = np.where(entered[:, 1, places - 1], -1, 0)
    margin = np.rint(random.normal(3, 12, games)).astype(np.int64)
    margin[margin == 0] = 1
    total = np.rint(random.normal(225, 18, games)).astype(np.int64)
    home = (total + margin) // 2
    points = np.stack([home, home - margin], axis=1)
    return built(lines, points, stage=1, stats=STAGE_1_STATS, active=entered)


def american(decimal: float) -> int:
    return round((decimal - 1) * 100) if decimal >= 2 else round(-100 / (decimal - 1))


def decimal(american_price: int) -> float:
    return 1 + american_price / 100 if american_price > 0 else 1 + 100 / -american_price


def price(
    book: str,
    market: str,
    outcome: str,
    line: float | None,
    american_price: int,
    player_id: int | None = None,
    snapshot_id: int = 1,
    updated: datetime | None = None,
) -> Price:
    return Price(snapshot_id, book, market, player_id, outcome, line, decimal(american_price), updated)


def two_sided(
    market: str,
    line: float | None,
    first: int,
    second: int,
    books: Sequence[str] = US_BOOKS[:5],
    player_id: int | None = None,
    snapshot_id: int = 1,
) -> list[Price]:
    """Every one of ``books`` posting the same two prices at the same line."""
    sides = {
        "h2h": ("home", "away"), "spreads": ("home", "away"), "totals": ("over", "under"),
    }.get(market, ("over", "under"))  # fmt: skip
    second_line = -line if (line is not None and market == "spreads") else line
    return [
        one
        for book in books
        for one in (
            price(book, market, sides[0], line, first, player_id, snapshot_id),
            price(book, market, sides[1], second_line, second, player_id, snapshot_id),
        )
    ]


def write_snapshot(
    db: duckdb.DuckDBPyConnection,
    snapshot_id: int,
    prices: Sequence[Price],
    slot_at: datetime,
    market_set: str = "game_lines",
    label: str = "interval",
    game_id: str = GAME_ID,
    taken_after: timedelta = timedelta(seconds=30),
) -> None:
    """One snapshot and its prices in market.odds."""
    snapshot_at = slot_at + taken_after
    with transaction(db):
        db.execute(
            """
            INSERT INTO market.odds_snapshots VALUES (
                ?, ?, ?, 'event', ?, ?, ?, ?, ?, false, false, 1, ?, 'odds_api', 1, 1, ?
            )
            """,
            [
                snapshot_id, game_id, market_set, snapshot_at, snapshot_at, slot_at,
                slot_at + timedelta(hours=2), label, len(prices), LOADED,
            ],
        )  # fmt: skip
        for one in prices:
            db.execute(
                "INSERT INTO market.odds VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    snapshot_id, one.book_key, one.market_key, one.player_id,
                    None if one.player_id is None else f"player {one.player_id}",
                    one.book_updated_at or snapshot_at, one.outcome, one.line, one.price_decimal,
                    american(one.price_decimal),
                ],
            )  # fmt: skip
