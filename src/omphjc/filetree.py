"""Walk, copy and link directory trees without following symbolic links, replace a
file in one step, find a file in the directories above a path, follow a chain of
symbolic links, find the paths that match a glob pattern, and open a regular file
for reading."""

import contextlib
import os
import stat
import sys
import tempfile
from collections.abc import Collection, Iterable, Iterator
from fnmatch import fnmatch
from io import BufferedReader, FileIO
from pathlib import Path, PurePath, PurePosixPath
from typing import TYPE_CHECKING

from omphjc.safe_paths import is_occupied, require_no_links

if TYPE_CHECKING:
    from _typeshed import WriteableBuffer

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

# The characters that make a glob pattern match names other than itself
# (https://docs.python.org/3/library/fnmatch.html).
_GLOB_CHARACTERS = "*?["

_READ_ONLY = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH

# How open_regular_file opens a file. Opened without O_NONBLOCK, a named pipe
# waits for a program to write to it, and the flag has no effect on a regular
# file (https://pubs.opengroup.org/onlinepubs/9699919799/functions/open.html).
# Windows has no such flag, and O_BINARY keeps its C library from changing line
# endings (https://docs.python.org/3/library/os.html#open-flag-constants).
_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)

# Hidden names beside a link that replace_links_with_copies replaces: the copy is
# made at ".<name>.copy", and a linked directory is moved to ".<name>.link" while
# its copy takes its place.
_COPY_SUFFIX = ".copy"
_ASIDE_SUFFIX = ".link"


def latest_change_ns(path: Path) -> int:
    """Return the latest ``ctime`` of `path` and of every folder in it, in ns.

    Adding, removing or renaming an entry changes the folder that holds it,
    so the folders alone show such changes. Editing a file in place changes
    only the file, and the function does not read the files. Symbolic links
    are not followed.
    """
    status = path.lstat()
    latest = status.st_ctime_ns
    if stat.S_ISDIR(status.st_mode):
        for entry, is_dir in _tree_entries(path):
            if is_dir:
                latest = max(latest, entry.stat(follow_symlinks=False).st_ctime_ns)
    return latest


def tree_files(path: Path, excluded_patterns: Collection[str] = ()) -> list[Path]:
    """Return the files under the directory `path`, sorted.

    `path` itself may be a symbolic link to the directory. A file or folder
    whose name matches one of `excluded_patterns`, glob patterns such as
    ``"*.pkl"``, is left out with everything in it.

    Raises
    ------
    ValueError
        If the tree holds a symbolic link that is not left out.
    """
    files = []
    for entry, is_dir in _tree_entries(path, excluded_patterns):
        if is_dir:
            continue
        if entry.is_symlink():
            raise ValueError(
                f"{entry.path} is a symbolic link. Replace it with the file "
                "or directory that it points to."
            )
        files.append(Path(entry.path))
    return sorted(files)


def tree_size(path: str | os.PathLike[str]) -> int:
    """Return the bytes held by the files under the directory `path`.

    `path` itself may be a symbolic link to the directory. A symbolic link in
    the tree counts with its own size and is not followed.
    """
    return sum(
        entry.stat(follow_symlinks=False).st_size
        for entry, is_dir in _tree_entries(path)
        if not is_dir
    )


def _tree_entries(
    path: str | os.PathLike[str], excluded_patterns: Collection[str] = ()
) -> Iterator[tuple[os.DirEntry[str], bool]]:
    """Yield each entry under the directory `path`, and whether it is a folder.

    A folder is entered after its entry is given. A symbolic link is never a
    folder, so it is never entered. An entry whose name matches one of
    `excluded_patterns` is left out with everything in it.
    """
    folders = [os.fspath(path)]
    while folders:
        with os.scandir(folders.pop()) as entries:
            for entry in entries:
                if excluded_patterns and any(
                    fnmatch(entry.name, pattern) for pattern in excluded_patterns
                ):
                    continue
                is_dir = entry.is_dir(follow_symlinks=False)
                if is_dir:
                    folders.append(entry.path)
                yield entry, is_dir


def copy_read_only(
    source_path: Path,
    copy_dir: Path,
    relative_path: str,
    *,
    source_bytes: bytes | None = None,
) -> Path:
    """Copy the file at `source_path` to `relative_path` under `copy_dir`.

    The copy is made read-only. An equal file that is already there is kept,
    so a call can complete the copies of an earlier call that stopped.

    Parameters
    ----------
    source_path : Path
        The file to copy.
    copy_dir : Path
        The directory of the copy.
    relative_path : str
        The path of the copy relative to `copy_dir`, written with ``/``.
    source_bytes : bytes, optional
        The bytes of `source_path`, for a caller that has read them already.
        The copy holds them, and an equal file is compared with them. By
        default the file is read.

    Returns
    -------
    Path
        The copy.

    Raises
    ------
    FileExistsError
        If another file is there, or a symbolic link is on the way to it from
        `copy_dir`.
    """
    copy_path = require_no_links(copy_dir, copy_dir / relative_path)
    if source_bytes is None:
        source_bytes = source_path.read_bytes()
    copy_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with copy_path.open("xb") as stream:
            stream.write(source_bytes)
    except FileExistsError:
        if copy_path.read_bytes() != source_bytes:
            raise FileExistsError(
                f"{copy_path} is already there and is not a copy of {source_path}. "
                "Move it away."
            ) from None
    copy_path.chmod(_READ_ONLY)
    return copy_path


