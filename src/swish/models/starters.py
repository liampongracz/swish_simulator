"""Who starts: the five each team is projected to start, and each player's chance of starting.

The design is in the Models tab, under "Part 2: who starts". What was chosen here is in
docs/decisions/2026-12-07-who-starts.md.

**How a team's five are chosen, for one set of players who can play:**

1. Its usual starters who can play start, the ones who have started most first, up to five. A usual
   starter is a player who has started half or more of the games he entered, the recent ones
   counting most (B2).
2. Where that leaves a place open, each usual starter who can't play is replaced by the teammate
   who has most often started in his absence this season (B2). Failing that, it is the teammate
   with the most recent minutes (B1) at the absent starter's positions (P3).
3. A place still open goes to whoever has started most, and then to whoever has played most.

``starting_five`` is that rule. The simulator's sampled rosters will each be handed to it.

The user's word on who starts (A6) comes before all three. A player he has starting takes a place in
every set in which he can play, and the usual starter who has started least gives his up where there
is no other. One he has coming off the bench is replaced as a starter who can't play is, and starts
only where fewer than five others can.

**How a chance of starting is made of it:**

1. A player whose chance of playing (A2) is neither near nothing nor near certain may or may not
   play. A usual starter in his first games back from an absence may start or come off the bench,
   by the share of such players who started (A3).
2. Every way those questions can come out is given its five and its probability, the questions
   taken as independent. Past a number of questions, the ones about the players who play least are
   given their likelier answer.
3. A player's chance of starting if he plays is the probability of the ways in which he starts,
   over that of the ways in which he plays.
4. The projected five are the five most likely to start, each player's chance of playing counted in.

Once a team has confirmed its five (A5), about 22 minutes before the tip, that five replaces all of
this: ``swish.models.playing`` reads it. Where the user has ruled one of the five out since (A6),
his place goes to a teammate by the second step of the rule above, and where he has said since who
starts, the five is changed for that too. ``settled_fives`` is the five that come of it.
"""

import math
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import product

from swish.features import Context
from swish.features.minutes import USUAL_SHARE, starter_of
from swish.features.player_profile import NO_POSITION, POSITIONS
from swish.models.playing import (
    UNSURE,
    chances_of_playing,
    confirmed_fives,
    ruled_out_starters,
    said_to_start,
)

STARTERS = 5
# The most questions about a team that are left open: who plays, and which returning starters start.
MOST_OPEN = 8

Scores = tuple[float, ...]
DECIMALS = 6


@dataclass(frozen=True)
class Candidate:
    """One player on a roster, as the rule for the five sees him: the share of his games he has
    started, his recent minutes, his chance of playing, the chance that he starts if he is one of the
    five, which is below 1 only in his first games back, his position scores, how often he has
    started in each usual starter's absence, and whether the user has said that he starts or comes off
    the bench, which is None where he hasn't."""

    player_id: int
    share: float = 0.0
    minutes: float = 0.0
    available: float = 1.0
    returns: float = 1.0
    position: Scores = NO_POSITION.scores
    stood_in: Mapping[int, float] = field(default_factory=dict)
    said: bool | None = None

    @property
    def usual(self) -> bool:
        """Whether he is one of the team's usual starters."""
        return self.share >= USUAL_SHARE


@dataclass(frozen=True)
class PlayerStart:
    """One player's place in his team's projected start: his chance of starting if he plays, his
    chance of playing, and whether he is one of the five projected to start."""

    team_id: int
    player_id: int
    chance: float
    available: float
    projected: bool

    @property
    def starts(self) -> float:
        """His chance of starting tonight: that he plays, and starts."""
        return self.chance * self.available


def _overlap(one: Scores, other: Scores) -> float:
    return math.fsum(min(mine, his) for mine, his in zip(one, other, strict=True))


def _most_started(candidates: Sequence[Candidate]) -> list[Candidate]:
    """The candidates in the order they are looked to: most started first, then most played."""
    return sorted(candidates, key=lambda one: (-one.share, -one.minutes, one.player_id))


def _stand_in(bench: Sequence[Candidate], gone: Candidate) -> Candidate:
    """Who of the bench takes an absent starter's place: the one who has most often started in his
    absence, then the one with the most recent minutes at his positions."""
    return max(
        bench,
        key=lambda one: (
            one.stood_in.get(gone.player_id, 0.0),
            one.minutes * _overlap(one.position, gone.position),
            one.minutes,
            -one.player_id,
        ),
    )


