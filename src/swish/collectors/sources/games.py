"""The games collector: eight files for each finished game.

The live play-by-play comes from the NBA's live feed. The other seven come from stats.nba.com:
PlayByPlayV3, GameRotation, and the traditional, tracking, hustle, matchup and summary box scores.

A file is done once the archive holds a good copy of it, so a second run over the same dates fetches
nothing, and a run that was stopped picks up where it left off. A response that fails its check is kept
under ``_rejected`` and its file stays undone, which is how a tracking or hustle box score that isn't
out yet gets fetched by a later run.

Two things keep a file the NBA will never have from being asked for on every run:

- **The list of known gaps**, ``database/seeds/ops.source_gaps.csv``. A file it lists as unavailable is
  not asked for, and a plan counts it apart from the files to fetch.
- **A stand-in.** When the NBA has nothing usable for a summary box score, the game's live box score
  is fetched in its place. It holds the same facts: the tip time, the length, the attendance, the
  arena, the officials, the score by period and the inactive players. It is fetched once the summary
  has been turned down, or has a row in the list of known gaps, such as a summary whose duration is
  0:00.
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

from swish.archive import Pull, game_label, rejected_copy, saved_copy
from swish.collectors import gaps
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


_STOPS_EARLY = "it stops before the end of the game"
_GAME_END = ("game", "end")
_PERIOD_END = ("period", "end")


def _actions(game: Any) -> list[dict[str, Any]]:
    actions = game.get("actions")
    return [action for action in actions if isinstance(action, dict)] if isinstance(actions, list) else []


def _kind(action: dict[str, Any]) -> tuple[Any, Any]:
    return action.get("actionType"), action.get("subType")


def _number(value: Any) -> int:
    """A period or a score as a number. PlayByPlayV3 leaves the score blank on most actions."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def live_play_by_play_check(game_id: str) -> Check:
    """Valid JSON for the right game, which reaches the end of the game.

    The feed marks the end with a "Game End" action. It is not always the last one: the NBA sometimes
    lists a blank memo, a replay review or a foul at 0:00 after it. So the file is good when it has the
    action, and nothing after it is in a later period or changes the score.
    """

    def check(content: bytes) -> str | None:
        game, problem = _game_of(content, "game", game_id)
        if problem is not None:
            return problem
        actions = _actions(game)
        if not actions:
            return "it has no actions"
        ends = [place for place, action in enumerate(actions) if _kind(action) == _GAME_END]
        if not ends:
            return _STOPS_EARLY
        end = actions[ends[-1]]
        final = (end.get("period"), str(end.get("scoreHome")), str(end.get("scoreAway")))
        for action in actions[ends[-1] + 1 :]:
            if (action.get("period"), str(action.get("scoreHome")), str(action.get("scoreAway"))) != final:
                return "play goes on after its end of the game"
        return None

    return check


def final_score(game: Any) -> tuple[int, int]:
    """The final score of a play-by-play from either feed, away team first.

    It is the highest score any action carries, since a score never goes down. The score on the last
    action can't be used: in a few PlayByPlayV3 files the entry that ends a period carries a score
    from much earlier in the game.
    """
    actions = _actions(game)
    return (
        max((_number(action.get("scoreAway")) for action in actions), default=0),
        max((_number(action.get("scoreHome")) for action in actions), default=0),
    )


def play_by_play_v3_check(game_id: str) -> Check:
    """Valid JSON for the right game, which reaches the end of the game.

    PlayByPlayV3 has no action for the end of a game, and its actions are not always in order: a replay
    review or a last-second miss can be listed after the entry that ends the last period. So the file
    is good when its last period is the fourth or later, that period has its end entry, and the final
    score isn't a tie. A file cut short has no end entry for its last period, and one that stops at the
    end of a tied fourth period is missing its overtime.
    """

    def check(content: bytes) -> str | None:
        game, problem = _game_of(content, "game", game_id)
        if problem is not None:
            return problem
        actions = _actions(game)
        if not actions:
            return "it has no actions"
        last_period = max(_number(action.get("period")) for action in actions)
        ended = any(
            _kind(action) == _PERIOD_END and _number(action.get("period")) == last_period
            for action in actions
        )
        away, home = final_score(game)
        if last_period < 4 or not ended or away == home:
            return _STOPS_EARLY
        return None

    return check


def _teams_problem(game: dict[str, Any]) -> str | None:
    for side, name in (("awayTeam", "away"), ("homeTeam", "home")):
        team = game.get(side)
        if not isinstance(team, dict):
            return f"the {name} team is missing"
        if not (isinstance(team.get("players"), list) and team["players"]):
            return f"the {name} team has no players listed"
    return None


def box_score_check(game_id: str, key: str) -> Check:
    """Both teams are present, with players listed."""

    def check(content: bytes) -> str | None:
        game, problem = _game_of(content, key, game_id)
        if problem is not None:
            return problem
        return _teams_problem(game)

    return check


# The NBA's number for a game that is over.
_FINAL = 3


def live_box_score_check(game_id: str) -> Check:
    """Valid JSON for the right game, which is over, with both teams' players listed."""

    def check(content: bytes) -> str | None:
        game, problem = _game_of(content, "game", game_id)
        if problem is not None:
            return problem
        if game.get("gameStatus") != _FINAL:
            return "its game isn't over"
        return _teams_problem(game)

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


