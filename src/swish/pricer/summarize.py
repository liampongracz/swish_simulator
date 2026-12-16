"""Part 1 of the pricer: a run's simulated games summarized, with no odds.

The design is in the Pricer tab, under "From simulated games to projections" and "From simulated
games to probabilities". What was chosen is in docs/decisions/2026-12-16-the-pricer.md.

- **Projections** (``projections``): for every player, team and the game, each statistic's mean,
  standard deviation and 10th to 90th percentiles. A player's are over the simulated games he took
  the floor in, with the share of games he did beside them, so 18 points at a 60 percent chance of
  playing means 18 points if he plays. A share, such as a team's chance of winning or the chance of
  overtime, has its mean alone, and so do the model's fair spread and total.
- **Two peaks.** A player's statistic is marked bimodal when one uncertain teammate's availability
  moves its average by more than half a standard deviation (``config/pricer.toml``): the games he
  took the floor in, split on whether that teammate was in uniform.
- **Priced lines** (``priced_lines``): the model's win and push shares for each side of each line
  worth storing. Game lines at every half point within ``line_range`` of the market's line, or of the
  model's fair line without odds, and every line a book posts. Props at every posted line and, for
  the standard markets, the model's fair line. A backtest can ask for the posted lines alone.
"""

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from swish.common import PricerSettings
from swish.pricer.consensus import modal_line
from swish.pricer.model import MILESTONES, Model
from swish.pricer.settle import Market, Shares
from swish.pricer.stats import PLAYER_STATS, counted
from swish.simulator.output import TEAM_DREB, TEAM_OREB

__all__ = [
    "FULL_GAME",
    "PERIODS",
    "LinePrice",
    "Projection",
    "Summary",
    "priced_lines",
    "projections",
]

FULL_GAME = "full_game"
QUARTERS = ("first_quarter", "second_quarter", "third_quarter", "fourth_quarter")
HALVES = (("first_half", (0, 1)), ("second_half", (2, 3)))
PERIODS = (FULL_GAME, "first_half", "second_half", *QUARTERS)
PERCENTILES = (10, 25, 50, 75, 90)
# The outcomes of each settle rule, the first being the side a market's line is written from.
OUTCOMES = {
    "moneyline": ("home", "away"),
    "spread": ("home", "away"),
    "total": ("over", "under"),
    "player_over_under": ("over", "under"),
    "player_yes_no": ("yes", "no"),
}


@dataclass(frozen=True)
class Summary:
    """The numbers one statistic is reduced to."""

    mean: float
    sd: float | None = None
    p10: float | None = None
    p25: float | None = None
    p50: float | None = None
    p75: float | None = None
    p90: float | None = None


@dataclass(frozen=True)
class Projection:
    """One row of output.projections, without its run."""

    entity_type: str
    entity_id: str
    stat_name: str
    period: str
    summary: Summary
    p_plays: float | None = None
    is_bimodal: bool = False


@dataclass(frozen=True)
class LinePrice:
    """One row of output.market_projections, without its run."""

    market_key: str
    player_id: int | None
    outcome: str
    line: float | None
    shares: Shares

    @property
    def model_prob(self) -> float:
        return self.shares.win

    @property
    def push_prob(self) -> float:
        return self.shares.push


def summary_of(values: np.ndarray) -> Summary:
    """The mean, the standard deviation and the percentiles of some simulated values."""
    values = np.asarray(values, dtype=float).reshape(-1)
    p10, p25, p50, p75, p90 = (float(one) for one in np.percentile(values, PERCENTILES))
    return Summary(float(values.mean()), float(values.std()), p10, p25, p50, p75, p90)


def _share(values: np.ndarray) -> Summary:
    return Summary(float(np.mean(values)))


