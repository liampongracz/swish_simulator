"""Stage 1: the baseline's scores and lines, drawn into the form every stage hands over.

The design is in the Simulator tab, in the table of the three stages. What was chosen here is in
docs/decisions/2026-12-11-the-simulators-shell.md.

Stage 1 plays no game. It draws each simulated game's two scores around the baseline's, and each
player's line by himself, so that moneylines, spreads, totals and props on single statistics are
priced by the same code from the first stage on. The lines don't add up to the team's drawn score.

**How a simulated game is drawn:**

1. **The scores.** The margin is drawn around the baseline's (``swish.models.team_scores``) like a
   bell curve as wide as the league's margins fall from the team ratings (I1's ``margin_spread``),
   and the total around the baseline's, as wide as the context's spread for a total or, where it
   has none, the starting value in ``config/simulator.toml``. The two are drawn apart, which is
   what links the two scores: the wider the total is than the margin, the more the two teams' points
   rise and fall together. Each score is then a whole number, and a tie is settled for the side the
   margin leaned to.
2. **Who is active.** Each player is in uniform with his chance of playing
   (``swish.models.chances_of_playing``), and one in uniform enters the game with the rest of his
   chance of entering. Each is drawn by himself: his minutes are the baseline's, which already
   count how often each teammate plays, and aren't moved for who was drawn tonight.
3. **His minutes.** One of the hundred numbers of minutes the ranges are worked out over
   (``swish.models.drawn_minutes``), each as likely as the next.
4. **Each statistic.** A count around the number expected at those minutes, with the league's
   spread for the statistic: the same negative binomial or Poisson count the ranges are made of
   (``swish.models.count_chances``), and for points the same makes worth one, two and three. So the
   share of simulated games in which a player has a count is the chance the ranges give it.

A player who isn't in uniform or doesn't enter has an empty line. One the context has no rate for
in a statistic has -1 there in every game he enters: nothing could be drawn for him, and a zero
would say he did nothing.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast

import numpy as np

from swish.common import SimulatorSettings
from swish.features import Context
from swish.features.box_rates import STATS
from swish.models import (
    Made,
    chances_of_playing,
    drawn_minutes,
    player_minutes,
    player_ranges,
    projected_starters,
    team_scores,
)
from swish.simulator import output, seeds
from swish.simulator.errors import SimulatorError
from swish.simulator.output import COUNT, Simulations
from swish.simulator.rotation import AWAY, HOME, Roster, roster_of

# The statistics stage 1 gives: a player's seconds, and the seven the baseline has a rate for.
STAGE_1_STATS = (output.SECONDS, *STATS)
# What a player's line holds for a statistic the context has no rate of his for.
NOTHING_DRAWN = -1


@dataclass(frozen=True)
class Prepared:
    """What stage 1 reads of a context, worked out once before the first game is drawn."""

    game_id: str
    roster: Roster
    # The baseline's margin and total, and how wide each is drawn.
    margin: float
    total: float
    margin_spread: float
    total_spread: float
    # By team and place: his chance of being in uniform, his chance of entering if he is, and
    # whether he is one of the five projected to start.
    playing: np.ndarray
    entering: np.ndarray
    starter: np.ndarray
    # By team and place, the numbers of minutes he may play, each as likely as the next.
    minutes: np.ndarray
    # For each statistic, by team and place, what its count is made of, or None.
    parts: dict[str, list[list[Made | None]]]


def prepare(context: Context, config: SimulatorSettings) -> Prepared:
    """Read a context for stage 1.

    Raises SimulatorError where the context lacks the team anchors or the spread of a margin, or
    gives a team fewer than five players with minutes.
    """
    game = context.game
    scores = team_scores(context)
    margin_spread = context.number("I1", "margin_spread")
    if scores is None or margin_spread is None or margin_spread <= 0:
        raise SimulatorError(
            f"The context of game {game.game_id} lacks the team anchors or how far a margin falls "
            "from them (I1, I2, G4), so stage 1 has no scores to draw around."
        )
    total_spread = context.number("I1", "total_spread") or config.total_spread
    teams = (game.home_team_id, game.away_team_id)
    chance = {(one.team_id, one.player_id): one.chance for one in player_minutes(context)}
    ranges = {team_id: [one for one in player_ranges(context) if one.team_id == team_id] for team_id in teams}
    for team_id in teams:
        if len(ranges[team_id]) < 5:
            raise SimulatorError(
                f"The context of game {game.game_id} gives minutes to {len(ranges[team_id])} players "
                f"of team {team_id}, and a team plays five."
            )
    roster = roster_of(*teams, *([one.player_id for one in ranges[team_id]] for team_id in teams))
    shape = (2, roster.places)
    playing, entering, starter = np.zeros(shape), np.zeros(shape), np.zeros(shape, dtype=bool)
    available = chances_of_playing(context)
    projected = {one.player_id for one in projected_starters(context) if one.projected}
    most = max(len(drawn_minutes(one.minutes, one.misses)) for team_id in teams for one in ranges[team_id])
    minutes = np.zeros((*shape, most))
    parts: dict[str, list[list[Made | None]]] = {
        stat: [[None] * roster.places for _ in teams] for stat in STATS
    }
    for team, team_id in enumerate(teams):
        for place, one in enumerate(ranges[team_id]):
            enters = chance.get((team_id, one.player_id), 0.0)
            # His chance of entering is his chance of playing times his chance of entering a game
            # he is in uniform for. It is never above his chance of playing.
            playing[team, place] = max(min(available.get(one.player_id, 1.0), 1.0), enters)
            entering[team, place] = enters / playing[team, place] if playing[team, place] > 0 else 0.0
            starter[team, place] = one.player_id in projected
            drawn = drawn_minutes(one.minutes, one.misses)
            # A player with one number of minutes has it at every draw.
            minutes[team, place] = np.resize(np.asarray(drawn), most)
            for stat in STATS:
                parts[stat][team][place] = one.parts.get(stat)
    return Prepared(
        game_id=game.game_id,
        roster=roster,
        margin=scores.margin,
        total=scores.total,
        margin_spread=margin_spread,
        total_spread=total_spread,
        playing=playing,
        entering=entering,
        starter=starter,
        minutes=minutes,
        parts=parts,
    )


def drawn_scores(prepared: Prepared, games: int, random: np.random.Generator) -> np.ndarray:
    """Each simulated game's two scores, the home team's first: whole numbers, and never level."""
    margin = random.normal(prepared.margin, prepared.margin_spread, games)
    total = random.normal(prepared.total, prepared.total_spread, games)
    scores = np.rint(np.stack([(total + margin) / 2, (total - margin) / 2], axis=1)).astype(np.int64)
    scores = np.maximum(scores, 0)
    level = scores[:, HOME] == scores[:, AWAY]
    # A margin of exactly nothing has no side to lean to, and goes to the home team.
    scores[level & (margin >= 0), HOME] += 1
    scores[level & (margin < 0), AWAY] += 1
    return scores


def drawn_active(
    prepared: Prepared, games: int, random: np.random.Generator
) -> tuple[np.ndarray, np.ndarray]:
    """By game, team and place: who is in uniform, and who of them enters the game."""
    held = prepared.roster.held
    shape = (games, *held.shape)
    active = (random.random(shape) < prepared.playing) & held
    entered = active & (random.random(shape) < prepared.entering)
    return active, entered


def drawn_counts(
    made: Made, minutes: np.ndarray, random: np.random.Generator
) -> np.ndarray:  # fmt: skip
    """One statistic's count for a player in each simulated game, given the minutes he plays in
    each: the count whose chances ``swish.models.count_chances`` gives for those minutes."""
    # An array of minutes is read as the sequence the model asks for.
    expected = np.maximum(made.expected(cast("Sequence[float]", minutes)), 1e-12)
    shares = np.asarray(made.sizes, dtype=float) / float(np.sum(made.sizes))
    worth = np.arange(1, len(shares) + 1, dtype=float)
    # What a make is worth on average, and what a point comes with on average.
    each = float((shares * worth).sum())
    lump = float((shares * worth**2).sum()) / each
    squared = np.maximum(made.spread * expected + made.growth * expected**2, lump * expected)
    makes = expected / each
    # How much wider than a Poisson number of makes theirs is.
    wider = (squared - lump * expected) / each**2
    plain = wider <= 1e-9 * makes
    size = np.where(plain, 1.0, makes**2 / np.where(plain, 1.0, wider))
    count = np.where(
        plain, random.poisson(makes), random.negative_binomial(size, size / (size + makes))
    ).astype(np.int64)
    if len(shares) == 1:
        return count
    # Each make is worth one of a few numbers: so many of the makes are worth one, so many of
    # the rest two, and so on.
    points = np.zeros_like(count)
    left, remaining = count.copy(), 1.0
    for value, share in zip(worth[:-1], shares[:-1], strict=True):
        of_these = random.binomial(left, min(share / remaining, 1.0) if remaining > 0 else 0.0)
        points += (value * of_these).astype(np.int64)
        left -= of_these
        remaining -= share
    return points + (worth[-1] * left).astype(np.int64)


def draw(prepared: Prepared, games: int, seed: int, block: int) -> Simulations:
    """One block of stage 1's simulated games."""
    roster = prepared.roster
    scores = drawn_scores(prepared, games, seeds.stream(seed, block, seeds.SCORES))
    active, entered = drawn_active(prepared, games, seeds.stream(seed, block, seeds.ROSTER))
    budgets = seeds.stream(seed, block, seeds.BUDGETS)
    which = budgets.integers(0, prepared.minutes.shape[2], (games, 2, roster.places))
    minutes = np.take_along_axis(
        np.broadcast_to(prepared.minutes, (games, *prepared.minutes.shape)), which[..., None], axis=3
    )[..., 0]
    minutes = np.where(entered, minutes, 0.0)
    lines = np.zeros((games, 2, roster.places, len(STAGE_1_STATS)), dtype=COUNT)
    lines[..., 0] = np.rint(minutes * 60)
    random = seeds.stream(seed, block, seeds.LINES)
    for column, stat in enumerate(STATS, start=1):
        for team in (HOME, AWAY):
            for place in range(roster.places):
                made = prepared.parts[stat][team][place]
                if not roster.held[team, place]:
                    continue
                if made is None:
                    lines[:, team, place, column] = np.where(entered[:, team, place], NOTHING_DRAWN, 0)
                    continue
                counts = drawn_counts(made, minutes[:, team, place], random)
                lines[:, team, place, column] = np.where(entered[:, team, place], counts, 0)
    return Simulations(
        game_id=prepared.game_id,
        stage=1,
        roster=roster,
        stats=STAGE_1_STATS,
        lines=lines,
        active=active,
        started=entered & prepared.starter,
        points=scores.astype(COUNT),
        overtimes=np.zeros(games, dtype=np.int8),
    )


def expected_lines(prepared: Prepared, stats: Sequence[str] = STATS) -> dict[str, np.ndarray]:
    """By team and place, the count the baseline expects of each player in a game he enters: his
    rate times his projected minutes. The tests hold the draws to it."""
    found = {}
    for stat in stats:
        expected = np.full(prepared.roster.player_ids.shape, np.nan)
        for team in (HOME, AWAY):
            for place, made in enumerate(prepared.parts[stat][team]):
                if made is not None:
                    expected[team, place] = float(made.expected(prepared.minutes[team, place]).mean())
        found[stat] = expected
    return found
