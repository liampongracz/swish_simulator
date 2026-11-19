"""The games collector: eight files for each finished game.

The live play-by-play comes from the NBA's live feed. The other seven come from stats.nba.com:
PlayByPlayV3, GameRotation, and the traditional, tracking, hustle, matchup and summary box scores.

A file is done once the archive holds a good copy of it, so a second run over the same dates fetches
nothing, and a run that was stopped picks up where it left off. A response that fails its check is kept
under ``_rejected`` and its file stays undone, which is how a tracking or hustle box score that isn't
out yet gets fetched by a later run.
"""

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Any

from nba_api.stats.endpoints.boxscorehustlev2 import BoxScoreHustleV2
from nba_api.stats.endpoints.boxscorematchupsv3 import BoxScoreMatchupsV3
from nba_api.stats.endpoints.boxscoreplayertrackv3 import BoxScorePlayerTrackV3
from nba_api.stats.endpoints.boxscoresummaryv3 import BoxScoreSummaryV3
from nba_api.stats.endpoints.boxscoretraditionalv3 import BoxScoreTraditionalV3
from nba_api.stats.endpoints.gamerotation import GameRotation
from nba_api.stats.endpoints.playbyplayv3 import PlayByPlayV3

from swish.archive import Pull, game_label, saved_copy
from swish.collectors.errors import CollectorError
from swish.collectors.fetcher import Check, Job, Request
from swish.collectors.plans import PlannedPull
from swish.collectors.sources import nba, schedule
from swish.collectors.sources.schedule import Game
from swish.common import Paths

# The name a plan file gives this collector.
COLLECTOR = "games"

_NOT_JSON = "it is not valid JSON"


def _game_of(content: bytes, key: str, game_id: str) -> tuple[Any, str | None]:
    """The part of a response that holds the game, or the reason the response is turned down."""
    try:
        whole = json.loads(content)
    except json.JSONDecodeError:
        return None, _NOT_JSON
    game = whole.get(key) if isinstance(whole, dict) else None
    if not isinstance(game, dict):
        return None, f'it has no "{key}" part'
    if str(game.get("gameId")) != game_id:
        return None, f"it is for game {game.get('gameId')}, not {game_id}"
    return game, None


def _last_action(game: Any) -> Any:
    actions = game.get("actions")
    return actions[-1] if isinstance(actions, list) and actions and isinstance(actions[-1], dict) else None


def live_play_by_play_check(game_id: str) -> Check:
    """Valid JSON for the right game, whose last action ends the game."""

    def check(content: bytes) -> str | None:
        game, problem = _game_of(content, "game", game_id)
        if problem is not None:
            return problem
        last = _last_action(game)
        if last is None:
            return "it has no actions"
        if (last.get("actionType"), last.get("subType")) != ("game", "end"):
            return "its last action doesn't end the game"
        return None

    return check


def play_by_play_v3_check(game_id: str) -> Check:
    """Valid JSON for the right game, whose last action ends the game.

    PlayByPlayV3 has no action for the end of a game. Its last action is the end of a period, which
    ends the game when it is the fourth period or later and the score isn't tied.
    """

    def check(content: bytes) -> str | None:
        game, problem = _game_of(content, "game", game_id)
        if problem is not None:
            return problem
        last = _last_action(game)
        if last is None:
            return "it has no actions"
        try:
            period = int(last.get("period") or 0)
        except (TypeError, ValueError):
            period = 0
        home, away = str(last.get("scoreHome") or ""), str(last.get("scoreAway") or "")
        ends_a_period = (last.get("actionType"), last.get("subType")) == ("period", "end")
        if not ends_a_period or period < 4 or (home and home == away):
            return "its last action doesn't end the game"
        return None

    return check


def box_score_check(game_id: str, key: str) -> Check:
    """Both teams are present, with players listed."""

    def check(content: bytes) -> str | None:
        game, problem = _game_of(content, key, game_id)
        if problem is not None:
            return problem
        for side, name in (("awayTeam", "away"), ("homeTeam", "home")):
            team = game.get(side)
            if not isinstance(team, dict):
                return f"the {name} team is missing"
            if not (isinstance(team.get("players"), list) and team["players"]):
                return f"the {name} team has no players listed"
        return None

    return check


def rotation_check(game_id: str) -> Check:
    """Both teams are present, with players listed. GameRotation answers in the older table shape."""

    def check(content: bytes) -> str | None:
        try:
            whole = json.loads(content)
        except json.JSONDecodeError:
            return _NOT_JSON
        tables = whole.get("resultSets") if isinstance(whole, dict) else None
        if not isinstance(tables, list):
            return 'it has no "resultSets" part'
        rows = {table.get("name"): table.get("rowSet") for table in tables if isinstance(table, dict)}
        for table, name in (("AwayTeam", "away"), ("HomeTeam", "home")):
            if table not in rows:
                return f"the {name} team is missing"
            players = rows[table]
            if not (isinstance(players, list) and players):
                return f"the {name} team has no players listed"
            first = players[0]
            if not (isinstance(first, list) and first and str(first[0]) == game_id):
                return f"it is not for game {game_id}"
        return None

    return check


@dataclass(frozen=True)
class GameFile:
    """One of the eight files: where it is asked for, how it is filed and how it is checked."""

    source: str
    endpoint: str
    # What a person calls it, for the command's output.
    name: str
    request: Callable[[str], Request]
    check: Callable[[str], Check]


