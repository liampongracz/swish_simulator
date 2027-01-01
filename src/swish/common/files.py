"""Copying a large file quickly, writing a small one whole, adding whole lines to one, putting a whole new
folder in place of an old one, how much room the disk has, and files iCloud Drive took off it."""

import errno
import fcntl
import json
import os
import shutil
import subprocess
import sys
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any

# What `cp` says where the file system can't make a clone. Anything else it says is a real failure. Some
# disks that aren't the Mac's own kind may call it an invalid argument. If the files are what is wrong, the
# ordinary copy fails as well, and says why.
_NO_CLONES = tuple(os.strerror(code) for code in (errno.ENOTSUP, errno.EXDEV, errno.EINVAL))


def _cloned(source: Path, target: Path) -> bool:
    """Clone one file. Returns False where a clone can't be made here, and raises OSError if it failed."""
    command = ["cp", "-c"] if sys.platform == "darwin" else ["cp", "--reflink=auto"]
    try:
        done = subprocess.run(
            [*command, "--", str(source), str(target)],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
    except OSError:
        return False
    if done.returncode == 0:
        return True
    if any(words in done.stderr for words in _NO_CLONES):
        return False
    said = done.stderr.strip() or f"cp ended with code {done.returncode}"
    raise OSError(f"{source} can't be copied to {target}: {said}")


def clone_file(source: Path, target: Path) -> None:
    """Copy ``source`` to ``target``, as a clone where the file system can make one.

    On the Mac's file system a clone takes moments and no extra space until the two files differ, however
    large the file is. Where a clone can't be made, such as across two disks, this is an ordinary copy.
    A file already at ``target`` is replaced once the copy is whole, and stays if it fails. Raises OSError
    if it does, as on a full disk. The caller checks ``target`` with ``Paths.writable`` first.
    """
    if target.is_dir():
        raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), str(target))
    staged = target.with_name(f"{target.name}.{uuid.uuid4().hex}.part")
    try:
        if not _cloned(source, staged):
            shutil.copyfile(source, staged)
        staged.replace(target)
    finally:
        staged.unlink(missing_ok=True)


def flush_folder(folder: Path, *, drive_too: bool = False) -> None:
    """Flush a folder's list of names to disk. Not every file system allows it, and it is only a help.

    On a Mac this hands the data to the drive, which may still write it in an order of its own. With
    ``drive_too`` the drive is asked to write down everything it was handed so far, so nothing written
    after this can outlive what came before it. That takes some milliseconds more.
    """
    with suppress(OSError):
        handle = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(handle)
            if drive_too and sys.platform == "darwin":
                fcntl.fcntl(handle, fcntl.F_FULLFSYNC)
        finally:
            os.close(handle)


def write_whole(file: Path, text: str, *, flushed: bool = False) -> None:
    """Put ``text`` in ``file``, whole or not at all, in place of what it held. A reader never sees half of
    it, and a write that fails, as on a full disk, leaves the file as it was and raises OSError.

    It is written beside the file first, under a name of its own, so two programs that write the same file
    at once never write into each other's. With ``flushed`` it is on the drive before this returns, for a
    file that must not fall behind what is written after it when the power goes. The caller checks ``file``
    with ``Paths.writable`` first.
    """
    file.parent.mkdir(parents=True, exist_ok=True)
    staged = file.with_name(f"{file.name}.{uuid.uuid4().hex}.tmp")
    try:
        with staged.open("w", encoding="utf-8") as handle:
            handle.write(text)
            if flushed:
                handle.flush()
                os.fsync(handle.fileno())
        staged.replace(file)
    finally:
        staged.unlink(missing_ok=True)
    if flushed:
        flush_folder(file.parent, drive_too=True)


