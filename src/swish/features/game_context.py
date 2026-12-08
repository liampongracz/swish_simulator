"""Group G of the catalog: game context. Conditions that hold for the whole game.

G1, rest, G2, travel, and G3, altitude, say what each team comes into the game with. G4 is home
court. What was chosen for the three conditions and their effects, which are step 1.6, is in
docs/decisions/2026-12-08-rest-travel-and-altitude.md.

**How the effect of a condition is worked out:**

1. Over three seasons, each team's points for each 100 possessions in each game are set against what
   the two teams, the home edge and the arena say of them: the league's rate, the team's offense
   that season, the opponent's defense, and half the home edge and the arena's own either way. What
   is left of each is the part those don't explain.
2. That is fitted on the conditions of the two teams: what a team's own condition adds to the
   points it scores, and what it adds to the points it allows. Every condition of G1 to G3 is in
   the fit together, so that a long trip isn't credited with what the second night of a
   back-to-back did.
3. A condition is counted from what is usual: the league's average of it over those games, for a
   team at home and for a team away. The ratings and the home edge of step 1 already hold the
   usual amount of each, since a team's rating is over all its nights and the home edge is over
   visitors who have mostly travelled. So an effect moves a team only by how far tonight is from
   usual, and a rested team at home is a little above its rating.
4. Each feature gives the effects of its own conditions, pulled toward none by its own k, and what
   is usual of each. The others' are in its fit under a penalty of their own.
"""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from swish.features import fits, queries
from swish.features.context import Value
from swish.features.define import Asked, feature, tuning_of
from swish.features.known import refit_day

# The number in the entries of G1 to G3 for whether the effects of its conditions are fitted and
# given: 1 for yes, 0 for no. The baseline moves a game's scores by the effects it is given.
EFFECTS = "effects"
# The conditions of each feature: the name of the value that says how much of it a team has tonight,
# and the end of the names of its two effects, ``scored_<end>`` and ``allowed_<end>``, which are
# what one of it adds to the points the team scores and allows for each 100 possessions. What is
# usual of it is in ``usual_<value>_at_home`` and ``usual_<value>_away``.
CONDITIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "G1": (("is_back_to_back", "on_back_to_back"), ("is_three_in_four", "on_three_in_four")),
    "G2": (
        ("thousand_miles", "per_thousand_miles"),
        ("hours_east", "per_hour_east"),
        ("hours_west", "per_hour_west"),
    ),
    "G3": (("thousand_feet_gained", "per_thousand_feet_gained"),),
}
_STATES = tuple(state for conditions in CONDITIONS.values() for state, _ in conditions)
# The effects are fitted on this season's games and those of the two seasons before.
CONTEXT_SEASONS = 3
# What the fit of step 1 pulls a team's offense and defense and an arena's own edge toward none by,
# in games. They are the numbers home court (G4) has in the registry.
_TEAM_K, _VENUE_K = 7.0, 400.0
# In one feature's fit, the other features' conditions are pulled toward none by this many games.
_OTHERS_K = 100.0
_LEAGUE: fits.Column = ("league",)
_HOME: fits.Column = ("home",)


def scored_name(end: str) -> str:
    """The name of the value that gives what a condition adds to the points a team scores."""
    return f"scored_{end}"


def allowed_name(end: str) -> str:
    """The name of the value that gives what a condition adds to the points a team allows."""
    return f"allowed_{end}"


def usual_name(state: str, *, at_home: bool) -> str:
    """The name of the value that gives the league's average of a condition, for a team at home or
    for a team away. A team at a neutral site is away."""
    return f"usual_{state}_{'at_home' if at_home else 'away'}"


def _came(asked: Asked, first: int, last: int, games: list[str]) -> dict[tuple[str, int], tuple[float, ...]]:
    """How much of each condition each team came into each game with, in the order of ``_STATES``:
    for the games of some seasons before the refit day, and for the games named."""
    found: dict[tuple[str, int], tuple[float, ...]] = {}
    for game_id, team_id, night_before, lately, miles, clock, here, home, recent in asked.known.rows(
        queries.TEAM_CONTEXT, [first, last, refit_day(asked.cutoff), games]
    ):
        # A team has gained the height of tonight's arena over its own, or over the highest it has
        # played at in the last three days if that is higher.
        used_to = None if home is None else max(home, recent if recent is not None else home)
        gained = 0.0 if here is None or used_to is None else max(here - used_to, 0.0) / 1000
        found[game_id, team_id] = (
            float(night_before),
            float(lately >= 2),
            (miles or 0.0) / 1000,
            max(clock or 0.0, 0.0),
            max(-(clock or 0.0), 0.0),
            gained,
        )
    return found


