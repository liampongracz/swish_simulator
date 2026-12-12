"""B8 of the catalog at stage 2: who plays the end of a close game.

The design is in the Minutes and rotation tab, under "Part 5: game events": in a close finish the
closing five come on and stay on. What was chosen here is in
docs/decisions/2026-12-11-the-closing-five.md.

- **A close finish** is a game a team was within ``close_margin`` points in, ahead or behind, with
  five minutes of regulation left: ``CLOSING_STEPS`` half-minute steps. The margin is the one as
  the stint on the floor then began, as a rotation of the library (B13) has it.
- **A closing five** is the five who played the most of those steps in one such game, a tie going
  to the player on the floor at the end. The table ``ClosingFives`` has, for each of tonight's two
  teams, the fives it has closed with and how often, a game counted by its age in the team's
  games and each offseason since as ``offseason_games`` more.
- **A player's closing role** is the share of those steps he was on the floor for, over the close
  finishes he was available in, counted the same way. It is given for each player with the games
  it was counted from as its sample.
- **The prior** is the league's share by a player's place in his team's minutes: the players who
  played in a close finish, the one with the most minutes a game over the team's last
  ``BASELINE_GAMES`` first, and the share of the last steps each place was on the floor for. It is
  fitted each Monday on the games of this season and last, and is in the same table. The model
  pulls a player's share toward it by ``prior_games``, the entry's k: it knows his place tonight.

The rotations are the library's own, read once for a game. With the table are the numbers the
model (``swish.models.closing``) is tuned by: ``close_margin``; ``from_history``, whether the closing
fives are those the team has closed with or the five with the largest closing shares; ``member_out``,
which a closing five of the team's is multiplied by for each of its players who isn't in uniform
tonight; and ``hold``, the share of its close finishes a team closes with its closing five.
"""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from swish.features import fits
from swish.features.arithmetic import games_ago, recency_weights
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.offense import OFFSEASON_GAMES
from swish.features.rotations import CLOSING_STEPS, STEPS, Regulars, Rotation, league_games, library_of
from swish.features.tables import Given, Table

FIRST_STEP = STEPS - CLOSING_STEPS
# The places in a team's minutes the prior is counted by: the last holds every player further down.
RANKS = 10
SHARE = "closing_share"
# The numbers the model is handed with the table.
CLOSE_MARGIN = "close_margin"
FROM_HISTORY = "from_history"
HOLD = "hold"
MEMBER_OUT = "member_out"
PRIOR_GAMES = "prior_games"


@dataclass(frozen=True)
class ClosingFives(Table):
    """Who closes. ``fives`` is by team: the fives it has closed its close finishes with, the one
    it has most often first, and ``weights`` how often each, in games counted by their age.
    ``rank_shares`` is the league's share of a close finish's last steps that the player at each
    place in his team's minutes was on the floor for, and ``rank_games`` how many player-games each
    was counted from."""

    first_step: int
    close_margin: float
    fives: dict[int, tuple[tuple[int, ...], ...]]
    weights: dict[int, tuple[float, ...]]
    rank_shares: tuple[float, ...]
    rank_games: tuple[int, ...]


def is_close(rotation: Rotation, close_margin: float) -> bool:
    """Whether a rotation is of a close finish."""
    return rotation.late_margin is not None and abs(rotation.late_margin) <= close_margin


def late_steps(fives: Sequence[Sequence[int]]) -> dict[int, int]:
    """How many of a game's last ``CLOSING_STEPS`` steps each player was on the floor for."""
    played: defaultdict[int, int] = defaultdict(int)
    for five in fives[FIRST_STEP:]:
        for player_id in five:
            played[player_id] += 1
    return dict(played)


def closing_five(fives: Sequence[Sequence[int]]) -> tuple[int, ...]:
    """The five who played the most of a game's last steps. A tie goes to the player on the floor
    at the end, and then to the lower ID."""
    played, last = late_steps(fives), set(fives[-1])
    order = sorted(played, key=lambda player_id: (-played[player_id], player_id not in last, player_id))
    return tuple(sorted(order[:5]))