def _five(order: Sequence[Candidate], active: Collection[int], benched: Collection[int]) -> list[int]:
    """The rule, for candidates already in the order they are looked to."""
    five = [one.player_id for one in order if one.said and one.player_id in active][:STARTERS]
    benched = {*benched, *(one.player_id for one in order if one.said is False)}
    missing: list[Candidate] = []
    for one in order:
        if not one.usual or len(five) == STARTERS:
            break
        if one.player_id in five:
            continue
        if one.player_id in active and one.player_id not in benched:
            five.append(one.player_id)
        else:
            missing.append(one)
    for gone in missing:
        bench = [
            one
            for one in order
            if one.player_id in active and one.player_id not in benched and one.player_id not in five
        ]
        if len(five) == STARTERS or not bench:
            break
        five.append(_stand_in(bench, gone).player_id)
    # Whoever has started most, and last of all one who was to come off the bench.
    for may_be_benched in (False, True):
        for one in order:
            if len(five) == STARTERS:
                return five
            free = one.player_id in active and one.player_id not in five
            if free and (may_be_benched or one.player_id not in benched):
                five.append(one.player_id)
    return five


def starting_five(
    candidates: Sequence[Candidate], active: Collection[int], benched: Collection[int] = frozenset()
) -> tuple[int, ...]:
    """The players a team starts when ``active`` are the ones who can play, in the order they are
    chosen. ``benched`` are the returning starters who come off the bench tonight. There are fewer
    than five only where fewer than five can play."""
    return tuple(_five(_most_started(candidates), active, benched))


def _unsure(chance: float) -> bool:
    return UNSURE <= chance <= 1 - UNSURE


def start_chances(candidates: Sequence[Candidate]) -> dict[int, float]:
    """Each candidate's chance of starting if he plays, by player."""
    order = _most_started(candidates)
    # A question is whether a player plays, or whether a returning starter starts. The ones about the
    # players who play most are left open.
    plays, returns = "plays", "returns"
    asked = [(one, plays, one.available) for one in candidates if _unsure(one.available)]
    asked += [
        (one, returns, one.returns)
        for one in candidates
        if one.usual and one.said is None and _unsure(one.returns)
    ]
    asked.sort(key=lambda question: (-question[0].minutes, question[0].player_id, question[1]))
    left_open = asked[:MOST_OPEN]
    settled_in = {one.player_id for one in candidates if one.available >= 0.5} - {
        one.player_id for one, kind, _ in left_open if kind == plays
    }
    settled_benched = {one.player_id for one in candidates if one.usual and one.returns < 0.5} - {
        one.player_id for one, kind, _ in left_open if kind == returns
    }

    started: defaultdict[int, float] = defaultdict(float)
    played: defaultdict[int, float] = defaultdict(float)
    likeliest: tuple[float, set[int], set[int]] = (-1.0, set(), set())
    for answers in product((True, False), repeat=len(left_open)):
        weight, active, benched = 1.0, set(settled_in), set(settled_benched)
        for (one, kind, chance), yes in zip(left_open, answers, strict=True):
            weight *= chance if yes else 1.0 - chance
            if kind == plays and yes:
                active.add(one.player_id)
            if kind == returns and not yes:
                benched.add(one.player_id)
        five = _five(order, active, benched)
        for player_id in active:
            played[player_id] += weight
        for player_id in five:
            started[player_id] += weight
        if weight > likeliest[0]:
            likeliest = (weight, active, benched)

    found = {}
    for one in candidates:
        player_id = one.player_id
        if played[player_id] > 0:
            found[player_id] = started[player_id] / played[player_id]
            continue
        # He plays in none of them, so he is put into the likeliest: with the chance that he starts on
        # his return, and without it.
        _, active, benched = likeliest
        starts = float(player_id in _five(order, active | {player_id}, benched - {player_id}))
        off_bench = float(player_id in _five(order, active | {player_id}, benched | {player_id}))
        share = one.returns if one.usual else 1.0
        found[player_id] = share * starts + (1.0 - share) * off_bench
    return {player_id: round(chance, DECIMALS) for player_id, chance in found.items()}


def _candidates(context: Context) -> dict[int, list[Candidate]]:
    """Each team's candidates, read from a game's context. A player is a candidate if the context has
    a share of starts for him, with or without a number, which is every player on the two rosters."""
    recent, back, position = (
        {(value.name, value.player_id): value.number for value in context.of(feature)}
        for feature in ("B1", "A3", "P3")
    )
    playing, said = chances_of_playing(context), said_to_start(context)
    stood_in: defaultdict[int, dict[int, float]] = defaultdict(dict)
    rostered: dict[int, tuple[int, float | None]] = {}
    for value in context.of("B2"):
        if value.player_id is None or value.team_id is None:
            continue
        gone = starter_of(value.name)
        if gone is not None and value.number is not None:
            stood_in[value.player_id][gone] = value.number
        elif value.name == "started_share":
            rostered[value.player_id] = (value.team_id, value.number)
    found: defaultdict[int, list[Candidate]] = defaultdict(list)
    for player_id, (team_id, share) in sorted(rostered.items()):
        available, returns = playing.get(player_id), back.get(("start_share", player_id))
        scores = (
            tuple(position.get((name, player_id)) or 0.0 for name in POSITIONS)
            if position.get((POSITIONS[0], player_id)) is not None
            else NO_POSITION.scores
        )
        found[team_id].append(
            Candidate(
                player_id,
                share or 0.0,
                recent.get(("minutes", player_id)) or 0.0,
                1.0 if available is None else available,
                1.0 if returns is None else returns,
                scores,
                stood_in.get(player_id, {}),
                said.get(player_id),
            )
        )
    return dict(found)


