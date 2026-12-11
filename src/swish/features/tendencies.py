"""Group E of the catalog at stage 2: what a team does whoever is on the floor. So far E1, pace, and
E2, transition frequency.

The design is in the Features tab, under "E. Team tendencies", and in the Possession model tab,
where the first draw of a chance is how long it takes. The choices it left open are in
docs/decisions/2026-12-11-pace-and-transition.md.

- **E1, pace**: how many seconds a team's possessions take from their start to the end of their
  first chance, on offense and on defense. The stage 1 pace (I2) is one number for a team, its
  possessions in 48 minutes. This is the two halves of it: a team that shoots early and a team
  whose opponents shoot early both play fast games, and tonight's game is one team's offense
  against the other's defense, each way.
- **E2, transition frequency**: of a team's possessions that began with the ball won in play, after
  a defensive rebound or a steal, the share whose first chance ended within 8 seconds, for the
  team's offense and for what its defense allows.

Each is one regression across the league, as the team ratings (I1) are: a team's number in a game
is the league's, plus its own effect on offense, plus its opponent's on defense, with the effects
pulled toward zero by k games. A game counts by its recency and by how many possessions it has to
count. They are refitted each Monday on the games before it.

**What is counted** is the first chance of each possession, since a second chance after an
offensive rebound is short whoever plays, and how many of those a team gets is its rebounding. A
chance the horn cut or that ended in a heave is left out, as the clock chose its length. Garbage
time is in: a game's possessions are counted to its end.
"""

from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from swish.features import fits, queries
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.offense import OFFSEASON_GAMES
from swish.features.team_strength import LEAGUE, PLAYOFFS

# The fits read this season's games and last season's, as the team ratings do.
SEASONS = 2
OFFENSE, DEFENSE = "offense", "defense"
# How many first chances, and how many possessions that began with the ball won in play, a team has
# in a usual game. A game with that many counts as one game, so each k is in games.
A_GAME_OF_CHANCES = 100.0
A_GAME_WON_IN_PLAY = 40.0


@dataclass(frozen=True)
class _Counted:
    """One team's first chances in one game: how many, the seconds they took between them, how
    many began with the ball won in play, and how many of those were in transition."""

    chances: int
    seconds: float
    won_in_play: int
    in_transition: int


def _first_chances(asked: Asked) -> dict[tuple[str, int], _Counted]:
    """Each team's first chances in each game a fit reads, by the game and the team. One statement
    answers for both features, once for the week."""
    season = asked.game.season

    def read() -> dict[tuple[str, int], _Counted]:
        rows = asked.known.rows(
            queries.FIRST_CHANCES_OF_GAMES, [season - SEASONS + 1, season, refit_day(asked.cutoff)]
        )
        return {
            (game_id, team_id): _Counted(int(chances), float(seconds or 0), int(won), int(ran))
            for game_id, team_id, chances, seconds, won, ran in rows
        }

    return asked.known.weekly(("first chances of games", season), read)


@dataclass(frozen=True)
class _Fitted:
    """One fit: each column's effect, the weights of the games behind each team's effect on offense
    and on defense, and the number of games it read."""

    effects: dict[fits.Column, float]
    games: int
    behind: dict[tuple[str, int], list[float]] = field(default_factory=dict)

    def of(self, side: str, team_id: int, *, playoffs: bool) -> float | None:
        """A team's number on one side against an average opponent, in a game of one kind: the
        league's plus its own effect. None before the league has a game."""
        league = self.league(playoffs=playoffs)
        if league is None:
            return None
        return round(league + self.effects.get((side, team_id), 0.0), fits.DECIMALS)

    def league(self, *, playoffs: bool) -> float | None:
        """The league's number in a game of one kind. None before the league has a game."""
        league = self.effects.get(LEAGUE)
        if league is None:
            return None
        return round(league + (self.effects.get(PLAYOFFS, 0.0) if playoffs else 0.0), fits.DECIMALS)


