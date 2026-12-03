"""The event parser: one row for each action in the live play-by-play.

The live play-by-play is one file a game, a list of actions: every shot, free throw, rebound, turnover,
foul, substitution and stoppage, each with its period and clock, the real time, the team, the players
involved and the score after it. The reader changes as little as it can. It sorts the actions by the
feed's order number, turns the clock into seconds, gives each action a type from a short list of codes,
and keeps every field it has no column for.

Three things are worked out here because every later step needs them the same way:

- **The running score.** A made shot or free throw is the only thing that moves the score, and the
  score the feed gives after each action must be the one the actions before it add up to.
- **The box score counts.** Each player's and each team's 14 counts, counted from the actions.
- **The shot zone.** One of five, from where the shot was taken. The feed's own label is only a check:
  it is missing in 2021-22 and from 2026-27, and it is coarse where it is there.

Nothing here opens a file or the database.
"""

import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from swish.parsers.errors import ParserError

PARSER = "events"

SOURCE = "nba_live"
PLAY_BY_PLAY = "playbyplay"
FILES = ((SOURCE, PLAY_BY_PLAY),)

# The action types, as in ref.codes. An action the feed names otherwise is stored under the feed's word.
SHOT = "shot"
FREE_THROW = "free_throw"
HEAVE = "heave"
REBOUND = "rebound"
TURNOVER = "turnover"
FOUL = "foul"
STEAL = "steal"
BLOCK = "block"
SUBSTITUTION = "substitution"
TIMEOUT = "timeout"
JUMP_BALL = "jump_ball"
VIOLATION = "violation"
PERIOD = "period"
GAME = "game"
EJECTION = "ejection"
STOPPAGE = "stoppage"
INSTANT_REPLAY = "instant_replay"
MEMO = "memo"

_SHOT_VALUES = {"2pt": 2, "3pt": 3}
# The feed's word for each type whose code is written differently.
_TYPES = {
    "2pt": SHOT,
    "3pt": SHOT,
    "freethrow": FREE_THROW,
    "jumpball": JUMP_BALL,
    "instantreplay": INSTANT_REPLAY,
}
ACTION_TYPES = (
    SHOT,
    FREE_THROW,
    HEAVE,
    REBOUND,
    TURNOVER,
    FOUL,
    STEAL,
    BLOCK,
    SUBSTITUTION,
    TIMEOUT,
    JUMP_BALL,
    VIOLATION,
    PERIOD,
    GAME,
    EJECTION,
    STOPPAGE,
    INSTANT_REPLAY,
    MEMO,
)

# The foul types, as in ref.codes: the feed's kind of foul and its descriptor, as one code.
_FOULS = {
    ("personal", ""): "personal",
    ("personal", "shooting"): "shooting",
    ("personal", "loose ball"): "loose_ball",
    ("personal", "take"): "take",
    ("personal", "transition take"): "transition_take",
    ("personal", "away-from-play"): "away_from_play",
    ("personal", "clear-path"): "clear_path",
    ("personal", "flagrant-type-1"): "flagrant_1",
    ("personal", "flagrant-type-2"): "flagrant_2",
    ("personal", "double"): "double_personal",
    ("offensive", ""): "offensive",
    ("offensive", "charge"): "charge",
    ("offensive", "off-the-ball"): "offensive_off_the_ball",
    ("technical", ""): "technical",
    ("technical", "technical"): "technical",
    ("technical", "double"): "double_technical",
    ("technical", "defensive-3-second"): "defensive_3_second",
    ("technical", "delay"): "delay_technical",
    ("technical", "flopping"): "flopping",
    ("technical", "rim-hanging"): "rim_hanging",
    ("technical", "bench"): "bench_technical",
    ("technical", "non-unsportsmanlike"): "non_unsportsmanlike_technical",
    ("technical", "excess timeout"): "excess_timeout_technical",
    ("technical", "too-many-players"): "too_many_players_technical",
}
FOUL_TYPES = tuple(dict.fromkeys(_FOULS.values()))
# The fouls the box score counts as personal fouls: every one the feed calls personal or offensive.
PERSONAL_FOULS = frozenset(code for (kind, _), code in _FOULS.items() if kind in ("personal", "offensive"))
OFFENSIVE_FOULS = frozenset(code for (kind, _), code in _FOULS.items() if kind == "offensive")
TECHNICAL_FOULS = frozenset(code for (kind, _), code in _FOULS.items() if kind == "technical")

