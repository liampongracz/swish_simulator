"""Group E of the catalog at stage 2: what a team does whoever is on the floor. E1, pace, E2,
transition frequency, E3, crashing the glass, E4, the shot profile a defense allows, and E5, the
team's foul tendency.

The design is in the Features tab, under "E. Team tendencies", and in the Possession model tab,
where the first draw of a chance is how long it takes. The choices it left open are in
docs/decisions/2026-12-11-pace-and-transition.md, for E3 in
docs/decisions/2026-12-11-crashing-the-glass.md, for E4 in
docs/decisions/2026-12-12-the-shot-profile-allowed.md and for E5 in
docs/decisions/2026-12-11-the-team-foul-tendency.md.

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

- **E3, crashing the glass**: how much more often a team's offense gets a rebounded miss than
  its players' own rebounding shares give, and how much more often its defense lets the other
  team get one. It is fitted the same way on what the players' shares leave over in each game.
- **E4, the shot profile a defense allows**: how much more often the attempts against a team's
  defense are threes, and the twos against it at the rim, than the shooters' own effects and the
  five defenders' give. Fitted the same way on what the players leave over in each game.
- **E5, the team's foul tendency**: how much more often a team's defense is charged with a
  shooting foul on a try, and with a foul that isn't on a shot in a chance, than its defenders'
  own rates give. Fitted the same way on what the defenders' rates leave over in each game.

**What is counted** for the first two is the first chance of each possession, since a second chance after an
offensive rebound is short whoever plays, and how many of those a team gets is its rebounding. A
chance the horn cut or that ended in a heave is left out, as the clock chose its length. Garbage
time is in: a game's possessions are counted to its end.
"""

from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field

import numpy as np

from swish.features import defenders, fits, other_fouls, queries, shares
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day
from swish.features.offense import OFFSEASON_GAMES, ON_THE_FLOOR, garbage_time_rule
from swish.features.team_strength import LEAGUE, PLAYOFFS

# The fits read this season's games and last season's, as the team ratings do.
SEASONS = 2
OFFENSE, DEFENSE = "offense", "defense"
# How many first chances, and how many possessions that began with the ball won in play, a team has
# in a usual game. A game with that many counts as one game, so each k is in games.
A_GAME_OF_CHANCES = 100.0
A_GAME_WON_IN_PLAY = 40.0
# And how many of its misses are rebounded.
A_GAME_OF_REBOUNDS = 45.0
# The number in E3's entry for how much of a team's effect the possession model uses: 0 is none
# of it and 1 all of it.
WEIGHT = "weight"
# For E3 a player's share of the rebounds over the window is pulled toward the league's by this
# many rebounded misses on the floor, as C10's and D6's k has it.
_OWN_K = 80.0
# How many tries a team defends in a usual game, and how many chances of every kind.
A_GAME_OF_TRIES = 95.0
A_GAME_OF_ALL_CHANCES = 110.0
# For E5 a defender's rate of fouls over the window is pulled toward the league's by this many
# tries, or chances, of the opponents while he was on the floor, as D7's k has it.
_OWN_FOUL_K = 800.0
# How many field goal attempts a team takes in a usual game, garbage time left out, and how many of
# them are twos.
A_GAME_OF_ATTEMPTS = 85.0
A_GAME_OF_TWOS = 50.0
# For E4 what the players explain is one fit for each, as D5's and D1's are: a defender pulled
# toward nothing by the attempts, or twos, that those start from, and last season's attempts
# counted for half.
_THREES_K = 3000.0
_RIM_K = 2000.0
_LAST_SEASON_SHOTS = 0.5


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
    counted = {key: of(mine) for key, mine in _first_chances(asked).items()}
    return _fit_counted(asked, counted, a_game)


