"""The baseline: stage 1's model, which every later stage must beat.

So far it projects a game's two scores from the team anchors: each team's offense and defense (I1),
moved for who is expected to play (I3, I4), its pace (I2) and home court (G4), and each player's
minutes from his full-strength minutes (B3), the shifts for teammates who may sit (B4), his role
(B2), his chance of playing (A2), his team's minutes by position (B5, P3) and the user's own word
on his minutes (B12). It plays no game. The
design is in the Models tab, under "The three stages" and "Part 3: how long". What was chosen here
is in docs/decisions/2026-12-05-the-team-anchors.md, docs/decisions/2026-12-06-minutes.md,
docs/decisions/2026-12-08-the-roster-adjustment.md and
docs/decisions/2026-12-08-the-margin-and-the-minutes.md.

**How a game's scores are projected:**

1. The game's pace is the home team's pace plus the visitor's, less the league's: each team moves
   the game from the league's average by its own effect.
2. Its possessions are that pace over the game's expected length, overtime included, since margins
   and totals are settled with overtime.
3. Each team's offense and defense are moved by its roster shift (``swish.models.roster``): the
   impact of the lineup expected tonight, from the minutes below, less that of the lineups its
   rating was earned with.
4. A team's points per 100 possessions are its offense plus the opponent's defense, less the
   league's average, and the home team gets half the home edge while the visitor loses half.
5. Each team's points are its possessions times that rate.

**How a team's minutes are projected:**

1. A player starts from his full-strength minutes: what he plays when the team's regulars are all
   available.
2. For each regular teammate who may sit, the shift in his minutes when that teammate is out is
   added, by the chance that the teammate sits.
3. His ceiling is the higher of his own high end and the high end of his role, a starter's or a
   reserve's, and never below his full-strength minutes or above the length of the game. No shift
   takes him past it. A starter is one who started the last game he entered, or one of the projected
   five (``swish.models.starters``) where the registry says to use them.
4. His chance of entering is his chance of playing times the league's chance that a player of his
   rank among the teammates who can play tonight enters (``swish.models.entry``). Where the registry
   has that switched off it is the share of the games he was available for that he entered.
5. Every player's minutes are multiplied by one number, each held to his ceiling, so that the
   minutes expected of the team, each player's counted by his chance of entering, come to five
   players for the game's expected length.
6. Where the context has the team's usual minutes by position (B5), the minutes expected at guard,
   at wing and at big are held to their usual range. A position outside it has its players' minutes
   moved toward the range, each by his score at that position (P3), and the team's are scaled again.
7. A player's minutes are for a game he plays in. So that number is worked out for him with his own
   chance of entering set to 1: a star who is questionable isn't given more minutes for the chance
   that he sits.

8. The chance that the game ends far apart moves two of these. A player's start is multiplied by
   the share of his minutes that players like him have played in games that ended in each band of
   margin (B10), and a deep reserve's chance of entering by how much likelier he is to enter in
   each (B1), both weighed by the chance of each band tonight (``margin_bands``). That chance is
   from the game's expected margin with the minutes as they stand before this step, so the two
   don't chase each other.

9. A minutes override (B12) is the user's word and comes last. A cap lowers the player's ceiling. A
   target fixes his minutes, and his teammates' are scaled around them.

With ``full_strength`` off, steps 1 and 2 are replaced by his recent minutes (B1) as they are, which
is step 1.3a's baseline and what step 1.3b is scored against.

Box score lines come with step 1.5, and the draws around these averages with the simulator's
stage 1.
"""

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial

from swish.features import Context
from swish.features.minutes import PROJECTED_ROLE, EntryChances, margin_names, margin_share, teammate_of
from swish.features.player_profile import NO_POSITION, POSITIONS
from swish.models.conditions import condition_shifts
from swish.models.entry import entry_chances
from swish.models.margin import margin_chances
from swish.models.playing import chances_of_playing, said_to_start
from swish.models.roster import roster_shifts, roster_weight
from swish.models.starters import projected_starters, settled_fives

REGULATION_MINUTES = 48
PLAYERS_ON_THE_FLOOR = 5
# A player who enters a game is given at least this many minutes before the team's are scaled.
LEAST_MINUTES = 1.0
# How many times a team's minutes are moved toward its usual range by position and scaled again.
POOL_ROUNDS = 8

Scores = tuple[float, ...]
# A team's usual range by position: the lowest and the highest share of its minutes at each.
Pool = tuple[Scores, Scores]
DECIMALS = 6


