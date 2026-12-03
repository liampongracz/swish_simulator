"""What the parser tests share: the saved real files, a database with the seed tables loaded, and a
way to put a file into the archive as a collector would."""

import gzip
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from swish.archive import Archive, Pull, Reply, Saved, load_pending
from swish.common import Paths
from swish.db import load_seeds, migrate, visit
from swish.parsers import seeds
from swish.parsers.names import TeamNames
from swish.parsers.seeds import Venues
from tests.helpers import REPO_ROOT, FakeClock, repo_paths

RAW = REPO_ROOT / "tests" / "fixtures" / "raw"

# The time written on the rows a test loads.
NOW = datetime(2026, 11, 19, 11, 30, tzinfo=UTC)

SCHEDULE_2026 = "nba_live/scheduleleaguev2_2026-27_ten_days"
SCHEDULE_2023 = "nba_stats/scheduleleaguev2_2023-24_twelve_days"


def raw(name: str) -> bytes:
    """One saved real file, such as nba_stats/playerindex_some_players."""
    return gzip.decompress((RAW / f"{name}.json.gz").read_bytes())


def changed(content: bytes, change: Callable[[Any], None]) -> bytes:
    """A saved file with something altered."""
    whole = json.loads(content)
    change(whole)
    return json.dumps(whole).encode()


def database(home: Path) -> Paths:
    """A database with every migration applied and every seed file loaded."""
    paths = repo_paths(home)
    migrate(paths)
    load_seeds(paths)
    return paths


def team_names(paths: Paths) -> TeamNames:
    with visit(paths) as db:
        return seeds.team_names(db)


def venues(paths: Paths) -> Venues:
    with visit(paths) as db:
        return seeds.venues(db)


def save(
    paths: Paths,
    clock: FakeClock,
    endpoint: str,
    content: bytes,
    *,
    source: str = "nba_stats",
    season: str | None = None,
    label: str | None = None,
    params: dict[str, Any] | None = None,
    rejected: str | None = None,
) -> int:
    """Save a file in the archive at the clock's time, with its row in the manifest. Returns its file ID."""
    pull = Pull(source=source, endpoint=endpoint, params=params or {}, season=season, label=label)
    kept = Archive(paths, clock).save(pull, Reply(content=content, extension="json"), rejected=rejected)
    assert isinstance(kept, Saved)
    load_pending(paths)
    return kept.companion.file_id


def rows(paths: Paths, sql: str, *values: Any) -> list[tuple[Any, ...]]:
    with visit(paths) as db:
        return db.execute(sql, list(values)).fetchall()


def statuses(paths: Paths) -> dict[int, tuple[Any, ...]]:
    """Each archive file's parse status, parser, version and note."""
    found = rows(
        paths, "SELECT file_id, parse_status, parser, parser_version, parse_error FROM ops.source_files"
    )
    return {file_id: tuple(rest) for file_id, *rest in found}