def _fit_counted(
    asked: Asked, counted: Mapping[tuple[str, int], tuple[float, int]], a_game: float
) -> _Fitted:
    """Fit one number across the league from each team's total in each game and how many it is
    over, by the game and the team. ``a_game`` is how many of those count as one game."""
    game, k = asked.game, fits.penalty_of(asked)
    games = fits.games_before(asked.known, game.season, SEASONS)
    recency = fits.weights_by_game(
        games, game.season, asked.settings.half_life_games, asked.tuned(OFFSEASON_GAMES)
    )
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
            total, over = counted.get((played.game_id, team), (0.0, 0))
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


# E3: crashing the glass.


@dataclass(frozen=True)
class ReboundRows:
    """The rebounded misses a fit reads, a row for each game, team with the ball and pair of fives
    on the floor, in the order of ``queries.REBOUNDS_BY_FIVES``: the game and the team, the five
    on offense and the five on defense, ``mine`` and ``theirs``, the combined strength of each
    side as the possession model's rule has it, how many misses were rebounded and how many of
    them the offense got. ``to_offense`` is the league's share that went to the offense."""

    games: tuple[str, ...]
    teams: np.ndarray
    offense: np.ndarray
    defense: np.ndarray
    mine: np.ndarray
    theirs: np.ndarray
    rebounded: np.ndarray
    got: np.ndarray
    to_offense: float


def rebounds_by_fives(asked: Asked) -> ReboundRows | None:
    """The rebounded misses of this season and last as of the latest Monday, by who was on the
    floor, with what the players on the floor give. None before the league has rebounded a miss.

    What the players give is the possession model's rule: each player's share of the rebounds on
    his side is a strength, with the league's share for each side as a team, and the offense's
    chance is its strengths over all twelve. A player's share is his own over this season and
    last, pulled toward the league's by ``_OWN_K`` misses.
    """
    season = asked.game.season

    def read() -> ReboundRows | None:
        league = shares.league_totals(asked, SEASONS)
        if not league.rebounded or not league.offensive + league.team_offensive:
            return None
        players = shares.totals_by_player(asked, SEASONS)
        usual = {
            OFFENSE: league.offensive / (ON_THE_FLOOR * league.rebounded),
            DEFENSE: league.defensive / (ON_THE_FLOOR * league.rebounded),
        }
        as_a_team = {
            OFFENSE: league.team_offensive / league.rebounded,
            DEFENSE: league.team_defensive / league.rebounded,
        }
        strengths: dict[tuple[str, int], float] = {}

        def strength(side: str, player_id: int) -> float:
            if (side, player_id) not in strengths:
                mine = players.get(player_id)
                got, of = (
                    (0, 0)
                    if mine is None
                    else (mine.offensive_rebounds, mine.offensive_chances)
                    if side == OFFENSE
                    else (mine.defensive_rebounds, mine.defensive_chances)
                )
                strengths[side, player_id] = (got + _OWN_K * usual[side]) / (of + _OWN_K)
            return strengths[side, player_id]

        rows = asked.known.rows(
            queries.REBOUNDS_BY_FIVES,
            [season - SEASONS + 1, season, refit_day(asked.cutoff), *garbage_time_rule()],
        )
        if not rows:
            return None
        fives = np.array([[*offense, *defense] for _, _, offense, defense, _, _ in rows], dtype=np.int64)
        return ReboundRows(
            tuple(game_id for game_id, *_ in rows),
            np.array([team_id for _, team_id, *_ in rows], dtype=np.int64),
            fives[:, :ON_THE_FLOOR],
            fives[:, ON_THE_FLOOR:],
            np.array(
                [
                    sum(strength(OFFENSE, int(player)) for player in offense) + as_a_team[OFFENSE]
                    for _, _, offense, *_ in rows
                ]
            ),
            np.array(
                [
                    sum(strength(DEFENSE, int(player)) for player in defense) + as_a_team[DEFENSE]
                    for _, _, _, defense, *_ in rows
                ]
            ),
            np.array([rebounded for *_, rebounded, _ in rows], dtype=np.int64),
            np.array([got for *_, got in rows], dtype=np.int64),
            (league.offensive + league.team_offensive) / league.rebounded,
        )

    return asked.known.weekly(("rebounds by fives", season), read)


