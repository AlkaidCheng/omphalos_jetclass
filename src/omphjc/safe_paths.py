"""Keep the files a run writes and deletes inside the directory they belong to.

The module applies these rules:

- A name that comes from data, such as a process name or a model name of a
  catalogue, is screened before it becomes part of a path.
- Paths are normalized before they are compared.
- A deletion names the directory that it must stay inside.

A malformed name such as ``""``, ``".."`` or ``"/etc"`` is refused, so it
cannot point a write or a deletion somewhere else.
"""

import os
import re
import shutil
from collections.abc import Iterable
from pathlib import Path

# One path component that cannot be empty, "." or "..", hold a separator or
# whitespace, or start with "-" (read as an option) or "." (a hidden file).
_PLAIN_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
# A name that is safe as a file or directory name on every system. It is
# lowercase because macOS and Windows ignore case in file names.
_PORTABLE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
# Names that Windows reserves for devices, with or without a suffix:
# https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file
_WINDOWS_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{digit}" for digit in "0123456789"}
    | {f"lpt{digit}" for digit in "0123456789"}
)


def require_plain_name(name: str, *, what: str = "Name") -> str:
    """Return `name` if it is safe as a single path component.

    A plain name consists of letters, digits, ``_``, ``.`` and ``-`` and starts
    with a letter, a digit or ``_``.

    Parameters
    ----------
    name : str
        The name to screen.
    what : str, optional
        What the name is, for the error message, for example
        ``"Process name"``.

    Raises
    ------
    ValueError
        If `name` is not a plain name.
    """
    if not _PLAIN_NAME.fullmatch(name):
        raise ValueError(
            f"{what} {name!r} must consist of letters, digits, '_', '.' and '-', "
            "and start with a letter, a digit or '_'"
        )
    return name


def require_portable_name(name: str, *, what: str = "name") -> str:
    """Return `name` if it is safe as a file or directory name on every system.

    A portable name has only lowercase letters, digits, ``_`` and ``-``, starts
    with a letter or a digit, and is not a Windows device name such as ``con``.

    Parameters
    ----------
    name : str
        The name to check.
    what : str, optional
        What the name is, for the error message, such as ``"project name"``.

    Raises
    ------
    ValueError
        If `name` is not a portable name.
    """
    if not _PORTABLE_NAME.fullmatch(name):
        reason = (
            'use only lowercase letters, digits, "_" and "-", and start with a '
            "letter or a digit"
        )
    elif name in _WINDOWS_DEVICE_NAMES:
        reason = "Windows reserves this name for a device"
    else:
        return name
    raise ValueError(f'Invalid {what} "{name}": {reason}.')


def normalize_path(path: str | os.PathLike[str]) -> Path:
    """Return `path` absolute, with ``~`` expanded and ``..`` and links resolved."""
    return Path(path).expanduser().resolve()


def working_directory(path: str | os.PathLike[str]) -> Path:
    """Return `path` normalized for use as the directory of a run.

    Raises
    ------
    ValueError
        If `path` is a filesystem root.
    """
    directory = normalize_path(path)
    if directory == Path(directory.anchor):
        raise ValueError(f"A run cannot use a filesystem root as its directory: {path}")
    return directory


def is_occupied(path: Path) -> bool:
    """Return whether something, a broken symbolic link included, is at `path`."""
    return path.exists() or path.is_symlink()


def require_file(path: Path, *, what: str) -> Path:
    """Return `path` if it is a file.

    Parameters
    ----------
    path : Path
        The file a run reads.
    what : str
        What the file is, for the error message, for example ``"Event file"``.

    Raises
    ------
    FileNotFoundError
        If `path` is not a file.
    """
    if not path.is_file():
        raise FileNotFoundError(f"{what} {path} not found")
    return path


def require_unoccupied(path: Path, *, what: str) -> Path:
    """Return `path` if nothing is at it.

    Parameters
    ----------
    path : Path
        Where a run writes its output.
    what : str
        What the output is, for the error message, for example
        ``"Output file"``.

    Raises
    ------
    FileExistsError
        If something is at `path`. A broken symbolic link counts. The message
        says to pass ``overwrite=True`` to replace it.
    """
    if is_occupied(path):
        raise FileExistsError(
            f"{what} {path} already exists; pass overwrite=True to replace it"
        )
    return path


def require_no_links(root_dir: Path, path: Path) -> Path:
    """Return `path` if no symbolic link is on the way to it from `root_dir`.

    `root_dir`, `path` and each directory between them are looked at, and the
    directories above `root_dir` are not. A write through such a link would
    land outside `root_dir`.

    Raises
    ------
    FileExistsError
        If one of them is a symbolic link.
    ValueError
        If `path` is not inside `root_dir`.
    """
    if not path.is_relative_to(root_dir) or ".." in path.relative_to(root_dir).parts:
        raise ValueError(f"{path} is not inside {root_dir}")
    parts = path.relative_to(root_dir).parts
    for depth in range(len(parts) + 1):
        step_path = root_dir.joinpath(*parts[:depth])
        if step_path.is_symlink():
            problem = (
                "is" if step_path == path else f"leads through {step_path}, which is"
            )
            raise FileExistsError(
                f"{path} {problem} a symbolic link to {step_path.readlink()}. Move "
                "the link away."
            )
    return path


def inside(root_dir: Path, *names: str) -> Path:
    """Return `root_dir` joined with `names`, each a plain name.

    Raises
    ------
    ValueError
        If a name is not a plain name.
    """
    path = root_dir
    for name in names:
        path = path / require_plain_name(name, what="Path component")
    return path


def remove_inside(root_dir: Path, paths: Iterable[Path]) -> None:
    """Delete the files and directory trees in `paths`, all inside `root_dir`.

    Every path is validated before any is removed, so a refused path leaves all
    of them in place. A path that does not exist is skipped. Directory trees
    are removed with :func:`shutil.rmtree`, which deletes the symbolic links
    inside a tree rather than following them.

    Parameters
    ----------
    root_dir : Path
        Directory the removals must stay inside. It is never removed itself.
    paths : iterable of Path
        Files or directories to delete.

    Raises
    ------
    ValueError
        If a path is a symbolic link, is `root_dir` itself or lies outside it.
    """
    resolved_root = normalize_path(root_dir)
    targets = []
    for path in paths:
        if path.is_symlink():
            raise ValueError(f"Refusing to remove {path}: it is a symbolic link")
        if not path.exists():
            continue
        target = normalize_path(path)
        if target == resolved_root or not target.is_relative_to(resolved_root):
            raise ValueError(f"Refusing to remove {path}: it is not inside {root_dir}")
        targets.append(target)
    for target in targets:
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
