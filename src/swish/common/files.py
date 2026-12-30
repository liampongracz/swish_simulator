"""Copying a large file quickly, how much room the disk has, and files iCloud Drive took off it."""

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