@dataclass(frozen=True)
class TeamScores:
    """The points each team is expected to score, overtime included, and the possessions each is
    expected to have."""

    home: float
    away: float
    possessions: float

    @property
    def margin(self) -> float:
        """The home team's points less the visitor's."""
        return self.home - self.away

    @property
    def total(self) -> float:
        """Both teams' points."""
        return self.home + self.away


def expected_minutes(context: Context, *, margin: bool = True) -> dict[int, dict[int, float]]:
    """The minutes expected of each player tonight, by team and player: his minutes if he plays
    times his chance of entering the game. With ``margin`` off they are as they stand before the
    chance of a blowout moves them."""
    found: defaultdict[int, dict[int, float]] = defaultdict(dict)
    for player in player_minutes(context, margin=margin):
        found[player.team_id][player.player_id] = player.chance * player.minutes
    return dict(found)


def team_scores(context: Context) -> TeamScores | None:
    """The scores the team anchors in a game's context give, each team's rating moved for who is
    expected to play where the context has the roster adjustment. None if the context lacks one of
    the anchors, as it does before the database has any finished game."""
    return _scores(context, margin=True)


def margin_bands(context: Context) -> tuple[float, ...] | None:
    """The chance that tonight's game ends in each band of margin, closest first
    (``swish.models.margin``). The expected margin is the baseline's with the minutes as they stand
    before the margin moves them, since those minutes are what this is for. None where the context
    lacks the anchors or how far a margin falls from them (I1)."""
    spread = context.number("I1", "margin_spread")
    scores = _scores(context, margin=False) if spread is not None and spread > 0 else None
    if scores is None or spread is None:
        return None
    return margin_chances(scores.margin, spread)


def _scores(context: Context, *, margin: bool) -> TeamScores | None:
    """``team_scores``, with the minutes behind the roster adjustment moved for the margin or not.
    Each is worked out once for a context."""
    return context.once(("team scores", margin), lambda: _worked_scores(context, margin=margin))


def _worked_scores(context: Context, *, margin: bool) -> TeamScores | None:
    game = context.game
    league = context.number("I1", "league_per_100")
    league_pace = context.number("I2", "league_pace_per_48")
    minutes = context.number("I2", "game_minutes")
    edge = context.number("G4", "home_per_100")
    home, away = (
        (
            context.number("I1", "offense_per_100", team_id=team),
            context.number("I1", "defense_per_100", team_id=team),
            context.number("I2", "pace_per_48", team_id=team),
        )
        for team in (game.home_team_id, game.away_team_id)
    )
    asked = (league, league_pace, minutes, edge, *home, *away)
    numbers = [number for number in asked if number is not None]
    if len(numbers) < len(asked):
        return None
    league, league_pace, minutes, edge, *sides = numbers
    home_offense, home_defense, home_pace, away_offense, away_defense, away_pace = sides
    shifts = (
        roster_shifts(context, expected_minutes(context, margin=margin)) if roster_weight(context) else {}
    )
    if game.home_team_id in shifts:
        home_offense += shifts[game.home_team_id].offense
        home_defense += shifts[game.home_team_id].defense
    if game.away_team_id in shifts:
        away_offense += shifts[game.away_team_id].offense
        away_defense += shifts[game.away_team_id].defense
    # What each team comes into the game with: its rest, its travel and the altitude (step 1.6).
    came = condition_shifts(context)
    if game.home_team_id in came:
        home_offense += came[game.home_team_id].offense
        home_defense += came[game.home_team_id].defense
    if game.away_team_id in came:
        away_offense += came[game.away_team_id].offense
        away_defense += came[game.away_team_id].defense
    possessions = (home_pace + away_pace - league_pace) * minutes / REGULATION_MINUTES
    home_rate = home_offense + away_defense - league + edge / 2
    away_rate = away_offense + home_defense - league - edge / 2
    return TeamScores(possessions * home_rate / 100, possessions * away_rate / 100, possessions)


@dataclass(frozen=True)
class PlayerMinutes:
    """The minutes one player is expected to play if he plays, with what they were made of: the
    minutes he started from before the team's were scaled, his ceiling, and his chance of entering
    the game.

    The rest is how his start came about, for the account of a projection that a run keeps
    (``swish.simulator.adjustments``): his full-strength minutes, the minutes he gains for each
    teammate who may sit, the share of the two he is expected to play tonight, and his start before
    the user's own word on his minutes. A player only the user's target puts in the game has none."""

    team_id: int
    player_id: int
    minutes: float
    start: float
    ceiling: float
    chance: float
    level: float
    gains: tuple[tuple[int, float], ...]
    share: float
    own_start: float


