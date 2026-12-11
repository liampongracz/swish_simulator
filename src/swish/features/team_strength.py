"""Group I of the catalog: team strength anchors. Ratings of a whole team, adjusted for the opponents
it faced, and of each player, adjusted for the nine others on the floor.

The baseline projects a game's margin and total from them, and later stages hold the simulator's
averages close to them.

I1 and I2 are the team's ratings and its pace. I3 and I4 are step 1.4, the roster adjustment: each
player's impact, and the impact of the lineups a team's rating was earned with, which
``swish.models.roster`` sets against the lineup expected tonight. What was chosen for them is in
docs/decisions/2026-12-08-the-roster-adjustment.md.
"""

import math
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

import numpy as np

from swish.features import fits, queries
from swish.features.arithmetic import (
    GARBAGE_TIME_MARGIN,
    GARBAGE_TIME_SECONDS_LEFT,
    REGULATION_SECONDS,
    games_ago,
    recency_weights,
)
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day

# The fits read this season's games and last season's. With a half-life of 20 games and an offseason
# between, a game older than that weighs under a hundredth of the newest.
SEASONS = 2
LEAGUE: fits.Column = ("league",)
HOME: fits.Column = ("home",)
PLAYOFFS: fits.Column = ("playoffs",)


def _fit_ratings(asked: Asked) -> fits.Fitted:
    game, k = asked.game, fits.penalty_of(asked)
    games = fits.games_before(asked.known, game.season, SEASONS)
    recency = fits.weights_by_game(
        games, game.season, asked.settings.half_life_games, asked.tuned("offseason_games")
    )
    rows: list[dict[fits.Column, float]] = []
    outcomes: list[float] = []
    weights: list[float] = []
    behind: defaultdict[int, list[float]] = defaultdict(list)
    for played, weight in zip(games, recency, strict=True):
        edge = 0.0 if played.is_neutral_site else 0.5
        for team, opponent, points, possessions, side in (
            (played.home_team_id, played.away_team_id, played.home_points, played.home_possessions, 1),
            (played.away_team_id, played.home_team_id, played.away_points, played.away_possessions, -1),
        ):
            row: dict[fits.Column, float] = {LEAGUE: 1.0, ("offense", team): 1.0, ("defense", opponent): 1.0}
            if edge:
                row[HOME] = side * edge
            rows.append(row)
            outcomes.append(100 * points / possessions)
            # A game counts by its possessions, with 100 of them as one game, so k is in games.
            weights.append(weight * possessions / 100)
            behind[team].append(weights[-1])
    penalties = {"offense": k, "defense": k}
    effects = fits.ridge(rows, outcomes, weights, penalties)
    # How far each game's margin, and its total, fell from what the ratings say of it: the root of
    # the mean square, the games counted by their recency. The ratings are the ones fitted without
    # that game, as the ratings fitted with it have bent toward its score and miss it by less than
    # they would a new game. A game's two rows are next to each other, home first, and are left out
    # together.
    apart = fits.left_out(rows, outcomes, weights, penalties, together=2)
    margins, totals = [], []
    for place, (played, weight) in enumerate(zip(games, recency, strict=True)):
        home = apart[2 * place] * played.home_possessions
        away = apart[2 * place + 1] * played.away_possessions
        margin, total = (home - away) / 100, (home + away) / 100
        margins.append(weight * margin * margin)
        totals.append(weight * total * total)
    counted = math.fsum(recency)

    def spread(squares: list[float]) -> float | None:
        return round(math.sqrt(math.fsum(squares) / counted), fits.DECIMALS) if counted > 0 else None

    return fits.Fitted(effects, dict(behind), len(games), spread=spread(margins), total_spread=spread(totals))


