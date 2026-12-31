"""The swish archive commands: look at the archive by hand, and keep the manifest in step."""

import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.archive import Archive, Companion, Pull, Reply, companion_files, read_companion
from swish.cli import app
from swish.common import SwishError
from tests.archive.helpers import GAME_DAY, game_pull, json_reply
from tests.helpers import FakeClock, repo_paths


def a_small_archive(home: Path) -> Archive:
    runner = CliRunner()
    assert runner.invoke(app, ["doctor"]).exit_code == 0
    assert runner.invoke(app, ["db", "migrate"]).exit_code == 0
    archive = Archive(repo_paths(home), FakeClock())
    for endpoint in ("playbyplayv3", "boxscoretraditionalv3"):
        archive.save(game_pull(endpoint), json_reply({"endpoint": endpoint, "rows": list(range(100))}))
    archive.save(
        Pull(
            "nba_injury", "injury_report", {"report": "05_15PM"}, "2025-26", GAME_DAY, label="report-0515PM"
        ),
        Reply(b"%PDF-1.7 a report", "pdf", 200),
    )
    archive.save(game_pull("gamerotation"), Reply(b"{", "json", 200), rejected="not valid JSON")
    return archive


def run(*arguments: str, code: int = 0) -> str:
    """Run one archive command. An error swish raised on purpose is returned as its message."""
    result = CliRunner().invoke(app, ["archive", *arguments])
    assert result.exit_code == code, result.output
    if isinstance(result.exception, SwishError):
        return result.output + str(result.exception)
    return result.output


def test_status_counts_files_by_source_and_endpoint(home: Path) -> None:
    a_small_archive(home)
    output = run("status")
    assert "files        3 kept, 1 rejected" in output
    assert "manifest     0 rows, 4 files waiting to be loaded" in output
    assert "nba_stats/playbyplayv3" in output
    assert "2025-11-18 to 2025-11-18" in output


def test_status_of_an_empty_archive(home: Path) -> None:
    runner = CliRunner()
    assert runner.invoke(app, ["doctor"]).exit_code == 0
    assert runner.invoke(app, ["db", "migrate"]).exit_code == 0
    output = run("status")
    assert "files        0 kept, 0 rejected" in output
    assert "Nothing has been saved yet." in output


def test_sync_loads_the_manifest_and_a_dry_run_changes_nothing(home: Path) -> None:
    a_small_archive(home)
    planned = run("sync", "--dry-run")
    assert "4 files in the archive, 0 already in the manifest." in planned
    assert "4 would be added. Nothing was changed." in planned
    assert "manifest     0 rows" in run("status")

    assert "4 added." in run("sync")
    assert "manifest     4 rows, 0 files waiting to be loaded" in run("status")
    assert "0 added." in run("sync")


def test_ls_lists_every_pull_of_a_game_side_by_side(home: Path) -> None:
    a_small_archive(home)
    listed = run("ls", "--game", "BOS-at-PHI").splitlines()
    assert [line.split()[0] for line in listed] == [
        "nba_stats/boxscoretraditionalv3/2025-26/2025-11-18/BOS-at-PHI_0022500123_20251119T110512Z.json.gz",
        "nba_stats/playbyplayv3/2025-26/2025-11-18/BOS-at-PHI_0022500123_20251119T110512Z.json.gz",
    ]
    assert len(run("ls", "--source", "nba_injury", "--date", "2025-11-18").splitlines()) == 1
    assert "No files match." in run("ls", "--date", "2025-11-19")
    assert "_rejected/nba_stats/gamerotation/" in run("ls", "--rejected")
    assert "2 more. Narrow the search" in run("ls", "--limit", "1")


def test_show_prints_a_file_by_id_or_by_path(home: Path) -> None:
    a_small_archive(home)
    run("sync")
    by_id = run("show", "1", "--lines", "5")
    assert "source        nba_stats" in by_id
    assert 'params        {"GameID": "0022500123"}' in by_id
    assert '"endpoint": "playbyplayv3"' in by_id
    assert "more lines. Pass --lines 0 for all of them." in by_id

    path = "nba_stats/playbyplayv3/2025-26/2025-11-18/BOS-at-PHI_0022500123_20251119T110512Z.json.gz"
    whole = run("show", path, "--lines", "0")
    assert "more lines" not in whole
    assert whole.count("\n") > 100
    assert run("show", path + ".meta.json", "--meta").strip().splitlines()[-1].startswith("compression")

    assert "is a pdf file, which isn't printed" in run("show", "3")
    assert "not valid JSON" in run("show", "4")
    assert "No file has ID 99" in run("show", "99", code=1)
    assert "There is no archive file at nowhere.json.gz" in run("show", "nowhere.json.gz", code=1)


