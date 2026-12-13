"""B11 of the catalog at stage 2: rotation depth, and how far a team tightens it in the postseason.

Step 2.1e of the minutes and rotation model. The design is in the Features tab, row B11, and in the
Minutes and rotation tab, under "Part 5: game events": in playoff and play-in games fewer players
are used and the top of the rotation plays more. What was chosen here is in
docs/decisions/2026-12-13-the-kind-of-game.md.

For each team it gives the share of its minutes that went to its eight players with the most of
them, a game at a time: over this season's regular season games, a game counting by its age in
the team's games, and over this season's play-in and playoff games, which are kept apart. With them
are the tuned numbers ``swish.models.depth`` tightens tonight's minutes by in a postseason game.
"""

from collections import defaultdict
from collections.abc import Iterator

from swish.features import queries
from swish.features.context import Value
from swish.features.define import Asked, feature

# The players a rotation's depth is counted over: the eight with the most minutes in a game.
TOP = 8
# The tuned numbers: what tonight's minutes are raised to in a team's first postseason game, and
# how many of its postseason games halve what is left of it.
TIGHT_POWER, TIGHT_HALF_LIFE = "tight_power", "tight_half_life"
# The postseason's kinds of game. The NBA Cup's final counts with the regular season here.
_POSTSEASON = ("play_in", "playoffs")


def top_share(seconds: list[float]) -> float:
    """The share of a team's seconds in one game that its ``TOP`` players with the most had."""
    ordered = sorted(seconds, reverse=True)
    return sum(ordered[:TOP]) / sum(ordered)


@feature("B11", tuned=(TIGHT_POWER, TIGHT_HALF_LIFE))
def rotation_depth(asked: Asked) -> Iterator[Value]:
    """Rotation depth, for each team: ``top_eight_share`` over this season's regular season games
    before tonight whose results were known, each weighted by its age in the team's games with the
    feature's half-life, and ``postseason_top_eight_share`` over its play-in and playoff games,
    each alike. Each has the games behind it as its sample, and is missing with none. With them are
    ``tight_power`` and ``tight_half_life``, about the game."""
    game = asked.game
    yield asked.value(TIGHT_POWER, asked.tuned(TIGHT_POWER))
    yield asked.value(TIGHT_HALF_LIFE, asked.tuned(TIGHT_HALF_LIFE))
    half_life = asked.settings.half_life_games
    rows = asked.known.rows(
        queries.DEPTH_SECONDS, [game.season, game.game_date, game.home_team_id, game.away_team_id]
    )
    games: dict[tuple[int, str], list[float]] = defaultdict(list)
    kinds: dict[tuple[int, str], str] = {}
    order: dict[int, list[str]] = defaultdict(list)
    for game_id, season_type, team_id, _, seconds in rows:
        key = (int(team_id), str(game_id))
        if key not in games:
            order[int(team_id)].append(str(game_id))
        games[key].append(float(seconds))
        kinds[key] = str(season_type)
    for team_id in (game.home_team_id, game.away_team_id):
        later = [game_id for game_id in order[team_id] if kinds[team_id, game_id] in _POSTSEASON]
        regular = [game_id for game_id in order[team_id] if kinds[team_id, game_id] not in _POSTSEASON]
        # The games come newest first, so a regular season game's age is its place among them.
        weights = [0.5 ** (age / half_life) if half_life else 1.0 for age in range(len(regular))]
        if regular:
            share = sum(
                weight * top_share(games[team_id, game_id])
                for weight, game_id in zip(weights, regular, strict=True)
            ) / sum(weights)
            yield asked.value("top_eight_share", share, team_id=team_id, sample=len(regular))
        else:
            yield asked.value("top_eight_share", team_id=team_id)
        if later:
            share = sum(top_share(games[team_id, game_id]) for game_id in later) / len(later)
            yield asked.value("postseason_top_eight_share", share, team_id=team_id, sample=len(later))
        else:
            yield asked.value("postseason_top_eight_share", team_id=team_id)
