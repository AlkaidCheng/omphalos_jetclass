"""Keep the files a run writes and deletes inside the directory they belong to.

The module applies these rules:

- A name that comes from data, such as a process name or a model name of a
  catalogue, is checked against a :class:`NameRule` before it becomes part
  of a path (:func:`require_name`, :func:`inside`,
  :func:`relative_posix_path`).
- Paths are normalized before they are compared.
- A record writes each path relative to a directory that it names
  (:class:`BaseDirectories`).
- A deletion names the directory that it must stay inside.

A malformed name such as ``""``, ``".."`` or ``"/etc"`` is refused, so it
cannot point a write or a deletion somewhere else.
"""

import os
import re
import shutil
import stat
from collections.abc import Iterable, Mapping
from enum import Enum
from pathlib import Path

from omphjc.file_access import validate_path, validated_stat

# A name that Windows reads as a device, in any case, alone or before an
# extension or a colon: the part before the first dot or colon, without its
# trailing spaces, is the name of a device, as in "nul", "NUL.txt",
# "nul .tar.gz" or "nul:". The names are those of
# https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file
# and of ``ntpath.isreserved`` in CPython 3.13
# (https://github.com/python/cpython/blob/v3.13.13/Lib/ntpath.py#L305-L331),
# with COM0 and LPT0, which can name a device too; Windows ignores a colon
# after the name of a device
# (https://learn.microsoft.com/en-us/windows/win32/devnotes/rtlisdosdevicename_u).
_WINDOWS_DEVICE_NAME = (
    r"(?i:con|prn|aux|nul|conin\$|conout\$|com[0-9\u00b9\u00b2\u00b3]"
    r"|lpt[0-9\u00b9\u00b2\u00b3]) *(?:[.:]|\Z)"
)