def link_paths(source_dir: Path, link_dir: Path, relative_paths: Iterable[str]) -> None:
    """Link each path under `source_dir` to the same path under `link_dir`.

    Each link is a symbolic link to the absolute path of its file or directory.
    A path inside another directory of `relative_paths` gets no link: it is
    reached through the link of that directory. An equal link that is already
    there is kept.

    Parameters
    ----------
    source_dir : Path
        The directory that holds the files and directories to link.
    link_dir : Path
        The directory of the links.
    relative_paths : iterable of str
        The paths to link, relative to `source_dir` and written with ``/``.

    Raises
    ------
    FileExistsError
        If something other than an equal link is where a link goes, or a
        symbolic link is on the way to it from `link_dir`.
    ValueError
        If the system cannot make a symbolic link.
    """
    paths = [PurePosixPath(relative_path) for relative_path in relative_paths]
    for path in paths:
        if any(path != other and path.is_relative_to(other) for other in paths):
            continue
        target_path = source_dir.absolute() / path
        link_path = link_dir / path
        require_no_links(link_dir, link_path.parent)
        link_path.parent.mkdir(parents=True, exist_ok=True)
        if link_path.is_symlink() and link_path.readlink() == target_path:
            continue
        if is_occupied(link_path):
            raise FileExistsError(
                f"{link_path} is already there and is not a link to "
                f"{target_path}. Move it away."
            )
        make_link(
            link_path, target_path, remedy="Copy the files in place of linking them."
        )


def make_link(link_path: Path, target_path: Path, *, remedy: str) -> None:
    """Make `link_path` a symbolic link to the absolute path of `target_path`.

    Parameters
    ----------
    link_path : Path
        The path of the link, in a directory that exists.
    target_path : Path
        The file or directory that the link leads to.
    remedy : str
        How to go on without a link, such as by copying the file. It ends the
        message of the refusal.

    Raises
    ------
    ValueError
        If the link cannot be made, because something is already at
        `link_path` or the system cannot make a symbolic link.
    """
    target_path = target_path.absolute()
    try:
        link_path.symlink_to(target_path, target_is_directory=target_path.is_dir())
    except OSError as error:
        raise ValueError(
            f"{link_path} cannot be made a symbolic link to {target_path}: "
            f"{error.strerror}. {remedy}"
        ) from error


def replace_links_with_copies(
    root_dir: Path, relative_paths: Iterable[str]
) -> list[str]:
    """Replace each symbolic link on the way to a file by a read-only copy.

    A link to a file is replaced by a copy of the file. A link to a directory
    is replaced by a directory that holds copies of the files of
    `relative_paths` under it, and nothing else. Other links under `root_dir`
    are left alone.

    A directory cannot replace a link in one step, so a call that stops can
    leave the link moved aside; :func:`finish_replacing_links` finishes its
    replacement.

    Parameters
    ----------
    root_dir : Path
        The directory that holds the files and the links.
    relative_paths : iterable of str
        The files, relative to `root_dir` and written with ``/``.

    Returns
    -------
    list of str
        The path of each link that was replaced, relative to `root_dir`.

    Raises
    ------
    FileExistsError
        If a file is in the place of a copy, or a symbolic link is on the way
        to a link from `root_dir`.
    """
    files = list(relative_paths)
    replaced = []
    for relative_path in _paths_on_the_way(files):
        link_path = root_dir / relative_path
        if not link_path.is_symlink():
            continue
        require_no_links(root_dir, link_path.parent)
        copy_name = f".{link_path.name}{_COPY_SUFFIX}"
        copy_path = link_path.with_name(copy_name)
        if link_path.is_dir():
            copy_path.mkdir(exist_ok=True)
            prefix = f"{relative_path}/"
            for file in files:
                if file.startswith(prefix):
                    copy_read_only(
                        root_dir / file, copy_path, file.removeprefix(prefix)
                    )
            aside_path = link_path.with_name(f".{link_path.name}{_ASIDE_SUFFIX}")
            link_path.rename(aside_path)
            copy_path.rename(link_path)
            aside_path.unlink()
        else:
            copy_read_only(link_path, link_path.parent, copy_name)
            copy_path.replace(link_path)
        replaced.append(relative_path)
    return replaced


