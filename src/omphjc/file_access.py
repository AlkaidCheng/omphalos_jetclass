"""Say what is at a path, and open or read a regular file without waiting on anything
else."""

import gzip
import os
import stat
import zlib
from dataclasses import dataclass, replace
from enum import Enum
from io import BufferedReader, FileIO, RawIOBase
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeAlias

from omphjc.exceptions import InvalidFileError, MissingFileError, UnreadableFileError

if TYPE_CHECKING:
    from _typeshed import WriteableBuffer

# How open_regular_file opens a file. Opened without O_NONBLOCK, a named pipe
# waits for a program to write to it, and the flag has no effect on a regular
# file (https://pubs.opengroup.org/onlinepubs/9699919799/functions/open.html).
# Windows has no such flag, and O_BINARY keeps its C library from changing line
# endings (https://docs.python.org/3/library/os.html#open-flag-constants).
_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)

# How open_regular_file refuses a symbolic link at the path it opens
# (https://pubs.opengroup.org/onlinepubs/9699919799/functions/open.html).
# Windows has no such flag
# (https://docs.python.org/3/library/os.html#open-flag-constants).
_NO_FOLLOW_FLAG = getattr(os, "O_NOFOLLOW", 0)

# The name of a file that open_decompressed_file reads as gzip data ends in this
# suffix, which gzip gives the files that it writes
# (https://www.gnu.org/software/gzip/manual/gzip.html#Overview).
_GZIP_SUFFIX = ".gz"

# What the gzip module raises for data that is not valid gzip: BadGzipFile,
# EOFError and zlib.error
# (https://docs.python.org/3/library/gzip.html#gzip.BadGzipFile).
_GZIP_ERRORS = (EOFError, gzip.BadGzipFile, zlib.error)

PathKind: TypeAlias = Literal["file", "directory", "executable"]


class PathProblem(Enum):
    """What keeps a path from being used, with the words that say it of the path.

    The first three keep anything from being found at the path. The others say
    how the entry found differs from the one asked for
    (:meth:`PathStatus.problem_as`). A symbolic link is found only by a look
    that does not follow links.
    """

    MISSING = "does not exist"
    UNREADABLE = "cannot be read"
    INVALID = "is not a valid path"
    IS_DIRECTORY = "is a directory"
    IS_NAMED_PIPE = "is a named pipe"
    IS_SOCKET = "is a socket"
    IS_DEVICE = "is a device"
    IS_SYMBOLIC_LINK = "is a symbolic link"
    NOT_A_FILE = "is not a file"
    NOT_A_DIRECTORY = "is not a directory"
    NOT_EXECUTABLE = "is not an executable file"