def scale_to(
    recent: Sequence[float], ceilings: Sequence[float], chances: Sequence[float], total: float
) -> float | None:
    """The number to multiply every player's recent minutes by, each then held to his ceiling, for
    the minutes expected of the team to come to ``total``. A player's minutes count by his chance of
    entering. None where every player at his ceiling still falls short of it. Where there is
    nothing left to share, a total of none or less, it is 0: nobody is given minutes.
    """
    if total <= 0:
        return 0.0
    order = sorted(range(len(recent)), key=lambda place: ceilings[place] / recent[place])
    held = 0.0
    free = math.fsum(chance * minutes for chance, minutes in zip(chances, recent, strict=True))
    for place in order:
        # Up to this number nobody from here on is at his ceiling, and the expected minutes rise in
        # a straight line.
        edge = ceilings[place] / recent[place]
        if held + free * edge >= total:
            # With a total above none, the players held so far fall short of it, so some of the
            # rest are expected to play and ``free`` is above none. Rounding alone can leave it
            # at none, with the total already met at this player's edge.
            return (total - held) / free if free > 0 else edge
        held += chances[place] * ceilings[place]
        free -= chances[place] * recent[place]
    return None


def _reconciled(
    starts: Sequence[float],
    ceilings: Sequence[float],
    chances: Sequence[float],
    total: float,
    scores: Sequence[Scores],
    pool: Pool | None,
    fixed: Sequence[bool] | None = None,
) -> list[float]:
    """Each player's minutes: the starts scaled by one number to the team's total, each held to his
    ceiling, and with a pool the minutes expected at each position held to the team's usual range.

    A player marked in ``fixed`` keeps his start, whatever the others need: the minutes expected of
    him are taken off the total, and the others are scaled to what is left.

    A position's expected minutes are each player's by his chance of entering and his score at it.
    Where they fall outside the range, each player's minutes are multiplied by the mean, over his
    scores, of what would bring each position to the nearest edge, and the team's are scaled again.
    A few rounds bring them as close as the ceilings allow.
    """

    kept = [False] * len(starts) if fixed is None else list(fixed)
    free = [place for place, is_kept in enumerate(kept) if not is_kept]

    def scaled(starts: Sequence[float]) -> list[float]:
        left = total - math.fsum(
            chances[place] * starts[place] for place in range(len(starts)) if kept[place]
        )
        by = scale_to(
            [starts[place] for place in free],
            [ceilings[place] for place in free],
            [chances[place] for place in free],
            left,
        )
        found = list(starts)
        for place in free:
            # Fixed minutes that come to more than the game holds leave the others none.
            found[place] = (
                ceilings[place] if by is None else min(max(by, 0.0) * starts[place], ceilings[place])
            )
        return found

    minutes = scaled(starts)
    if pool is None:
        return minutes
    lows, highs = pool
    for _ in range(POOL_ROUNDS):
        expected = [
            math.fsum(
                chance * mine * score[place]
                for chance, mine, score in zip(chances, minutes, scores, strict=True)
            )
            for place in range(len(POSITIONS))
        ]
        moves = [
            min(max(at, low * total), high * total) / at if at > 0 else 1.0
            for at, low, high in zip(expected, lows, highs, strict=True)
        ]
        if all(abs(move - 1) < 1e-9 for move in moves):
            break
        moved = []
        for mine, score, ceiling, is_kept in zip(minutes, scores, ceilings, kept, strict=True):
            by = math.fsum(part * move for part, move in zip(score, moves, strict=True))
            moved.append(mine if is_kept else min(max(mine * by, 1e-9), ceiling))
        minutes = scaled(moved)
    return minutes


def _starts(context: Context, full_strength: bool) -> dict[int, tuple[int, float, dict[int, float]]]:
    """What each player starts from: his team, his minutes before any shift, and the minutes he is
    expected to gain from each regular teammate who may sit, which is the shift by the chance that
    the teammate does. With ``full_strength`` off it is his recent minutes and no shift."""
    feature = "B3" if full_strength else "B1"
    gains: defaultdict[int, dict[int, float]] = defaultdict(dict)
    if full_strength:
        sits = {player_id: 1.0 - chance for player_id, chance in chances_of_playing(context).items()}
        for value in context.of("B4"):
            regular = teammate_of(value.name)
            if regular is not None and value.number is not None and value.player_id is not None:
                gains[value.player_id][regular] = sits.get(regular, 0.0) * value.number
    found = {}
    for value in context.of(feature):
        if value.name == "minutes" and value.number is not None and (full_strength or value.number > 0):
            assert value.team_id is not None and value.player_id is not None
            found[value.player_id] = (value.team_id, value.number, gains.get(value.player_id, {}))
    return found


