"""The audit: reads the game files the archive holds and looks for what a check on one file can't see.

A collector's check sees one response, and asks only that it is the right game and has the parts a
whole file has. The audit reads all eight of a game's files side by side, after they are saved, and
holds each against the box score and against what a whole game has. It finds:

- **a box score that doesn't add up**: a team's total that isn't the sum of its players, or team minutes
  that aren't the players' minutes;
- **a play-by-play whose final score differs from the box score's.** A file that was cut short, or
  one the NBA got wrong, ends on another score than the traditional box score has;
- **a rotation whose stints don't fit the game**: on-court time that doesn't come to five players for
  the length of the game, or stints that credit a team with other points than the box score's;
- **a summary that differs from the box score, or has no duration**;
- **a tracking, hustle or matchup box score that measured only part of the game**: a team total under
  the least that any whole game of 2021-22 to 2025-26 has, with room to spare. The NBA answers with
  every player listed and little or nothing measured when its cameras or charting stopped;
- **a tracking or hustle box score with a part that wasn't measured**, such as no contested shots at all
  beside a whole game's touches. What the players of both teams add up to is held against the least a
  whole game has. The NBA also fills in a hustle box score in two goes: the points from screens and who
  won the rebound of a box out come last, and until then they are zero for everyone;
- **a row of the list of known gaps that no longer holds**: a file listed as unavailable that the
  archive now has, or one listed with something wrong that the audit finds nothing wrong with;
- **a file the archive doesn't hold at all**, which the list doesn't say the NBA lacks.

A finding the list of known gaps already has a row for is known. One it has no row for is new. The
daily run asks for a new or a missing file again, and adds it to the list by itself when asking doesn't
help: see ``watch``. A person can add a row to ``database/seeds/ops.source_gaps.csv`` sooner.
Nothing is fetched and nothing is written.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from functools import partial
from typing import Any

from swish.archive import ArchiveError, read_content, saved_copy
from swish.collectors import gaps
from swish.collectors.gaps import Gap, Kind
from swish.collectors.sources import games, schedule
from swish.collectors.sources.games import GameFile
from swish.collectors.sources.schedule import Game
from swish.common import Paths

_BY_ENDPOINT = {file.endpoint: file for file in games.FILES}
_BOX_SCORE = _BY_ENDPOINT["boxscoretraditionalv3"]
_PLAY_BY_PLAYS = (_BY_ENDPOINT["playbyplay"], _BY_ENDPOINT["playbyplayv3"])
_ROTATION = _BY_ENDPOINT["gamerotation"]
_SUMMARY = _BY_ENDPOINT["boxscoresummaryv3"]
_TRACKING = _BY_ENDPOINT["boxscoreplayertrackv3"]
_HUSTLE = _BY_ENDPOINT["boxscorehustlev2"]
_MATCHUPS = _BY_ENDPOINT["boxscorematchupsv3"]
_SIDES = ("awayTeam", "homeTeam")
_SIDE_NAMES = ("away", "home")

# The least a team has in a whole game, set well under the lowest of the 6,675 games of 2021-22 to
# 2025-26 that were measured in full: about 15.3 miles, 294 touches, 209 passes, 75 minutes of matchups
# and 23 contested shots. A total under one of these was measured for part of the game at most.
LEAST_TRACKED = {"distance": 12.0, "touches": 250, "passes": 150}
_UNITS = {"distance": "miles", "touches": "touches", "passes": "passes"}
LEAST_MATCHUP_MINUTES = 60
LEAST_CONTESTED_SHOTS = 15
# The least all of a game's players have between them in a whole game, for the parts of a file that can be
# missing while the rest is there. Every whole game of the 7,100 from 2021-22 to December 2026 has more:
# the lowest have 38 contested, 54 uncontested and 19 defended at the rim, 69 chances at a rebound, and
# speeds that add up to 56. The ones with less have next to none, and nothing falls in between but two
# games whose shots were followed for part of the time. ``box_scores`` in the parsers has the same
# numbers, and leaves out what falls short of them.
LEAST_TRACKED_BY_PLAYERS = {
    "contestedFieldGoalsAttempted": 30,
    "uncontestedFieldGoalsAttempted": 45,
    "defendedAtRimFieldGoalsAttempted": 12,
    "reboundChancesTotal": 50,
    "speed": 30,
}
# The hustle statistics that are never zero for both teams in a whole game. The others can be: in those
# 7,100 games nobody drew a charge in 3,400, nobody boxed out on offense in 870, and the loose balls of
# one end, the defensive box outs and the rebounds by the player who boxed out are each zero in some too,
# as the secondary assists and the free throw assists are in the tracking box score. Two of the games have
# no box out of any kind, and are taken as not charted.
LEAST_CHARTED_BY_PLAYERS = {
    "contestedShots2pt": 1,
    "contestedShots3pt": 1,
    "deflections": 1,
    "screenAssists": 1,
    "screenAssistPoints": 1,
    "boxOuts": 1,
    "boxOutPlayerTeamRebounds": 1,
}
# The box score's totals that must be the sum of its players'.
_ADDED_UP = (
    "points",
    "fieldGoalsMade",
    "fieldGoalsAttempted",
    "threePointersMade",
    "freeThrowsMade",
    "reboundsTotal",
    "assists",
    "steals",
    "blocks",
    "turnovers",
    "foulsPersonal",
)
# How far a sum of minutes may be from what it should be, for the rounding of each player's seconds.
_MINUTES_SLACK = 1.0


@dataclass(frozen=True)
class Finding:
    """Something wrong with one saved file of one game."""

    game: Game
    file: GameFile
    problem: str
    # The list of known gaps already has a row for this file.
    known: bool

    @property
    def kind(self) -> Kind:
        """The kind of gap this is, for a row of the list."""
        return kind_of(self.problem)


@dataclass(frozen=True)
class Missing:
    """A file of a finished game that the archive holds no good copy of, and that the list of known
    gaps doesn't say the NBA lacks."""

    game: Game
    file: GameFile
    # The archive holds a good copy of another of the game's files, so the game has been collected.
    # False for a game that never was, which is `swish collect games`'s to fetch.
    collected: bool


