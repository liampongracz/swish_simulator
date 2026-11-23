"""The audit: reads the game files the archive holds and looks for what a check on one file can't see.

A collector's check sees one response. The audit reads a game's files side by side, after they are
saved, and finds:

- **a play-by-play whose final score differs from the box score's.** A file that was cut short, or
  one the NBA got wrong, ends on another score than the traditional box score has;
- **a tracking box score with zeros where its statistics should be.** The NBA answers with every
  player listed and nothing measured when camera tracking has nothing for the game;
- **a row of the list of known gaps that no longer holds**: a file listed as unavailable that the
  archive now has, or one listed as hollow or flawed that the audit finds nothing wrong with.

A finding the list of known gaps already has a row for is known. One it has no row for is new: a person
looks into it and, if it is the source's doing, adds a row to ``database/seeds/ops.source_gaps.csv``.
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
_TRACKING = _BY_ENDPOINT["boxscoreplayertrackv3"]
_PLAY_BY_PLAYS = (_BY_ENDPOINT["playbyplay"], _BY_ENDPOINT["playbyplayv3"])
# The tracking statistics a team can't finish a game without.
_TRACKED = ("distance", "touches", "passes")
_SIDES = ("awayTeam", "homeTeam")


@dataclass(frozen=True)
class Finding:
    """Something wrong with one saved file of one game."""

    game: Game
    file: GameFile
    problem: str
    # The list of known gaps already has a row for this file.
    known: bool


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


def _part(content: bytes, key: str) -> dict[str, Any]:
    part = json.loads(content)[key]
    if not isinstance(part, dict):
        raise TypeError(f'its "{key}" part is not a table')
    return part


def _points(content: bytes) -> tuple[int, int]:
    """The final score in a traditional box score, away team first."""
    box = _part(content, "boxScoreTraditional")
    away, home = (int(box[side]["statistics"]["points"]) for side in _SIDES)
    return away, home


def _score_problem(content: bytes, official: tuple[int, int]) -> str | None:
    away, home = games.final_score(_part(content, "game"))
    if (away, home) == official:
        return None
    return f"it ends at {away} to {home}, and the box score has {official[0]} to {official[1]}"


def _tracking_problem(content: bytes) -> str | None:
    box = _part(content, "boxScorePlayerTrack")
    totals = [box[side]["statistics"] for side in _SIDES]
    zero = [name for name in _TRACKED if any(not team.get(name) for team in totals)]
    if not zero:
        return None
    if len(zero) == len(_TRACKED) and all(not team.get(name) for team in totals for name in _TRACKED):
        return "every tracking statistic is zero"
    return f"{' and '.join(zero)} {'is' if len(zero) == 1 else 'are'} zero"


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
    official: tuple[int, int] | None = None
    box = look.content(_BOX_SCORE)
    if box is not None:
        try:
            official = _points(box)
        except (KeyError, TypeError, ValueError) as error:
            look.problems[_BOX_SCORE.endpoint] = f"its final score can't be read ({type(error).__name__})"
    if official is not None:
        # Without the box score there is nothing to hold a play-by-play against.
        against = partial(_score_problem, official=official)
        for file in _PLAY_BY_PLAYS:
            content = look.content(file)
            if content is not None:
                look.examine(file, content, against)
    tracking = look.content(_TRACKING)
    if tracking is not None:
        look.examine(_TRACKING, tracking, _tracking_problem)
    return look


def audit(paths: Paths, first: date, last: date) -> Report:
    """Audit the saved files of the finished games from ``first`` to ``last``.

    The games come from the newest saved schedule of each season, as they do for ``collect games``.
    """
    known = gaps.load(paths)
    findings: list[Finding] = []
    stale: list[Stale] = []
    files_read = 0
    played = [game for game in games.games_between(schedule.load_all(paths), first, last) if game.finished]
    for game in played:
        look = _audit_game(paths, game)
        files_read += len(look.examined)
        for file in games.FILES:
            gap = known.of(file.source, file.endpoint, game.game_id)
            problem = look.problems.get(file.endpoint)
            if problem is not None:
                listed = gap is not None and gap.kind is not Kind.UNAVAILABLE
                findings.append(Finding(game, file, problem, known=listed))
            if gap is None:
                continue
            if gap.kind is Kind.UNAVAILABLE:
                if saved_copy(paths, games.job_for(game, file).pull) is not None:
                    stale.append(
                        Stale(gap, "it is listed as unavailable, and the archive now holds a good copy")
                    )
            elif problem is None and file in look.examined:
                stale.append(
                    Stale(gap, f"it is listed as {gap.kind}, and the audit finds nothing wrong with it")
                )
    return Report(len(played), files_read, tuple(findings), tuple(stale))