@dataclass(frozen=True)
class PathStatus:
    """What is at a path.

    :meth:`observe` looks at a path, and :meth:`from_error` reads the error
    that a look at it or its open raised. :meth:`problem_as` tells what keeps
    the path from being used as a file, a directory or a program, and
    :meth:`describe` says it of the path, such as ``"does not exist"``,
    ``"is a directory"`` or ``"cannot be read (Permission denied)"``.

    Parameters
    ----------
    path : Path
        The path.
    mode : int or None, optional
        The mode of the entry at the path (``st_mode``), or ``None`` when none
        was found.
    problem : PathProblem or None, optional
        What kept the path from being looked at or opened:
        :attr:`PathProblem.MISSING`, :attr:`~PathProblem.UNREADABLE` or
        :attr:`~PathProblem.INVALID`. An unreadable path may still have the
        `mode` of the entry found at it.
    reason : str or None, optional
        The system's words for an unreadable path, or Python's for an invalid
        one, such as ``"Permission denied"``.
    blocking_path : Path or None, optional
        The path of the entry on the way to a missing path that is not a
        directory, such as the file ``a`` on the way to ``a/b``.
    """

    path: Path
    mode: int | None = None
    problem: PathProblem | None = None
    reason: str | None = None
    blocking_path: Path | None = None

    @classmethod
    def observe(cls, path: Path, *, follow_symlinks: bool = True) -> "PathStatus":
        """Return the status of `path`, from a look at what it leads to.

        With `follow_symlinks` false, a symbolic link at `path` is looked at
        itself, and is :attr:`PathProblem.IS_SYMBOLIC_LINK` where a file is
        asked for. Links on the way to `path` are always followed.
        """
        # From Python 3.14 on, Path.exists, Path.is_file and Path.is_dir return
        # False where stat fails, such as for a denied permission, since they
        # call os.path (https://github.com/python/cpython/blob/3.14/Lib/pathlib/__init__.py).
        try:
            mode = os.stat(path, follow_symlinks=follow_symlinks).st_mode
        except (OSError, ValueError) as error:
            return cls._from_error_alone(path, error)
        return cls(path, mode=mode)

    @classmethod
    def from_error(
        cls, path: Path, error: OSError | ValueError, *, follow_symlinks: bool = True
    ) -> "PathStatus":
        """Return the status of `path` told by `error`, raised by its stat or open.

        A path that cannot be read is looked at again, as :meth:`observe` does
        with `follow_symlinks`, and the status keeps the mode of the entry found
        with the error. The entry can explain the error, as a directory does
        when Windows refuses its open with a denied permission
        (:meth:`problem_as`).
        """
        status = cls._from_error_alone(path, error)
        if status.problem is PathProblem.UNREADABLE:
            observed = cls.observe(path, follow_symlinks=follow_symlinks)
            if observed.mode is not None:
                return replace(status, mode=observed.mode)
        return status

    @classmethod
    def _from_error_alone(cls, path: Path, error: OSError | ValueError) -> "PathStatus":
        """Return the status that `error` tells of `path`, with no second look."""
        if isinstance(error, ValueError):
            # Python names the function that refused the path, as in "stat:
            # embedded null character in path", in some of its versions.
            message = str(error)
            function_name, separator, rest = message.partition(": ")
            reason = rest if separator and function_name.isidentifier() else message
            return cls(path, problem=PathProblem.INVALID, reason=reason)
        # A path under a file leads to nothing either: NotADirectoryError. With
        # no entry found in the way, the path itself may be a file used as a
        # directory, so the error stands.
        if isinstance(error, (FileNotFoundError, NotADirectoryError)):
            blocking_path = cls._find_blocking_path(path)
            if blocking_path is not None or isinstance(error, FileNotFoundError):
                return cls(
                    path, problem=PathProblem.MISSING, blocking_path=blocking_path
                )
        return cls._unreadable(path, error)

    @classmethod
    def _unreadable(cls, path: Path, error: OSError) -> "PathStatus":
        """Return the status of `path`, which `error` kept from being read."""
        return cls(
            path, problem=PathProblem.UNREADABLE, reason=error.strerror or str(error)
        )

    @staticmethod
    def _find_blocking_path(path: Path) -> Path | None:
        """Find the entry on the way to `path` that is not a directory.

        The way is the path as written, then the path with its symbolic links
        resolved, since a link may lead through a file. The entry's path is
        returned, or ``None`` where no such entry is found.
        """
        for candidate_path in (path, Path(os.path.realpath(path))):
            for parent in candidate_path.parents:
                try:
                    mode = os.stat(parent).st_mode
                except (FileNotFoundError, NotADirectoryError):
                    continue
                except OSError:
                    break
                if not stat.S_ISDIR(mode):
                    return parent
                break
        return None

    @property
    def is_absent(self) -> bool:
        """Whether nothing is at the path, with only directories on the way to it.

        Nothing can be made at a path whose way is blocked (:attr:`blocking_path`)
        until the entry in the way is moved.
        """
        return self.problem is PathProblem.MISSING and self.blocking_path is None

    def problem_as(self, kind: PathKind | None = None) -> PathProblem | None:
        """Return what keeps the path from being used as `kind`, or ``None``.

        An entry of another kind is named by what it is: a file is a regular
        file, and an executable a regular file that this process may run, so
        that a directory where a file is asked for is
        :attr:`PathProblem.IS_DIRECTORY`. Otherwise the problem is what kept
        the path from being looked at or opened, if anything did. With no
        `kind`, the entry may be of any kind.
        """
        if self.mode is None or kind is None:
            return self.problem
        if kind == "directory":
            if not stat.S_ISDIR(self.mode):
                return PathProblem.NOT_A_DIRECTORY
        elif not stat.S_ISREG(self.mode):
            return self._entry_problem(self.mode)
        elif kind == "executable" and not os.access(self.path, os.X_OK):
            return PathProblem.NOT_EXECUTABLE
        return self.problem

    def describe(self, kind: PathKind | None = None) -> str | None:
        """Return what keeps the path from being used as `kind`, in words, or ``None``.

        The words are those of :meth:`problem_as`, with what kept anything from
        being found, as in ``"cannot be read (Permission denied)"`` or ``"does
        not exist (a is not a directory)"``.
        """
        problem = self.problem_as(kind)
        if problem is None:
            return None
        if problem is not self.problem:
            return problem.value
        if self.blocking_path is not None:
            return f"{problem.value} ({self.blocking_path} is not a directory)"
        if self.reason:
            return f"{problem.value} ({self.reason})"
        return problem.value

    @staticmethod
    def _entry_problem(mode: int) -> PathProblem:
        """Return the problem of an entry of `mode` where a file is asked for."""
        if stat.S_ISDIR(mode):
            return PathProblem.IS_DIRECTORY
        if stat.S_ISFIFO(mode):
            return PathProblem.IS_NAMED_PIPE
        if stat.S_ISSOCK(mode):
            return PathProblem.IS_SOCKET
        if stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
            return PathProblem.IS_DEVICE
        if stat.S_ISLNK(mode):
            return PathProblem.IS_SYMBOLIC_LINK
        return PathProblem.NOT_A_FILE


