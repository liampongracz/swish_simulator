"""Step C2's first pass condition: a process killed in the middle of a pull leaves no partial file."""

import gzip
import subprocess
import sys
from pathlib import Path

from swish.archive import (
    Archive,
    Saved,
    check_files,
    companion_files,
    load_pending,
    problem_with,
    read_companion,
)
from swish.archive.layout import COMPANION_SUFFIX
from swish.common import Environment, Paths
from swish.db import migrate, visit
from tests.archive import killed_saves
from tests.archive.helpers import game_pull, json_reply
from tests.helpers import REPO_ROOT

WHOLE = json_reply(killed_saves.BIG).content


def archive_names(paths: Paths) -> list[Path]:
    """Every file that has a name in the archive, leaving out the archive's own bookkeeping."""
    own = {paths.archive_staging, paths.archive_pending}
    return sorted(
        file
        for file in paths.archive.rglob("*")
        if file.is_file() and file.parent != paths.archive and not own & set(file.parents)
    )


def test_a_save_killed_at_any_step_leaves_no_partial_file(tmp_path: Path) -> None:
    base = tmp_path / "homes"
    base.mkdir()
    ran = subprocess.run(
        [sys.executable, "-m", "tests.archive.killed_saves", str(base)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert ran.returncode == 0, ran.stderr
    survived = int(ran.stdout)
    # The save makes a few dozen calls, and the run was killed before each one of them in turn.
    assert survived > 20

    left_without_companion = 0
    for count in range(1, survived + 1):
        paths = Paths(environment=Environment.TEST, home=base / str(count), checkout=REPO_ROOT)
        companions = [read_companion(file) for file in companion_files(paths)]

        # Whatever has a name in the archive is whole: it unzips to exactly what was fetched.
        for file in archive_names(paths):
            if not file.name.endswith(COMPANION_SUFFIX):
                assert gzip.decompress(file.read_bytes()) == WHOLE, f"killed at call {count}: {file}"
        # Every companion has its file, and the file matches the hash the companion holds.
        for companion in companions:
            assert problem_with(paths, companion) is None, f"killed at call {count}"
        # The save that finished before the kill is untouched. The killed one is there whole or not at all.
        assert [companion.endpoint for companion in companions] in (
            ["playbyplayv3"],
            ["boxscoretraditionalv3", "playbyplayv3"],
        ), f"killed at call {count}"
        if count == survived:
            assert len(companions) == 2
        data_files = [file for file in archive_names(paths) if not file.name.endswith(COMPANION_SUFFIX)]
        left_without_companion += len(data_files) - len(companions)

        # The next run carries on: it saves the file again, and the manifest loads with no trouble.
        for folder in paths.data_folders:
            folder.mkdir(parents=True, exist_ok=True)
        again = Archive(paths).save(game_pull("boxscoretraditionalv3"), json_reply(killed_saves.BIG))
        assert isinstance(again, Saved)
        assert again.companion.file_id not in {companion.file_id for companion in companions}
        assert check_files(paths, sample=None).problems == []
        if count % 10 == 0 or count == survived:
            migrate(paths)
            load_pending(paths)
            with visit(paths) as db:
                [(rows,)] = db.execute("SELECT count(*) FROM ops.source_files").fetchall()
            assert rows == len(list(companion_files(paths)))

    # A kill between the two links leaves a whole file with no companion. That is one step of them all.
    # The manifest never sees such a file, and `swish archive check` reports it.
    assert left_without_companion == 1