def _rebounds_beyond(asked: Asked) -> dict[tuple[str, int], tuple[float, int]] | None:
    """For each team in each game the fit reads, by the game and the team: how far the log odds
    that one of its rebounded misses went to the offense were from what the players on the floor
    give, added up over those misses, and how many they were. None before the league has
    rebounded a miss.

    What the players give is in ``rebounds_by_fives``. The offense's rebounds beyond that are
    turned into log odds at the league's rate.
    """
    rows = rebounds_by_fives(asked)
    if rows is None:
        return None
    to_offense = rows.to_offense
    per_rebound = 1.0 / (to_offense * (1.0 - to_offense)) if 0 < to_offense < 1 else 0.0
    beyond: defaultdict[tuple[str, int], list[float]] = defaultdict(lambda: [0.0, 0.0])
    left_over = (rows.got - rows.rebounded * (rows.mine / (rows.mine + rows.theirs))) * per_rebound
    for game_id, team_id, more, rebounded in zip(
        rows.games, rows.teams, left_over, rows.rebounded, strict=True
    ):
        total = beyond[game_id, int(team_id)]
        total[0] += float(more)
        total[1] += int(rebounded)
    return {key: (total, int(over)) for key, (total, over) in beyond.items()}


def _fit_crashing(asked: Asked) -> _Fitted:
    beyond = _rebounds_beyond(asked)
    return _Fitted({}, 0) if beyond is None else _fit_counted(asked, beyond, A_GAME_OF_REBOUNDS)


@feature("E3", tuned=(OFFSEASON_GAMES, WEIGHT))
def crashing(asked: Asked) -> Iterator[Value]:
    """Crashing the glass (E3): how much more often a team's offense gets a rebounded miss than
    its players' own rebounding gives, and its defense lets the other team get one, against an
    average opponent.

    Each is in log odds: what is added to the log odds that a rebounded miss goes to the offense,
    on top of what the ten players' shares on the floor give (C10, D6). One regression over every
    team's games gives them, as pace's does: what the players' shares left over in a game is the
    league's, plus the team's effect on offense, plus the opponent's on defense, the effects
    pulled toward zero by k games. A game counts by its recency and by its rebounded misses, 45
    of them as one game.

    Each team has ``offense_rebounds_beyond`` and ``defense_rebounds_beyond``, each with the
    league's in it, and the game ``league_rebounds_beyond``, which is what the players' shares
    leave over across the league and is near 0. The game also has ``weight``, how much of a
    team's effect the possession model uses. A team with no game in the window is at the
    league's, and everything but the weight is missing before the league has rebounded a miss.
    """
    fitted = fits.fitted_once(asked, _fit_crashing)
    yield asked.value(WEIGHT, asked.tuned(WEIGHT))
    names = ("offense_rebounds_beyond", "defense_rebounds_beyond")
    yield from _given(asked, fitted, "league_rebounds_beyond", names)


Beyond = dict[tuple[str, int], tuple[float, int]]


# E4: the shot profile a defense allows.


def _shots_beyond_of(
    season: int,
    games: list[str],
    teams: np.ndarray,
    seasons: np.ndarray,
    five: np.ndarray,
    shooter: np.ndarray,
    in_transition: np.ndarray,
    tried: np.ndarray,
    won: np.ndarray,
    k: float,
) -> Beyond | None:
    """How far one kind of attempt was from what the shooter and the five defenders give, added up
    for each game and team with the ball, in log odds at the league's rate, and what it is over."""
    whole = defenders.explained(
        season, seasons, five, shooter, in_transition, tried, won, k=k, last_season_weight=_LAST_SEASON_SHOTS
    )
    if whole is None or not 0 < whole.chance < 1:
        return None
    chance = 1.0 / (1.0 + np.exp(-whole.odds(five, shooter, in_transition)))
    left = (won - tried * chance) / (whole.chance * (1.0 - whole.chance))
    total: defaultdict[tuple[str, int], list[float]] = defaultdict(lambda: [0.0, 0.0])
    for game_id, team_id, beyond, over in zip(
        games, teams.tolist(), left.tolist(), tried.tolist(), strict=True
    ):
        if over:
            total[game_id, int(team_id)][0] += beyond
            total[game_id, int(team_id)][1] += over
    return {key: (beyond, int(over)) for key, (beyond, over) in total.items()} or None


