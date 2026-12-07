"""Keep the files a run writes and deletes inside the directory they belong to.

The module applies these rules:

- A name that comes from data, such as a process name or a model name of a
  catalogue, is checked against a :class:`NameRule` before it becomes part
  of a path (:func:`require_name`, :func:`inside`).
- Paths are normalized before they are compared.
- A deletion names the directory that it must stay inside.

A malformed name such as ``""``, ``".."`` or ``"/etc"`` is refused, so it
cannot point a write or a deletion somewhere else.
"""

import os
import re
import shutil
from collections.abc import Iterable
from enum import Enum
from pathlib import Path


class NameRule(Enum):
    """A rule for a name that becomes one component of a path.

    Each rule asks what the one before it asks, and more:

    - ``CONTAINED``: no ``/``, ``\\`` or NUL character, no drive such as
      ``C:`` at the start, and more than dots and spaces. Such a name stays
      in its directory on every system. A file name that a user chose
      follows it.
    - ``PLAIN``: also only letters, digits, ``_``, ``.`` and ``-``, starting
      with a letter, a digit or ``_``. Such a name holds no whitespace and
      cannot be read as an option (``-x``) or name a hidden file (``.x``). A
      name that comes from data, such as a process name, follows it.
    - ``PORTABLE``: also lowercase and without ``.``, and not a name that
      Windows reserves for a device, such as ``con``
      (https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file).
      It names the same file on every system, since macOS and Windows ignore
      case in file names. A project name follows it.
    """

    pattern: re.Pattern[str]
    requirement: str

    CONTAINED = (
        r"(?![. ]*\Z)(?![A-Za-z]:)[^/\\\x00]+",
        'hold no "/", "\\" or NUL character, start with no drive such as "C:", '
        "and be more than dots and spaces",
    )
    PLAIN = (
        r"[A-Za-z0-9_][A-Za-z0-9_.-]*",
        'use only letters, digits, "_", "." and "-", and start with a letter, '
        'a digit or "_"',
    )
    PORTABLE = (
        r"(?!(?:con|prn|aux|nul|com[0-9]|lpt[0-9])\Z)[a-z0-9][a-z0-9_-]*",
        'use only lowercase letters, digits, "_" and "-", start with a letter '
        "or a digit, and avoid the names that Windows reserves for devices, such "
        'as "con"',
    )

    def __init__(self, pattern: str, requirement: str) -> None:
        self.pattern = re.compile(pattern)
        self.requirement = requirement


def require_name(name: str, rule: NameRule, *, what: str = "name") -> str:
    """Return `name` if it follows `rule`, as one component of a path.

    Parameters
    ----------
    name : str
        The name to check.
    rule : NameRule
        The rule that the name must follow.
    what : str, optional
        What the name is, for the error message, such as ``"process name"``.

    Raises
    ------
    ValueError
        If `name` does not follow `rule`. The message says what the rule asks.
    """
    if not rule.pattern.fullmatch(name):
        raise ValueError(f'Invalid {what} "{name}": {rule.requirement}.')
    return name


def normalize_path(path: str | os.PathLike[str]) -> Path:
    """Return `path` absolute, with ``~`` expanded and ``..`` and links resolved."""
    return Path(path).expanduser().resolve()


def lexical_path(path: str | os.PathLike[str]) -> Path:
    """Return `path` absolute, with ``..`` removed as text.

    The filesystem is not read, so a symbolic link in the path is kept: the
    result names the link, not what it points to.
    """
    return Path(os.path.abspath(path))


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


def inside(root_dir: Path, *names: str, rule: NameRule = NameRule.PLAIN) -> Path:
    """Return `root_dir` joined with `names`, each a name that follows `rule`.

    Raises
    ------
    ValueError
        If a name does not follow `rule` (:func:`require_name`).
    """
    checked_names = [require_name(name, rule, what="path component") for name in names]
    return root_dir.joinpath(*checked_names)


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
