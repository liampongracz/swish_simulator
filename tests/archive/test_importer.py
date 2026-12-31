"""Importing dev's archive into live: copies only, new IDs, every file checked, and safe to run again."""

import gzip
import hashlib
import os
from datetime import timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.archive import (
    Archive,
    ArchiveError,
    Companion,
    Pull,
    Reply,
    Saved,
    check_files,
    companion_files,
    problem_with,
    read_companion,
    read_content,
    writer,
)
from swish.archive.importer import ArchiveImportError, read_record, run, survey
from swish.archive.writer import highest_file_id
from swish.cli import app
from swish.common import Environment, Paths, WrongEnvironmentError
from tests.archive.helpers import GAME_DAY, game_pull, json_reply
from tests.helpers import FakeClock, repo_paths


def snapshot(folder: Path) -> dict[str, tuple[str, float, int]]:
    """Every file below a folder with its hash, change time and mode, to show nothing was touched."""
    found: dict[str, tuple[str, float, int]] = {}
    for root, _folders, names in os.walk(folder):
        for name in names:
            file = Path(root, name)
            status = file.stat()
            digest = hashlib.sha256(file.read_bytes()).hexdigest()
            found[file.relative_to(folder).as_posix()] = (digest, status.st_mtime, status.st_mode)
    return found


def dev_archive(home: Path, clock: FakeClock) -> Paths:
    """A dev archive with game files, a report, a file a check turned down and one with a pull ID."""
    dev = repo_paths(home, Environment.DEV)
    archive = Archive(dev, clock)
    for endpoint in ("playbyplayv3", "boxscoretraditionalv3", "gamerotation"):
        archive.save(game_pull(endpoint), json_reply({"endpoint": endpoint, "rows": list(range(50))}))
        clock.advance(2)
    archive.save(
        Pull(
            "nba_injury", "injury_report", {"report": "05_15PM"}, "2025-26", GAME_DAY, label="report-0515PM"
        ),
        Reply(b"%PDF-1.7 a report", "pdf", 200),
    )
    clock.advance(2)
    archive.save(game_pull("boxscorematchupsv3"), Reply(b"{", "json", 200), rejected="not valid JSON")
    clock.advance(2)
    archive.save(game_pull("boxscorehustlev2", pull_id=77, reason="repull"), json_reply({"hustle": 1}))
    return dev


def live_archive(home: Path, clock: FakeClock, files: int = 4) -> Paths:
    """A live archive whose IDs overlap dev's: files about another day."""
    live = repo_paths(home)
    archive = Archive(live, clock)
    for number in range(files):
        archive.save(
            Pull(
                "nba_lineups",
                "daily_lineups",
                {"date": f"2025112{number}"},
                "2025-26",
                GAME_DAY + timedelta(3),
            ),
            json_reply({"lineups": number}),
        )
        clock.advance(2)
    return live


def every(paths: Paths) -> list[Companion]:
    return [read_companion(file) for file in companion_files(paths)]


def test_a_dry_run_counts_the_files_and_writes_nothing(home: Path) -> None:
    clock = FakeClock()
    dev = dev_archive(home, clock)
    live = live_archive(home, clock)
    before = snapshot(live.data)

    report = run(_reading(dev), live, clock, dry_run=True)

    assert len(report.survey.to_copy) == 6
    assert report.survey.stored_bytes == sum(
        (dev.archive / companion.path).stat().st_size for companion in every(dev)
    )
    names = {group.name: tally.files for group, tally in report.survey.groups.items()}
    assert names["nba_stats/boxscorematchupsv3 (rejected)"] == 1
    assert names["nba_injury/injury_report"] == 1
    assert snapshot(live.data) == before


def _reading(paths: Paths) -> Paths:
    """Another environment's paths, as the live copy reads them: nothing can be written through them."""
    return Paths(environment=paths.environment, home=paths.home, checkout=paths.checkout, read_only=True)