def _bimodal(
    values: np.ndarray, kept: np.ndarray, others: Sequence[np.ndarray], config: PricerSettings
) -> bool:
    """Whether one of ``others``, each an uncertain teammate's being in uniform in every game, moves
    the mean of ``values`` over the ``kept`` games by more than the threshold."""
    mine = values[kept].astype(float)
    spread = float(mine.std())
    if spread <= 0:
        return False
    for active in others:
        split = active[kept]
        sitting, playing = mine[~split], mine[split]
        if min(len(sitting), len(playing)) < config.bimodal_min_games:
            continue
        if abs(float(playing.mean()) - float(sitting.mean())) > config.bimodal_shift * spread:
            return True
    return False


def _player_rows(model: Model, config: PricerSettings) -> list[Projection]:
    sims = model.sims
    games = sims.games
    rows: list[Projection] = []
    in_uniform = sims.active.mean(axis=0)
    stats = {name: counted(sims, name) for name in PLAYER_STATS}
    milestones = {name: model.milestone(name) for name in MILESTONES} if model.gives_milestones else {}
    for player_id, (team, place) in model.places.items():
        played = model.played[:, team, place]
        if not played.any():
            continue
        p_plays = float(played.sum()) / games
        uncertain = [
            sims.active[:, team, other]
            for other in range(sims.roster.places)
            if other != place
            and sims.roster.player_ids[team, other]
            and config.uncertain_from < in_uniform[team, other] < config.uncertain_to
        ]
        for name, found in stats.items():
            if found is None:
                continue
            kept = played & found.known[:, team, place]
            if not kept.any():
                continue
            values = found.values[:, team, place]
            rows.append(
                Projection(
                    "player",
                    str(player_id),
                    name,
                    FULL_GAME,
                    summary_of(values[kept]),
                    p_plays,
                    _bimodal(values, kept, uncertain, config),
                )
            )
        for name, reached in milestones.items():
            rows.append(
                Projection(
                    "player", str(player_id), name, FULL_GAME, _share(reached[played, team, place]), p_plays
                )
            )
    return rows


def _periods(points: np.ndarray) -> list[tuple[str, np.ndarray]]:
    """A team's or the game's points by quarter and half, from points by game and period. A second
    half and a fourth quarter hold no overtime."""
    found = [(name, points[:, at]) for at, name in enumerate(QUARTERS) if at < points.shape[1]]
    for name, (first, second) in HALVES:
        if second < points.shape[1]:
            found.append((name, points[:, first] + points[:, second]))
    return found


def _team_rows(model: Model) -> list[Projection]:
    sims = model.sims
    rows: list[Projection] = []
    margin = sims.margin
    rebounds = counted(sims, "rebounds")
    for team, team_id in enumerate(sims.roster.team_ids):
        entity = str(team_id)
        points = sims.points[:, team].astype(float)
        rows.append(Projection("team", entity, "points", FULL_GAME, summary_of(points)))
        if sims.periods is not None:
            for period, values in _periods(sims.periods[:, team, :].astype(float)):
                rows.append(Projection("team", entity, "points", period, summary_of(values)))
        if sims.possessions is not None:
            possessions = sims.possessions[:, team, :].astype(float).sum(axis=1)
            rows.append(Projection("team", entity, "possessions", FULL_GAME, summary_of(possessions)))
        if rebounds is not None and sims.team_lines is not None:
            players = np.where(rebounds.known[:, team, :], rebounds.values[:, team, :], 0).sum(axis=1)
            whole = players + sims.team_stat(TEAM_OREB)[:, team] + sims.team_stat(TEAM_DREB)[:, team]
            rows.append(Projection("team", entity, "rebounds", FULL_GAME, summary_of(whole)))
        won = margin > 0 if team == 0 else margin < 0
        rows.append(Projection("team", entity, "win", FULL_GAME, _share(won)))
    return rows


