"""Where a raw file sits in the archive, and what it is called. This is the only module that decides.

A file is filed by what was asked for, then by when it is about:

    <source>/<endpoint>/<season>/<date>/<label>_<fetch time>.<type>

for example

    nba_stats/boxscoretraditionalv3/2025-26/2025-11-18/BOS-at-PHI_0022500123_20251119T110512Z.json.gz

- source     who was asked, such as nba_stats or odds_api
- endpoint   what was asked for, such as boxscoretraditionalv3 or injury_report
- season     the season the file belongs to, such as 2025-26, or no-season
- date       the date the file is about: the game date, the report date or the day of the slate. A file
             that is about no date is filed under the Eastern date it was fetched on
- label      what the file covers, such as BOS-at-PHI_0022500123 for a game. Files in a date folder
             then sort by game. A file with no label is named for its endpoint
- fetch time when it was fetched, in UTC. Two pulls of the same thing sit side by side, oldest first

Every pull of one game lands in one folder whenever it was fetched, so the first pull, the second pull
two days later and a backfill of the same game are neighbours. The companion file sits beside its file
and has the same name with ``.meta.json`` on the end.
"""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import PurePosixPath

from swish.archive.errors import ArchiveError
from swish.common import EASTERN

COMPANION_SUFFIX = ".meta.json"
NO_SEASON = "no-season"
# Top-level folders whose names start with an underscore are the archive's own. A source never does.
REJECTED = "_rejected"

# Kinds of file that are already compressed, so they are stored as they arrived and open with a click.
STORED_AS_RECEIVED = frozenset({"pdf", "png", "jpg", "jpeg", "gz", "zip"})

_FOLDER = re.compile(r"[a-z][a-z0-9_]{0,59}")
_SEASON = re.compile(r"([0-9]{4})-([0-9]{2})")
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_EXTENSION = re.compile(r"[a-z0-9]{1,8}")
_TRICODE = re.compile(r"[A-Z]{2,4}")
_GAME_ID = re.compile(r"[0-9]{10}")
_STAMP = "%Y%m%dT%H%M%SZ"
_STAMPED = re.compile(r".*_([0-9]{8}T[0-9]{6}Z)(?:-[0-9]+)?\.")


@dataclass(frozen=True)
class Place:
    """Where one file goes: its folder below the archive, and its name without the type on the end."""

    folder: PurePosixPath
    stem: str
    suffix: str

    def name(self, copy: int = 1) -> str:
        """The file's name. ``copy`` above 1 tells apart two files fetched in the same second."""
        return f"{self.stem}{'' if copy == 1 else f'-{copy}'}{self.suffix}"


def game_label(away: str, home: str, game_id: str) -> str:
    """The label every file about one game carries, such as BOS-at-PHI_0022500123."""
    if not (_TRICODE.fullmatch(away) and _TRICODE.fullmatch(home)):
        raise ArchiveError(f'"{away}" and "{home}" must be team codes in capitals, such as BOS and PHI.')
    if not _GAME_ID.fullmatch(game_id):
        raise ArchiveError(f'"{game_id}" is not an NBA game ID, which has ten digits.')
    return f"{away}-at-{home}_{game_id}"


def check_folder_name(kind: str, value: str) -> str:
    """A source or an endpoint, which becomes a folder: lowercase letters, digits and underscores."""
    if not _FOLDER.fullmatch(value):
        raise ArchiveError(
            f'The {kind} "{value}" can\'t name a folder. Use lowercase letters, digits and underscores, '
            "starting with a letter."
        )
    return value


def check_season(season: str | None) -> str:
    """The season's folder: 2025-26 for the season that starts in 2025, or no-season."""
    if season is None:
        return NO_SEASON
    match = _SEASON.fullmatch(season)
    if not match or (int(match[1]) + 1) % 100 != int(match[2]):
        raise ArchiveError(f'"{season}" is not a season. Write it like 2025-26.')
    return season


def check_label(label: str) -> str:
    if not _LABEL.fullmatch(label):
        raise ArchiveError(
            f'The label "{label}" can\'t be part of a file name. Use letters, digits, dots, hyphens and '
            "underscores, starting with a letter or a digit."
        )
    return label


def check_extension(extension: str) -> str:
    if not _EXTENSION.fullmatch(extension):
        raise ArchiveError(f'"{extension}" is not a file type. Write it like json, pdf or html.')
    return extension


def is_compressed(extension: str) -> bool:
    """Whether the archive compresses this kind of file. A PDF is kept as it arrived."""
    return extension not in STORED_AS_RECEIVED


def filed_under(covers: date | None, fetched_at: datetime) -> date:
    """The date folder: the date the file is about, or the Eastern date it was fetched on."""
    return covers if covers is not None else fetched_at.astimezone(EASTERN).date()


def place(
    *,
    source: str,
    endpoint: str,
    season: str | None,
    covers: date | None,
    label: str | None,
    extension: str,
    fetched_at: datetime,
    rejected: bool = False,
) -> Place:
    """Work out where a file goes. Nothing on disk is read or changed."""
    if fetched_at.tzinfo is None:
        raise ArchiveError("A fetch time must carry its time zone.")
    folder = PurePosixPath(
        check_folder_name("source", source),
        check_folder_name("endpoint", endpoint),
        check_season(season),
        filed_under(covers, fetched_at).isoformat(),
    )
    if rejected:
        folder = PurePosixPath(REJECTED) / folder
    stem = (
        f"{endpoint if label is None else check_label(label)}_{fetched_at.astimezone(UTC).strftime(_STAMP)}"
    )
    check_extension(extension)
    return Place(
        folder=folder, stem=stem, suffix=f".{extension}.gz" if is_compressed(extension) else f".{extension}"
    )


def fetched_in_name(file_name: str) -> datetime | None:
    """When a file was fetched, to the second, by its name or its companion's. None if the name says
    nothing of it, so isn't one this module gave."""
    found = _STAMPED.match(file_name)
    if found is None:
        return None
    try:
        return datetime.strptime(found[1], _STAMP).replace(tzinfo=UTC)
    except ValueError:
        return None


def companion_name(file_name: str) -> str:
    return f"{file_name}{COMPANION_SUFFIX}"