@dataclass(frozen=True)
class Stale:
    """A row of the list of known gaps that no longer holds, and why."""

    gap: Gap
    why: str


@dataclass(frozen=True)
class Report:
    """What an audit of some dates found."""

    games: int
    files_read: int
    findings: tuple[Finding, ...]
    stale: tuple[Stale, ...]
    missing: tuple[Missing, ...] = ()

    @property
    def new(self) -> tuple[Finding, ...]:
        return tuple(finding for finding in self.findings if not finding.known)

    @property
    def known(self) -> tuple[Finding, ...]:
        return tuple(finding for finding in self.findings if finding.known)

    @property
    def clean(self) -> bool:
        """Whether there is nothing for a person to look at."""
        return not self.new and not self.stale


# How a problem's words begin when nothing in the file was measured, and what they hold when part of
# the game was. The checks below write them, and ``kind_of`` reads them.
_NOTHING = "every "
_PART_OF_THE_GAME = "for part of the game"


def kind_of(problem: str) -> Kind:
    """The kind of gap a problem makes of its file: hollow when nothing in it was measured, partial
    when part of the game was, and flawed when one part of it is wrong and the rest holds."""
    if problem.startswith(_NOTHING):
        return Kind.HOLLOW
    if _PART_OF_THE_GAME in problem:
        return Kind.PARTIAL
    return Kind.FLAWED


def _part(content: bytes, key: str) -> dict[str, Any]:
    part = json.loads(content)[key]
    if not isinstance(part, dict):
        raise TypeError(f'its "{key}" part is not a table')
    return part