@feature("I1", tuned=("offseason_games",))
def offense_and_defense(asked: Asked) -> Iterator[Value]:
    """Team offense and defense: the points each team scores and allows for each 100 possessions,
    against an average opponent on a neutral floor.

    One regression over every team's games gives them. Each team's points per 100 possessions in a
    game are the league's average, plus that team's offense, plus the opponent's defense, plus or
    minus half the home edge. The team effects are pulled toward zero, which is the league's average,
    by k games. Last season's games stay in with the offseason counted as extra games, which is how
    last season, pulled toward the mean, becomes the prior.

    ``margin_spread`` is how far those games' margins fell from what the ratings say of them: the
    root of the mean square, in points, each game set against the ratings fitted without it. It is
    what the models take a game's margin to vary by around its projection, for the chance of a
    blowout. ``total_spread`` is the same of the two teams' points together, which the simulator
    takes a game's total to vary by.
    """
    game, k = asked.game, fits.penalty_of(asked)
    fitted = fits.fitted_once(asked, _fit_ratings)
    league = fitted.effects.get(LEAGUE)
    yield asked.value("league_per_100", league, sample=fitted.games if league is not None else None)
    if league is not None and fitted.spread is not None:
        yield asked.value("margin_spread", fitted.spread, sample=fitted.games)
    if league is not None and fitted.total_spread is not None:
        yield asked.value("total_spread", fitted.total_spread, sample=fitted.games)
    for team in (game.home_team_id, game.away_team_id):
        behind = fitted.sample(team, k) if league is not None else None
        for name, kind in (("offense_per_100", "offense"), ("defense_per_100", "defense")):
            # A team with no game in the window is at the league's average, on the prior alone.
            rating = None if league is None else league + fitted.effects.get((kind, team), 0.0)
            yield asked.value(name, rating, team_id=team, sample=behind)


def _fit_pace(asked: Asked) -> fits.Fitted:
    game, k = asked.game, fits.penalty_of(asked)
    games = fits.games_before(asked.known, game.season, SEASONS)
    weights = fits.weights_by_game(
        games, game.season, asked.settings.half_life_games, asked.tuned("offseason_games")
    )
    rows: list[dict[fits.Column, float]] = []
    behind: defaultdict[int, list[float]] = defaultdict(list)
    for played, weight in zip(games, weights, strict=True):
        row: dict[fits.Column, float] = {
            LEAGUE: 1.0,
            ("team", played.home_team_id): 1.0,
            ("team", played.away_team_id): 1.0,
        }
        if played.is_playoff:
            row[PLAYOFFS] = 1.0
        rows.append(row)
        behind[played.home_team_id].append(weight)
        behind[played.away_team_id].append(weight)
    outcomes = [fits.REGULATION_MINUTES * played.possessions / played.minutes for played in games]
    effects = fits.ridge(rows, outcomes, weights, {"team": k})
    # 48 minutes, and 5 for each overtime period of the average game.
    minutes = (
        round(math.fsum(played.minutes for played in games) / len(games), fits.DECIMALS) if games else None
    )
    return fits.Fitted(effects, dict(behind), len(games), minutes)


@feature("I2", tuned=("offseason_games",))
def pace(asked: Asked) -> Iterator[Value]:
    """Team pace: each team's possessions per 48 minutes against an opponent of average pace.

    A game's pace is the league's average plus an effect for each of its two teams, with the team
    effects pulled toward zero by k games. Play-in and playoff games are slower, so they carry one
    league-wide shift of their own, and the values here are for a game of tonight's kind. The game's
    expected length, overtime included, is given with them.
    """
    game, k = asked.game, fits.penalty_of(asked)
    fitted = fits.fitted_once(asked, _fit_pace)
    league = fitted.effects.get(LEAGUE)
    games = fitted.games if league is not None else None
    if league is not None and game.season_type in fits.PLAYOFF_TYPES:
        league += fitted.effects.get(PLAYOFFS, 0.0)
    yield asked.value("league_pace_per_48", league, sample=games)
    yield asked.value("game_minutes", fitted.minutes, sample=games)
    for team in (game.home_team_id, game.away_team_id):
        rating = None if league is None else league + fitted.effects.get(("team", team), 0.0)
        behind = fitted.sample(team, k) if league is not None else None
        yield asked.value("pace_per_48", rating, team_id=team, sample=behind)