def test_every_file_is_copied_with_a_new_id_and_dev_is_left_as_it_was(home: Path) -> None:
    clock = FakeClock()
    dev = dev_archive(home, clock)
    live = live_archive(home, clock)
    dev_before = snapshot(dev.data)
    live_ids = {companion.file_id for companion in every(live)}

    report = run(_reading(dev), live, clock, commit="abc123")

    assert report.copied == 6 and not report.damaged
    assert snapshot(dev.data) == dev_before
    copied = [companion for companion in every(live) if companion.imported_from is not None]
    assert len(copied) == 6
    by_old = {companion.imported_from.file_id: companion for companion in copied if companion.imported_from}
    olds = {companion.file_id: companion for companion in every(dev)}
    assert set(by_old) == set(olds)
    for old_id, here in by_old.items():
        there = olds[old_id]
        # Only the ID and the pull ID change. The file is the same, byte for byte.
        assert here.model_dump(exclude={"file_id", "pull_id", "imported_from"}) == there.model_dump(
            exclude={"file_id", "pull_id", "imported_from"}
        )
        assert here.file_id not in live_ids and here.pull_id is None
        assert here.imported_from is not None
        assert (here.imported_from.environment, here.imported_from.pull_id) == ("dev", there.pull_id)
        assert here.imported_from.imported_by == "abc123"
        assert (live.archive / here.path).read_bytes() == (dev.archive / there.path).read_bytes()
        assert problem_with(live, here) is None
        assert read_content(live, here) == read_content(dev, there)
    # The pull ID that pointed at dev's plans is kept where it came from.
    assert by_old[6].imported_from is not None and by_old[6].imported_from.pull_id == 77
    # The new IDs keep the order the files were first saved in, after live's own.
    assert [by_old[old].file_id for old in sorted(by_old)] == sorted(c.file_id for c in copied)
    assert min(c.file_id for c in copied) > max(live_ids)
    assert highest_file_id(live) == max(c.file_id for c in copied)
    record = read_record(live.archive_import_record(Environment.DEV))
    assert {line.from_id: line.to_id for line in record.values()} == {
        old: here.file_id for old, here in by_old.items()
    }
    # The rejected file stays rejected, under _rejected.
    rejected = [companion for companion in copied if companion.rejected]
    assert len(rejected) == 1 and rejected[0].path.startswith("_rejected/")


def test_run_again_it_copies_nothing_twice(home: Path) -> None:
    clock = FakeClock()
    dev = dev_archive(home, clock)
    live = live_archive(home, clock)
    run(_reading(dev), live, clock)
    after_first = snapshot(live.archive)

    again = run(_reading(dev), live, clock)

    assert again.copied == 0 and again.survey.imported == 6 and not again.survey.to_copy
    assert snapshot(live.archive) == after_first


def test_a_file_live_already_holds_is_recorded_and_not_copied(home: Path) -> None:
    clock = FakeClock()
    dev = dev_archive(home, clock)
    live = live_archive(home, clock)
    # Live fetched the same box score itself, later, and got the same answer.
    clock.advance(3600)
    same = Archive(live, clock).save(
        game_pull("boxscoretraditionalv3"),
        json_reply({"endpoint": "boxscoretraditionalv3", "rows": list(range(50))}),
    )

    report = run(_reading(dev), live, clock)

    assert report.copied == 5 and report.recorded_same == 1
    lines = read_record(live.archive_import_record(Environment.DEV)).values()
    assert isinstance(same, Saved)
    assert [line.to_id for line in lines if line.how == "same_as"] == [same.companion.file_id]
    assert len([c for c in every(live) if c.endpoint == "boxscoretraditionalv3"]) == 1


