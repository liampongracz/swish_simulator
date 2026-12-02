"""The list of known gaps: game files the source doesn't have, or has with something wrong in them.

The list is ``database/seeds/ops.source_gaps.csv``, a seed file, so the database holds the same rows in
ops.source_gaps and a parser can leave out what the list says to. A person adds a row once a file has
been looked into and found to be the source's doing. Each row names one file of one game and says what
kind of gap it is:

- **unavailable**: the source has nothing usable for the file, and asking again won't change that. The
  games collector doesn't ask for it.
- **hollow**: the archive holds the file, and nothing, or next to nothing, in it was measured. It is to
  be read as missing, not as zeros.
- **partial**: the archive holds the file, and it was measured for part of the game. Its totals are to
  be read as missing, not as a whole game's.
- **flawed**: the archive holds the file, and the part its reason names is wrong. That part is to be
  read as missing, and the rest can be used.

``swish collect audit`` finds the files that belong on the list and the rows that no longer do.

The list has a second part, which swish keeps by itself: ``_listed_gaps.jsonl`` at the top of the
archive of record. The daily run adds a file to it once the file has been asked for on enough different
days and is still missing or incomplete, with how often it asked and what came back. That is the test a
person applies before adding a row to the seed file, so a file listed either way is treated the same.
The file only grows: a line lists a file, and a later line takes it off again, when the NBA has repaired
it. Where both parts name a file, the seed file's row holds.

The database's ops.source_gaps holds both parts. ``swish db seed`` loads the seed file's rows, and
``sync_database``, which every daily run calls, makes the table the whole list again.
"""

import json
import os
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from enum import StrEnum
from functools import cached_property
from typing import Any

from swish.collectors import queries
from swish.collectors.errors import CollectorError
from swish.common import Paths
from swish.db import read_seed, transaction, visit

SEED_FILE = "ops.source_gaps.csv"
_COLUMNS = ("source", "endpoint", "game_id", "game_date", "game", "kind", "reason", "checked_on")


class Kind(StrEnum):
    UNAVAILABLE = "unavailable"
    HOLLOW = "hollow"
    PARTIAL = "partial"
    FLAWED = "flawed"


@dataclass(frozen=True)
class Gap:
    """One row of the list."""

    source: str
    endpoint: str
    game_id: str
    game_date: date
    # The two teams, as a person reads them: CHA at SAC.
    game: str
    kind: Kind
    reason: str
    checked_on: date
    # swish listed it by itself, in the archive's _listed_gaps.jsonl. A person listed the others, in
    # the seed file.
    automatic: bool = False

    @property
    def file(self) -> tuple[str, str, str]:
        return self.source, self.endpoint, self.game_id


@dataclass(frozen=True)
class Gaps:
    """The whole list, by file."""

    rows: tuple[Gap, ...] = ()

    def of(self, source: str, endpoint: str, game_id: str) -> Gap | None:
        """The row for one file of one game, or None when the list has none."""
        return self._by_file.get((source, endpoint, game_id))

    def unavailable(self, source: str, endpoint: str, game_id: str) -> bool:
        """Whether the list says the source has nothing usable for this file."""
        gap = self.of(source, endpoint, game_id)
        return gap is not None and gap.kind is Kind.UNAVAILABLE

    @cached_property
    def _by_file(self) -> dict[tuple[str, str, str], Gap]:
        return {gap.file: gap for gap in self.rows}


def load(paths: Paths) -> Gaps:
    """The whole list: the seed file's rows, and after them the files swish has listed by itself and
    not taken off again. A file both parts name is in it once, as the seed file has it."""
    by_hand = load_seed(paths)
    named = {gap.file for gap in by_hand.rows}
    return Gaps((*by_hand.rows, *(gap for gap in listed(paths) if gap.file not in named)))


def load_seed(paths: Paths) -> Gaps:
    """Read the rows a person listed, from database/seeds. A checkout without the file has none."""
    file = paths.seeds_dir / SEED_FILE
    if not file.is_file():
        return Gaps()
    seed = read_seed(file)
    missing = [column for column in _COLUMNS if column not in seed.columns]
    if missing:
        raise CollectorError(f"{file} needs a column named {missing[0]}.")
    rows: list[Gap] = []
    seen: set[tuple[str, str, str]] = set()
    for number, values in enumerate(seed.rows, start=2):
        row = dict(zip(seed.columns, values, strict=True))
        empty = [column for column in _COLUMNS if not row[column]]
        if empty:
            raise CollectorError(f"{file}, line {number}: {empty[0]} is empty.")
        try:
            gap = Gap(
                source=str(row["source"]),
                endpoint=str(row["endpoint"]),
                game_id=str(row["game_id"]),
                game_date=date.fromisoformat(str(row["game_date"])),
                game=str(row["game"]),
                kind=Kind(str(row["kind"])),
                reason=str(row["reason"]),
                checked_on=date.fromisoformat(str(row["checked_on"])),
            )
        except ValueError as error:
            raise CollectorError(
                f"{file}, line {number}: {error}. A date is written as 2026-11-22, and kind is one of "
                f"{', '.join(Kind)}."
            ) from None
        if gap.file in seen:
            raise CollectorError(f"{file}, line {number}: this file of game {gap.game_id} is listed twice.")
        seen.add(gap.file)
        rows.append(gap)
    return Gaps(tuple(rows))


