"""Group G of the catalog: game context. Conditions that hold for the whole game.

Built so far: G1 and G4. G2 and G3 come with step 1.6.
"""

from collections import defaultdict
from collections.abc import Iterator

from swish.features import fits, queries
from swish.features.context import Value
from swish.features.define import Asked, feature


@feature("G1")
def rest(asked: Asked) -> Iterator[Value]:
    """Rest: for each team, the days since its last game, whether this is the second night of a
    back-to-back or the third game in four nights, and its games in the seven days before."""
    for team_id, rest_days, is_back_to_back, last_3_days, last_7_days in asked.known.rows(
        queries.REST, [asked.game.game_id]
    ):
        # A team's first game of a season has no game before it, so these two are missing.
        yield asked.value("rest_days", rest_days, team_id=team_id)
        yield asked.value(
            "is_back_to_back", None if is_back_to_back is None else float(is_back_to_back), team_id=team_id
        )
        yield asked.value("is_three_in_four", float(last_3_days >= 2), team_id=team_id)
        yield asked.value("games_last_7_days", last_7_days, team_id=team_id)


# G4 reads this season's games and those of the two seasons before.
HOME_COURT_SEASONS = 3
_HOME: fits.Column = ("home",)


def _fit_home_court(asked: Asked) -> fits.Fitted:
    games = fits.games_before(asked.known, asked.game.season, HOME_COURT_SEASONS)
    rows: list[dict[fits.Column, float]] = []
    behind: defaultdict[int, list[float]] = defaultdict(list)
    for played in games:
        row: dict[fits.Column, float] = {
            ("team", played.home_team_id, played.season): 1.0,
            ("team", played.away_team_id, played.season): -1.0,
        }
        if not played.is_neutral_site:
            row[_HOME] = 1.0
            if played.venue_id is not None:
                row["venue", played.venue_id] = 1.0
                behind[played.venue_id].append(1.0)
        rows.append(row)
    outcomes = [100 * (played.home_points - played.away_points) / played.possessions for played in games]
    penalties = {"team": asked.tuned("team_k"), "venue": fits.penalty_of(asked)}
    return fits.Fitted(fits.ridge(rows, outcomes, [1.0] * len(games), penalties), dict(behind), len(games))


@feature("G4", tuned=("team_k",))
def home_court(asked: Asked) -> Iterator[Value]:
    """Home court: the points for each 100 possessions that playing at home adds to the home team's
    margin, for the league and for tonight's arena.

    One regression over three seasons gives them. The home team's margin per 100 possessions in a
    game is its strength that season, less the visitor's, plus the league's home edge, plus the
    arena's own. Team strengths are pulled toward zero by a few games and an arena's own effect by k,
    which is many games, so an arena has to show its edge for seasons before it counts. A game at a
    neutral site has no home edge.
    """
    game, k = asked.game, fits.penalty_of(asked)
    fitted = fits.fitted_once(asked, _fit_home_court)
    league = fitted.effects.get(_HOME)
    yield asked.value("league_home_per_100", league, sample=fitted.games if league is not None else None)
    if league is None or game.is_neutral_site:
        yield asked.value("venue_per_100")
        yield asked.value("home_per_100", None if league is None else 0.0)
        return
    if game.venue_id is None:
        yield asked.value("venue_per_100")
        yield asked.value("home_per_100", league)
        return
    # An arena with no game in the window is at the league's edge, on the prior alone.
    venue = fitted.effects.get(("venue", game.venue_id), 0.0)
    yield asked.value("venue_per_100", venue, sample=fitted.sample(game.venue_id, k))
    yield asked.value("home_per_100", league + venue)