# The live box score, which is not one of the eight. It is fetched only as a stand-in.
LIVE_BOX_SCORE = GameFile(
    nba.LIVE_SOURCE, "boxscore", "live box score", nba.live_box_score_request, live_box_score_check
)

# The file fetched in place of one the NBA has nothing usable for, by the source and endpoint of the
# file it stands in for.
STAND_INS: dict[tuple[str, str], GameFile] = {
    (nba.STATS_SOURCE, BoxScoreSummaryV3.endpoint): LIVE_BOX_SCORE,
}

# Every file a game can have, by its source and endpoint, and what a person calls each.
_EVERY_FILE: dict[tuple[str, str], GameFile] = {
    (file.source, file.endpoint): file for file in (*FILES, *STAND_INS.values())
}
NAMES: dict[tuple[str, str], str] = {key: file.name for key, file in _EVERY_FILE.items()}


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


def stand_ins(paths: Paths, pulls: Iterable[PlannedPull]) -> list[PlannedPull]:
    """A pull of the stand-in for each planned file the NBA has answered with nothing usable.

    A file needs its stand-in once the archive holds a turned-down copy of it and no good one, or once
    the list of known gaps has a row for it, such as a summary with no duration. Until then nothing is
    planned, so a day's plan gains the pull on the first run after the file was turned down. A stand-in
    the archive already holds is planned all the same, and counts as done.
    """
    known = gaps.load(paths)
    found: list[PlannedPull] = []
    for pull in pulls:
        file = STAND_INS.get((pull.source, pull.endpoint))
        if pull.collector != COLLECTOR or file is None or pull.game_id is None:
            continue
        asked = pull.archive_pull()
        listed = known.of(pull.source, pull.endpoint, pull.game_id) is not None
        turned_down = saved_copy(paths, asked) is None and rejected_copy(paths, asked) is not None
        if not listed and not turned_down:
            continue
        found.append(
            pull.model_copy(
                update={
                    "pull_id": 0,
                    "source": file.source,
                    "endpoint": file.endpoint,
                    "params": dict(file.request(pull.game_id).params),
                    # Any good copy will do, whichever pull of the game this one stands in for.
                    "not_before": None,
                }
            )
        )
    return found


def job_for_pull(pull: PlannedPull) -> Job:
    """The job that carries out one planned pull of a game's file."""
    file = _EVERY_FILE.get((pull.source, pull.endpoint))
    if file is None or pull.game_id is None or pull.game_date is None or pull.label is None:
        raise CollectorError(f"The planned pull {pull.key} is not one of a game's files.")
    request = file.request(pull.game_id)
    filed = replace(pull.archive_pull(), params=dict(request.params), url=request.url)
    return Job(filed, request, file.check(pull.game_id))


@dataclass(frozen=True)
class GamePlan:
    """One finished game: the files still to fetch, and how many the archive already holds."""

    game: Game
    jobs: tuple[Job, ...]
    held: int
    # The files the list of known gaps says the NBA doesn't have, which are not asked for.
    unavailable: int = 0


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

    @property
    def unavailable(self) -> int:
        return sum(game.unavailable for game in self.games)


def games_between(schedules: Iterable[schedule.Schedule], first: date, last: date) -> list[Game]:
    """The games played from ``first`` to ``last``, in date order."""
    found = [game for each in schedules for game in each.games if first <= game.day <= last]
    return sorted(found, key=lambda game: (game.day, game.game_id))


def _plan_game(paths: Paths, game: Game, known: gaps.Gaps, reason: str) -> GamePlan:
    jobs: list[Job] = []
    held = unavailable = 0
    for file in FILES:
        job = job_for(game, file, reason)
        stand_in = STAND_INS.get((file.source, file.endpoint))
        if stand_in is not None and (
            known.of(file.source, file.endpoint, game.game_id) is not None
            or (saved_copy(paths, job.pull) is None and rejected_copy(paths, job.pull) is not None)
        ):
            instead = job_for(game, stand_in, reason)
            if saved_copy(paths, instead.pull) is None:
                jobs.append(instead)
            else:
                held += 1
        if saved_copy(paths, job.pull) is not None:
            held += 1
        elif known.unavailable(file.source, file.endpoint, game.game_id):
            unavailable += 1
        else:
            jobs.append(job)
    return GamePlan(game, tuple(jobs), held, unavailable)


def plan(paths: Paths, first: date, last: date, reason: str = "manual") -> Plan:
    """Work out which files to fetch for the games from ``first`` to ``last``. Nothing is fetched.

    The games come from the newest saved schedule of each season. A file the list of known gaps says the
    NBA doesn't have is left out, and a file with a stand-in gets it once it needs one.
    """
    schedules = schedule.load_all(paths)
    known = gaps.load(paths)
    planned: list[GamePlan] = []
    not_finished: list[Game] = []
    for game in games_between(schedules, first, last):
        if not game.finished:
            not_finished.append(game)
            continue
        planned.append(_plan_game(paths, game, known, reason))
    return Plan(tuple(planned), tuple(not_finished), tuple(schedules))
