"""Group I of the catalog: team strength anchors. Ratings of a whole team, adjusted for the opponents
it faced.

The baseline projects a game's margin and total from them, and later stages hold the simulator's
averages close to them.

Built so far: I1 and I2. I3 and I4 come with step 1.4, the roster adjustment.
"""

import math
from collections import defaultdict
from collections.abc import Iterator

from swish.features import fits
from swish.features.context import Value
from swish.features.define import Asked, feature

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
    effects = fits.ridge(rows, outcomes, weights, {"offense": k, "defense": k})
    return fits.Fitted(effects, dict(behind), len(games))


@feature("I1", tuned=("offseason_games",))
def offense_and_defense(asked: Asked) -> Iterator[Value]:
    """Team offense and defense: the points each team scores and allows for each 100 possessions,
    against an average opponent on a neutral floor.

    One regression over every team's games gives them. Each team's points per 100 possessions in a
    game are the league's average, plus that team's offense, plus the opponent's defense, plus or
    minus half the home edge. The team effects are pulled toward zero, which is the league's average,
    by k games. Last season's games stay in with the offseason counted as extra games, which is how
    last season, pulled toward the mean, becomes the prior.
    """
    game, k = asked.game, fits.penalty_of(asked)
    fitted = fits.fitted_once(asked, _fit_ratings)
    league = fitted.effects.get(LEAGUE)
    yield asked.value("league_per_100", league, sample=fitted.games if league is not None else None)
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