def finish_replacing_links(root_dir: Path, relative_paths: Iterable[str]) -> list[str]:
    """Finish each replacement of a linked directory that stopped half way.

    :func:`replace_links_with_copies` moves a linked directory aside before its
    copy takes its place. Where the copy is not in place yet, it is moved
    there; then the link that was moved aside is removed.

    Parameters
    ----------
    root_dir : Path
        The directory that holds the files and the links.
    relative_paths : iterable of str
        The files, relative to `root_dir` and written with ``/``.

    Returns
    -------
    list of str
        The path of each directory whose replacement was finished, relative to
        `root_dir`.
    """
    finished = []
    for relative_path in _paths_on_the_way(relative_paths):
        path = root_dir / relative_path
        aside_path = path.with_name(f".{path.name}{_ASIDE_SUFFIX}")
        if not aside_path.is_symlink():
            continue
        copy_path = path.with_name(f".{path.name}{_COPY_SUFFIX}")
        if not is_occupied(path) and copy_path.is_dir():
            copy_path.rename(path)
        if path.is_dir() and not path.is_symlink():
            aside_path.unlink()
            finished.append(relative_path)
    return finished


def _paths_on_the_way(relative_paths: Iterable[str]) -> list[str]:
    """Return each path on the way to the files, a directory before its contents."""
    paths = set()
    for relative_path in relative_paths:
        path = PurePosixPath(relative_path)
        paths.add(path)
        paths.update(parent for parent in path.parents if parent.parts)
    return [path.as_posix() for path in sorted(paths)]


def write_text_atomically(path: Path, text: str) -> None:
    """Write `text` to the file at `path`, replacing the file in one step.

    The text is written to a hidden temporary file beside `path`, which then
    takes the place of `path` (:func:`os.replace`). A crash leaves the earlier
    file as it was. A write or a replacement that fails removes the temporary
    file, if it can, and raises its own error.
    """
    descriptor, temporary_path = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}-"
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary_path, path)
    except BaseException:
        with contextlib.suppress(OSError):
            Path(temporary_path).unlink(missing_ok=True)
        raise


def matching_paths(base_dir: Path, pattern: str) -> list[Path]:
    """Return the paths under `base_dir` that match the glob `pattern`, sorted.

    The pattern is relative and matches at a fixed depth: each of its parts,
    such as ``*``, ``job_*`` and ``job.json`` in ``"*/job_*/job.json"``,
    matches the names of one level as :meth:`pathlib.Path.glob` matches them,
    symbolic links followed. Where :meth:`~pathlib.Path.glob` passes over a
    directory that it cannot list or search, or a match that is a symbolic
    link to nothing, this function raises, so that no match is missed without
    a word. Of several such paths, the first in order is named.

    Raises
    ------
    ValueError
        If `pattern` is empty or absolute, or one of its parts is ``**``.
    OSError
        If a directory on the way cannot be listed or searched, such as a
        :class:`PermissionError`, or a match is a symbolic link to nothing, a
        :class:`FileNotFoundError`.
    """
    pattern_path = PurePath(pattern)
    if not pattern_path.parts or pattern_path.anchor or "**" in pattern_path.parts:
        raise ValueError(
            f'Cannot match "{pattern}": a pattern is relative, names at least '
            'one level and has no "**" part.'
        )
    # Each level is sorted, so the paths are found in order.
    paths = [base_dir]
    for name_pattern in pattern_path.parts:
        paths = [
            child for path in paths for child in _matching_children(path, name_pattern)
        ]
    for path in paths:
        path.stat()
    return paths


def _matching_children(directory: Path, name_pattern: str) -> list[Path]:
    """Return the entries of `directory` whose names match `name_pattern`, sorted.

    A `directory` that does not exist or is not a directory has none. A name
    without glob characters is looked up rather than listed, so a directory
    that may be searched but not listed holds it. A symbolic link is an
    entry, even one to nothing.
    """
    try:
        if not any(character in name_pattern for character in _GLOB_CHARACTERS):
            child = directory / name_pattern
            child.lstat()
            return [child]
        with os.scandir(directory) as entries:
            return sorted(
                Path(entry.path)
                for entry in entries
                if fnmatch(entry.name, name_pattern)
            )
    except (FileNotFoundError, NotADirectoryError):
        return []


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