# I3 and I4: the roster adjustment.

# A fit of player impact reads this season's stints and those of the two seasons before.
IMPACT_SEASONS = 3
PLAYERS_ON_THE_FLOOR = 5
# The switch in I3's entry for the box-score prior. At 0 every player is pulled toward the league's
# average.
BOX_PRIOR = "box_prior"
# The number in I4's entry the roster adjustment is multiplied by. At 0 there is none.
ROSTER_WEIGHT = "roster_weight"
# The box score counts the prior is built from, in the order BOX_TOTALS gives them.
BOX_COUNTS = ("points", "fga", "fta", "fg3m", "oreb", "dreb", "ast", "stl", "blk", "tov", "pf")
# A player's rates are his own counts with this many minutes at the league's rates added, so a
# player with a handful of minutes has rates near the league's.
PRIOR_MINUTES = 250.0
# His minutes a game are counted with this many more games of no minutes, for the same reason.
PRIOR_GAMES = 5.0
# The prior is fitted only when this many players have a stint to fit it to.
PRIOR_PLAYERS = 50
# What the box score says is pulled toward nothing by this much, in hundreds of possessions for each
# term: next to nothing beside a season's possessions, and enough that two terms that say the same
# thing share it.
BOX_PENALTY = 1.0
# A player with no box score has the average prior of this share of players: those with the fewest
# minutes a game. He is most like them, and the prior's line isn't run out past the players it was
# fitted on.
FEWEST_MINUTES = 0.1
# How many stints' observations are added to the regression at a time. It bounds the memory used.
_CHUNK = 20_000


@dataclass(frozen=True)
class Impact:
    """What one fit of player impact gives.

    ``offense`` and ``defense`` are each player's effect on the points his team scores and allows for
    each 100 possessions he is on the floor, against the league's average player. ``sample`` is the
    effective number of observations behind each, in hundreds of possessions, the penalty's k among
    them. ``nobody`` is the two effects of a player with no stint and no box score: the average
    prior of the players with the fewest minutes a game. ``stints`` is how many stints the fit read.
    """

    offense: dict[int, float]
    defense: dict[int, float]
    sample: dict[int, float]
    nobody: tuple[float, float]
    stints: int

    def of(self, player_id: int) -> tuple[float, float]:
        """One player's two effects: his own, or those of a player who has never played."""
        if player_id in self.offense:
            return self.offense[player_id], self.defense[player_id]
        return self.nobody


_NO_IMPACT = Impact({}, {}, {}, (0.0, 0.0), 0)


def _box_rows(asked: Asked) -> tuple[list[int], np.ndarray]:
    """The players with a box score in the games a fit reads, and for each what the prior is made
    of: his minutes a game, and each count for 36 minutes."""
    season = asked.game.season
    rows = asked.known.rows(
        queries.BOX_TOTALS, [season - IMPACT_SEASONS + 1, season, refit_day(asked.cutoff)]
    )
    players = [int(row[0]) for row in rows]
    games = np.array([float(row[1]) for row in rows])
    minutes = np.array([float(row[2]) / 60 for row in rows])
    counts = np.array([[float(count or 0) for count in row[3:]] for row in rows]).reshape(
        len(rows), len(BOX_COUNTS)
    )
    league = counts.sum(axis=0) / minutes.sum() if rows else np.zeros(len(BOX_COUNTS))
    rates = 36 * (counts + PRIOR_MINUTES * league) / (minutes + PRIOR_MINUTES)[:, None]
    a_game = minutes / (games + PRIOR_GAMES)
    return players, np.column_stack([a_game, rates])


def _solved(normal: np.ndarray, target: np.ndarray) -> np.ndarray:
    """The effects that solve a regression's normal equations. Where the rows can't tell two effects
    apart, the smallest numbers that fit."""
    try:
        return np.linalg.solve(normal, target)
    except np.linalg.LinAlgError:
        return np.linalg.lstsq(normal, target, rcond=None)[0]