def _share(
    listed: dict[tuple[str, int | None], float | None],
    back: dict[tuple[str, int | None], float | None],
    worked: dict[tuple[str, int | None], float | None],
    player_id: int | None,
    margins: Sequence[float] | None,
) -> float:
    """The share of his minutes one player is expected to play tonight: in his first games back from
    an absence his ramp's (A3), otherwise through a listing his listing's (A1), and on a heavy night
    times his workload's (B10). A player coming back is often listed, and his ramp already says what
    a player like him plays, so the two aren't both taken.

    With ``margins``, the chance that the game ends in each band of margin, it is also times the
    share he plays in each (B10), weighed by them."""
    ramp, listing = back.get(("minutes_share", player_id)), listed.get(("minutes_share", player_id))
    own = ramp if ramp is not None else listing
    load = worked.get(("minutes_share", player_id))
    apart = 1.0
    if margins is not None:
        apart = math.fsum(
            chance * (1.0 if share is None else share)
            for chance, share in zip(
                margins, (worked.get((margin_share(name), player_id)) for name in margin_names()), strict=True
            )
        )
    return (1.0 if own is None else own) * (1.0 if load is None else load) * apart


def _start(level: float, gains: dict[int, float], share: float, high: float, with_him: int) -> float:
    """The minutes a player starts from in a game the player ``with_him`` plays in: his share of his
    full-strength minutes and of what he gains for the other teammates who may sit, up to ``high``."""
    more = math.fsum(gain for regular, gain in gains.items() if regular != with_him)
    return min(max(share * (level + more), LEAST_MINUTES), high)


def _moved_by_margin(context: Context, worked: dict[tuple[str, int | None], float | None]) -> bool:
    """Whether the context has anything the margin moves: a deep reserve's chance of entering by
    the band of margin (B1's table of who enters), or a player's share of his minutes by it (B10)."""
    shares = {margin_share(name) for name in margin_names()}
    entries = context.table("B1", EntryChances)
    return (entries is not None and bool(entries.likelier)) or any(name in shares for name, _ in worked)


def player_minutes(
    context: Context, *, full_strength: bool = True, margin: bool = True
) -> list[PlayerMinutes]:
    """The minutes of each player on the two rosters who has minutes to start from, in the order of
    team and player. A player with no chance of playing in the context is taken as sure to be
    available, and one with no share of games entered as sure to enter. A player's start is
    multiplied by the share of his minutes the context gives him for a return, a listing or a heavy
    night, before the team's minutes are scaled, so the minutes he loses go to his teammates.

    Where the context has them, the chance that the game ends far apart moves a player's share of
    his minutes and a deep reserve's chance of entering (``margin_bands``). With ``margin`` off it
    moves neither, which is what the expected margin itself is worked out from.

    The user's own word on a player's minutes (B12) comes last. A cap lowers his ceiling. A target
    fixes his minutes, held to his cap if he has one, and his teammates' are scaled around them. A
    player with a target and no minutes to start from is given the target.

    With ``full_strength`` off a player starts from his recent minutes (B1), no shift is added, no
    share is taken, no position is held to its range and no override is applied.

    A game's minutes are worked out once for a context, whichever of the scores, the lines and the
    ranges asks first, and each is handed a list of its own.
    """
    key = ("player minutes", full_strength, margin)
    work = partial(_worked_minutes, context, full_strength=full_strength, margin=margin)
    return list(context.once(key, work))


