"""Who guards the player with the ball, and how much bigger he is: step 3.4 of the possession model,
the candidates D8 and F6.

The design is in the Possession model tab, under "Build steps and tests". What was chosen here is in
docs/decisions/2026-12-22-the-stage-3-candidates.md.

**On the floor.** D8's table gives, for each player on offense, the chance that each defender of the
other team is the one guarding him over a whole game, which goes with how long each defender plays. On
the floor the five are all there, so each one's chance is first divided by the possessions he guards
in a game, and the five's are then scaled to add to 1: ``on_him``. A defender who has guarded nobody
this season or last isn't in the table, and has what his shares against the player's roles come to.

**What a defender counts for.** Stage 2 adds up what the five do. ``times`` says how many times each of
them counts instead: with a ``lean`` of 0 once each, and with a lean of 1 five times the chance that he
is the one guarding the player with the ball, which adds up to 5 as well, so the five between them keep
the size their effects were fitted at. ``guarding`` gives it for each of the things they do, each with
a lean of its own, in the shape ``swish.models.laid_out`` takes.

Two of them lean in the loop, as much as D8's ``fouler_lean`` and ``rim_lean`` say: which of the five is
charged with a shooting foul, and what they do to how many of the twos are at the rim. The rest did
nothing or harm on past chances and stay the sum.

**The size mismatch** (F6). ``size_shifts`` gives what the shooter's height does to his chance: a slope
for each inch that his edge over the five, each by the chance that he is on him, is above the edge he
usually has. That is his edge over whoever D8's own shares have on players of his roles across the league
(``EXPECTED``): D8 spreads a player's defenders over the five more than the matchup box score does, so
set against the edge the box score gives him (``IN_THE_BOX``), a big would have one above his usual on
most nights and a guard one below. It is added to what the five on offense do, a column for each of
``swish.features.lineups.OUTCOMES``, and has none for the turnover or for a two at the rim. A player
with no height or no usual edge, or a five with no height among them, is moved by nothing.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from swish.features import Context
from swish.features.lineups import OUTCOMES
from swish.features.matchups import FOULER_LEAN, RIM_LEAN, SLOPES, Assignments
from swish.models.laid_out import Guarding

__all__ = [
    "EXPECTED",
    "IN_THE_BOX",
    "Leans",
    "Matchups",
    "edges",
    "guarding",
    "matchups_of",
    "on_him",
    "size_shifts",
    "times",
]

# F6's two usual edges.
EXPECTED, IN_THE_BOX = "usual_expected_edge", "usual_height_edge"


@dataclass(frozen=True)
class Leans:
    """How far each thing the defenders do leans to the one guarding the player with the ball: 0 is
    stage 2's sum of the five, and 1 is all of it by who guards him. In the order of ``Guarding``."""

    steals: float = 0.0
    fouls: float = 0.0
    fouler: float = 0.0
    threes: float = 0.0
    rim: float = 0.0
    rim_makes: float = 0.0


@dataclass(frozen=True)
class Matchups:
    """Who guards whom among some players, by place in ``player_ids``.

    ``weight`` has a row for each player on offense and a column for each defender: how much the
    defender is on him while both are on the floor, against the others there. Two players of one team
    have 0. ``height`` is each player's in inches and ``usual_edge`` how many inches taller he is than
    whoever is usually expected on him, neither a number where it isn't known. ``per_inch`` is how far each
    of ``OUTCOMES``' log odds moves for each inch above it, 0 for each without F6. ``leans`` is how
    far the possession model leans what the five do to the one on the player with the ball.
    """

    player_ids: tuple[int, ...]
    weight: np.ndarray
    height: np.ndarray
    usual_edge: np.ndarray
    per_inch: np.ndarray
    leans: Leans = field(default_factory=Leans)


def _by_player(context: Context, feature: str, name: str) -> dict[int, float]:
    return {
        value.player_id: value.number
        for value in context.of(feature)
        if value.name == name and value.player_id is not None and value.number is not None
    }