def _fit_impact(asked: Asked) -> Impact:
    """Fit every player's impact, as of the refit day.

    Each stint gives two observations: the home team's points per 100 possessions in it and the
    visitor's. Each is the league's average, plus the effects of the five on offense, plus those of
    the five on defense, plus or minus half the home edge. An observation counts by its possessions,
    with 100 of them as one, and by its game's recency weight.

    A player's effect has two parts, fitted together. The first is what his box score says: one
    league-wide weight on his minutes a game and on each of his counts for 36 minutes, the same for
    every player, so it is what players with his box score have been worth. It is his prior. The
    second is his own, and it is pulled toward zero by k, so k is the hundreds of possessions that
    weigh as much as the prior. A player with few possessions is close to what his box score says,
    and one with many is where the scoreboard puts him.
    """
    game, k = asked.game, fits.penalty_of(asked)
    first = game.season - IMPACT_SEASONS + 1
    games = fits.games_before(asked.known, game.season, IMPACT_SEASONS)
    recency = dict(
        zip(
            (played.game_id for played in games),
            fits.weights_by_game(
                games, game.season, asked.settings.half_life_games, asked.tuned("offseason_games")
            ),
            strict=True,
        )
    )
    neutral = {played.game_id for played in games if played.is_neutral_site}
    stints = [
        row
        for row in asked.known.rows(
            queries.STINTS_TO_FIT,
            [
                first,
                game.season,
                refit_day(asked.cutoff),
                GARBAGE_TIME_MARGIN,
                REGULATION_SECONDS - GARBAGE_TIME_SECONDS_LEFT,
            ],
        )
        if row[0] in recency
    ]
    if not stints:
        return _NO_IMPACT
    fives = np.array([[*row[1], *row[2]] for row in stints], dtype=np.int64)
    players, places = np.unique(fives, return_inverse=True)
    places = places.reshape(fives.shape)
    count = len(players)
    league, home, width = 2 * count, 2 * count + 1, 2 * count + 2
    weight = np.array([recency[row[0]] for row in stints])
    edge = np.array([0.0 if row[0] in neutral else 0.5 for row in stints])
    home_five, away_five = places[:, :PLAYERS_ON_THE_FLOOR], places[:, PLAYERS_ON_THE_FLOOR:]
    normal, target = np.zeros((width, width)), np.zeros(width)
    behind, squares = np.zeros(count), np.zeros(count)
    for side, (offense, defense, possessions_at, points_at) in enumerate(
        ((home_five, away_five, 3, 4), (away_five, home_five, 5, 6))
    ):
        possessions = np.array([float(row[possessions_at]) for row in stints])
        points = np.array([float(row[points_at]) for row in stints])
        played = possessions > 0
        # A stint's rate counts by its possessions, with 100 of them as one observation.
        weights = (weight * possessions / 100)[played]
        rates = 100 * points[played] / possessions[played]
        columns = np.column_stack(
            [
                offense[played],
                count + defense[played],
                np.full(len(rates), league),
                np.full(len(rates), home),
            ]
        )
        values = np.ones(columns.shape)
        values[:, -1] = (1 - 2 * side) * edge[played]
        for start in range(0, len(rates), _CHUNK):
            part = slice(start, start + _CHUNK)
            cells = (columns[part, :, None] * width + columns[part, None, :]).ravel()
            products = (weights[part, None, None] * values[part, :, None] * values[part, None, :]).ravel()
            normal += np.bincount(cells, products, width * width).reshape(width, width)
        target += np.bincount(columns.ravel(), ((weights * rates)[:, None] * values).ravel(), width)
        # What is behind a player is counted on offense, in hundreds of possessions. His defense has
        # the same stints behind it. The squares are the possessions by the recency weight squared, as
        # a tally's are, so the sample is the possessions themselves where every weight is 1.
        behind += np.bincount(offense[played].ravel(), np.repeat(weights, PLAYERS_ON_THE_FLOOR), count)
        uneven = weights * weight[played]
        squares += np.bincount(offense[played].ravel(), np.repeat(uneven, PLAYERS_ON_THE_FLOOR), count)
    # ``spread`` turns what is solved for into each column's effect. Without the prior they are the
    # same thing. With it, a player's effect is his own part plus what his box score says.
    penalties, spread, never = [k] * (2 * count) + [0.0, 0.0], np.eye(width), [0.0, 0.0]
    with_prior = asked.tuned(BOX_PRIOR) != 0 and count >= PRIOR_PLAYERS
    if with_prior:
        boxed, box = _box_rows(asked)
        row_of = {player_id: row for row, player_id in enumerate(boxed)}
        fewest = box[box[:, 0] <= np.quantile(box[:, 0], FEWEST_MINUTES)].mean(axis=0)
        # A player with a stint and no box score is given the row of one who never played.
        rows = np.array([box[row_of[name]] if name in row_of else fewest for name in map(int, players)])
        # Each term is measured from the average player's, in spreads, so no term stands in for the
        # league's average and one small penalty suits them all.
        center = np.average(rows, axis=0, weights=behind)
        scale = np.sqrt(np.average((rows - center) ** 2, axis=0, weights=behind))
        scale[scale == 0] = 1.0
        terms = rows.shape[1]
        spread = np.hstack([spread, np.zeros((width, 2 * terms))])
        spread[:count, width : width + terms] = (rows - center) / scale
        spread[count : 2 * count, width + terms :] = (rows - center) / scale
        penalties += [BOX_PENALTY] * (2 * terms)
    solved = _solved(spread.T @ normal @ spread + np.diag(penalties), spread.T @ target)
    effects = (spread @ solved)[: 2 * count]
    if with_prior:
        for kind in range(2):
            said = solved[width + kind * terms : width + (kind + 1) * terms]
            never[kind] = round(float(((fewest - center) / scale) @ said), fits.DECIMALS) + 0.0
    names = [int(player_id) for player_id in players]
    offense_of = {
        name: round(float(effect), fits.DECIMALS) + 0.0
        for name, effect in zip(names, effects[:count], strict=True)
    }
    defense_of = {
        name: round(float(effect), fits.DECIMALS) + 0.0
        for name, effect in zip(names, effects[count:], strict=True)
    }
    sample = {
        name: round(float((mine + k) ** 2 / (square + k)), fits.DECIMALS)
        for name, mine, square in zip(names, behind, squares, strict=True)
    }
    return Impact(offense_of, defense_of, sample, (never[0], never[1]), len(stints))