class NameRule(Enum):
    """A rule for a name that becomes one component of a path.

    Each rule asks what the one before it asks, and more:

    - ``CONTAINED``: no ``/``, ``\\`` or NUL character, no drive such as
      ``C:`` at the start, more than dots and spaces, and not a name that
      Windows reserves for a device, alone or before an extension or a colon,
      such as ``nul``, ``nul.txt`` or ``nul:``
      (https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file).
      Such a name stays in its directory on every operating system. A file
      name that a user chose follows it.
    - ``PLAIN``: also only letters, digits, ``_``, ``.`` and ``-``, starting
      with a letter, a digit or ``_``. Such a name holds no whitespace and
      cannot be read as an option (``-x``) or name a hidden file (``.x``). A
      name that comes from data, such as a process name, follows it.
    - ``PORTABLE``: also lowercase and without ``.``. Such a name names the
      same file on every operating system, since macOS and Windows ignore case
      in file names. A project name follows it.
    """

    pattern: re.Pattern[str]
    requirement: str

    CONTAINED = (
        rf"(?!{_WINDOWS_DEVICE_NAME})(?![. ]*\Z)(?![A-Za-z]:)[^/\\\x00]+",
        'hold no "/", "\\" or NUL character, start with no drive such as "C:", '
        "be more than dots and spaces, and avoid the names that Windows reserves "
        'for devices, such as "nul.txt"',
    )
    PLAIN = (
        rf"(?!{_WINDOWS_DEVICE_NAME})[A-Za-z0-9_][A-Za-z0-9_.-]*",
        'use only letters, digits, "_", "." and "-", start with a letter, a digit '
        'or "_", and avoid the names that Windows reserves for devices, such as '
        '"nul.txt"',
    )
    PORTABLE = (
        rf"(?!{_WINDOWS_DEVICE_NAME})[a-z0-9][a-z0-9_-]*",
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
    """Return `path` absolute, with ``~`` expanded and ``..`` and links resolved.

    A loop of symbolic links is left in the path, for whatever uses the path to
    report.
    """
    # Path.resolve calls os.path.realpath, which leaves a loop in place. Python
    # 3.10 to 3.12 then stat the result to raise a RuntimeError for a loop, and
    # 3.13 does not (https://github.com/python/cpython/blob/3.12/Lib/pathlib.py,
    # https://github.com/python/cpython/blob/3.13/Lib/pathlib/_local.py).
    return Path(os.path.realpath(Path(path).expanduser()))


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
    """Return whether something, a broken symbolic link included, is at `path`.

    Raises
    ------
    UnreadableFileError
        If `path` cannot be looked at.
    """
    return validate_path(path, "any", required=False, follow_symlinks=False) is not None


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
    try:
        parts: tuple[str, ...] | None = path.relative_to(root_dir).parts
    except ValueError:
        parts = None
    if parts is None or ".." in parts:
        raise ValueError(f"{path} is not inside {root_dir}")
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


def relative_posix_path(path: str, *, rule: NameRule = NameRule.PLAIN) -> Path:
    """Return the relative path that `path` writes with ``/``.

    Each component must follow `rule`, so the path stays inside the directory
    that it is joined to. The components are checked as written, before
    :class:`~pathlib.Path` could drop an empty one or a ``.``.

    Raises
    ------
    ValueError
        If a component does not follow `rule` (:func:`require_name`), such as
        an empty one, which an absolute path or a doubled ``/`` gives, or
        ``..``.
    """
    return inside(Path(), *path.split("/"), rule=rule)


def remove_files(directory: Path, paths: Iterable[Path]) -> None:
    """Remove the named regular files directly inside `directory`.

    Pass full paths, for example ``remove_files(folder, [folder / "run.log"])``.
    Missing files, symbolic links and other non-regular entries are left
    alone. The function checks all paths before removing the first file.

    Raises
    ------
    ValueError
        If a path is not a direct child of `directory`.
    UnreadableFileError
        If `directory` is a link or a different kind of entry, or a path
        cannot be inspected.
    """
    paths = tuple(paths)
    for path in paths:
        if path.parent != directory or path.name in {"", ".."}:
            raise ValueError(f"{path} is not a direct child of {directory}")
    if (
        not paths
        or validate_path(directory, "directory", required=False, follow_symlinks=False)
        is None
    ):
        return

    files = []
    for path in paths:
        entry = validated_stat(path, "any", required=False, follow_symlinks=False)
        if entry is not None and stat.S_ISREG(entry.st_mode):
            files.append(path)
    for path in files:
        path.unlink(missing_ok=True)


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


class BaseDirectories:
    """Named directories that the paths of a record are written relative to.

    A record writes each path relative to one of the directories and names
    that directory beside it, as its base::

        base_dirs = BaseDirectories({"project": project_dir, "job": job_dir})
        base, path = base_dirs.relative_path(job_dir / "x" / "events.lhe")
        # ("job", Path("x/events.lhe"))
        base_dirs.resolved_path(base, path)  # job_dir / "x" / "events.lhe"

    Paths are compared as written (:func:`lexical_path`), so a path through a
    symbolic link in a base directory is in that directory.

    Parameters
    ----------
    dirs : Mapping[str, str or os.PathLike]
        Each directory by the name of its base, a plain name
        (:attr:`NameRule.PLAIN`), as a record reads it back.

    Raises
    ------
    ValueError
        If the name of a base is not a plain name.
    """

    __slots__ = ("_dirs",)

    def __init__(self, dirs: Mapping[str, str | os.PathLike[str]]) -> None:
        self._dirs = {
            require_name(base, NameRule.PLAIN, what="base"): lexical_path(directory)
            for base, directory in dirs.items()
        }

    @property
    def names(self) -> tuple[str, ...]:
        """The names of the bases, in the order they were given."""
        return tuple(self._dirs)

    def get_dir(self, base: str) -> Path:
        """Return the directory of the base `base`.

        Raises
        ------
        ValueError
            If there is no base named `base`. The message lists the names
            there are.
        """
        if base not in self._dirs:
            names = [f'"{name}"' for name in self._dirs]
            only = f", only {_joined(names)}" if names else ""
            raise ValueError(f'there is no base directory named "{base}"{only}')
        return self._dirs[base]

    def resolved_path(self, base: str, path: str | os.PathLike[str]) -> Path:
        """Return the full path of `path`, a path relative to the base `base`.

        Raises
        ------
        ValueError
            If there is no base named `base`.
        """
        return self.get_dir(base) / path

    def relative_path(self, path: str | os.PathLike[str]) -> tuple[str, Path]:
        """Return the base nearest to `path` and `path` relative to it.

        Of the base directories that hold `path`, the deepest is the nearest,
        and of two as deep, the one given first.

        Raises
        ------
        ValueError
            If `path` is in none of the base directories. The message lists
            them.
        """
        full_path = lexical_path(path)
        holding = [
            base
            for base, directory in self._dirs.items()
            if full_path.is_relative_to(directory)
        ]
        if not holding:
            dirs = [f'"{base}" ({directory})' for base, directory in self._dirs.items()]
            listed = f": {_joined(dirs)}" if dirs else ""
            raise ValueError(f"{path} is in none of the base directories{listed}")
        base = max(holding, key=lambda name: len(self._dirs[name].parts))
        return base, full_path.relative_to(self._dirs[base])

    def contains(self, base: str, path: str | os.PathLike[str]) -> bool:
        """Whether `path` is in the directory of the base `base`.

        Raises
        ------
        ValueError
            If there is no base named `base`.
        """
        return lexical_path(path).is_relative_to(self.get_dir(base))

    def with_dir(
        self, base: str, directory: str | os.PathLike[str]
    ) -> "BaseDirectories":
        """Return these base directories and `directory` as the base `base`.

        Raises
        ------
        ValueError
            If there is a base named `base` already, or `base` is not a plain
            name.
        """
        if base in self._dirs:
            raise ValueError(
                f'there is a base directory named "{base}" already: {self._dirs[base]}'
            )
        return BaseDirectories({**self._dirs, base: directory})

    def __eq__(self, other: object) -> bool:
        """Whether `other` holds the same bases, in the same order."""
        if not isinstance(other, BaseDirectories):
            return NotImplemented
        return list(self._dirs.items()) == list(other._dirs.items())

    def __repr__(self) -> str:
        return f"BaseDirectories({self._dirs!r})"


def _joined(items: list[str]) -> str:
    """Return one or more `items` as a list in a sentence, such as ``a, b and c``."""
    head, last = items[:-1], items[-1]
    return f"{', '.join(head)} and {last}" if head else last
