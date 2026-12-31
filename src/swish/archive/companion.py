"""The companion file: the small file beside each archive file that says what it is.

It records the source, the request, the fetch time, the status and a hash of the content, in JSON that
a person can read. The manifest in the database is loaded from these files, so it can always be rebuilt.
"""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from swish.archive.errors import ArchiveError, CompanionMissingError

VERSION: Literal[1] = 1


def _in_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("a time must carry its time zone")
    return value.astimezone(UTC)


UtcTime = Annotated[datetime, AfterValidator(_in_utc)]


class ImportedFrom(BaseModel):
    """Where a file copied in from another environment's archive came from.

    The file and its content are the ones that arrived there. Only its file ID is new, and its pull ID,
    which pointed at that environment's plans, is kept here instead.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    environment: str
    file_id: Annotated[int, Field(ge=1)]
    pull_id: int | None = None
    imported_at: UtcTime
    # The commit of the code that copied it.
    imported_by: str | None = None


class Companion(BaseModel):
    """Everything known about one archive file, apart from its content."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1] = VERSION
    file_id: Annotated[int, Field(ge=1)]
    # Where the file sits, below the archive folder. The companion sits beside it.
    path: str
    source: str
    endpoint: str
    params: dict[str, Any] = {}
    url: str | None = None
    season: str | None = None
    # The date and the game the file is about, when it is about one.
    game_date: date | None = None
    game_id: str | None = None
    label: str | None = None
    fetched_at: UtcTime
    # The time the pull was for, such as a report time or a point on the odds grid.
    slot_at: UtcTime | None = None
    # Why it was pulled: scheduled, repull, backfill, buy_back or manual.
    reason: str | None = None
    # True when it was fetched long after the fact, so the fetch time says nothing about when it was known.
    is_backfill: bool = False
    # The planned pull that produced the file, in ops.pulls. Empty for a file fetched outside a plan.
    pull_id: int | None = None
    http_status: int | None = None
    # Response headers worth keeping, such as the credit counts The Odds API sends.
    headers: dict[str, str] = {}
    # The hash and size of the content exactly as it arrived, before any compression.
    content_hash: str
    content_bytes: Annotated[int, Field(ge=0)]
    compression: Literal["gzip", "none"]
    # Why a collector's check turned the file down. Empty for a file that was kept as good.
    rejected: str | None = None
    # The commit of the code that wrote the file.
    written_by: str | None = None
    # Set on a file copied in from another environment's archive, such as dev's game backfill.
    imported_from: ImportedFrom | None = None

    def to_json(self) -> str:
        # A file saved here has no import to describe, and its companion reads as it always has.
        left_out = {"imported_from"} if self.imported_from is None else set()
        return json.dumps(self.model_dump(mode="json", exclude=left_out), indent=2, ensure_ascii=False) + "\n"


def read_companion(file: Path) -> Companion:
    """Read one companion file. Raises ArchiveError, naming the file, if it can't be read, and
    CompanionMissingError, which is one, if it isn't there."""
    try:
        return Companion.model_validate_json(file.read_bytes())
    except FileNotFoundError as error:
        raise CompanionMissingError(f"The companion file {file} can't be read: {error}") from error
    except (OSError, ValidationError) as error:
        raise ArchiveError(f"The companion file {file} can't be read: {error}") from error