def _players_of(asked: Asked, seasons: int) -> list[tuple[int, int]]:
    """The team and player of everyone an impact is given for: on either roster, or who played for
    either team in the games behind its rating."""
    season = asked.game.season
    rows = asked.known.rows(
        queries.PLAYERS_OF_THE_TEAMS,
        [asked.game.game_id, season - seasons + 1, season, refit_day(asked.cutoff)],
    )
    return [(int(team_id), int(player_id)) for team_id, player_id in rows]


@feature("I3", tuned=("offseason_games", BOX_PRIOR))
def player_impact(asked: Asked) -> Iterator[Value]:
    """Player impact: each player's effect on the points his team scores and allows for each 100
    possessions he is on the floor, against the league's average player, with the nine others on
    the floor accounted for.

    One regression over three seasons of stints gives them, each player's two effects pulled toward
    a prior from his box score: what players with his minutes a game and his counts for 36 minutes
    have been worth, fitted in the same regression. A lower defense is the better one, since it is
    points allowed.

    Values are given for everyone on the two rosters and everyone who played for either team in
    this season or the last, which is who a team's rating was earned with (I4). A player with no
    stint in the window has the average prior of the players with the fewest minutes a game, and a
    sample of k.
    """
    k = fits.penalty_of(asked)
    fitted = fits.fitted_once(asked, _fit_impact)
    if not fitted.stints:
        return
    for team_id, player_id in _players_of(asked, SEASONS):
        offense, defense = fitted.of(player_id)
        behind = fitted.sample.get(player_id, k)
        yield asked.value("offense_per_100", offense, team_id=team_id, player_id=player_id, sample=behind)
        yield asked.value("defense_per_100", defense, team_id=team_id, player_id=player_id, sample=behind)