def shots_beyond(asked: Asked) -> tuple[Beyond | None, Beyond | None]:
    """For each team's field goal attempts in each game the fit reads, by the game and that team:
    how far the log odds that an attempt was a three were from what the shooter and the five
    defenders on the floor give, added up, and how many attempts they were added up over. Then the
    same for whether a two was at the rim, over the twos. Either is None before the league has had
    one.

    What the players give is one regression for each, as D5's and D1's are: the shooter's effect,
    the five defenders' and one for a chance in transition, over this season's attempts and last
    season's, these counted for half. A defender is pulled toward nothing by the attempts D5 and D1
    start from. What is left over is turned into log odds at the league's rate.
    """
    season = asked.game.season

    def read() -> tuple[Beyond | None, Beyond | None]:
        rows = asked.known.rows(
            queries.SHOTS_DEFENDED_BY_GAME,
            [season - SEASONS + 1, season, refit_day(asked.cutoff), *garbage_time_rule()],
        )
        if not rows:
            return None, None
        games = [str(row[1]) for row in rows]
        counted = np.array([(row[0], *row[2:]) for row in rows], dtype=np.int64).reshape(len(rows), 12)
        seasons, teams, five, shooter = counted[:, 0], counted[:, 1], counted[:, 2:7], counted[:, 7]
        in_transition = counted[:, 8].astype(bool)
        attempts, threes, at_rim = counted[:, 9], counted[:, 10], counted[:, 11]
        shared = (season, games, teams, seasons, five, shooter, in_transition)
        return (
            _shots_beyond_of(*shared, attempts, threes, _THREES_K),
            _shots_beyond_of(*shared, attempts - threes, at_rim, _RIM_K),
        )

    return asked.known.weekly(("shots beyond the players", season), read)


def _fit_shots(asked: Asked) -> tuple[_Fitted, _Fitted]:
    threes, rim = shots_beyond(asked)
    return (
        _Fitted({}, 0) if threes is None else _fit_counted(asked, threes, A_GAME_OF_ATTEMPTS),
        _Fitted({}, 0) if rim is None else _fit_counted(asked, rim, A_GAME_OF_TWOS),
    )


@feature("E4", tuned=(OFFSEASON_GAMES, WEIGHT))
def shot_profile(asked: Asked) -> Iterator[Value]:
    """The shot profile a defense allows (E4): how much more often the attempts against a team's
    defense are threes, and its opponents' twos at the rim, than the shooters and the five
    defenders on the floor give, against an average opponent.

    Each team has ``threes_beyond``, what it adds to the log odds that an attempt against it is a
    three, and ``rim_beyond``, what it adds to the log odds that a two against it is at the rim.
    Each is on top of what the shooter's own mix and the five defenders' effects give (D5, D1).
    One regression for each over every team's games gives them, as pace's does: what the players
    left over in a game is the league's, plus the defense's effect, plus one for the team with the
    ball, the effects pulled toward zero by k games. The effect of the team with the ball is fitted
    so that a defense isn't charged with the shot profile of the offenses it met, and isn't given:
    the shooters' own mixes have it.

    A game counts by its recency and by its attempts, 85 of them as one game, or by its twos, 50
    as one. Each team's number has the league's in it, and the game has ``league_threes_beyond``
    and ``league_rim_beyond``, which are what the players leave over across the league and are
    near 0. The game also has ``weight``, how much of a team's effect the possession model uses. A
    team with no game in the window is at the league's, and everything but the weight is missing
    before the league has taken a shot.
    """
    threes, rim = fits.fitted_once(asked, _fit_shots)
    yield asked.value(WEIGHT, asked.tuned(WEIGHT))
    yield from _of_the_defense(asked, threes, "league_threes_beyond", "threes_beyond")
    yield from _of_the_defense(asked, rim, "league_rim_beyond", "rim_beyond")