def closers_of(
    rotations: Sequence[Rotation], weights: Sequence[float], close_margin: float
) -> tuple[dict[tuple[int, ...], float], dict[int, tuple[float, float]]]:
    """What one team's close finishes say, from its rotations with a weight for each: how often
    it closed with each five, and for each player the steps' worth of games he was on the floor
    for at the end and the games he was available in."""
    units: defaultdict[tuple[int, ...], float] = defaultdict(float)
    played: defaultdict[int, float] = defaultdict(float)
    games: defaultdict[int, float] = defaultdict(float)
    for rotation, weight in zip(rotations, weights, strict=True):
        if not is_close(rotation, close_margin):
            continue
        fives = rotation.fives()
        late = late_steps(fives)
        units[closing_five(fives)] += weight
        for player_id in sorted({*rotation.available, *late}):
            games[player_id] += weight
            played[player_id] += weight * late.get(player_id, 0) / CLOSING_STEPS
    return dict(units), {player_id: (played[player_id], games[player_id]) for player_id in sorted(games)}


def _count_ranks(asked: Asked, close_margin: float) -> tuple[tuple[int, int], ...]:
    """The league's close finishes in the games a fit reads: by the place in his team's minutes,
    how many of the last steps the players at it were on the floor for, and how many
    player-games that was."""
    regulars = Regulars()
    counted = [[0, 0] for _ in range(RANKS)]
    for team_id, fives, margins in league_games(asked):
        order = regulars.ranked(team_id, fives)
        regulars.add(team_id, fives)
        if margins is None or not order or abs(margins[FIRST_STEP]) > close_margin:
            continue
        late = late_steps(fives)
        for place, player_id in enumerate(order):
            cell = counted[min(place, RANKS - 1)]
            cell[0] += late.get(player_id, 0)
            cell[1] += 1
    return tuple((steps, games) for steps, games in counted)


@feature("B8", tuned=(OFFSEASON_GAMES, CLOSE_MARGIN, FROM_HISTORY, MEMBER_OUT, HOLD))
def closing_role(asked: Asked) -> Iterator[Value | Given]:
    """Closing role (B8): who plays the last five minutes of a close game.

    Gives, for each player of tonight's two teams who was available in one of his team's close
    finishes of this season and last, ``closing_share``: the share of their last five minutes he
    was on the floor for, a game counted by its age, with the games as its sample. And the table
    ``ClosingFives``: the fives each team closed them with and how often, and the league's share
    by a player's place in his team's minutes, as of the latest Monday, which is the prior. With
    them are ``close_margin``, ``from_history``, ``member_out`` and ``hold``, as the registry has
    them, and ``prior_games``, the entry's k.
    """
    close_margin = asked.tuned(CLOSE_MARGIN)
    yield asked.value(CLOSE_MARGIN, close_margin)
    yield asked.value(FROM_HISTORY, asked.tuned(FROM_HISTORY))
    yield asked.value(MEMBER_OUT, asked.tuned(MEMBER_OUT))
    yield asked.value(HOLD, asked.tuned(HOLD))
    yield asked.value(PRIOR_GAMES, fits.penalty_of(asked))
    fives: dict[int, tuple[tuple[int, ...], ...]] = {}
    weights: dict[int, tuple[float, ...]] = {}
    for team_id, rotations in library_of(asked).items():
        ages = games_ago(
            [rotation.season for rotation in rotations], asked.game.season, asked.tuned(OFFSEASON_GAMES)
        )
        units, players = closers_of(
            rotations, recency_weights(ages, asked.settings.half_life_games), close_margin
        )
        order = sorted(units, key=lambda five: (-units[five], five))
        fives[team_id] = tuple(order)
        weights[team_id] = tuple(round(units[five], fits.DECIMALS) for five in order)
        for player_id, (played, games) in players.items():
            yield asked.value(SHARE, played / games, team_id=team_id, player_id=player_id, sample=games)
    ranks = asked.known.weekly(
        ("closing ranks", asked.game.season, close_margin), lambda: _count_ranks(asked, close_margin)
    )
    shares = tuple(
        round(steps / (games * CLOSING_STEPS), fits.DECIMALS) if games else 0.0 for steps, games in ranks
    )
    if any(fives.values()) or any(games for _, games in ranks):
        yield asked.table(
            ClosingFives(FIRST_STEP, close_margin, fives, weights, shares, tuple(games for _, games in ranks))
        )