def _fit(asked: Asked, of: Callable[[_Counted], tuple[float, int]], a_game: float) -> _Fitted:
    """Fit one number across the league. ``of`` gives, for a team's first chances in a game, the
    total to average and how many it is over, and ``a_game`` how many of those count as one game."""
    game, k = asked.game, fits.penalty_of(asked)
    games = fits.games_before(asked.known, game.season, SEASONS)
    recency = fits.weights_by_game(
        games, game.season, asked.settings.half_life_games, asked.tuned(OFFSEASON_GAMES)
    )
    counted = _first_chances(asked)
    rows: list[dict[fits.Column, float]] = []
    outcomes: list[float] = []
    weights: list[float] = []
    behind: defaultdict[tuple[str, int], list[float]] = defaultdict(list)
    read = 0
    for played, weight in zip(games, recency, strict=True):
        before = len(rows)
        for team, opponent in (
            (played.home_team_id, played.away_team_id),
            (played.away_team_id, played.home_team_id),
        ):
            mine = counted.get((played.game_id, team))
            total, over = of(mine) if mine is not None else (0.0, 0)
            if not over:
                continue
            row: dict[fits.Column, float] = {LEAGUE: 1.0, (OFFENSE, team): 1.0, (DEFENSE, opponent): 1.0}
            if played.is_playoff:
                row[PLAYOFFS] = 1.0
            rows.append(row)
            outcomes.append(total / over)
            weights.append(weight * over / a_game)
            behind[OFFENSE, team].append(weights[-1])
            behind[DEFENSE, opponent].append(weights[-1])
        read += len(rows) > before
    effects = fits.ridge(rows, outcomes, weights, {OFFENSE: k, DEFENSE: k})
    return _Fitted(effects, read, dict(behind))


def _given(
    asked: Asked, fitted: _Fitted, league: str, names: tuple[str, str], *, a_share: bool = False
) -> Iterator[Value]:
    """The league's number for a game of tonight's kind, and each team's on offense and on defense.
    A share is held between 0 and 1, which a sum of effects needn't be."""
    game, k = asked.game, fits.penalty_of(asked)
    playoffs = game.season_type in fits.PLAYOFF_TYPES
    usual = fitted.league(playoffs=playoffs)
    yield asked.value(league, usual, sample=fitted.games if usual is not None else None)
    for team in (game.home_team_id, game.away_team_id):
        for name, side in zip(names, (OFFENSE, DEFENSE), strict=True):
            number = fitted.of(side, team, playoffs=playoffs)
            if a_share and number is not None:
                number = min(max(number, 0.0), 1.0)
            behind = fits.sample(fitted.behind.get((side, team), []), k) if number is not None else None
            yield asked.value(name, number, team_id=team, sample=behind)


def _fit_pace(asked: Asked) -> _Fitted:
    return _fit(asked, lambda mine: (mine.seconds, mine.chances), A_GAME_OF_CHANCES)


@feature("E1", tuned=(OFFSEASON_GAMES,))
def pace(asked: Asked) -> Iterator[Value]:
    """Pace (E1): how many seconds a team's possessions take to the end of their first chance, on
    offense and on defense, against an average opponent.

    One regression over every team's games gives them. The seconds a team's first chances took in
    a game, on average, are the league's, plus that team's effect on offense, plus the opponent's
    on defense. The effects are pulled toward zero, which is the league's, by k games, and a game
    counts by its recency and by its first chances, 100 of them as one game. Last season's games
    stay in with the offseason counted as extra games. Play-in and playoff games carry one
    league-wide shift of their own, and the values are for a game of tonight's kind.

    Each team has ``offense_seconds`` and ``defense_seconds``, and the game ``league_seconds``. A
    team with no game in the window is at the league's.
    """
    fitted = fits.fitted_once(asked, _fit_pace)
    yield from _given(asked, fitted, "league_seconds", ("offense_seconds", "defense_seconds"))


def _fit_transition(asked: Asked) -> _Fitted:
    return _fit(asked, lambda mine: (float(mine.in_transition), mine.won_in_play), A_GAME_WON_IN_PLAY)


@feature("E2", tuned=(OFFSEASON_GAMES,))
def transition(asked: Asked) -> Iterator[Value]:
    """Transition frequency (E2): of a team's possessions that began with the ball won in play, the
    share whose first chance ended within 8 seconds, for its offense and for what its defense
    allows, against an average opponent.

    One regression over every team's games gives them, as pace's does: a team's share in a game is
    the league's, plus its own effect on offense, plus the opponent's on defense, the effects
    pulled toward zero by k games. A game counts by its recency and by the possessions that began
    with the ball won in play, after a defensive rebound or a steal, 40 of them as one game.

    Each team has ``offense_transition_share`` and ``defense_transition_share``, and the game
    ``league_transition_share``. A team with no game in the window is at the league's.
    """
    fitted = fits.fitted_once(asked, _fit_transition)
    names = ("offense_transition_share", "defense_transition_share")
    yield from _given(asked, fitted, "league_transition_share", names, a_share=True)
