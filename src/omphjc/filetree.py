"""Walk, copy and link directory trees without following symbolic links, replace or
create a file in one step, make the missing directories of a path and remove them
again, find enclosing directories, follow links, check cleanup against input paths,
and find the paths that match a glob pattern."""

import contextlib
import os
import secrets
import stat
import sys
import tempfile
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from fnmatch import fnmatch
from functools import cache
from pathlib import Path, PurePath, PurePosixPath
from unicodedata import normalize

from omphjc.exceptions import UnreadableFileError
from omphjc.file_access import read_regular_file, reading, validate_path, validated_stat
from omphjc.safe_paths import is_occupied, normalize_path, require_no_links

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

# The names of the caches that an import of a model leaves in its directory, as
# glob patterns. MadGraph writes its cache of the model there, py3_model.pkl
# (import_full_model in models/import_ufo.py,
# https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/models/import_ufo.py#L454-L456),
# and Python writes the byte code of the model's modules to __pycache__
# (https://docs.python.org/3.12/tutorial/modules.html#compiled-python-files).
IMPORT_CACHE_PATTERNS = ("__pycache__", "*.pkl")

# How often make_missing_dirs starts again when a directory on the way
# disappears, as when another process removes the directories that it made for
# a request that was refused. Each start needs another such removal.
MAKE_DIRS_RESTARTS = 3

# The characters that make a glob pattern match names other than itself
# (https://docs.python.org/3/library/fnmatch.html).
_GLOB_CHARACTERS = "*?["

_READ_ONLY = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH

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

    Raises
    ------
    MissingFileError
        If nothing is at `path`.
    UnreadableFileError
        If `path` or a folder in it cannot be read.
    """
    with reading(path):
        status = path.lstat()
    latest = status.st_ctime_ns
    if stat.S_ISDIR(status.st_mode):
        for entry, is_dir in _tree_entries(path):
            if is_dir:
                latest = max(latest, _entry_status(entry).st_ctime_ns)
    return latest


def tree_files(path: Path, excluded_patterns: Collection[str] = ()) -> list[Path]:
    """Return the files under the directory `path`, sorted.

    `path` itself may be a symbolic link to the directory. A file or folder
    whose name matches one of `excluded_patterns`, glob patterns such as
    ``"*.pkl"``, is left out with everything in it.

    Raises
    ------
    MissingFileError
        If nothing is at `path`.
    UnreadableFileError
        If `path` is not a directory, a folder of the tree cannot be read, or
        the tree holds a symbolic link that is not left out.
    """
    files = []
    for entry, is_dir in _tree_entries(path, excluded_patterns):
        if is_dir:
            continue
        with reading(entry.path):
            is_link = entry.is_symlink()
        if is_link:
            raise UnreadableFileError(
                Path(entry.path),
                "is a symbolic link",
                remedy="Replace it with the file or directory that it points to.",
            )
        files.append(Path(entry.path))
    return sorted(files)


def tree_size(path: str | os.PathLike[str]) -> int:
    """Return the bytes held by the files under the directory `path`.

    `path` itself may be a symbolic link to the directory. A symbolic link in
    the tree counts with its own size and is not followed.

    Raises
    ------
    MissingFileError
        If nothing is at `path`.
    UnreadableFileError
        If `path` is not a directory, or a folder of the tree cannot be read.
    """
    return sum(
        _entry_status(entry).st_size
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

    Raises
    ------
    MissingFileError
        If nothing is at `path`.
    UnreadableFileError
        If `path` is not a directory, or a folder or an entry of the tree
        cannot be read.
    """
    folders = [os.fspath(path)]
    while folders:
        for entry in _directory_entries(folders.pop()):
            if excluded_patterns and any(
                fnmatch(entry.name, pattern) for pattern in excluded_patterns
            ):
                continue
            with reading(entry.path):
                is_dir = entry.is_dir(follow_symlinks=False)
            if is_dir:
                folders.append(entry.path)
            yield entry, is_dir