class _RegularFileIO(FileIO):
    """The raw stream of a regular file, whose failed calls name the file.

    A read, ``seek`` or ``tell`` that the system cannot carry out raises
    :class:`~omphjc.exceptions.UnreadableFileError` with the system's words,
    such as ``"cannot be read (Input/output error)"``.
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

    def seek(self, offset: int, whence: int = os.SEEK_SET, /) -> int:
        try:
            return super().seek(offset, whence)
        except OSError as error:
            raise self._refusal(error) from None

    def tell(self) -> int:
        try:
            return super().tell()
        except OSError as error:
            raise self._refusal(error) from None

    def _refusal(self, error: OSError) -> UnreadableFileError:
        return _descriptor_refusal(self._path, error)


class _GzipFileIO(RawIOBase):
    """The decompressed bytes of a gzip file, whose failed reads name the file.

    A read of data that is not gzip, is cut short or is damaged raises
    :class:`~omphjc.exceptions.InvalidFileError` with the words of the gzip
    module, such as ``"is not a valid gzip file: Compressed file ended before
    the end-of-stream marker was reached"``. An empty file is not valid gzip
    either: it is refused as ``"is not a valid gzip file: it is empty"``.
    """

    def __init__(self, path: Path, file_stream: BufferedReader) -> None:
        super().__init__()
        self._path = path
        self._file_stream = file_stream
        self._gzip_stream = gzip.GzipFile(fileobj=file_stream)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: "WriteableBuffer", /) -> int:
        # One step of decompression at a time, so that a reader that stops
        # early, as at the end of a header, decompresses no further.
        try:
            n_bytes = self._gzip_stream.readinto1(buffer)
        except _GZIP_ERRORS as error:
            problem = f"is not a valid gzip file: {error}"
            raise InvalidFileError(self._path, problem) from None
        # A gzip file is a series of members (RFC 1952, section 2.2), and gzip
        # refuses a file with none, which the gzip module reads as no data.
        if n_bytes == 0 and self._file_stream.tell() == 0:
            raise InvalidFileError(self._path, "is not a valid gzip file: it is empty")
        return n_bytes

    def close(self) -> None:
        if not self.closed:
            self._gzip_stream.close()
            self._file_stream.close()
        super().close()


def open_regular_file(path: Path, *, follow_symlinks: bool = True) -> BufferedReader:
    """Open the regular file at `path` for reading its bytes.

    A path that leads to anything other than a regular file, such as a
    directory or a named pipe, is refused without waiting on it. A read,
    ``seek`` or ``tell`` of the stream that the system cannot carry out raises
    :class:`~omphjc.exceptions.UnreadableFileError`.

    Parameters
    ----------
    path : Path
        The path of the file.
    follow_symlinks : bool, optional
        Whether a symbolic link at `path` is followed. If false, such a link is
        refused. The open itself refuses it on every operating system but
        Windows, which has no ``O_NOFOLLOW``; there the entry at `path` is
        looked at just before the open. Links on the way to `path` are always
        followed.

    Raises
    ------
    MissingFileError
        If nothing is at `path` (:attr:`PathStatus.is_absent`).
    UnreadableFileError
        If `path` is not a regular file, is not a valid path or cannot be
        opened, or an entry on the way to it is not a directory. Also if it is
        a symbolic link that is not to be followed.
    """
    flags = _READ_FLAGS
    if not follow_symlinks:
        flags |= _NO_FOLLOW_FLAG
        if not _NO_FOLLOW_FLAG:
            status = PathStatus.observe(path, follow_symlinks=False)
            if status.problem_as("file") is not None:
                raise _path_refusal(status)
    try:
        descriptor = os.open(path, flags)
    except (OSError, ValueError) as error:
        # A link refused by the open is found by the second look, whatever error
        # the system gives for it, while a loop of links on the way keeps its own.
        status = PathStatus.from_error(path, error, follow_symlinks=follow_symlinks)
        raise _path_refusal(status) from None
    try:
        try:
            mode = os.fstat(descriptor).st_mode
        except OSError as error:
            raise _descriptor_refusal(path, error) from None
        status = PathStatus(path, mode=mode)
        if status.problem_as("file") is not None:
            raise _file_refusal(status)
    except BaseException:
        os.close(descriptor)
        raise
    return BufferedReader(_RegularFileIO(path, descriptor))


def open_decompressed_file(path: Path) -> BufferedReader:
    """Open the regular file at `path` for reading its bytes, decompressed.

    A file whose name ends in ``.gz`` is read as gzip data, and any other file
    as it is. A read of gzip data that is not valid raises
    :class:`~omphjc.exceptions.InvalidFileError`, and a read that the system
    cannot carry out :class:`~omphjc.exceptions.UnreadableFileError`.

    Raises
    ------
    MissingFileError
        If nothing is at `path` (:attr:`PathStatus.is_absent`).
    UnreadableFileError
        If `path` is not a regular file, is not a valid path or cannot be
        opened, or an entry on the way to it is not a directory.
    """
    file_stream = open_regular_file(path)
    if path.suffix != _GZIP_SUFFIX:
        return file_stream
    return BufferedReader(_GzipFileIO(path, file_stream))


def read_regular_file(path: Path, *, follow_symlinks: bool = True) -> bytes:
    """Return the bytes of the regular file at `path`.

    The file is opened by :func:`open_regular_file`, with the same refusals.

    Parameters
    ----------
    path : Path
        The path of the file.
    follow_symlinks : bool, optional
        Whether a symbolic link at `path` is followed, as for
        :func:`open_regular_file`.

    Raises
    ------
    MissingFileError
        If nothing is at `path` (:attr:`PathStatus.is_absent`).
    UnreadableFileError
        If `path` is not a regular file, is not a valid path or cannot be read,
        or an entry on the way to it is not a directory. Also if it is a
        symbolic link that is not to be followed.
    """
    with open_regular_file(path, follow_symlinks=follow_symlinks) as stream:
        return stream.read()


def read_text(path: Path, *, follow_symlinks: bool = True) -> str:
    """Return the text of the regular file at `path`, read as UTF-8.

    The file is read by :func:`read_regular_file` and decoded by
    :func:`decode_text`, with their refusals.

    Parameters
    ----------
    path : Path
        The path of the file.
    follow_symlinks : bool, optional
        Whether a symbolic link at `path` is followed, as for
        :func:`open_regular_file`.

    Raises
    ------
    MissingFileError
        If nothing is at `path` (:attr:`PathStatus.is_absent`).
    UnreadableFileError
        If `path` is not a regular file, is not a valid path or cannot be read,
        or an entry on the way to it is not a directory. Also if it is a
        symbolic link that is not to be followed.
    InvalidFileError
        If the file is not UTF-8 text.
    """
    return decode_text(read_regular_file(path, follow_symlinks=follow_symlinks), path)


def decode_text(content: bytes, path: Path) -> str:
    """Return `content`, the bytes of the file at `path`, as UTF-8 text.

    The line ends are kept as they are, so that a parser counts the characters
    of the file.

    Raises
    ------
    InvalidFileError
        If the bytes are not UTF-8 text. The message gives the first byte that
        is not and its position in the file.
    """
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as error:
        problem = (
            f"is not UTF-8 text (byte 0x{content[error.start]:02x} at position "
            f"{error.start}: {error.reason})"
        )
        raise InvalidFileError(path, problem) from None
    return text


def _path_refusal(status: PathStatus) -> MissingFileError | UnreadableFileError:
    """Return the refusal of a path that could not be looked at or opened as a file."""
    if status.is_absent:
        return MissingFileError(status.path, PathProblem.MISSING.value)
    return _file_refusal(status)


def _file_refusal(status: PathStatus) -> UnreadableFileError:
    """Return the refusal of a path that could not be opened or read as a file."""
    # The open or the read failed, so the file cannot be read even where the
    # status, taken after it, finds nothing wrong.
    problem = status.describe("file") or PathProblem.UNREADABLE.value
    return UnreadableFileError(status.path, problem)


def _descriptor_refusal(path: Path, error: OSError) -> UnreadableFileError:
    """Return the refusal of the file opened at `path`, whose descriptor failed."""
    # The file was opened, so the error is the descriptor's own, whatever the
    # path leads to now.
    return _file_refusal(PathStatus._unreadable(path, error))


def is_executable_file(path: str | os.PathLike[str]) -> bool:
    """Return whether `path` leads to a regular file that this process may run.

    A symbolic link is followed. An entry of another kind, such as a directory
    or a named pipe, is not an executable file whatever its mode.
    """
    return os.path.isfile(path) and os.access(path, os.X_OK)
