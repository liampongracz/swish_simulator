"""Copying a large file quickly, and how much room the disk has."""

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