# The part swish keeps by itself.

_LISTED, _WITHDRAWN = "listed", "withdrawn"


def _lines(paths: Paths) -> list[dict[str, Any]]:
    """Every line of the archive of record's own list, oldest first. In dev that is live's."""
    file = paths.of_record().archive_listed_gaps_file
    try:
        text = file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    lines: list[dict[str, Any]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            raise CollectorError(f"{file}, line {number}: it is not valid JSON.") from None
        if not isinstance(entry, dict) or entry.get("action") not in (_LISTED, _WITHDRAWN):
            raise CollectorError(f'{file}, line {number}: its action is neither "listed" nor "withdrawn".')
        lines.append(entry)
    return lines


def _listed_gap(entry: dict[str, Any], where: str) -> Gap:
    try:
        return Gap(
            source=str(entry["source"]),
            endpoint=str(entry["endpoint"]),
            game_id=str(entry["game_id"]),
            game_date=date.fromisoformat(str(entry["game_date"])),
            game=str(entry["game"]),
            kind=Kind(str(entry["kind"])),
            reason=str(entry["reason"]),
            checked_on=date.fromisoformat(str(entry["checked_on"])),
            automatic=True,
        )
    except (KeyError, ValueError) as error:
        raise CollectorError(f"{where}: {type(error).__name__}: {error}.") from None


def listed(paths: Paths) -> tuple[Gap, ...]:
    """The files swish has listed by itself and not taken off again, in the order they were listed."""
    return tuple(gap for gap, _ in listed_since(paths, None))


def listed_since(paths: Paths, since: datetime | None) -> list[tuple[Gap, datetime]]:
    """The files swish listed by itself at or after ``since`` and has not taken off again, each with
    the time it was listed. With None, every one."""
    file = paths.of_record().archive_listed_gaps_file
    standing: dict[tuple[str, str, str], tuple[Gap, datetime]] = {}
    for number, entry in enumerate(_lines(paths), start=1):
        where = f"{file}, entry {number}"
        try:
            key = (str(entry["source"]), str(entry["endpoint"]), str(entry["game_id"]))
            at = datetime.fromisoformat(str(entry["at"])).astimezone(UTC)
        except (KeyError, ValueError) as error:
            raise CollectorError(f"{where}: {type(error).__name__}: {error}.") from None
        if entry["action"] == _WITHDRAWN:
            standing.pop(key, None)
        else:
            standing[key] = (_listed_gap(entry, where), at)
    return [(gap, at) for gap, at in standing.values() if since is None or at >= since]


def _append(paths: Paths, entry: dict[str, Any]) -> None:
    file = paths.writable(paths.archive_listed_gaps_file)
    file.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
    # One write of one whole line, so a reader never finds half of one.
    descriptor = os.open(file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(descriptor, line.encode("utf-8"))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def list_automatically(paths: Paths, gap: Gap, asked_on: Iterable[date], at: datetime) -> Gap:
    """Add a file to swish's own part of the list, with the days it was asked for. Only the environment
    that keeps the archive of record may."""
    if not paths.keeps_the_record:
        raise CollectorError("Only the live copy adds to the list of known gaps by itself.")
    listed_gap = replace(gap, automatic=True)
    _append(
        paths,
        {
            "action": _LISTED,
            "at": at.astimezone(UTC).isoformat(),
            "source": gap.source,
            "endpoint": gap.endpoint,
            "game_id": gap.game_id,
            "game_date": gap.game_date.isoformat(),
            "game": gap.game,
            "kind": gap.kind.value,
            "reason": gap.reason,
            "checked_on": gap.checked_on.isoformat(),
            "asked_on": [day.isoformat() for day in sorted(asked_on)],
        },
    )
    return listed_gap


def withdraw(paths: Paths, gap: Gap, why: str, at: datetime) -> None:
    """Take a file off swish's own part of the list again, and say why. The line that listed it stays."""
    if not paths.keeps_the_record:
        raise CollectorError("Only the live copy changes the list of known gaps by itself.")
    _append(
        paths,
        {
            "action": _WITHDRAWN,
            "at": at.astimezone(UTC).isoformat(),
            "source": gap.source,
            "endpoint": gap.endpoint,
            "game_id": gap.game_id,
            "why": why,
        },
    )


def sync_database(paths: Paths) -> int:
    """Make ops.source_gaps the whole list: the seed file's rows and the ones swish listed by itself.
    Returns the number of rows. Safe to run at any time."""
    rows = [
        (
            gap.source,
            gap.endpoint,
            gap.game_id,
            gap.game_date,
            gap.game,
            gap.kind.value,
            gap.reason,
            gap.checked_on,
        )
        for gap in load(paths).rows
    ]
    with visit(paths) as db, transaction(db):
        db.execute(queries.DELETE_SOURCE_GAPS)
        for row in rows:
            db.execute(queries.INSERT_SOURCE_GAP, row)
    return len(rows)