def _tonight(asked: Asked) -> dict[int, dict[str, float]]:
    """Each team's conditions tonight, by team and then by the name of the value."""
    game = asked.game

    def read() -> dict[int, dict[str, float]]:
        came = _came(asked, 1, 0, [game.game_id])
        return {team_id: dict(zip(_STATES, states, strict=True)) for (_, team_id), states in came.items()}

    return asked.known.once(("conditions tonight", game.game_id), read)


@dataclass(frozen=True)
class _Left:
    """What step 1 leaves of each team's scoring in each game, with the game's weight, and how far
    from usual the conditions were that the team and its opponent came with. ``usual`` is what was
    taken from them: the average of each condition, for a team at home and then for a team away."""

    left: np.ndarray
    weights: np.ndarray
    own: np.ndarray
    faced: np.ndarray
    usual: np.ndarray
    games: int


def _from_usual(came: np.ndarray, at_home: np.ndarray, usual: np.ndarray) -> np.ndarray:
    """Each row's conditions less what is usual for a team where it is."""
    return came - np.where(at_home[:, None], usual[0], usual[1])


def _left_over(asked: Asked) -> _Left:
    season = asked.game.season

    def work() -> _Left:
        games = fits.games_before(asked.known, season, CONTEXT_SEASONS)
        came = _came(asked, season - CONTEXT_SEASONS + 1, season, [])
        nothing = (0.0,) * len(_STATES)
        rows: list[dict[fits.Column, float]] = []
        outcomes, weights, own, faced, hosting, visited = [], [], [], [], [], []
        for played in games:
            for team, opponent, points, possessions, side in (
                (played.home_team_id, played.away_team_id, played.home_points, played.home_possessions, 1),
                (played.away_team_id, played.home_team_id, played.away_points, played.away_possessions, -1),
            ):
                row: dict[fits.Column, float] = {
                    _LEAGUE: 1.0,
                    ("offense", team, played.season): 1.0,
                    ("defense", opponent, played.season): 1.0,
                }
                if not played.is_neutral_site:
                    row[_HOME] = side * 0.5
                    if played.venue_id is not None:
                        row["venue", played.venue_id] = side * 0.5
                rows.append(row)
                outcomes.append(100 * points / possessions)
                weights.append(possessions / 100)
                own.append(came.get((played.game_id, team), nothing))
                faced.append(came.get((played.game_id, opponent), nothing))
                hosting.append(side == 1 and not played.is_neutral_site)
                visited.append(side == -1 and not played.is_neutral_site)
        effects = fits.ridge(
            rows, outcomes, weights, {"offense": _TEAM_K, "defense": _TEAM_K, "venue": _VENUE_K}
        )
        said = [sum(effects.get(column, 0.0) * value for column, value in row.items()) for row in rows]
        shape = (len(rows), len(_STATES))
        weighed = np.asarray(weights, dtype=float)
        mine, theirs = (np.asarray(one, dtype=float).reshape(shape) for one in (own, faced))
        at_home, at_theirs = np.asarray(hosting, dtype=bool), np.asarray(visited, dtype=bool)
        # Every team's night is in ``mine`` once, so the averages are over those.
        usual = np.zeros((2, len(_STATES)))
        for place, where in enumerate((at_home, ~at_home)):
            if weighed[where].sum() > 0:
                usual[place] = np.average(mine[where], axis=0, weights=weighed[where])
        return _Left(
            np.asarray(outcomes, dtype=float) - np.asarray(said, dtype=float),
            weighed,
            _from_usual(mine, at_home, usual),
            _from_usual(theirs, at_theirs, usual),
            usual,
            len(games),
        )

    return asked.known.weekly(("scoring the teams and arenas don't explain", season), work)