def _usual(
    lines: Sequence[tuple[str, int, int, float]],
    impact: dict[int, tuple[float, float]],
    season: int,
    half_life: float | None,
    offseason_games: float,
) -> tuple[float, float, float] | None:
    """The impact of the lineups one team played its games with: for each game the impact of the
    five on the floor, each player's counted by his share of the team's minutes, and the games
    averaged by their recency. With them is the effective number of games. None for a team with no
    game."""
    by_game: dict[str, tuple[int, list[tuple[int, float]]]] = {}
    for game_id, played_in, player_id, seconds in lines:
        by_game.setdefault(game_id, (played_in, []))[1].append((player_id, seconds))
    if not by_game:
        return None
    weights = recency_weights(
        games_ago([played_in for played_in, _ in by_game.values()], season, offseason_games), half_life
    )
    totals = [0.0, 0.0]
    for weight, (_, players) in zip(weights, by_game.values(), strict=True):
        on_floor = math.fsum(seconds for _, seconds in players)
        for kind in range(2):
            lineup = math.fsum(seconds * impact[player_id][kind] for player_id, seconds in players)
            totals[kind] += weight * PLAYERS_ON_THE_FLOOR * lineup / on_floor
    total = math.fsum(weights)
    games = total**2 / math.fsum(weight**2 for weight in weights)
    return totals[0] / total, totals[1] / total, games


@feature("I4", needs=("I3",), tuned=("offseason_games", ROSTER_WEIGHT))
def usual_lineup(asked: Asked) -> Iterator[Value]:
    """Roster-adjusted rating, the feature builder's part: the impact of the lineups each team's
    rating (I1) was earned with.

    A team's rating says how it has done with the players it has had. For each of its games of this
    season and the last, the impact of its lineup is the sum of its players' impact (I3), each
    counted by his share of the team's minutes, times five. Those are averaged with the recency
    weights of the rating. ``swish.models.roster`` sets the same sum for the minutes projected
    tonight against it, and the difference moves the team's rating: a team without its best player
    is rated below what it earned with him.

    ``weight`` is the number that difference is multiplied by.
    """
    game = asked.game
    yield asked.value("weight", asked.tuned(ROSTER_WEIGHT))
    impact: dict[int, list[float | None]] = defaultdict(lambda: [None, None])
    for value in asked.built["I3"]:
        if value.player_id is not None and value.name in ("offense_per_100", "defense_per_100"):
            impact[value.player_id][value.name == "defense_per_100"] = value.number
    known = {
        player_id: (offense, defense)
        for player_id, (offense, defense) in impact.items()
        if offense is not None and defense is not None
    }
    if not known:
        return
    lines: defaultdict[int, list[tuple[str, int, int, float]]] = defaultdict(list)
    for team_id, game_id, played_in, player_id, seconds in asked.known.rows(
        queries.MINUTES_BEHIND_A_RATING,
        [game.game_id, game.season - SEASONS + 1, game.season, refit_day(asked.cutoff)],
    ):
        if player_id in known:
            lines[team_id].append((game_id, played_in, player_id, float(seconds)))
    for team_id in (game.home_team_id, game.away_team_id):
        usual = _usual(
            lines.get(team_id, []),
            known,
            game.season,
            asked.settings.half_life_games,
            asked.tuned("offseason_games"),
        )
        if usual is None:
            continue
        offense, defense, games = usual
        for name, number in (("usual_offense_per_100", offense), ("usual_defense_per_100", defense)):
            yield asked.value(
                name, round(number, fits.DECIMALS), team_id=team_id, sample=round(games, fits.DECIMALS)
            )