def test_a_stopped_import_is_finished_with_the_ids_it_gave(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    dev = dev_archive(home, clock)
    live = live_archive(home, clock)
    real = Archive.copy_in
    calls = 0

    def stops_on_the_third(self: Archive, companion, source_file):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        if calls == 3:
            # Killed after the record line was written and before the file was copied.
            raise KeyboardInterrupt
        return real(self, companion, source_file)

    monkeypatch.setattr(Archive, "copy_in", stops_on_the_third)
    with pytest.raises(KeyboardInterrupt):
        run(_reading(dev), live, clock)
    monkeypatch.setattr(Archive, "copy_in", real)
    given = {
        line.from_id: line.to_id for line in read_record(live.archive_import_record(Environment.DEV)).values()
    }
    assert len(given) == 3

    report = run(_reading(dev), live, clock)

    assert report.finished == 1 and report.copied == 3
    copied = [c for c in every(live) if c.imported_from is not None]
    assert len(copied) == 6 == len({c.file_id for c in copied})
    for companion in copied:
        assert companion.imported_from is not None
        if companion.imported_from.file_id in given:
            assert companion.file_id == given[companion.imported_from.file_id]


def test_a_dev_file_that_no_longer_matches_its_hash_is_not_copied(home: Path) -> None:
    clock = FakeClock()
    dev = dev_archive(home, clock)
    live = live_archive(home, clock)
    damaged = next(c for c in every(dev) if c.endpoint == "gamerotation")
    file = dev.archive / damaged.path
    file.chmod(0o644)
    file.write_bytes(gzip.compress(b'{"changed": true}'))

    report = run(_reading(dev), live, clock)

    assert report.copied == 5
    assert len(report.damaged) == 1 and damaged.path in report.damaged[0]
    assert not (live.archive / damaged.path).exists()
    assert damaged.file_id not in read_record(live.archive_import_record(Environment.DEV))


def test_a_different_file_at_the_same_place_is_left_alone(home: Path) -> None:
    clock = FakeClock()
    dev = dev_archive(home, clock)
    live = live_archive(home, clock)
    taken = next(c for c in every(dev) if c.endpoint == "playbyplayv3")
    there = live.archive / taken.path
    there.parent.mkdir(parents=True, exist_ok=True)
    there.write_bytes(b"something else")

    report = run(_reading(dev), live, clock)

    assert report.copied == 5
    assert any(taken.path in problem for problem in report.survey.problems)
    assert there.read_bytes() == b"something else"


def test_the_other_archive_must_be_read_only_and_one_import_runs_at_a_time(home: Path) -> None:
    clock = FakeClock()
    dev = dev_archive(home, clock)
    live = live_archive(home, clock)
    with pytest.raises(ArchiveImportError, match="can't write"):
        run(dev, live, clock)
    with pytest.raises(WrongEnvironmentError):
        Archive(_reading(dev), clock)

    import fcntl

    lock = live.archive_import_lock_file
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with pytest.raises(ArchiveImportError, match="Another import"):
            run(_reading(dev), live, clock)


def test_the_survey_reads_only_the_files_asked_for(home: Path) -> None:
    clock = FakeClock()
    dev = dev_archive(home, clock)
    live = live_archive(home, clock)
    found = survey(_reading(dev), live, only_source="nba_injury")
    assert [companion.endpoint for companion, _ in found.to_copy] == ["injury_report"]


def test_the_command_runs_only_where_the_archive_of_record_is(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    assert runner.invoke(app, ["doctor"]).exit_code == 0
    assert runner.invoke(app, ["db", "migrate"]).exit_code == 0
    clock = FakeClock()
    dev_archive(home, clock)
    test = repo_paths(home)
    monkeypatch.setattr("swish.archive.cli.new_clock", lambda: clock)

    planned = runner.invoke(app, ["archive", "import", "--from", "dev", "--dry-run"])
    assert planned.exit_code == 0, planned.output
    assert "To copy: 6 files" in planned.output
    assert "This was a dry run. Nothing was written." in planned.output
    assert not test.archive_import_record(Environment.DEV).exists()

    done = runner.invoke(app, ["archive", "import", "--from", "dev"])
    assert done.exit_code == 0, done.output
    assert "Copied 6 files" in done.output
    assert "Added 6 files to the manifest." in done.output
    assert "Nothing in the dev archive was changed." in done.output
    checked = runner.invoke(app, ["archive", "check", "--all"])
    assert checked.exit_code == 0, checked.output
    assert "no companion" not in checked.output

    again = runner.invoke(app, ["archive", "import", "--from", "dev"])
    assert again.exit_code == 0, again.output
    assert "Imported by an earlier run: 6 files." in again.output
    assert "Nothing to copy." in again.output

    same = runner.invoke(app, ["archive", "import", "--from", "test"])
    assert same.exit_code == 2

    monkeypatch.setenv("SWISH_ENV", "dev")
    refused = runner.invoke(app, ["archive", "import", "--from", "live"])
    assert refused.exit_code == 2
    assert "only the live copy writes it" in refused.output


# What an import that was stopped, or an archive with something wrong in it, leaves for the next one.


def rewrite(file: Path, companion: Companion) -> None:
    file.chmod(0o644)
    file.write_text(companion.to_json())


def test_a_copy_that_reached_the_disk_damaged_never_gets_its_name(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    dev = dev_archive(home, clock)
    live = live_archive(home, clock)
    write = writer._write_whole

    def damaged(file: Path, data: bytes, mode: int = 0o444) -> None:
        write(file, data[:-1] if file.suffix == ".data" else data, mode)

    monkeypatch.setattr(writer, "_write_whole", damaged)
    with pytest.raises(ArchiveError, match="isn't the same once it is written to this disk"):
        run(_reading(dev), live, clock)
    monkeypatch.undo()
    assert not [companion for companion in every(live) if companion.imported_from is not None]
    assert list(live.archive_staging.iterdir()) == []

    # The next run finds nothing in its way, and nothing is taken for copied that isn't.
    again = run(_reading(dev), live, clock)
    assert (again.finished, again.copied, again.survey.problems) == (1, 5, [])
    assert check_files(live, sample=None).problems == []


def test_a_full_disk_stops_an_import_and_the_next_finishes_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    dev = dev_archive(home, clock)
    live = live_archive(home, clock)
    write = os.write

    def full(handle: int, data: bytes) -> int:
        if len(data) > 100 and b'"from_id"' not in bytes(data):
            raise OSError(28, "No space left on device")
        return write(handle, data)

    monkeypatch.setattr(os, "write", full)
    with pytest.raises(OSError, match="No space left"):
        run(_reading(dev), live, clock)
    monkeypatch.undo()
    assert list(live.archive_staging.iterdir()) == []
    again = run(_reading(dev), live, clock)
    assert again.finished + again.copied == 6 and check_files(live, sample=None).problems == []


def test_a_companion_without_its_file_is_named_and_the_rest_are_copied(home: Path) -> None:
    clock = FakeClock()
    dev = dev_archive(home, clock)
    live = live_archive(home, clock)
    taken = next(c for c in every(dev) if c.endpoint == "playbyplayv3")
    there = live.archive / f"{taken.path}.meta.json"
    there.parent.mkdir(parents=True, exist_ok=True)
    there.write_text(taken.model_copy(update={"file_id": 900}).to_json())

    report = run(_reading(dev), live, clock)

    assert report.copied == 5
    [problem] = report.survey.problems
    assert problem.startswith(f"Not copied: {taken.path} has a companion here already")
    assert not (live.archive / taken.path).exists()
    assert taken.file_id not in read_record(live.archive_import_record(Environment.DEV))


def test_two_files_there_with_one_id_are_named_and_only_the_first_is_copied(home: Path) -> None:
    clock = FakeClock()
    dev = dev_archive(home, clock)
    live = live_archive(home, clock)
    first, second = (
        next(file for file in companion_files(dev) if endpoint in file.parts)
        for endpoint in ("gamerotation", "playbyplayv3")
    )
    one, other = read_companion(first), read_companion(second)
    rewrite(second, other.model_copy(update={"file_id": one.file_id}))

    report = run(_reading(dev), live, clock)

    assert report.copied == 5
    [problem] = report.survey.problems
    assert problem == f"Not copied: {other.path} has dev file ID {one.file_id}, which {one.path} has too."
    # The same after the first has been imported.
    again = run(_reading(dev), live, clock)
    assert (again.survey.imported, again.survey.problems) == (5, [problem])


def test_a_companion_here_that_cant_be_read_doesnt_end_the_survey(home: Path) -> None:
    clock = FakeClock()
    dev = dev_archive(home, clock)
    live = live_archive(home, clock)
    run(_reading(dev), live, clock)
    # One that was imported, and one in a folder where a new file might already be.
    imported = next(file for file in companion_files(live) if "playbyplayv3" in file.parts)
    imported.chmod(0o644)
    imported.write_text("{ not json")
    beside = next(file for file in companion_files(live) if "gamerotation" in file.parts)
    beside.chmod(0o644)
    beside.write_text("{ not json")
    clock.advance(60)
    Archive(dev, clock).save(game_pull("gamerotation"), json_reply({"another": "pull"}))

    found = survey(_reading(dev), live)

    assert found.imported == 4 and not found.to_copy
    assert len(found.problems) == 3
    assert all(each.startswith("Not copied: ") and "can't be read" in each for each in found.problems)


def test_a_file_under_another_id_than_the_record_gives_is_named(home: Path) -> None:
    clock = FakeClock()
    dev = dev_archive(home, clock)
    live = live_archive(home, clock)
    run(_reading(dev), live, clock)
    changed = next(file for file in companion_files(live) if "playbyplayv3" in file.parts)
    here = read_companion(changed)
    rewrite(changed, here.model_copy(update={"file_id": 900}))
    [problem] = survey(_reading(dev), live).problems
    assert (
        f"The record gives it file ID {here.file_id} here, and its companion here has file ID 900" in problem
    )


def test_an_import_run_again_lists_the_files_a_stopped_one_left_off_the_manifest(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    assert runner.invoke(app, ["doctor"]).exit_code == 0
    assert runner.invoke(app, ["db", "migrate"]).exit_code == 0
    clock = FakeClock()
    dev = dev_archive(home, clock)
    here = repo_paths(home)
    monkeypatch.setattr("swish.archive.cli.new_clock", lambda: clock)
    # Killed once every file was copied: five wait for their rows, and one was never put in the queue.
    run(_reading(dev), here, clock)
    next(here.archive_pending.iterdir()).unlink()

    again = runner.invoke(app, ["archive", "import", "--from", "dev"])

    assert again.exit_code == 0, again.output
    assert "Nothing to copy." in again.output and "Added 6 files to the manifest." in again.output
    assert list(here.archive_pending.iterdir()) == []
    assert "to the manifest" not in runner.invoke(app, ["archive", "import", "--from", "dev"]).output