def test_check_passes_a_sound_archive_and_fails_a_changed_file(home: Path) -> None:
    paths = repo_paths(home)
    a_small_archive(home)
    before = run("check")
    assert "4 files with companions, 4 compared with their hashes." in before
    assert "note  4 files aren't in the manifest yet" in before
    assert "Nothing is wrong." in before
    run("sync")

    file = paths.archive / "nba_injury/injury_report/2025-26/2025-11-18/report-0515PM_20251119T110512Z.pdf"
    file.chmod(0o644)
    file.write_bytes(b"%PDF-1.7 another report")
    after = run("check", "--all", code=1)
    assert "FAIL  nba_injury/injury_report/2025-26/2025-11-18/report-0515PM_20251119T110512Z.pdf" in after
    assert "Nothing is wrong." not in after


def test_check_and_sync_go_on_past_a_companion_that_cant_be_read(home: Path) -> None:
    paths = repo_paths(home)
    a_small_archive(home)
    broken = next(iter(companion_files(paths)))
    broken.chmod(0o644)
    broken.write_text("{ not json")

    checked = run("check", code=1)
    assert "3 files with companions, 3 compared with their hashes." in checked
    assert "note  3 files aren't in the manifest yet" in checked
    # Both the check of the files and that of the manifest come upon it, and it is said once.
    assert checked.count("FAIL  ") == 1 and f"FAIL  The companion file {broken} can't be read" in checked

    synced = run("sync", code=1)
    assert "3 added." in synced and f"The companion file {broken} can't be read" in synced


def test_ls_opens_only_the_folders_it_is_asked_for(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a_small_archive(home)
    root = repo_paths(home).archive
    walked: list[str] = []
    walk = os.walk

    def noted(top: Path) -> Iterator[tuple[str, list[str], list[str]]]:
        for step in walk(top):
            walked.append(Path(step[0]).relative_to(root).as_posix())
            yield step

    monkeypatch.setattr("swish.archive.cli.os.walk", noted)
    only = "nba_stats/playbyplayv3/2025-26/2025-11-18"
    [line] = run("ls", "--source", "nba_stats", "--endpoint", "playbyplayv3").splitlines()
    assert line.startswith(f"{only}/")
    assert walked == [".", "nba_stats", "nba_stats/playbyplayv3", "nba_stats/playbyplayv3/2025-26", only]
    # An endpoint is looked for under every source.
    assert run("ls", "--endpoint", "injury_report").startswith("nba_injury/injury_report/")
    assert run("ls", "--rejected", "--season", "2025-26").startswith("_rejected/nba_stats/gamerotation/")


def test_counts_below_nothing_are_refused(home: Path) -> None:
    for arguments in (("ls", "--limit", "-1"), ("check", "--sample", "-1"), ("show", "1", "--lines", "-1")):
        assert CliRunner().invoke(app, ["archive", *arguments]).exit_code == 2


def test_check_reads_each_companion_once(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a_small_archive(home)
    run("sync")
    read: list[Path] = []

    def noted(file: Path) -> Companion:
        read.append(file)
        return read_companion(file)

    monkeypatch.setattr("swish.archive.cli.read_companion", noted)
    assert "Nothing is wrong." in run("check")
    assert sorted(read) == sorted(companion_files(repo_paths(home)))


def test_show_refuses_a_file_that_isnt_in_the_archive_it_looks_in(home: Path) -> None:
    a_small_archive(home)
    file = next(iter(companion_files(repo_paths(home))))
    elsewhere = home / "copies"
    elsewhere.mkdir()
    for name in (file.name, file.name.removesuffix(".meta.json")):
        shutil.copyfile(file.with_name(name), elsewhere / name)
    refused = run("show", str(elsewhere / file.name), code=1)
    assert "isn't in the archive at" in refused and "Only a file in the archive can be shown." in refused
    # A digit of another kind is no file ID.
    assert "There is no archive file at \u00b2" in run("show", "\u00b2", code=1)