# The five shot zones, as in ref.codes.
RESTRICTED_AREA = "restricted_area"
PAINT = "paint"
MIDRANGE = "midrange"
CORNER_THREE = "corner_three"
ABOVE_BREAK_THREE = "above_break_three"
SHOT_ZONES = (RESTRICTED_AREA, PAINT, MIDRANGE, CORNER_THREE, ABOVE_BREAK_THREE)
# The feed's label for each zone, where it has one.
ZONE_LABELS = {
    "Restricted Area": RESTRICTED_AREA,
    "In The Paint (Non-RA)": PAINT,
    "Mid-Range": MIDRANGE,
    "Left Corner 3": CORNER_THREE,
    "Right Corner 3": CORNER_THREE,
    "Above the Break 3": ABOVE_BREAK_THREE,
}

# The court, in feet. The basket's center is 5.25 feet in from the baseline.
COURT_LENGTH = 94.0
COURT_WIDTH = 50.0
BASKET_FROM_BASELINE = 5.25
RESTRICTED_AREA_FEET = 4.0
# The paint is 16 feet wide and runs from the baseline to the free throw line, 19 feet out.
PAINT_HALF_WIDTH = 8.0
PAINT_DEPTH = 19.0 - BASKET_FROM_BASELINE
# A three from no farther out than this is a corner three. It is the line the NBA's own zones use.
CORNER_DEPTH = 9.25

QUARTER_SECONDS = 720
OVERTIME_SECONDS = 300
QUARTERS = 4

# The 14 counts of a box score line, in the order the box score tables have them.
COUNTS = (
    "points",
    "fgm",
    "fga",
    "fg3m",
    "fg3a",
    "ftm",
    "fta",
    "oreb",
    "dreb",
    "ast",
    "stl",
    "blk",
    "tov",
    "pf",
)
# The two kinds of rebound, and the tag on a rebound of a ball that was dead.
OFFENSIVE = "offensive"
DEFENSIVE = "defensive"
DEAD_BALL = "deadball"

_CLOCK = re.compile(r"PT(\d+)M(\d+(?:\.\d+)?)S")
_TIME = re.compile(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.(\d+))?Z")
_WORD_START = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NOT_A_WORD = re.compile(r"[^a-z0-9]+")

# Fields that have a column, and fields that only repeat another: names beside IDs, and the like.
_USED = frozenset(
    {
        "actionNumber",
        "orderNumber",
        "period",
        "clock",
        "timeActual",
        "teamId",
        "actionType",
        "subType",
        "qualifiers",
        "personId",
        "assistPersonId",
        "blockPersonId",
        "stealPersonId",
        "foulDrawnPersonId",
        "officialId",
        "xLegacy",
        "yLegacy",
        "area",
        "shotDistance",
        "shotResult",
        "scoreHome",
        "scoreAway",
        "description",
    }
)
_REPEATED = frozenset(
    {
        "periodType",
        "teamTricode",
        "playerName",
        "playerNameI",
        "personIdsFilter",
        "isFieldGoal",
        "assistPlayerNameInitial",
        "blockPlayerName",
        "stealPlayerName",
        "foulDrawnPlayerName",
        "jumpBallRecoveredName",
        "jumpBallWonPlayerName",
        "jumpBallLostPlayerName",
        "shortFormattedClock",
        "jerseyNumber",
    }
)


def code(words: Any) -> str | None:
    """The feed's words as a code: "Jump Shot" becomes jump_shot, and "3-second-violation"
    3_second_violation. None when there are none."""
    text = _WORD_START.sub("_", str(words or "").strip())
    return _NOT_A_WORD.sub("_", text.lower()).strip("_") or None


def clock_seconds(written: Any) -> float | None:
    """The seconds left in the period, from the feed's clock, such as PT00M00.30S."""
    match = _CLOCK.fullmatch(written) if isinstance(written, str) else None
    return int(match.group(1)) * 60 + float(match.group(2)) if match else None


def period_seconds(period: int) -> int:
    """How long a period is: 12 minutes for a quarter and 5 for an overtime."""
    return QUARTER_SECONDS if period <= QUARTERS else OVERTIME_SECONDS


def period_start_seconds(period: int) -> int:
    """The game time at which a period starts, counted from the tip."""
    quarters, overtimes = min(period - 1, QUARTERS), max(period - 1 - QUARTERS, 0)
    return quarters * QUARTER_SECONDS + overtimes * OVERTIME_SECONDS