def _filled(candidates: Sequence[Candidate], five: frozenset[int], out: frozenset[int]) -> frozenset[int]:
    """A confirmed five with the user's word since put on it. One he has starting comes in, if he is
    expected to play, and where nobody has gone the starter who has started least makes room for him.
    The place of each one ruled out (``out``), or said to come off the bench, goes to a teammate who
    is expected to play, and stays open where nobody is left to take it."""
    order = _most_started(candidates)
    by_player = {one.player_id: one for one in order}
    gone = out | {one.player_id for one in order if one.said is False and one.player_id in five}
    bench = [
        one for one in order if one.available >= 0.5 and one.player_id not in gone and one.said is not False
    ]
    sure = [one.player_id for one in bench if one.said][:STARTERS]
    # The five as confirmed, the ones who have started most first, after those the user has starting.
    kept = sorted(five - gone - set(sure), key=lambda one: _place(order, one))
    chosen = {*sure, *kept[: STARTERS - len(sure)]}
    for player_id in sorted(gone, key=lambda one: (one not in by_player, one)):
        free = [one for one in bench if one.player_id not in chosen]
        if not free or len(chosen) >= STARTERS:
            break
        chosen.add(_stand_in(free, by_player.get(player_id, Candidate(player_id))).player_id)
    return frozenset(chosen)


def _place(order: Sequence[Candidate], player_id: int) -> tuple[int, int]:
    """Where a player is among the candidates, and after them all where he isn't one."""
    return next((at for at, one in enumerate(order) if one.player_id == player_id), len(order)), player_id


def settled_fives(context: Context) -> dict[int, frozenset[int]]:
    """The five each team that has confirmed one (A5) starts tonight, by team: the five it
    confirmed, and where the user has since ruled one of them out or said who starts (A6), the five
    that makes. They are worked out once for a context, and each caller is handed a dictionary of its
    own."""
    return dict(context.once("settled fives", lambda: _worked_fives(context)))


def _worked_fives(context: Context) -> dict[int, frozenset[int]]:
    posted = confirmed_fives(context)
    out, said = ruled_out_starters(context), said_to_start(context)
    if not posted or not (out or said):
        return posted
    by_team = _candidates(context)
    found = {}
    for team_id, five in posted.items():
        candidates = by_team.get(team_id, [])
        moved = team_id in out or any(one.said is not None for one in candidates)
        found[team_id] = _filled(candidates, five, out.get(team_id, frozenset())) if moved else five
    return found


def projected_starters(context: Context) -> list[PlayerStart]:
    """Each rostered player's chance of starting, and the five each team is projected to start, in
    the order of team and player. The five are the players most likely to start, each one's chance of
    playing counted in, and a tie goes to whoever has started most.

    A team that has confirmed its five (A5) starts that five: each of them is sure to start, and
    nobody else on the team does. One of them the roster doesn't have yet is given all the same.
    One the user has ruled out since (A6) doesn't start, and the teammate who takes his place does, and
    so with one the user has said since comes off the bench.
    """
    found: list[PlayerStart] = []
    posted = settled_fives(context)
    by_team = _candidates(context)
    playing = chances_of_playing(context)
    for team_id in sorted(posted.keys() | by_team.keys()):
        candidates = by_team.get(team_id, [])
        if team_id in posted:
            settled = posted[team_id]
            known = {one.player_id for one in candidates}
            found.extend(
                PlayerStart(
                    team_id,
                    player_id,
                    float(player_id in settled),
                    playing.get(player_id, 1.0),
                    player_id in settled,
                )
                for player_id in sorted(known | settled)
            )
            continue
        chances = start_chances(candidates)
        rank = {one.player_id: place for place, one in enumerate(_most_started(candidates))}
        likely = sorted(
            candidates, key=lambda one: (-chances[one.player_id] * one.available, rank[one.player_id])
        )
        five = {one.player_id for one in likely[:STARTERS] if chances[one.player_id] * one.available > 0}
        found.extend(
            PlayerStart(team_id, one.player_id, chances[one.player_id], one.available, one.player_id in five)
            for one in candidates
        )
    return found