# E5: the team's foul tendency.


@dataclass(frozen=True)
class FoulRates:
    """How often each defender fouls, over this season and last: the league's shooting fouls for each try
    (``on_a_try``) and fouls not on a shot for each chance (``in_a_chance``), and each defender's
    fouls of each kind with the tries and the chances he defended."""

    on_a_try: float
    in_a_chance: float
    counted: dict[int, tuple[int, int, int, int]]

    def of(self, player_id: int) -> tuple[float, float]:
        """A defender's own rate of each, pulled toward the league's by ``_OWN_FOUL_K``."""
        fouls, tries, charged, chances = self.counted.get(player_id, (0, 0, 0, 0))
        return (
            (fouls + _OWN_FOUL_K * self.on_a_try / ON_THE_FLOOR) / (tries + _OWN_FOUL_K),
            (charged + _OWN_FOUL_K * self.in_a_chance / ON_THE_FLOOR) / (chances + _OWN_FOUL_K),
        )


def foul_rates(asked: Asked) -> FoulRates:
    """How often each defender fouls, as of the latest Monday: what a five would, by the possession
    model's rule, is what its five defenders' rates add up to."""
    season = asked.game.season

    def read() -> FoulRates:
        league = shares.league_totals(asked, SEASONS)
        others = other_fouls.league_fouls(asked)
        shooters = shares.totals_by_player(asked, SEASONS)
        charged = {
            int(player_id): (int(fouls), int(chances))
            for player_id, chances, fouls in asked.known.rows(
                queries.OTHER_FOUL_TOTALS_BY_PLAYER,
                [season - SEASONS + 1, season, refit_day(asked.cutoff), *garbage_time_rule()],
            )
        }
        counted = {}
        for player_id in {*shooters, *charged}:
            mine = shooters.get(player_id)
            on_shots = (0, 0) if mine is None else (mine.fouls, mine.tries_against)
            counted[player_id] = (*on_shots, *charged.get(player_id, (0, 0)))
        return FoulRates(
            league.fouls / league.tries if league.tries else 0.0,
            others.charged / others.chances if others.chances else 0.0,
            counted,
        )

    return asked.known.weekly(("foul rates of the defenders", season), read)


def fouls_beyond(asked: Asked) -> tuple[Beyond | None, Beyond | None]:
    """For each team's chances with the ball in each game the fit reads, by the game and that
    team: how far the log odds of a foul by its opponent's defense were from what the five
    defenders on the floor give, added up, and how many they were added up over. First for a
    shooting foul on a try, then for a foul not on a shot in a chance. Either is None before the
    league has had one.

    What the defenders give is the possession model's rule: a five fouls as often as the league
    does, times the sum of its defenders' rates over five times the league's for one defender. A
    defender's rate is his own over this season and last, pulled toward the league's by
    ``_OWN_FOUL_K``. The fouls beyond that are turned into log odds at the league's rate.
    """
    season = asked.game.season

    def read() -> tuple[Beyond | None, Beyond | None]:
        parameters = [season - SEASONS + 1, season, refit_day(asked.cutoff), *garbage_time_rule()]
        rates = foul_rates(asked)
        own: dict[int, tuple[float, float]] = {}

        def rates_of(player_id: int) -> tuple[float, float]:
            if player_id not in own:
                own[player_id] = rates.of(player_id)
            return own[player_id]

        shooting: defaultdict[tuple[str, int], list[float]] = defaultdict(lambda: [0.0, 0.0])
        other: defaultdict[tuple[str, int], list[float]] = defaultdict(lambda: [0.0, 0.0])
        for game_id, team_id, five, chances, tries, shot_fouls, other_fouls_charged in asked.known.rows(
            queries.FOULS_BY_DEFENSE_FIVES, parameters
        ):
            of_the_five = [rates_of(int(player_id)) for player_id in five]
            key = (game_id, int(team_id))
            for total, league_rate, place, trials, happened in (
                (shooting, rates.on_a_try, 0, int(tries), int(shot_fouls)),
                (other, rates.in_a_chance, 1, int(chances), int(other_fouls_charged)),
            ):
                if not 0 < league_rate < 1 or not trials:
                    continue
                expected = trials * sum(mine[place] for mine in of_the_five)
                total[key][0] += (happened - expected) / (league_rate * (1.0 - league_rate))
                total[key][1] += trials

        def counted(total: dict[tuple[str, int], list[float]]) -> Beyond | None:
            return {key: (beyond, int(over)) for key, (beyond, over) in total.items()} or None

        return counted(shooting), counted(other)

    return asked.known.weekly(("fouls beyond the defenders", season), read)