def _minutes(value: Any) -> float:
    """Minutes as the NBA writes them, "39:21" or "PT39M21.00S", as a number."""
    text = str(value or "")
    if text.startswith("PT"):
        whole, _, rest = text[2:].partition("M")
        return float(whole or 0) + float(rest.rstrip("S") or 0) / 60
    whole, _, seconds = text.partition(":")
    return float(whole or 0) + float(seconds or 0) / 60


def _number(value: float) -> str:
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"


@dataclass(frozen=True)
class _Official:
    """What the traditional box score says of the game, which the other files are held against."""

    # The final score, away team first.
    points: tuple[int, int]
    # The length of the game in minutes: 48, and 5 more for each overtime.
    minutes: float


def _official(content: bytes) -> _Official:
    box = _part(content, "boxScoreTraditional")
    away, home = (int(box[side]["statistics"]["points"]) for side in _SIDES)
    played = sum(_minutes(player["statistics"].get("minutes")) for player in box["awayTeam"]["players"])
    return _Official((away, home), round(played / 5))


def _box_score_problem(content: bytes) -> str | None:
    box = _part(content, "boxScoreTraditional")
    found = []
    for side, name in zip(_SIDES, _SIDE_NAMES, strict=True):
        team, players = box[side]["statistics"], box[side]["players"]
        for stat in _ADDED_UP:
            added = sum(player["statistics"].get(stat) or 0 for player in players)
            if (team.get(stat) or 0) != added:
                found.append(
                    f"the {name} team's {stat} is {team.get(stat)}, and its players' add up to {added}"
                )
        played = sum(_minutes(player["statistics"].get("minutes")) for player in players)
        if abs(_minutes(team.get("minutes")) - played) > _MINUTES_SLACK:
            found.append(
                f"the {name} team's minutes are {team.get('minutes')}, and its players' add up to "
                f"{_number(round(played))}"
            )
    return "; ".join(found) or None


def _score_problem(official: _Official, content: bytes) -> str | None:
    away, home = games.final_score(_part(content, "game"))
    if (away, home) == official.points:
        return None
    return f"it ends at {away} to {home}, and the box score has {official.points[0]} to {official.points[1]}"


def _rotation_problem(official: _Official, content: bytes) -> str | None:
    found = []
    sets = {each["name"]: each for each in json.loads(content)["resultSets"]}
    for name, side, points in zip(_SIDE_NAMES, ("AwayTeam", "HomeTeam"), official.points, strict=True):
        headers, rows = sets[side]["headers"], sets[side]["rowSet"]
        start, end, scored = (headers.index(key) for key in ("IN_TIME_REAL", "OUT_TIME_REAL", "PLAYER_PTS"))
        # The NBA counts a stint's times in tenths of a second.
        on_court = sum((row[end] or 0) - (row[start] or 0) for row in rows) / 600
        if abs(on_court - 5 * official.minutes) > _MINUTES_SLACK:
            found.append(
                f"the {name} team's stints add up to {_number(round(on_court))} player-minutes, not the "
                f"{_number(5 * official.minutes)} of five players for the whole game"
            )
        credited = sum(row[scored] or 0 for row in rows)
        if credited != points:
            found.append(f"the {name} team's stints credit {credited} points, and the box score has {points}")
    return "; ".join(found) or None


def _summary_problem(official: _Official, content: bytes) -> str | None:
    summary = _part(content, "boxScoreSummary")
    found = []
    score = tuple(int(summary[side]["score"]) for side in _SIDES)
    if score != official.points:
        found.append(
            f"its score is {score[0]} to {score[1]}, and the box score has {official.points[0]} to "
            f"{official.points[1]}"
        )
    by_period = tuple(
        sum(int(period["score"] or 0) for period in summary[side]["periods"]) for side in _SIDES
    )
    if by_period != score:
        found.append(f"its scores by period add up to {by_period[0]} to {by_period[1]}, not its final score")
    if not _minutes(summary.get("duration")):
        found.append(f"its duration is {summary.get('duration') or 'missing'}")
    if not summary.get("officials"):
        found.append("it lists no officials")
    return "; ".join(found) or None