def _directory_entries(
    directory: str | os.PathLike[str], *, required: bool = True
) -> Iterator[os.DirEntry[str]]:
    """Yield the entries of `directory`, in the order of the system.

    Parameters
    ----------
    directory : str or path-like
        The directory to list.
    required : bool, optional
        Whether `directory` must be there. If false, a path at which nothing
        is, or a file is, has no entries.

    Raises
    ------
    MissingFileError
        If nothing is at `directory` and it is required. Also if the
        directory is removed while it is listed, required or not.
    UnreadableFileError
        If `directory` is a file and it is required, or cannot be listed.
    """
    # Only the opening may find that the directory is not there: a listing
    # that stops once it has begun would leave entries out.
    absent = () if required else (FileNotFoundError, NotADirectoryError)
    scanner = None
    with reading(directory, "directory"), contextlib.suppress(*absent):
        scanner = os.scandir(directory)
    if scanner is None:
        return
    with scanner:
        while True:
            with reading(directory):
                entry = next(scanner, None)
            if entry is None:
                return
            yield entry


def _entry_status(entry: os.DirEntry[str]) -> os.stat_result:
    """Return the status of `entry` itself, a symbolic link not followed."""
    with reading(entry.path):
        return entry.stat(follow_symlinks=False)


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
    UnreadableFileError
        If `source_path`, or what is already at the path of the copy, is not a
        regular file, such as a directory or a named pipe, or cannot be read.
    """
    copy_path = require_no_links(copy_dir, copy_dir / relative_path)
    if source_bytes is None:
        source_bytes = read_regular_file(source_path)
    copy_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with copy_path.open("xb") as stream:
            stream.write(source_bytes)
    except FileExistsError:
        if read_regular_file(copy_path) != source_bytes:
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


def create_text_atomically(path: Path, text: str) -> None:
    """Write `text` to a new file at `path`, which is complete as soon as it is there.

    The text is written to a hidden temporary file beside `path`, which is then
    linked to `path` (:func:`os.link`) and removed. A reader never finds the
    file empty or half written, and of several calls for one path only one
    creates it. The file gets the permissions of a new file. A crash between
    the two steps leaves the temporary file behind.

    Raises
    ------
    FileExistsError
        If something is already at `path`, a symbolic link included.
    OSError
        If the file system cannot link a file to a second name. Nothing is
        left at `path`.
    """
    temporary_path = path.with_name(f".{path.name}-{secrets.token_hex(8)}")
    stream = temporary_path.open("x", encoding="utf-8")
    try:
        with stream:
            stream.write(text)
        os.link(temporary_path, path)
    finally:
        with contextlib.suppress(OSError):
            temporary_path.unlink()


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
    MissingFileError
        If a match is a symbolic link to nothing.
    UnreadableFileError
        If a directory on the way cannot be listed or searched.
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
        validate_path(path, "any")
    return paths


def _matching_children(directory: Path, name_pattern: str) -> list[Path]:
    """Return the entries of `directory` whose names match `name_pattern`, sorted.

    A `directory` that does not exist or is not a directory has none. A name
    without glob characters is looked up rather than listed, so a directory
    that may be searched but not listed holds it. A symbolic link is an
    entry, even one to nothing.
    """
    if not any(character in name_pattern for character in _GLOB_CHARACTERS):
        child = directory / name_pattern
        return [child] if is_occupied(child) else []
    return sorted(
        Path(entry.path)
        for entry in _directory_entries(directory, required=False)
        if fnmatch(entry.name, name_pattern)
    )


def make_missing_dirs(path: Path, base_dir: Path) -> list[Path]:
    """Make the directory `path` and each missing directory between it and `base_dir`.

    Each directory on the way that is there already must be a directory, not
    a symbolic link, so that nothing is made outside `base_dir`. `base_dir`
    itself may be a link. When a directory disappears on the way, as when
    another process removes the directories that it made, the directories are
    made again from `base_dir`, a few times at most.

    When a directory cannot be made, those made before it are removed again
    (:func:`remove_empty_dirs`) and the error is raised.

    Parameters
    ----------
    path : Path
        A directory inside `base_dir`.
    base_dir : Path
        An existing directory. It is never made.

    Returns
    -------
    list of Path
        The directories that this call made, from the outermost to `path`. A
        directory that was already there, or that another process made at the
        same time, is not one of them.

    Raises
    ------
    ValueError
        If `path` is not inside `base_dir`, or leads through ``..``.
    UnreadableFileError
        If an entry on the way is a symbolic link or not a directory.
    OSError
        If a directory cannot be made.

    Examples
    --------
    >>> made_dirs = make_missing_dirs(project_dir / "HToBB" / "job_1", project_dir)
    >>> remove_empty_dirs(made_dirs)  # leaves the project as it was
    """
    names = path.relative_to(base_dir).parts
    if ".." in names:
        raise ValueError(f"{path} is not inside {base_dir}")
    made_dirs: set[Path] = set()
    restarts = 0
    try:
        while True:
            try:
                _make_each_dir(base_dir, names, made_dirs)
                return sorted(made_dirs, key=lambda made: len(made.parts))
            except FileNotFoundError:
                if restarts == MAKE_DIRS_RESTARTS:
                    raise
                restarts += 1
    except BaseException:
        remove_empty_dirs(made_dirs)
        raise


def _make_each_dir(base_dir: Path, names: Sequence[str], made_dirs: set[Path]) -> None:
    """Make each missing directory of `names` below `base_dir`, outermost first.

    Each directory that this call makes is added to `made_dirs`.

    Raises
    ------
    FileNotFoundError
        If a directory on the way disappears, before it is made into or after
        it is found (:class:`~omphjc.exceptions.MissingFileError`).
    UnreadableFileError
        If an entry on the way is a symbolic link or not a directory.
    """
    directory = base_dir
    for name in names:
        directory /= name
        try:
            directory.mkdir()
        except FileExistsError:
            validate_path(directory, "directory", follow_symlinks=False)
        else:
            made_dirs.add(directory)


def remove_empty_dirs(made_dirs: Iterable[Path]) -> None:
    """Remove the directories that :func:`make_missing_dirs` made, while they are empty.

    The directories may come in any order, from several calls. The innermost
    goes first, and one that is gone already is skipped. The removal stops at
    the first directory that is not empty or cannot be removed, which stays
    with those above it.
    """
    for directory in sorted(set(made_dirs), key=lambda made: -len(made.parts)):
        try:
            directory.rmdir()
        except FileNotFoundError:
            continue
        except OSError:
            return


def find_enclosing_dir(path: Path, file_name: str) -> Path | None:
    """Return the nearest directory, from `path` upwards, that holds `file_name`.

    `path` is looked at first, then each directory above it, as git looks
    for the ``.git`` of a repository. An entry of any kind counts, even a
    symbolic link to nothing, so that the caller reads what is there and
    refuses what it cannot use. The result is None when none of the
    directories holds an entry of that name.

    Raises
    ------
    UnreadableFileError
        If a directory on the way cannot be searched.
    """
    for directory in (path, *path.parents):
        if is_occupied(directory / file_name):
            return directory
    return None


def path_dependencies(path: Path) -> tuple[Path, set[Path]]:
    """Resolve an input and keep the entries it still needs to be reachable.

    A link or a directory visited before `..` can disappear during cleanup
    even when the final file survives. Follow the components of link targets
    in the same order as the components the caller supplied.

    Returns
    -------
    Path, set of Path
        The resolved file or directory, and the links and directories left
        behind on the way to it. The ancestors of each path are implicit.

    Raises
    ------
    FileReadError
        If an entry cannot be read or a link leads back to itself.

    Examples
    --------
    Suppose ``previous`` links to ``task/process/Events``. Opening
    ``previous/../../outside.dat`` reaches ``task/outside.dat``. It still
    needs the link and both directories traversed by ``..``, namely
    ``task/process/Events`` and ``task/process``. Removing ``process``
    breaks the original path even though the file survives.
    """
    dependencies: set[Path] = set()
    following: set[Path] = set()

    def follow(directory: Path, target: Path) -> Path:
        for part in target.parts:
            if part == "..":
                dependencies.add(directory)
                directory = directory.parent
                continue
            entry = directory / part
            status = validated_stat(entry, "any", follow_symlinks=False)
            if not stat.S_ISLNK(status.st_mode):
                directory = entry
                continue
            if entry in following:
                raise UnreadableFileError(entry, "is part of a symbolic link loop")
            dependencies.add(entry)
            following.add(entry)
            with reading(entry):
                destination = entry.readlink()
            directory = follow(directory, destination)
            following.remove(entry)
        return directory

    return follow(Path(), path.absolute()), dependencies


def _caseless_name(name: str) -> str:
    """Return the canonical caseless form of a filename for comparison."""
    # Order combining marks before folding can turn one into a letter.
    return normalize("NFD", normalize("NFD", name).casefold())


def _same_file(first: os.stat_result | None, second: os.stat_result | None) -> bool:
    """Compare file identities only when both entries exist."""
    return first is not None and second is not None and os.path.samestat(first, second)


def validate_cleanup(
    *, inputs: Iterable[Path] | Mapping[str, Path], targets: Iterable[Path]
) -> None:
    """Refuse cleanup that would remove an input or break the path to it.

    Parameters
    ----------
    inputs : iterable of Path or mapping of str to Path
        Existing files and directories to keep. A mapping labels each
        path in error messages. Pass paths as written so that links and
        parent steps remain visible.
    targets : iterable of Path
        Entries to remove or replace. A final symlink is itself the target.
        A target need not exist yet.

    Raises
    ------
    ValueError
        If a target overlaps an input or a path needed to reach it.
    FileReadError
        If a path cannot be inspected or an input link forms a loop.

    Examples
    --------
    Check a card before clearing the previous output directory::

        validate_cleanup(inputs=[card], targets=[output_dir])
    """
    # Treat a literal ~ like any other path component, as path_dependencies does.
    targets = tuple(path.absolute() for path in targets)
    if not inputs or not targets:
        return
    # Resolve each parent only once, leaving the entry itself intact.
    resolve = cache(normalize_path)
    entries = [
        resolve(path) if path.name == ".." else resolve(path.parent) / path.name
        for path in targets
    ]

    @cache
    def status(path: Path) -> os.stat_result | None:
        # Cleanup removes a link itself, leaving its target alone.
        return validated_stat(path, "any", required=False, follow_symlinks=False)

    def contains(directory: Path, path: Path) -> bool:
        """Compare the entry and its ancestors, even across mount points."""
        if path.is_relative_to(directory):
            return True
        entry = status(directory)
        if entry is None:
            return False
        if stat.S_ISDIR(entry.st_mode):
            # Two paths to the same directory can have different depths.
            return any(
                _same_file(entry, status(ancestor))
                for ancestor in (path, *path.parents)
            )
        # Removing a separate hard link leaves the input reachable. Treat
        # equivalent spellings in the same directory as a single entry.
        same_entry = entry.st_nlink == 1 or (
            _caseless_name(directory.name) == _caseless_name(path.name)
            and _same_file(status(directory.parent), status(path.parent))
        )
        return same_entry and _same_file(entry, status(path))

    sources = (
        inputs.items()
        if isinstance(inputs, Mapping)
        else (("input", path) for path in inputs)
    )
    for label, source in sources:
        resolved, dependencies = path_dependencies(source)
        for target in entries:
            if (
                contains(resolved, target)
                or contains(target, resolved)
                or any(contains(target, entry) for entry in dependencies)
            ):
                raise ValueError(
                    f"The {label} at {source} overlaps {target}, which cleanup "
                    "would remove or replace. Use a copy in a separate directory."
                )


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