def _time(written: Any) -> datetime | None:
    """The real time of an action, such as 2025-10-25T23:11:05.0Z."""
    match = _TIME.fullmatch(written) if isinstance(written, str) else None
    if match is None:
        return None
    year, month, day, hour, minute, second = (int(part) for part in match.groups()[:6])
    micro = int((match.group(7) or "0").ljust(6, "0")[:6])
    return datetime(year, month, day, hour, minute, second, micro, tzinfo=UTC)


def _id(value: Any) -> int | None:
    """An NBA ID, or None for the zero the feed writes where there is none."""
    if value is None or isinstance(value, bool):
        return None
    return int(value) or None


@dataclass(frozen=True)
class Event:
    """One action, as a row of core.events."""

    action_number: int
    order_number: int
    period: int
    # Left in the period, and gone since the tip.
    clock_seconds: float
    elapsed_seconds: float
    wall_clock_at: datetime | None
    team_id: int | None
    action_type: str
    sub_type: str | None
    qualifiers: tuple[str, ...]
    # The main player. None for an action credited to the team.
    player_id: int | None
    assist_player_id: int | None
    block_player_id: int | None
    steal_player_id: int | None
    foul_drawn_player_id: int | None
    official_id: int | None
    # Where a shot was taken, in feet from the basket attacked: x across the court, and y out toward
    # midcourt.
    x_ft: float | None
    y_ft: float | None
    # The feed's zone label, and its distance.
    area: str | None
    shot_distance_ft: float | None
    shot_value: int | None
    is_made: bool | None
    # The score after the action, as the feed has it.
    home_score: int
    away_score: int
    description: str | None
    # The feed's fields that have no column, under their names in snake case.
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def points(self) -> int:
        """The points the action scores."""
        if not self.is_made:
            return 0
        return 1 if self.action_type == FREE_THROW else self.shot_value or 0

    @property
    def is_team(self) -> bool:
        """Whether the action is credited to a team and no player."""
        return self.player_id is None

    def has(self, qualifier: str) -> bool:
        return qualifier in self.qualifiers


def shot_zone(event: Event) -> str | None:
    """Which of the five zones a shot was taken from. None for an action that isn't a shot, and for a
    shot with no location, as a heave the feed credits to the team has none."""
    if event.action_type != SHOT or event.x_ft is None or event.y_ft is None:
        return None
    if event.shot_value == 3:
        return CORNER_THREE if event.y_ft <= CORNER_DEPTH else ABOVE_BREAK_THREE
    if math.hypot(event.x_ft, event.y_ft) <= RESTRICTED_AREA_FEET:
        return RESTRICTED_AREA
    if abs(event.x_ft) <= PAINT_HALF_WIDTH and event.y_ft <= PAINT_DEPTH:
        return PAINT
    return MIDRANGE


@dataclass(frozen=True)
class Tally:
    """The box score counts the actions of a game add up to."""

    # Each player's 14 counts, and each team's: the sum of its players'.
    players: dict[int, dict[str, int]]
    teams: dict[int, dict[str, int]]
    # Each player's team, from his actions.
    team_of: dict[int, int]
    # Rebounds and turnovers credited to a team and to no player. Dead-ball rebounds are left out, as
    # the box score leaves them out.
    team_rebounds: dict[int, int]
    team_turnovers: dict[int, int]