def _not_measured(box: dict[str, Any], least: dict[str, int]) -> str | None:
    """The statistics that the players of both teams have too little of between them for a whole game."""
    short = []
    for stat, floor in least.items():
        total = sum(player["statistics"].get(stat) or 0 for side in _SIDES for player in box[side]["players"])
        if total < floor:
            short.append(f"{_number(total)} {stat} (a whole game has at least {floor})")
    return f"the players of both teams add up to {', '.join(short)}" if short else None


def _tracking_problem(content: bytes) -> str | None:
    box = _part(content, "boxScorePlayerTrack")
    totals = [box[side]["statistics"] for side in _SIDES]
    if all(not team.get(stat) for team in totals for stat in LEAST_TRACKED):
        return f"{_NOTHING}tracking statistic is zero"
    low = [
        stat for stat, least in LEAST_TRACKED.items() if any((team.get(stat) or 0) < least for team in totals)
    ]
    by_players = _not_measured(box, LEAST_TRACKED_BY_PLAYERS)
    if not low:
        return by_players
    teams = "; ".join(
        f"the {name} team has " + ", ".join(f"{_number(team.get(stat) or 0)} {_UNITS[stat]}" for stat in low)
        for name, team in zip(_SIDE_NAMES, totals, strict=True)
    )
    least = ", ".join(f"{_number(LEAST_TRACKED[stat])} {_UNITS[stat]}" for stat in low)
    whole = f"{teams}, where a whole game has at least {least}"
    if len(low) == len(LEAST_TRACKED):
        return f"it was measured {_PART_OF_THE_GAME} at most: {whole}"
    words = f"{' and '.join(_UNITS[stat] for stat in low)} {'is' if len(low) == 1 else 'are'} short: {whole}"
    return f"{words}; {by_players}" if by_players is not None else words


def _hustle_problem(content: bytes) -> str | None:
    box = _part(content, "boxScoreHustle")
    totals = [box[side]["statistics"] for side in _SIDES]
    if all(not value for team in totals for stat, value in team.items() if stat not in ("minutes", "points")):
        return f"{_NOTHING}hustle statistic is zero"
    shots = [int(team.get("contestedShots") or 0) for team in totals]
    if min(shots) >= LEAST_CONTESTED_SHOTS:
        return _not_measured(box, LEAST_CHARTED_BY_PLAYERS)
    teams = "; ".join(
        f"the {name} team has {count} contested shots" for name, count in zip(_SIDE_NAMES, shots, strict=True)
    )
    return (
        f"it was charted {_PART_OF_THE_GAME} at most: {teams}, where a whole game has at least "
        f"{LEAST_CONTESTED_SHOTS}"
    )


def _matchups_problem(content: bytes) -> str | None:
    box = _part(content, "boxScoreMatchups")
    covered = [
        sum(
            float(matchup["statistics"].get("matchupMinutesSort") or 0) / 60
            for player in box[side]["players"]
            for matchup in player.get("matchups") or []
        )
        for side in _SIDES
    ]
    if min(covered) >= LEAST_MATCHUP_MINUTES:
        return None
    teams = "; ".join(
        f"the {name} team's matchups cover {_number(round(minutes))} minutes"
        for name, minutes in zip(_SIDE_NAMES, covered, strict=True)
    )
    return (
        f"it was measured {_PART_OF_THE_GAME} at most: {teams}, where a whole game has at least "
        f"{LEAST_MATCHUP_MINUTES}"
    )