def _stats_file(endpoint: Any, name: str, check: Callable[[str], Check]) -> GameFile:
    return GameFile(
        source=nba.STATS_SOURCE,
        endpoint=endpoint.endpoint,
        name=name,
        request=lambda game_id: nba.stats_request(endpoint, game_id=game_id),
        check=check,
    )


def _box_score(endpoint: Any, name: str, key: str) -> GameFile:
    return _stats_file(endpoint, name, lambda game_id: box_score_check(game_id, key))


# The eight files, in the order they are fetched for a game.
FILES: tuple[GameFile, ...] = (
    GameFile(
        nba.LIVE_SOURCE,
        "playbyplay",
        "live play-by-play",
        nba.live_play_by_play_request,
        live_play_by_play_check,
    ),
    _stats_file(PlayByPlayV3, "PlayByPlayV3", play_by_play_v3_check),
    _stats_file(GameRotation, "GameRotation", rotation_check),
    _box_score(BoxScoreTraditionalV3, "traditional box score", "boxScoreTraditional"),
    _box_score(BoxScorePlayerTrackV3, "tracking box score", "boxScorePlayerTrack"),
    _box_score(BoxScoreHustleV2, "hustle box score", "boxScoreHustle"),
    _box_score(BoxScoreMatchupsV3, "matchup box score", "boxScoreMatchups"),
    _box_score(BoxScoreSummaryV3, "summary box score", "boxScoreSummary"),
)


def job_for(game: Game, file: GameFile, reason: str = "manual", is_backfill: bool = False) -> Job:
    """The job that pulls one file of one game."""
    request = file.request(game.game_id)
    pull = Pull(
        source=file.source,
        endpoint=file.endpoint,
        params=dict(request.params),
        season=game.season,
        game_date=game.day,
        game_id=game.game_id,
        label=game_label(game.away, game.home, game.game_id),
        url=request.url,
        reason=reason,
        is_backfill=is_backfill,
    )
    return Job(pull, request, file.check(game.game_id))


def planned(game: Game, due_at: datetime, repull: bool = False) -> list[PlannedPull]:
    """The eight pulls of one finished game, for a day's plan.

    ``repull`` is the second pull, made two days after the game once the NBA has corrected its
    statistics. Only a copy fetched from ``due_at`` on counts for it, so the first pull's files don't.
    """
    label = game_label(game.away, game.home, game.game_id)
    return [
        PlannedPull(
            collector=COLLECTOR,
            source=file.source,
            endpoint=file.endpoint,
            params=dict(file.request(game.game_id).params),
            season=game.season,
            game_date=game.day,
            game_id=game.game_id,
            label=label,
            reason="repull" if repull else "scheduled",
            due_at=due_at,
            not_before=due_at if repull else None,
        )
        for file in FILES
    ]


def job_for_pull(pull: PlannedPull) -> Job:
    """The job that carries out one planned pull of a game's file."""
    file = next(
        (each for each in FILES if (each.source, each.endpoint) == (pull.source, pull.endpoint)), None
    )
    if file is None or pull.game_id is None or pull.game_date is None or pull.label is None:
        raise CollectorError(f"The planned pull {pull.key} is not one of a game's eight files.")
    request = file.request(pull.game_id)
    filed = replace(pull.archive_pull(), params=dict(request.params), url=request.url)
    return Job(filed, request, file.check(pull.game_id))


@dataclass(frozen=True)
class GamePlan:
    """One finished game: the files still to fetch, and how many the archive already holds."""

    game: Game
    jobs: tuple[Job, ...]
    held: int


@dataclass(frozen=True)
class Plan:
    """What a run over some dates would do."""

    # The finished games, in date order.
    games: tuple[GamePlan, ...]
    # Games in the dates that the schedule doesn't show as finished, so nothing is fetched for them.
    not_finished: tuple[Game, ...]
    # The schedules the plan was made from.
    schedules: tuple[schedule.Schedule, ...]

    @property
    def jobs(self) -> list[Job]:
        return [job for game in self.games for job in game.jobs]

    @property
    def held(self) -> int:
        return sum(game.held for game in self.games)


def games_between(schedules: Iterable[schedule.Schedule], first: date, last: date) -> list[Game]:
    """The games played from ``first`` to ``last``, in date order."""
    found = [game for each in schedules for game in each.games if first <= game.day <= last]
    return sorted(found, key=lambda game: (game.day, game.game_id))


def plan(paths: Paths, first: date, last: date, reason: str = "manual") -> Plan:
    """Work out which files to fetch for the games from ``first`` to ``last``. Nothing is fetched.

    The games come from the newest saved schedule of each season.
    """
    schedules = [
        loaded
        for season in schedule.saved_seasons(paths)
        if (loaded := schedule.load(paths, season)) is not None
    ]
    planned: list[GamePlan] = []
    not_finished: list[Game] = []
    for game in games_between(schedules, first, last):
        if not game.finished:
            not_finished.append(game)
            continue
        jobs = [job_for(game, file, reason) for file in FILES]
        to_do = tuple(job for job in jobs if saved_copy(paths, job.pull) is None)
        planned.append(GamePlan(game, to_do, held=len(jobs) - len(to_do)))
    return Plan(tuple(planned), tuple(not_finished), tuple(schedules))