def add_lines(file: Path, text: str, *, flushed: bool = True) -> None:
    """Add ``text``, one or more whole lines, to the end of ``file``, which is made if it isn't there.

    Programs that add to the same file at once wait for each other, so they never mix their lines. Half a
    line left by a program that lost power is ended first, so that what is added stands alone. With
    ``flushed`` the lines are on the drive before this returns. Raises OSError when they can't all be
    written, as on a full disk. The caller checks ``file`` with ``Paths.writable`` first.
    """
    file.parent.mkdir(parents=True, exist_ok=True)
    is_new = not file.exists()
    handle = os.open(file, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        size = os.fstat(handle).st_size
        if size and os.pread(handle, 1, size - 1) != b"\n":
            text = "\n" + text
        # A write to a drive that is nearly full may take only part of what it is given.
        left = text.encode("utf-8")
        while left:
            left = left[os.write(handle, left) :]
        if flushed:
            os.fsync(handle)
    finally:
        os.close(handle)
    if flushed and is_new:
        flush_folder(file.parent)


def json_line(line: str) -> dict[str, Any] | None:
    """The JSON object that a line of a log holds, or None when the line was cut short.

    A program that lost power can leave half a line, and the next one may have added its own straight
    behind it. So when a line can't be read whole, what starts at a later brace may still be a whole one.
    """
    start = line.find("{")
    while start >= 0:
        try:
            found = json.loads(line[start:])
        except ValueError:
            start = line.find("{", start + 1)
        else:
            return found if isinstance(found, dict) else None
    return None


# What the name of a folder ends in while a new one takes its place.
ASIDE = ".old"


def aside(folder: Path) -> Path:
    """Where the last copy of a folder waits while a new one takes its place."""
    return folder.with_name(f"{folder.name}{ASIDE}")


def put_in_place(staged: Path, to: Path) -> None:
    """Move a whole new copy of a folder to where the last one is. The last one is deleted only once the
    new one is there, so a stop in the middle leaves one or the other.

    The caller checks ``to`` with ``Paths.writable`` first.
    """
    last = aside(to)
    if to.exists():
        if last.exists():
            shutil.rmtree(last)
        to.replace(last)
    staged.replace(to)
    if last.exists():
        shutil.rmtree(last)


def free_gb(folder: Path) -> float:
    """How many gigabytes are free on the disk that holds ``folder``."""
    return shutil.disk_usage(folder).free / 1e9


_PLACEHOLDER = ".icloud"
# The mark macOS puts on a file whose content isn't on the disk. Python's `stat` has no name for it.
_DATALESS = 0x40000000


def icloud_placeholder(file: Path) -> Path:
    """The hidden file that stands in for ``file`` while only iCloud holds its content.

    With "Optimize Mac Storage" on, macOS takes files that haven't been used off the disk. Up to macOS
    13 it leaves ``.name.icloud`` in place of ``name``. Later versions keep the name and the size, and
    download the content when the file is read. ``is_dataless`` tells those apart.
    """
    return file.with_name(f".{file.name}{_PLACEHOLDER}")


def is_dataless(found: os.stat_result) -> bool:
    """Whether a file's content is only in iCloud, though its name and its size are here. That is how
    macOS 14 and later take a file off the disk. Reading it downloads it, which needs the network."""
    return bool(getattr(found, "st_flags", 0) & _DATALESS)


def _only_in_icloud(entry: "os.DirEntry[str]") -> bool:
    if entry.name.startswith(".") and entry.name.endswith(_PLACEHOLDER):
        return True
    try:
        return is_dataless(entry.stat(follow_symlinks=False))
    except FileNotFoundError:
        return False


def count_only_in_icloud(folder: Path) -> int:
    """How many files under ``folder`` are only in iCloud. None are in a folder that isn't there."""
    count = 0
    waiting = [folder]
    while waiting:
        try:
            with os.scandir(waiting.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        waiting.append(Path(entry.path))
                    else:
                        count += _only_in_icloud(entry)
        except (FileNotFoundError, NotADirectoryError):
            continue
    return count