@dataclass
class _Look:
    """A look at one game: the files that were examined, and what was wrong with any of them."""

    paths: Paths
    game: Game
    examined: list[GameFile]
    problems: dict[str, str]

    def content(self, file: GameFile) -> bytes | None:
        """The newest good copy of one of the game's files, or None when the archive has none."""
        copy = saved_copy(self.paths, games.job_for(self.game, file).pull)
        if copy is None:
            return None
        self.examined.append(file)
        try:
            return read_content(self.paths, copy)
        except ArchiveError as error:
            self.problems[file.endpoint] = str(error)
            return None

    def examine(self, file: GameFile, content: bytes, problem: Callable[[bytes], str | None]) -> None:
        """Note what ``problem`` finds in a file. One that can't be read as its kind is a finding too."""
        try:
            found = problem(content)
        except (KeyError, TypeError, ValueError) as error:
            found = f"it can't be read as the file it should be ({type(error).__name__}: {error})"
        if found is not None:
            self.problems[file.endpoint] = found


def _audit_game(paths: Paths, game: Game) -> _Look:
    look = _Look(paths, game, [], {})
    official: _Official | None = None
    box = look.content(_BOX_SCORE)
    if box is not None:
        look.examine(_BOX_SCORE, box, _box_score_problem)
        try:
            official = _official(box)
        except (KeyError, TypeError, ValueError) as error:
            look.problems.setdefault(
                _BOX_SCORE.endpoint, f"its final score can't be read ({type(error).__name__})"
            )
    # Without the box score there is nothing to hold these against.
    held_against: list[tuple[GameFile, Callable[[_Official, bytes], str | None]]] = [
        *((file, _score_problem) for file in _PLAY_BY_PLAYS),
        (_ROTATION, _rotation_problem),
        (_SUMMARY, _summary_problem),
    ]
    if official is not None:
        for file, problem in held_against:
            content = look.content(file)
            if content is not None:
                look.examine(file, content, partial(problem, official))
    for file, alone in (
        (_TRACKING, _tracking_problem),
        (_HUSTLE, _hustle_problem),
        (_MATCHUPS, _matchups_problem),
    ):
        content = look.content(file)
        if content is not None:
            look.examine(file, content, alone)
    return look


def problem_in(paths: Paths, game: Game, file: GameFile) -> str | None:
    """What is wrong with the newest good copy of one file of one game, or None."""
    return _audit_game(paths, game).problems.get(file.endpoint)


def came_after_all(problem: str | None) -> str:
    """Why a row that says a file is unavailable no longer holds, once the archive has a copy of it that
    passed its check. ``problem`` is what the audit finds wrong with the copy."""
    words = "it is listed as unavailable, and the archive now holds"
    if problem is None:
        return f"{words} a good copy"
    return f"{words} a copy that belongs on the list as {kind_of(problem)}: {problem}"


def audit(paths: Paths, first: date, last: date) -> Report:
    """Audit the saved files of the finished games from ``first`` to ``last``.

    The games come from the newest saved schedule of each season, as they do for ``collect games``.
    """
    known = gaps.load(paths)
    findings: list[Finding] = []
    stale: list[Stale] = []
    missing: list[Missing] = []
    files_read = 0
    played = [game for game in games.games_between(schedule.load_all(paths), first, last) if game.finished]
    for game in played:
        look = _audit_game(paths, game)
        files_read += len(look.examined)
        absent: list[GameFile] = []
        collected = False
        for file in games.FILES:
            gap = known.of(file.source, file.endpoint, game.game_id)
            problem = look.problems.get(file.endpoint)
            if problem is not None:
                findings.append(Finding(game, file, problem, known=gap is not None))
            held = file in look.examined or saved_copy(paths, games.job_for(game, file).pull) is not None
            collected = collected or held
            if not held and (gap is None or gap.kind is not Kind.UNAVAILABLE):
                absent.append(file)
            if gap is None:
                continue
            if gap.kind is Kind.UNAVAILABLE:
                if held:
                    stale.append(Stale(gap, came_after_all(problem)))
            elif problem is None and file in look.examined:
                stale.append(
                    Stale(gap, f"it is listed as {gap.kind}, and the audit finds nothing wrong with it")
                )
        missing.extend(Missing(game, file, collected) for file in absent)
    return Report(len(played), files_read, tuple(findings), tuple(stale), tuple(missing))
