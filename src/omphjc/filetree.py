"""Walks over directory trees that never follow symbolic links, and the search
for a file in the directories above a path."""

import os
import sys
from collections.abc import Collection
from fnmatch import fnmatch
from pathlib import Path

# Whether adding, removing or renaming an entry moves its folder's st_ctime. On
# Windows st_ctime holds the creation time
# (https://docs.python.org/3/library/os.html#os.stat_result.st_ctime), and
# sys.platform is "win32" on every Windows build, 64-bit x86 and ARM included
# (https://github.com/python/cpython/blob/v3.12.0/PC/pyconfig.h#L321-L325).
CHANGES_MOVE_CTIME = sys.platform != "win32"

# Hidden files and folders, whose names start with "." and which ls leaves out
# unless asked (https://pubs.opengroup.org/onlinepubs/9699919799/utilities/ls.html).
# Systems and editors write them beside a user's files, as the Finder of macOS
# writes .DS_Store and vim its swap files; they hold none of the user's data.
HIDDEN_NAME_PATTERNS = (".*",)


def latest_change_ns(path: Path) -> int:
    """Return the latest ``ctime`` of `path` and of every folder in it, in ns.

    Adding, removing or renaming an entry changes the folder that holds it,
    so the folders alone show such changes. Editing a file in place changes
    only the file, and the function does not read the files. Symbolic links
    are not followed.
    """
    latest = path.lstat().st_ctime_ns
    if path.is_symlink() or not path.is_dir():
        return latest
    folders = [os.fspath(path)]
    while folders:
        with os.scandir(folders.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    latest = max(latest, entry.stat(follow_symlinks=False).st_ctime_ns)
                    folders.append(entry.path)
    return latest


def tree_files(path: Path, excluded_patterns: Collection[str] = ()) -> list[Path]:
    """Return the files under the directory `path`, sorted.

    A file or folder whose name matches one of `excluded_patterns`, glob
    patterns such as ``"*.pkl"``, is left out with everything in it.

    Raises
    ------
    ValueError
        If the tree holds a symbolic link that is not left out.
    """
    files = []
    folders = [path]
    while folders:
        with os.scandir(folders.pop()) as entries:
            for entry in entries:
                if any(fnmatch(entry.name, pattern) for pattern in excluded_patterns):
                    continue
                if entry.is_symlink():
                    raise ValueError(
                        f"{entry.path} is a symbolic link. Replace it with the file "
                        "or directory that it points to."
                    )
                if entry.is_dir():
                    folders.append(Path(entry.path))
                else:
                    files.append(Path(entry.path))
    return sorted(files)


def tree_size(path: str | os.PathLike[str]) -> int:
    """Return the bytes held by the files under `path`; links are not followed."""
    total = 0
    folders = [os.fspath(path)]
    while folders:
        with os.scandir(folders.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    folders.append(entry.path)
                else:
                    total += entry.stat(follow_symlinks=False).st_size
    return total


def find_enclosing_dir(path: Path, file_name: str) -> Path | None:
    """Return the nearest directory, from `path` upwards, that holds `file_name`.

    `path` is looked at first, then each directory above it, as git looks
    for the ``.git`` of a repository. The result is None when none of them
    holds a file of that name.
    """
    for directory in (path, *path.parents):
        if (directory / file_name).is_file():
            return directory
    return None