@dataclass(frozen=True)
class EventLog:
    """The actions of one game, in order of play."""

    game_id: str
    events: tuple[Event, ...]
    # Action types the parser doesn't know, kept as they arrived.
    unknown: tuple[str, ...] = ()
    # Kinds of foul the parser doesn't know, kept as they arrived.
    unknown_fouls: tuple[str, ...] = ()

    @property
    def periods(self) -> int:
        return max((event.period for event in self.events), default=0)

    @property
    def team_ids(self) -> tuple[int, ...]:
        return tuple(sorted({event.team_id for event in self.events if event.team_id is not None}))

    @property
    def final_score(self) -> tuple[int, int]:
        """The last score the feed gives, home team first."""
        last = self.events[-1]
        return last.home_score, last.away_score

    def score_problems(self, home_team_id: int, away_team_id: int) -> list[str]:
        """Where the feed's running score isn't what the actions add up to. Empty when it follows."""
        found: list[str] = []
        scored = {home_team_id: 0, away_team_id: 0}
        for event in self.events:
            if event.points:
                if event.team_id not in scored:
                    found.append(
                        f"action {event.action_number} scores for team {event.team_id}, which isn't in "
                        "the game"
                    )
                    continue
                scored[event.team_id] += event.points
            counted = (scored[home_team_id], scored[away_team_id])
            if (event.home_score, event.away_score) != counted:
                found.append(
                    f"after action {event.action_number} the feed has {event.home_score} to "
                    f"{event.away_score}, home team first, and the actions add up to {counted[0]} to "
                    f"{counted[1]}"
                )
                # Go on from the feed's score, so that one break is reported once.
                scored[home_team_id], scored[away_team_id] = event.home_score, event.away_score
        return found

    def tally(self) -> Tally:
        """Count each player's and each team's box score line from the actions."""
        players: dict[int, dict[str, int]] = {}
        teams: dict[int, dict[str, int]] = {}
        team_of: dict[int, int] = {}
        team_rebounds: dict[int, int] = {}
        team_turnovers: dict[int, int] = {}

        def credit(player_id: int | None, team_id: int | None, **counts: int) -> None:
            if player_id is None or team_id is None:
                return
            team_of.setdefault(player_id, team_id)
            for line in (
                players.setdefault(player_id, dict.fromkeys(COUNTS, 0)),
                teams.setdefault(team_id, dict.fromkeys(COUNTS, 0)),
            ):
                for name, count in counts.items():
                    line[name] += count

        # A steal and a block are counted from the names on the turnover and on the shot, for the team
        # that didn't lose the ball or take the shot. The feed's own steal and block rows repeat them.
        ids = self.team_ids
        other: dict[int | None, int] = {ids[0]: ids[1], ids[1]: ids[0]} if len(ids) == 2 else {}
        for event in self.events:
            team, player, made = event.team_id, event.player_id, bool(event.is_made)
            if event.action_type == SHOT:
                three = event.shot_value == 3
                credit(player, team, fga=1, fgm=made, fg3a=three, fg3m=three and made, points=event.points)
                if made:
                    credit(event.assist_player_id, team, ast=1)
                else:
                    credit(event.block_player_id, other.get(team), blk=1)
            elif event.action_type == HEAVE:
                # A heave is no one's shot, and blocking one is still a block.
                credit(event.block_player_id, other.get(team), blk=1)
            elif event.action_type == FREE_THROW:
                credit(player, team, fta=1, ftm=made, points=event.points)
            elif event.action_type == REBOUND:
                name = "oreb" if event.sub_type == OFFENSIVE else "dreb"
                if player is not None:
                    credit(player, team, **{name: 1})
                elif team is not None and not event.has(DEAD_BALL):
                    team_rebounds[team] = team_rebounds.get(team, 0) + 1
            elif event.action_type == TURNOVER:
                if player is not None:
                    credit(player, team, tov=1)
                elif team is not None:
                    team_turnovers[team] = team_turnovers.get(team, 0) + 1
                credit(event.steal_player_id, other.get(team), stl=1)
            elif event.action_type == FOUL and event.sub_type in PERSONAL_FOULS:
                credit(player, team, pf=1)
        return Tally(players, teams, team_of, team_rebounds, team_turnovers)

    def zone_disagreements(self) -> int:
        """How many shots the feed labels with another zone than their location gives."""
        return sum(
            event.area in ZONE_LABELS and ZONE_LABELS[event.area] != shot_zone(event)
            for event in self.events
            if event.action_type == SHOT
        )


def _location(action: dict[str, Any]) -> tuple[float | None, float | None]:
    """Where a shot was taken, in feet from the basket it was taken at."""
    x, y = action.get("xLegacy"), action.get("yLegacy")
    if isinstance(x, int | float) and isinstance(y, int | float):
        # Tenths of a foot from the basket.
        return x / 10, y / 10
    # Without them, from the spot as a share of the court: x along its length and y across it.
    along, across = action.get("x"), action.get("y")
    if not isinstance(along, int | float) or not isinstance(across, int | float):
        return None, None
    along_ft, across_ft = along / 100 * COURT_LENGTH, (across - 50) / 100 * COURT_WIDTH
    if action.get("side") == "left" or (action.get("side") != "right" and along < 50):
        return round(-across_ft, 1), round(along_ft - BASKET_FROM_BASELINE, 1)
    return round(across_ft, 1), round(COURT_LENGTH - BASKET_FROM_BASELINE - along_ft, 1)


def _extra(action: dict[str, Any], kept: Iterable[str] = ()) -> dict[str, Any]:
    """Every field with no column that says something, under its name in snake case."""
    found = {}
    for name, value in action.items():
        if (name in _USED and name not in kept) or name in _REPEATED:
            continue
        if value is None or value == "" or value == [] or value is False:
            continue
        if name == "possession" and not value:
            # The feed writes a zero where no team has the ball.
            continue
        if isinstance(value, float):
            value = round(value, 2)
        found[code(name) or name] = value
    return found