def _game_rows(model: Model, markets: Mapping[str, Market]) -> list[Projection]:
    sims = model.sims
    entity = sims.game_id
    rows = [
        Projection("game", entity, "margin", FULL_GAME, summary_of(sims.margin)),
        Projection("game", entity, "total", FULL_GAME, summary_of(sims.total)),
        Projection("game", entity, "overtime", FULL_GAME, _share(sims.overtimes > 0)),
    ]
    if sims.periods is not None:
        home = _periods(sims.periods[:, 0, :].astype(float))
        away = dict(_periods(sims.periods[:, 1, :].astype(float)))
        for period, values in home:
            rows.append(Projection("game", entity, "margin", period, summary_of(values - away[period])))
            rows.append(Projection("game", entity, "total", period, summary_of(values + away[period])))
    if sims.possessions is not None:
        possessions = sims.possessions.astype(float).sum(axis=2).mean(axis=1)
        minutes = 48 + 5 * sims.overtimes.astype(float)
        rows.append(Projection("game", entity, "possessions", FULL_GAME, summary_of(possessions)))
        rows.append(Projection("game", entity, "pace", FULL_GAME, summary_of(possessions * 48 / minutes)))
    for stat, key in (("fair_spread", "spreads"), ("fair_total", "totals")):
        market = markets.get(key)
        line = model.fair(market) if market is not None else None
        if line is not None:
            rows.append(Projection("game", entity, stat, FULL_GAME, Summary(line)))
    return rows


def projections(model: Model, markets: Mapping[str, Market], config: PricerSettings) -> list[Projection]:
    """Every row of output.projections for one run: the players', the teams' and the game's."""
    return [*_player_rows(model, config), *_team_rows(model), *_game_rows(model, markets)]


def _around(center: float, reach: float) -> list[float]:
    """Every half point within ``reach`` of a line, the line on the grid of half points."""
    middle = round(center * 2) / 2
    steps = math.floor(reach * 2 + 1e-9)
    return [middle + step / 2 for step in range(-steps, steps + 1)]


def priced_lines(
    model: Model,
    markets: Iterable[Market],
    posted: Mapping[tuple[str, int | None], Iterable[float | None]],
    config: PricerSettings,
    only_posted: bool = False,
) -> list[LinePrice]:
    """The model's shares for each side of each line worth storing.

    ``posted`` has, by market and player (None for a game market), the lines the books post, each
    from the market's first side: a spread is the home team's. A game line is priced at every half
    point within ``line_range`` of the posted line most books share, or of the model's fair line
    where none is posted. A prop is priced at every posted line and, in a standard market, the
    model's fair line. ``only_posted`` keeps the posted lines alone, for a backtest.
    """
    found: list[LinePrice] = []
    for market in markets:
        if not market.is_priced:
            continue
        outcomes = OUTCOMES.get(market.settle_rule)
        if outcomes is None:
            continue
        players: Iterable[int | None]
        if market.is_player:
            named = {player for key, player in posted if key == market.market_key}
            players = sorted(
                (player for player in named if player is not None)
                if (only_posted or market.is_alternate)
                else set(model.places) | {player for player in named if player is not None}
            )
        elif only_posted and (market.market_key, None) not in posted:
            continue
        else:
            players = [None]
        for player_id in players:
            if model.distribution(market, player_id) is None:
                continue
            lines = _lines(model, market, player_id, posted.get((market.market_key, player_id), ()), config,
                           only_posted)  # fmt: skip
            for line in lines:
                for outcome in outcomes:
                    mirrored = line is not None and market.settle_rule == "spread" and outcome != outcomes[0]
                    at = -line + 0.0 if mirrored and line is not None else line
                    shares = model.shares(market, player_id, outcome, at)
                    if shares is not None:
                        found.append(LinePrice(market.market_key, player_id, outcome, at, shares))
    return found


def _lines(
    model: Model,
    market: Market,
    player_id: int | None,
    posted: Iterable[float | None],
    config: PricerSettings,
    only_posted: bool,
) -> list[float | None]:
    if market.settle_rule in ("moneyline", "player_yes_no"):
        return [None]
    every = [float(line) for line in posted if line is not None]
    shown: list[float | None] = [*sorted(set(every))]
    if only_posted:
        return shown
    lines = set(every)
    if market.is_player:
        fair = None if market.is_alternate else model.fair(market, player_id)
        if fair is not None:
            lines.add(fair)
        return [*sorted(lines)]
    center = modal_line(every) if every else model.fair(market)
    if center is not None:
        lines.update(_around(center, config.line_range))
    return [*sorted(lines)]
