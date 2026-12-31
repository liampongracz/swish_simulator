"""Copying a large file quickly, putting a whole new folder in place of an old one, how much room the disk
has, and files iCloud Drive took off it."""

import os
import shutil
import subprocess
import sys
from pathlib import Path


def clone_file(source: Path, target: Path) -> None:
    """Copy ``source`` to ``target``, as a clone where the file system can make one.

    On the Mac's file system a clone takes moments and no extra space until the two files differ, however
    large the file is. Where a clone can't be made, such as across two disks, this is an ordinary copy.
    The caller checks ``target`` with ``Paths.writable`` first.
    """
    command = ["cp", "-c"] if sys.platform == "darwin" else ["cp", "--reflink=auto"]
    try:
        done = subprocess.run([*command, str(source), str(target)], capture_output=True, check=False)
    except OSError:
        done = None
    if done is None or done.returncode != 0:
        shutil.copyfile(source, target)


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


def icloud_placeholder(file: Path) -> Path:
    """The hidden file that stands in for ``file`` while only iCloud holds its content.

    With "Optimize Mac Storage" on, macOS takes files that haven't been used off the disk. Up to macOS
    13 it leaves ``.name.icloud`` in place of ``name``. Later versions keep the name and the size, and
    download the content when the file is read, so there no program has to know.
    """
    return file.with_name(f".{file.name}{_PLACEHOLDER}")


def count_icloud_placeholders(folder: Path) -> int:
    """How many files under ``folder`` are only in iCloud. None are in a folder that isn't there."""
    return sum(
        name.startswith(".") and name.endswith(_PLACEHOLDER)
        for _, _, names in os.walk(folder)
        for name in names
    )