def _event(action: dict[str, Any], unknown: set[str], unknown_fouls: set[str]) -> Event:
    feed_type, feed_sub = str(action["actionType"]), str(action.get("subType") or "")
    action_type = _TYPES.get(feed_type, feed_type)
    if action_type not in ACTION_TYPES:
        unknown.add(feed_type)
    kept: tuple[str, ...] = ()
    if action_type == FOUL:
        kind = (feed_sub, str(action.get("descriptor") or ""))
        sub_type = _FOULS.get(kind)
        # The feed's own words for a foul stay beside the one code they become.
        kept = ("subType",)
        if sub_type is None:
            sub_type = code(" ".join(kind))
            unknown_fouls.add(" ".join(kind).strip())
    else:
        sub_type = code(feed_sub)

    period = int(action["period"])
    left = clock_seconds(action.get("clock"))
    if left is None:
        raise ValueError(f"action {action['actionNumber']} has the clock {action.get('clock')!r}")
    is_shot = action_type == SHOT
    x_ft, y_ft = _location(action) if is_shot else (None, None)
    distance = action.get("shotDistance") if action_type in (SHOT, HEAVE) else None
    result = str(action.get("shotResult") or "")
    team_id = _id(action.get("teamId"))
    player_id = _id(action.get("personId"))
    extra = _extra(action, kept)
    if action_type == HEAVE:
        # The zone the feed puts on a heave is wrong, and nothing is read from it.
        extra.pop("area_detail", None)
    return Event(
        action_number=int(action["actionNumber"]),
        order_number=int(action["orderNumber"]),
        period=period,
        clock_seconds=left,
        elapsed_seconds=period_start_seconds(period) + period_seconds(period) - left,
        wall_clock_at=_time(action.get("timeActual")),
        team_id=team_id,
        action_type=action_type,
        sub_type=sub_type,
        qualifiers=tuple(str(tag) for tag in action.get("qualifiers") or ()),
        # Some actions credited to a team carry the team's ID where a player's would be.
        player_id=None if player_id == team_id else player_id,
        assist_player_id=_id(action.get("assistPersonId")),
        block_player_id=_id(action.get("blockPersonId")),
        steal_player_id=_id(action.get("stealPersonId")),
        foul_drawn_player_id=_id(action.get("foulDrawnPersonId")),
        official_id=_id(action.get("officialId")),
        x_ft=x_ft,
        y_ft=y_ft,
        # The label the feed puts on a heave is wrong, and nothing is read from it.
        area=None if action_type == HEAVE else (action.get("area") or None),
        shot_distance_ft=float(distance) if isinstance(distance, int | float) else None,
        shot_value=_SHOT_VALUES.get(feed_type, 3 if action_type == HEAVE else None),
        is_made=(result == "Made") if action_type in (SHOT, FREE_THROW) else None,
        home_score=int(action["scoreHome"]),
        away_score=int(action["scoreAway"]),
        description=str(action["description"]) if action.get("description") else None,
        extra=extra,
    )


def read_events(content: bytes) -> EventLog:
    """Every action of a game, in the feed's order of play."""
    what = "play-by-play"
    try:
        game = json.loads(content)["game"]
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ParserError(f"The {what} is not valid JSON.") from None
    except (KeyError, TypeError):
        raise ParserError(f'The {what} has no "game" part.') from None
    if not isinstance(game, dict) or not game.get("gameId"):
        raise ParserError(f"The {what} doesn't say which game it is for.")
    actions = game.get("actions")
    if not isinstance(actions, list) or not actions:
        raise ParserError(f"The {what} lists no actions.")
    unknown: set[str] = set()
    unknown_fouls: set[str] = set()
    try:
        events = sorted(
            (_event(action, unknown, unknown_fouls) for action in actions),
            key=lambda event: (event.order_number, event.action_number),
        )
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ParserError(
            f"The {what} isn't laid out as expected: {type(error).__name__}: {error}."
        ) from None
    numbers = [event.action_number for event in events]
    if len(set(numbers)) != len(numbers):
        twice = sorted({number for number in numbers if numbers.count(number) > 1})
        raise ParserError(f"The {what} has action {twice[0]} more than once.")
    return EventLog(str(game["gameId"]), tuple(events), tuple(sorted(unknown)), tuple(sorted(unknown_fouls)))
