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
"""

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from functools import cached_property

from swish.collectors.errors import CollectorError
from swish.common import Paths
from swish.db import read_seed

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
    """Read the list from database/seeds. A checkout without the file has an empty list."""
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