def _fit_effects(asked: Asked) -> tuple[dict[str, tuple[float, float, float, float]], int]:
    """For each of one feature's conditions, by the name of its value: what one of it adds to the
    points a team scores and allows for each 100 possessions, and what is usual of it at home and
    away. With them, the number of games read."""
    over, k = _left_over(asked), fits.penalty_of(asked)
    mine = {state for state, _ in CONDITIONS[asked.feature_id]}
    rows: list[dict[fits.Column, float]] = []
    for own, faced in zip(over.own, over.faced, strict=True):
        row: dict[fits.Column, float] = {}
        for place, state in enumerate(_STATES):
            kind = "mine" if state in mine else "other"
            row[kind, place, 0] = float(own[place])
            row[kind, place, 1] = float(faced[place])
        rows.append(row)
    effects = fits.ridge(rows, list(over.left), list(over.weights), {"mine": k, "other": _OTHERS_K})
    found = {
        state: (
            effects.get(("mine", place, 0), 0.0),
            effects.get(("mine", place, 1), 0.0),
            round(float(over.usual[0, place]), fits.DECIMALS),
            round(float(over.usual[1, place]), fits.DECIMALS),
        )
        for place, state in enumerate(_STATES)
        if state in mine
    }
    return found, over.games


def _effects(asked: Asked) -> Iterator[Value]:
    """The league's values for one feature's conditions: what each adds to the points a team scores
    and to the points it allows, and what is usual of it at home and away. None is given where the
    registry has ``effects`` off, or before the database has a finished game."""
    if asked.tuned(EFFECTS) == 0:
        return
    key = ("effects of conditions", asked.feature_id, asked.game.season, tuning_of(asked.settings))
    found, games = asked.known.weekly(key, lambda: _fit_effects(asked))
    if not games:
        return
    for state, end in CONDITIONS[asked.feature_id]:
        scored, allowed, at_home, away = found[state]
        yield asked.value(scored_name(end), scored, sample=games)
        yield asked.value(allowed_name(end), allowed, sample=games)
        yield asked.value(usual_name(state, at_home=True), at_home, sample=games)
        yield asked.value(usual_name(state, at_home=False), away, sample=games)


@feature("G1", tuned=(EFFECTS,))
def rest(asked: Asked) -> Iterator[Value]:
    """Rest: for each team, the days since its last game, whether this is the second night of a
    back-to-back or the third game in four nights, and its games in the seven days before.

    Where the registry has ``effects`` in use there are also the league's ``scored_on_back_to_back``
    and ``allowed_on_back_to_back``, and the same two ``on_three_in_four``: what such a night adds
    to the points a team scores and allows for each 100 possessions, fitted each Monday. With them
    are ``usual_is_back_to_back_at_home`` and ``_away`` and the same two of ``is_three_in_four``: the
    share of teams' nights that were one, which an effect is counted from.
    """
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
    yield from _effects(asked)


@feature("G2", tuned=(EFFECTS,))
def travel(asked: Asked) -> Iterator[Value]:
    """Travel: for each team, how far it has come from its last game's arena, in thousands of miles,
    and how many hours ahead or behind tonight's clock is of that arena's: ``hours_east`` for a
    team that came east, ``hours_west`` for one that came west. A team with no game before this one,
    or an arena the database can't place, has none of each.

    Where the registry has ``effects`` in use there are also the league's ``scored_`` and
    ``allowed_per_thousand_miles``, ``per_hour_east`` and ``per_hour_west``: what each adds to the
    points a team scores and allows for each 100 possessions, fitted each Monday. With them is what
    is usual of each, at home and away, which an effect is counted from.
    """
    for team_id, came in sorted(_tonight(asked).items()):
        for state, _ in CONDITIONS["G2"]:
            yield asked.value(state, round(came[state], fits.DECIMALS), team_id=team_id)
    yield from _effects(asked)


@feature("G3", tuned=(EFFECTS,))
def altitude(asked: Asked) -> Iterator[Value]:
    """Altitude: for each team, how many thousands of feet higher tonight's arena is than the team is
    used to. It is used to its own arena, or to the highest arena it has played at in the last three
    days if that is higher. A team at home, or at an arena no higher, has gained none.

    Where the registry has ``effects`` in use there are also the league's
    ``scored_per_thousand_feet_gained`` and ``allowed_per_thousand_feet_gained``: what each thousand
    feet adds to the points a team scores and allows for each 100 possessions, fitted each Monday.
    The arena's own edge is taken out first, as home court (G4) has it, so this is what the height
    explains beyond that. With them is the usual gain, at home and away, which the effect is counted
    from.
    """
    for team_id, came in sorted(_tonight(asked).items()):
        for state, _ in CONDITIONS["G3"]:
            yield asked.value(state, round(came[state], fits.DECIMALS), team_id=team_id)
    yield from _effects(asked)


# G4 reads this season's games and those of the two seasons before.
HOME_COURT_SEASONS = 3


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
