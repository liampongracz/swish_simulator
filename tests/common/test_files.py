"""Copying a file, putting a new folder in place of an old one, and finding what is only in iCloud."""

import errno
import os
import shutil
import stat
import sys
from pathlib import Path

import pytest

from swish.common import add_lines, clone_file, files, json_line, write_whole


def a_cp(folder: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    """Put a stand-in for `cp` first on the PATH."""
    tool = folder / "cp"
    tool.write_text(f"#!/bin/sh\n{script}\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")


def test_a_file_is_copied_and_one_already_there_is_replaced(tmp_path: Path) -> None:
    source, target = tmp_path / "-source", tmp_path / "target"
    source.write_bytes(b"new")
    clone_file(source, target)
    assert target.read_bytes() == b"new"

    source.write_bytes(b"newer")
    reader = target.open("rb")
    clone_file(source, target)

    # Who had the old file open goes on reading it.
    assert target.read_bytes() == b"newer" and reader.read() == b"new"
    reader.close()
    assert sorted(each.name for each in tmp_path.iterdir()) == ["-source", "target"]


def test_a_folder_is_never_copied_into(tmp_path: Path) -> None:
    (tmp_path / "source").write_bytes(b"x")
    (tmp_path / "folder").mkdir()
    with pytest.raises(IsADirectoryError):
        clone_file(tmp_path / "source", tmp_path / "folder")
    assert list((tmp_path / "folder").iterdir()) == []


@pytest.mark.parametrize("why", [errno.ENOTSUP, errno.EXDEV, errno.EINVAL])
def test_where_no_clone_can_be_made_the_file_is_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, why: int
) -> None:
    (tmp_path / "bin").mkdir()
    a_cp(tmp_path / "bin", monkeypatch, f'echo "cp: target: {os.strerror(why)}" >&2; exit 1')
    (tmp_path / "source").write_bytes(b"x")
    clone_file(tmp_path / "source", tmp_path / "target")
    assert (tmp_path / "target").read_bytes() == b"x"


def test_a_copy_that_fails_is_an_error_and_leaves_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "bin").mkdir()
    # It writes half of the file before the disk is full, and that half goes as well.
    a_cp(tmp_path / "bin", monkeypatch, 'printf half > "$4"; echo "cp: No space left on device" >&2; exit 1')
    monkeypatch.setattr(shutil, "copyfile", lambda *_: pytest.fail("It was tried again byte by byte."))
    (tmp_path / "source").write_bytes(b"new")
    (tmp_path / "target").write_bytes(b"old")

    with pytest.raises(OSError, match=r"can't be copied to .*: cp: No space left on device"):
        clone_file(tmp_path / "source", tmp_path / "target")

    assert (tmp_path / "target").read_bytes() == b"old"
    assert sorted(each.name for each in tmp_path.iterdir()) == ["bin", "source", "target"]


def test_two_programs_that_write_a_file_at_once_leave_one_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "state" / "queue.json"
    write_whole(file, "first")
    replace = Path.replace

    def while_another_writes(staged: Path, target: Path) -> Path:
        """Another program writes the whole file between this one's write and its move."""
        monkeypatch.setattr(Path, "replace", replace)
        write_whole(file, "second")
        assert file.read_text() == "second"
        return replace(staged, target)

    monkeypatch.setattr(Path, "replace", while_another_writes)
    write_whole(file, "third")
    assert file.read_text() == "third"
    assert [each.name for each in file.parent.iterdir()] == ["queue.json"]


def test_a_write_that_fails_leaves_the_file_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "queue.json"
    write_whole(file, "first")

    def full(*_: object, **__: object) -> int:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    with monkeypatch.context() as patched:
        patched.setattr(Path, "replace", full)
        with pytest.raises(OSError, match="space"):
            write_whole(file, "second")
    assert file.read_text() == "first"
    assert [each.name for each in tmp_path.iterdir()] == ["queue.json"]