def _worked_minutes(context: Context, *, full_strength: bool, margin: bool) -> tuple[PlayerMinutes, ...]:
    length = context.number("I2", "game_minutes") or REGULATION_MINUTES
    # Each feature's numbers by name and player, read once: a context holds hundreds of values.
    recent, role, position, listed, back, worked = (
        {(value.name, value.player_id): value.number for value in context.of(feature)}
        for feature in ("B1", "B2", "P3", "A1", "A3", "B10")
    )
    playing = chances_of_playing(context)
    margins = None
    if full_strength and margin and _moved_by_margin(context, worked):
        margins = margin_bands(context)
    shares = {
        player_id: _share(listed, back, worked, player_id, margins)
        for _, player_id in (*listed, *back, *worked)
    }
    usual = {(value.name, value.team_id): value.number for value in context.of("B5")}
    by_team: defaultdict[
        int, list[tuple[int, float, dict[int, float], float, float, float, float | None]]
    ] = defaultdict(list)
    # The ceiling of each player who has minutes to start from, before the user's word on them.
    own_ceilings: dict[int, float] = {}
    manual = {(value.name, value.player_id): value for value in context.of("B12")} if full_strength else {}
    # With full strength, a player's chance of entering is the league's for his rank tonight where the
    # context has it, and his role is the projected five's where the registry says to use them.
    by_rank = entry_chances(context, margins) if full_strength else {}
    five: set[int] | None = None
    if full_strength and role.get((PROJECTED_ROLE, None)):
        five = {player.player_id for player in projected_starters(context) if player.projected}
    # A team that has confirmed its five has settled who starts for it tonight. Where the user has
    # ruled one of them out since, the teammate who takes his place has a starter's ceiling.
    posted = settled_fives(context) if full_strength else {}
    said = said_to_start(context) if full_strength else {}
    starting = _starts(context, full_strength)
    with_minutes = set(starting)
    for (name, player_id), value in manual.items():
        if name == "target" and value.number is not None and player_id not in starting:
            assert value.team_id is not None and player_id is not None
            starting[player_id] = (value.team_id, value.number, {})
    for player_id, (team_id, level, gains) in starting.items():
        share = shares.get(player_id, 1.0) if full_strength else 1.0
        if team_id in posted:
            started: float | bool | None = player_id in posted[team_id]
        else:
            last = role.get(("started_last", player_id)) if five is None else player_id in five
            # The user's word on who starts gives a player a starter's ceiling or a reserve's too.
            started = said.get(player_id, last)
        of_role = role.get(("starter_high_minutes" if started else "reserve_high_minutes", None))
        highs = (recent.get(("high_minutes", player_id)), of_role, level)
        ceiling = min(max(LEAST_MINUTES, *(high for high in highs if high is not None)), length)
        if player_id in with_minutes:
            own_ceilings[player_id] = ceiling
        cap, target = (
            None if (name, player_id) not in manual else manual[name, player_id].number
            for name in ("cap", "target")
        )
        if cap is not None:
            ceiling = min(ceiling, cap)
        # A target is his minutes, under his cap and the game's length. It is his ceiling too.
        held = None if target is None else min(target, length if cap is None else cap, length)
        if held is not None:
            ceiling = held
        available = playing.get(player_id)
        enters = by_rank.get(player_id, recent.get(("entered_share", player_id)))
        chance = (1.0 if available is None else available) * (1.0 if enters is None else enters)
        by_team[team_id].append((player_id, level, gains, ceiling, chance, share, held))
    found = []
    for team_id, unordered in sorted(by_team.items(), key=lambda team: team[0]):
        players = sorted(unordered, key=lambda player: player[0])
        ceilings = [ceiling for *_, ceiling, _, _, _ in players]
        chances = [chance for *_, chance, _, _ in players]
        fixed = [held is not None for *_, held in players]
        # A player with no position scores is counted as the league's minutes are shared.
        scores = [
            tuple(position.get((name, player_id)) or 0.0 for name in POSITIONS)
            if position.get((POSITIONS[0], player_id)) is not None
            else NO_POSITION.scores
            for player_id, *_ in players
        ]
        edges = [[usual.get((f"{name}_{edge}", team_id)) for name in POSITIONS] for edge in ("low", "high")]
        pool: Pool | None = None
        if full_strength and all(edge is not None for edge in (*edges[0], *edges[1])):
            pool = (tuple(edge or 0.0 for edge in edges[0]), tuple(edge or 0.0 for edge in edges[1]))
        for place, (player_id, level, gains, ceiling, chance, share, _) in enumerate(players):
            # His minutes are for a game he plays in. So he is counted as sure to enter it, and
            # nobody gains minutes from his absence.
            starts = [
                held if held is not None else _start(usual_level, more, part, high, player_id)
                for _, usual_level, more, high, _, part, held in players
            ]
            with_him = [*chances[:place], 1.0, *chances[place + 1 :]]
            total = PLAYERS_ON_THE_FLOOR * length
            scaled = _reconciled(starts, ceilings, with_him, total, scores, pool, fixed)[place]
            own = own_ceilings.get(player_id)
            found.append(
                PlayerMinutes(
                    team_id, player_id, round(scaled, DECIMALS), starts[place], ceiling, chance,
                    level=0.0 if own is None else level,
                    gains=tuple(sorted(gains.items())),
                    share=share,
                    own_start=0.0 if own is None else _start(level, gains, share, own, player_id),
                )
            )  # fmt: skip
    return tuple(found)