def _fit_fouls(asked: Asked) -> tuple[_Fitted, _Fitted]:
    shooting, other = fouls_beyond(asked)
    return (
        _Fitted({}, 0) if shooting is None else _fit_counted(asked, shooting, A_GAME_OF_TRIES),
        _Fitted({}, 0) if other is None else _fit_counted(asked, other, A_GAME_OF_ALL_CHANCES),
    )


def _of_the_defense(asked: Asked, fitted: _Fitted, league: str, name: str) -> Iterator[Value]:
    """The league's number for a game of tonight's kind, and each team's on defense."""
    game, k = asked.game, fits.penalty_of(asked)
    playoffs = game.season_type in fits.PLAYOFF_TYPES
    usual = fitted.league(playoffs=playoffs)
    yield asked.value(league, usual, sample=fitted.games if usual is not None else None)
    for team in (game.home_team_id, game.away_team_id):
        number = fitted.of(DEFENSE, team, playoffs=playoffs)
        behind = fits.sample(fitted.behind.get((DEFENSE, team), []), k) if number is not None else None
        yield asked.value(name, number, team_id=team, sample=behind)


@feature("E5", tuned=(OFFSEASON_GAMES, WEIGHT))
def team_fouls(asked: Asked) -> Iterator[Value]:
    """The team's foul tendency (E5): how much more often a team's defense fouls than its
    defenders' own rates give, against an average opponent.

    Each team has ``shooting_fouls_beyond``, what it adds to the log odds that a try against it
    draws a shooting foul, and ``other_fouls_beyond``, what it adds to the log odds that a chance
    against it has a foul that isn't on a shot. Each is on top of what the five defenders' own
    rates give (D7). One regression for each over every team's games gives them, as pace's does:
    what the defenders' rates left over in a game is the league's, plus the defense's effect, plus
    one for the team with the ball, the effects pulled toward zero by k games. The effect of the
    team with the ball is fitted so that a defense isn't charged with its opponents' knack for
    drawing fouls, and isn't given: the players' own rates of drawing them (C5, C6) have it.

    A game counts by its recency and by its tries, 95 of them as one game, or by its chances, 110
    as one. Each team's number has the league's in it, and the game has
    ``league_shooting_fouls_beyond`` and ``league_other_fouls_beyond``, which are what the
    defenders' rates leave over across the league and are near 0. The game also has ``weight``,
    how much of a team's effect the possession model uses. A team with no game in the window is
    at the league's, and everything but the weight is missing before the league has had a foul.
    """
    shooting, other = fits.fitted_once(asked, _fit_fouls)
    yield asked.value(WEIGHT, asked.tuned(WEIGHT))
    yield from _of_the_defense(asked, shooting, "league_shooting_fouls_beyond", "shooting_fouls_beyond")
    yield from _of_the_defense(asked, other, "league_other_fouls_beyond", "other_fouls_beyond")