def matchups_of(context: Context, player_ids: Sequence[int], usual_edge: str = EXPECTED) -> Matchups | None:
    """What a context says of who guards whom among these players (D8), and of their sizes (F6), with the
    usual edge of that name. None where it has no table of it."""
    table = context.table("D8", Assignments)
    if table is None:
        return None
    ids = tuple(int(player_id) for player_id in player_ids)
    place = {player_id: at for at, player_id in enumerate(ids) if player_id}
    a_game = _by_player(context, "D8", "guarded_per_game")
    scores = {role: _by_player(context, "P3", role) for role in table.roles}
    teams = {
        value.player_id: value.team_id
        for value in context.of("D8")
        if value.player_id is not None and value.team_id is not None
    }
    # A player with no score is as much of each role as another.
    even = 1.0 / len(table.roles)
    weight = np.zeros((len(ids), len(ids)))
    for attacker, row in place.items():
        team = teams.get(attacker)
        if team is None:
            continue
        role = np.array([scores[one].get(attacker, even) for one in table.roles])
        others = [one for one in place if teams.get(one) not in (None, team)]
        by_role = {one: float(role @ np.asarray(table.shares[one])) for one in others if one in table.shares}
        chances = dict(table.guarded_by.get(attacker, ()))
        # What the table's chances were scaled by: the possessions of the defenders in it against him.
        among = sum(
            a_game[one] * float(role @ np.asarray(table.shares[one]))
            for one in chances
            if a_game.get(one, 0.0) > 0 and one in table.shares
        )
        for defender in others:
            if defender in chances and a_game.get(defender, 0.0) > 0:
                weight[row, place[defender]] = chances[defender] / a_game[defender]
            elif defender in by_role:
                weight[row, place[defender]] = by_role[defender] / among if among > 0 else by_role[defender]
    height, usual = _by_player(context, "P2", "height_in"), _by_player(context, "F6", usual_edge)
    return Matchups(
        ids,
        weight,
        np.array([height.get(one, np.nan) for one in ids], dtype=float),
        np.array([usual.get(one, np.nan) for one in ids], dtype=float),
        np.array(
            [
                (context.number("F6", f"{outcome}_per_inch") or 0.0) if outcome in SLOPES else 0.0
                for outcome in OUTCOMES
            ]
        ),
        Leans(fouler=context.number("D8", FOULER_LEAN) or 0.0, rim=context.number("D8", RIM_LEAN) or 0.0),
    )


def on_him(given: Matchups, shooter: np.ndarray, defenders: np.ndarray) -> np.ndarray:
    """The chance that each of the five defenders is the one guarding each player: n by 5, each row
    adding up to 1. Where nothing is known of any of the five, each is as likely as another."""
    weight = given.weight[np.asarray(shooter)[:, None], defenders]
    total = weight.sum(axis=1, keepdims=True)
    found: np.ndarray = np.where(
        total > 0, weight / np.where(total > 0, total, 1.0), 1.0 / defenders.shape[1]
    )
    return found


def times(chances: np.ndarray, lean: float) -> np.ndarray | None:
    """How many times each of the five counts, n by 5, from the chance that each is the one guarding
    the player with the ball. None with no lean, where each counts once."""
    if lean == 0:
        return None
    return (1.0 - lean) + lean * chances.shape[1] * chances


def guarding(chances: np.ndarray, leans: Leans) -> Guarding:
    """How many times each of the five counts for each thing they do, as ``swish.models.laid_out``
    takes it, from the chance that each is the one guarding the player with the ball."""
    return Guarding(
        times(chances, leans.steals),
        times(chances, leans.fouls),
        times(chances, leans.fouler),
        times(chances, leans.threes),
        times(chances, leans.rim),
        times(chances, leans.rim_makes),
    )


def edges(
    given: Matchups, shooter: np.ndarray, defenders: np.ndarray, chances: np.ndarray | None = None
) -> np.ndarray:
    """How many inches each player's edge over the five is above the edge he usually has: his height
    less each one's by the chance that he is on him, which is worked out where it isn't given. Not a
    number where it can't be sized."""
    on = on_him(given, shooter, defenders) if chances is None else chances
    tall = given.height[defenders]
    known = np.isfinite(tall)
    weight = np.where(known, on, 0.0)
    total = weight.sum(axis=1)
    theirs = np.where(known, tall, 0.0)
    against = np.where(total > 0, (weight * theirs).sum(axis=1) / np.where(total > 0, total, 1.0), np.nan)
    found: np.ndarray = given.height[shooter] - against - given.usual_edge[shooter]
    return found


def size_shifts(
    given: Matchups, shooter: np.ndarray, defenders: np.ndarray, chances: np.ndarray | None = None
) -> np.ndarray:
    """What the shooter's size against the five adds to the log odds of each of ``OUTCOMES``: n by 5,
    to be added to what the five on offense do."""
    edge = np.nan_to_num(edges(given, shooter, defenders, chances), nan=0.0)
    found: np.ndarray = edge[:, None] * given.per_inch
    return found