def link_chain(path: Path) -> list[Path]:
    """Return `path` and each path that its symbolic links lead to, in turn.

    The first path is `path`, the last the file that it leads to, and those
    between are the links on the way. Each is absolute, with the links and
    ``..`` of its folders resolved and its own name kept. A link that leads
    back to a path of the chain ends it.

    Examples
    --------
    A link on PATH that leads to the link of a conda environment, which leads
    in turn to the file in conda's package cache:

    >>> for path in link_chain(Path("/usr/local/bin/DelphesROOT")):
    ...     print(path)
    /usr/local/bin/DelphesROOT
    /opt/conda/envs/hep/bin/DelphesROOT
    /opt/conda/pkgs/delphes-3.5.1-h8af8532_3/bin/DelphesROOT

    The ``..`` in the folders of a path is resolved:

    >>> print(link_chain(Path("/opt/conda/envs/hep/lib/../bin/DelphesROOT"))[0])
    /opt/conda/envs/hep/bin/DelphesROOT
    """
    chain: list[Path] = []
    current = path.absolute()
    while True:
        current = current.parent.resolve() / current.name
        if current in chain:
            return chain
        chain.append(current)
        try:
            target = os.readlink(current)
        except OSError:
            return chain
        current = current.parent / target


def describe_read_error(path: Path, error: OSError) -> str:
    """Return what is wrong with the file at `path`, which `error` kept from being read.

    The problem is said of the file, such as ``"does not exist"`` or
    ``"cannot be read (Permission denied)"``.
    """
    if isinstance(error, FileNotFoundError):
        return "does not exist"
    # os.path.isdir returns False on an error that Path.is_dir raises, such as
    # a denied permission.
    if os.path.isdir(path):
        return "is not a file"
    return f"cannot be read ({error.strerror})"


class UnreadableFileError(ValueError):
    """A path that does not lead to a regular file that can be read.

    The message names the path and says what is wrong with it.

    Parameters
    ----------
    path : Path
        The path.
    problem : str
        What is wrong with the path, said of it, such as ``"is not a file"`` or
        ``"cannot be read (Permission denied)"``.
    """

    def __init__(self, path: Path, problem: str) -> None:
        super().__init__(path, problem)
        self.path = path
        self.problem = problem

    def __str__(self) -> str:
        return f"{self.path} {self.problem}"


class _RegularFileIO(FileIO):
    """The raw stream of a regular file, whose failed reads name the file.

    A read that the system cannot carry out raises :class:`UnreadableFileError`
    in place of the system's error.
    """

    def __init__(self, path: Path, descriptor: int) -> None:
        super().__init__(descriptor, "rb")
        self._path = path

    def readinto(self, buffer: "WriteableBuffer", /) -> int | None:
        try:
            return super().readinto(buffer)
        except OSError as error:
            raise self._refusal(error) from None

    def readall(self) -> bytes:
        try:
            return super().readall()
        except OSError as error:
            raise self._refusal(error) from None

    def _refusal(self, error: OSError) -> UnreadableFileError:
        return UnreadableFileError(self._path, describe_read_error(self._path, error))


def open_regular_file(path: Path) -> BufferedReader:
    """Open the regular file at `path` for reading its bytes.

    A symbolic link is followed. A path that leads to anything else, such as a
    directory or a named pipe, is refused without waiting on it. A read of the
    stream that the system cannot carry out raises :class:`UnreadableFileError`.

    Raises
    ------
    FileNotFoundError
        If nothing is at `path`.
    UnreadableFileError
        If `path` is not a regular file or cannot be opened.
    """
    try:
        descriptor = os.open(path, _READ_FLAGS)
    except FileNotFoundError:
        raise
    except OSError as error:
        raise UnreadableFileError(path, describe_read_error(path, error)) from None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise UnreadableFileError(path, "is not a file")
    except BaseException:
        os.close(descriptor)
        raise
    return BufferedReader(_RegularFileIO(path, descriptor))


def existence_problem(path: Path) -> str | None:
    """Return why nothing can be found at `path`, or ``None`` when something is there.

    A symbolic link is followed. The problem is ``"does not exist"``,
    ``"cannot be read (Permission denied)"`` when a directory on the way
    cannot be searched, or ``"is not a valid path (...)"`` when the system
    refuses the path itself, such as one that holds a null character.
    """
    # From Python 3.14 on, Path.exists returns False where stat fails, such as
    # for a denied permission, since it calls os.path.exists
    # (https://github.com/python/cpython/blob/3.14/Lib/pathlib/__init__.py).
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return "does not exist"
    except OSError as error:
        return describe_read_error(path, error)
    # The system refuses a path that holds a null character with a ValueError.
    except ValueError as error:
        return f"is not a valid path ({str(error).removeprefix('stat: ')})"
    return None


def is_executable_file(path: str | os.PathLike[str]) -> bool:
    """Return whether `path` leads to a regular file that this process may run.

    A symbolic link is followed. An entry of another kind, such as a directory
    or a named pipe, is not an executable file whatever its mode.
    """
    return os.path.isfile(path) and os.access(path, os.X_OK)