def test_a_flushed_file_is_on_the_disk_before_it_takes_the_place_of_the_last_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "counter"
    write_whole(file, "1")
    done: list[str] = []
    fsync, replace = os.fsync, Path.replace

    def flushed(handle: int) -> None:
        done.append("folder" if stat.S_ISDIR(os.fstat(handle).st_mode) else "file")
        fsync(handle)

    def replaced(staged: Path, target: Path) -> Path:
        done.append("replaced")
        return replace(staged, target)

    monkeypatch.setattr(os, "fsync", flushed)
    monkeypatch.setattr(Path, "replace", replaced)
    write_whole(file, "2", flushed=True)
    assert (file.read_text(), done) == ("2", ["file", "replaced", "folder"])


def test_a_new_folder_takes_the_place_of_the_last_one(tmp_path: Path) -> None:
    to = tmp_path / "kept"
    for text in ("first", "second"):
        staged = tmp_path / "staged"
        staged.mkdir()
        (staged / "file").write_text(text)
        files.put_in_place(staged, to)
        assert (to / "file").read_text() == text
        assert [each.name for each in tmp_path.iterdir()] == ["kept"]


def test_the_last_folder_is_still_there_if_the_new_one_never_comes(tmp_path: Path) -> None:
    to = tmp_path / "kept"
    to.mkdir()
    (to / "file").write_text("first")
    with pytest.raises(FileNotFoundError):
        files.put_in_place(tmp_path / "never made", to)
    assert (files.aside(to) / "file").read_text() == "first"


def test_files_that_are_only_in_icloud_are_counted_however_macos_marks_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert files.count_only_in_icloud(tmp_path / "not there") == 0
    day = tmp_path / "archive" / "2026-11-19"
    day.mkdir(parents=True)
    for name in ("whole.json.gz", ".DS_Store", ".taken.json.gz.icloud", "marked.json.gz"):
        (day / name).write_bytes(b"x")
    assert files.count_only_in_icloud(tmp_path) == 1

    # macOS 14 and later leave the file's own name, with a mark that Linux has no field for.
    marked = (day / "marked.json.gz").stat().st_ino
    monkeypatch.setattr(files, "is_dataless", lambda found: found.st_ino == marked)
    assert files.count_only_in_icloud(tmp_path) == 2


@pytest.mark.parametrize(
    ("flags", "only_there"), [(0, False), (0x40000000, True), (0x40000020, True), (0x20, False)]
)
def test_the_mark_of_a_file_taken_off_the_disk_is_read_from_its_flags(flags: int, only_there: bool) -> None:
    class Found:
        st_flags = flags

    assert files.is_dataless(Found()) is only_there  # type: ignore[arg-type]


@pytest.mark.skipif(sys.platform == "darwin", reason="a Mac's files have the field")
def test_a_disk_without_such_a_mark_has_every_file(tmp_path: Path) -> None:
    assert files.is_dataless(tmp_path.stat()) is False


def test_lines_are_added_whole_after_half_a_line_and_by_a_drive_that_takes_a_few_bytes_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "state" / "log.jsonl"
    add_lines(file, "one\n")
    with file.open("a") as left:
        left.write('{"cut sho')
    flushed: list[int] = []
    write, flush = os.write, os.fsync
    monkeypatch.setattr(os, "write", lambda handle, data: write(handle, data[:3]))

    def fsync(handle: int) -> None:
        flushed.append(file.stat().st_size)
        flush(handle)

    monkeypatch.setattr(os, "fsync", fsync)
    add_lines(file, "two\nthrée\n")
    assert file.read_text().splitlines() == ["one", '{"cut sho', "two", "thrée"]
    # All of it was on the drive before the call came back.
    assert flushed == [file.stat().st_size]
    add_lines(file, "four\n", flushed=False)
    assert len(flushed) == 1 and file.read_text().endswith("thrée\nfour\n")


def test_a_line_of_a_log_is_read_though_it_was_added_behind_half_a_line() -> None:
    whole = '{"action": "listed", "game": "Montréal at PHI"}'
    found = {"action": "listed", "game": "Montréal at PHI"}
    assert json_line(whole) == json_line(whole + "\n") == found
    assert json_line(whole[:20] + whole) == found
    for cut_short in ("", "\n", whole[:20], "not json", "[1, 2]", "null"):
        assert json_line(cut_short) is None
