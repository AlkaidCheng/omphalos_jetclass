"""Check what is at a path, and open or read a regular file without waiting on
anything else.

:func:`validate_path` is the one check of a path: it returns the path when it
leads to what is asked for, and raises the error that says what is wrong
otherwise. The readers open a file directly and raise the same errors, so
code that reads a file never checks its path first. :func:`reading` gives the
same errors to a call that has no reader here, such as a stat.
"""

import gzip
import os
import stat
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from enum import Enum
from io import BufferedReader, FileIO, RawIOBase
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeAlias, overload

from omphjc.exceptions import (
    FileReadError,
    InvalidFileError,
    MissingFileError,
    UnreadableFileError,
)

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

PathKind: TypeAlias = Literal["file", "directory", "any"]


@overload
def validate_path(
    path: Path,
    kind: PathKind,
    *,
    required: Literal[True] = True,
    follow_symlinks: bool = True,
    subject: str | None = None,
    remedy: str | None = None,
) -> Path: ...


@overload
def validate_path(
    path: Path,
    kind: PathKind,
    *,
    required: bool,
    follow_symlinks: bool = True,
    subject: str | None = None,
    remedy: str | None = None,
) -> Path | None: ...


def validate_path(
    path: Path,
    kind: PathKind,
    *,
    required: bool = True,
    follow_symlinks: bool = True,
    subject: str | None = None,
    remedy: str | None = None,
) -> Path | None:
    """Return `path` if it leads to an entry of `kind`, and refuse it otherwise.

    The path is looked at once. Code that goes on to read the file needs no
    check first: the readers of this module refuse a path in the same way.

    Parameters
    ----------
    path : Path
        The path to check.
    kind : {"file", "directory", "any"}
        What the path must lead to: a regular file, a directory, or an entry
        of any kind.
    required : bool, optional
        Whether something must be at the path. If false, a path at which
        nothing is gives ``None``. Any other problem is still refused.
    follow_symlinks : bool, optional
        Whether a symbolic link at `path` is followed. If false, the link is
        the entry looked at: it is refused as a file or a directory, and is an
        entry of any kind even when it leads to nothing. Links on the way to
        `path` are always followed.
    subject : str, optional
        What the path is to the caller, which starts the message of a refusal.
    remedy : str, optional
        How to put a refusal right, which ends its message. A path that the
        system does not let omphjc look at takes none
        (:attr:`~omphjc.exceptions.FileReadError.from_system`).

    Returns
    -------
    Path or None
        `path`, or ``None`` when nothing is there and the path is not
        required.

    Raises
    ------
    MissingFileError
        If nothing is at `path` and it is required.
    UnreadableFileError
        If `path` leads to an entry of another kind, is not a valid path or
        cannot be looked at.

    Examples
    --------
    >>> validate_path(Path("cards/run_card.dat"), "file")
    PosixPath('cards/run_card.dat')
    >>> validate_path(Path("models"), "directory", required=False) is None
    True
    """
    status = _PathStatus.observe(path, follow_symlinks=follow_symlinks)
    problem = status.problem_as(kind)
    if problem is None:
        return path
    if problem is _PathProblem.MISSING and not required:
        return None
    raise status.error(kind).with_context(subject=subject, remedy=remedy)


@contextmanager
def reading(path: Path, kind: PathKind = "file") -> Iterator[None]:
    """Raise an error of the system in the block as that of a read of `path`.

    It is for a call on `path` that has no reader in this module, such as a
    stat or the listing of a directory, so that its failure names the path as
    a failed read does::

        with reading(path):
            n_bytes = path.stat().st_size

    The block holds only the call: an error of anything else in it would be
    taken for an error of the path.

    Parameters
    ----------
    path : Path
        The path that the block reads.
    kind : {"file", "directory", "any"}, optional
        What the block reads the path as. An entry of another kind is named
        by what it is.

    Raises
    ------
    MissingFileError
        If the block found nothing at `path`.
    UnreadableFileError
        If the block could not read `path`, or `path` is not a valid path.
    """
    try:
        yield
    except FileReadError:
        raise
    except (OSError, ValueError) as error:
        raise _PathStatus.from_error(path, error).error(kind) from None


class _PathProblem(Enum):
    """What keeps a path from being used, with the words that say it of the path.

    The first three keep anything from being found at the path. The others say
    how the entry found differs from the one asked for
    (:meth:`_PathStatus.problem_as`). A symbolic link is found only by a look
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


@dataclass(frozen=True)
class _PathStatus:
    """What a look at a path found, from which its error is made.

    :meth:`observe` looks at a path, and :meth:`from_error` reads the error
    that a call on it raised. :meth:`error` gives the error of a path that
    cannot be used as a file, a directory or an entry of any kind.

    Parameters
    ----------
    path : Path
        The path.
    mode : int or None, optional
        The mode of the entry at the path (``st_mode``), or ``None`` when none
        was found.
    problem : _PathProblem or None, optional
        What kept the path from being looked at or opened:
        :attr:`_PathProblem.MISSING`, :attr:`~_PathProblem.UNREADABLE` or
        :attr:`~_PathProblem.INVALID`. An unreadable path may still have the
        `mode` of the entry found at it.
    reason : str or None, optional
        The system's words for an unreadable path, or Python's for an invalid
        one, such as ``"Permission denied"``.
    """

    path: Path
    mode: int | None = None
    problem: _PathProblem | None = None
    reason: str | None = None

    @classmethod
    def observe(cls, path: Path, *, follow_symlinks: bool = True) -> "_PathStatus":
        """Return the status of `path`, from a look at what it leads to.

        With `follow_symlinks` false, a symbolic link at `path` is looked at
        itself, and is :attr:`_PathProblem.IS_SYMBOLIC_LINK` where a file is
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
    ) -> "_PathStatus":
        """Return the status of `path` told by `error`, raised by a call on it.

        Two errors are told apart by a second look at the path, as
        :meth:`observe` does with `follow_symlinks`:

        - A path that cannot be read keeps the mode of the entry found with
          the error. The entry can explain the error, as a directory does when
          Windows refuses its open with a denied permission.
        - A :class:`NotADirectoryError` is raised both for a path under a
          file, at which nothing is, and for the listing of a file, which is
          an entry of another kind.
        """
        status = cls._from_error_alone(path, error)
        if isinstance(error, NotADirectoryError):
            return cls.observe(path, follow_symlinks=follow_symlinks)
        if status.problem is _PathProblem.UNREADABLE:
            observed = cls.observe(path, follow_symlinks=follow_symlinks)
            if observed.mode is not None:
                return replace(status, mode=observed.mode)
        return status

    @classmethod
    def _from_error_alone(
        cls, path: Path, error: OSError | ValueError
    ) -> "_PathStatus":
        """Return the status that `error` tells of `path`, with no second look."""
        if isinstance(error, ValueError):
            # Python names the function that refused the path, as in "stat:
            # embedded null character in path", in some of its versions.
            message = str(error)
            function_name, separator, rest = message.partition(": ")
            reason = rest if separator and function_name.isidentifier() else message
            return cls(path, problem=_PathProblem.INVALID, reason=reason)
        # A stat or open of a path under a file raises NotADirectoryError.
        if isinstance(error, (FileNotFoundError, NotADirectoryError)):
            return cls(path, problem=_PathProblem.MISSING)
        return cls._unreadable(path, error)

    @classmethod
    def _unreadable(cls, path: Path, error: OSError) -> "_PathStatus":
        """Return the status of `path`, which `error` kept from being read."""
        return cls(
            path, problem=_PathProblem.UNREADABLE, reason=error.strerror or str(error)
        )

    def problem_as(self, kind: PathKind) -> _PathProblem | None:
        """Return what keeps the path from being used as `kind`, or ``None``.

        An entry of another kind is named by what it is, so that a directory
        where a file is asked for is :attr:`_PathProblem.IS_DIRECTORY`.
        Otherwise the problem is what kept the path from being looked at or
        opened, if anything did.
        """
        if self.mode is None or kind == "any":
            return self.problem
        if kind == "directory":
            if not stat.S_ISDIR(self.mode):
                return _PathProblem.NOT_A_DIRECTORY
        elif not stat.S_ISREG(self.mode):
            return self._entry_problem(self.mode)
        return self.problem

    def error(self, kind: PathKind) -> MissingFileError | UnreadableFileError:
        """Return the error of the path, which cannot be used as `kind`.

        The error is a :class:`~omphjc.exceptions.MissingFileError` where
        nothing is at the path. Otherwise it is an
        :class:`~omphjc.exceptions.UnreadableFileError` that names the entry
        of another kind, as in ``"is a directory"``, or gives the reason of a
        path that cannot be read or is not valid, as in ``"cannot be read
        (Permission denied)"``. A status that finds nothing wrong, as one
        taken after a failed read may, says only that the path "cannot be
        read". Only an error with the words of the system is from the system.
        """
        problem = self.problem_as(kind) or _PathProblem.UNREADABLE
        if problem is _PathProblem.MISSING:
            return MissingFileError(self.path, problem.value)
        words = problem.value
        if problem is self.problem and self.reason:
            words = f"{words} ({self.reason})"
        return UnreadableFileError(
            self.path, words, from_system=problem is _PathProblem.UNREADABLE
        )

    @staticmethod
    def _entry_problem(mode: int) -> _PathProblem:
        """Return the problem of an entry of `mode` where a file is asked for."""
        if stat.S_ISDIR(mode):
            return _PathProblem.IS_DIRECTORY
        if stat.S_ISFIFO(mode):
            return _PathProblem.IS_NAMED_PIPE
        if stat.S_ISSOCK(mode):
            return _PathProblem.IS_SOCKET
        if stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
            return _PathProblem.IS_DEVICE
        if stat.S_ISLNK(mode):
            return _PathProblem.IS_SYMBOLIC_LINK
        return _PathProblem.NOT_A_FILE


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
            raise _descriptor_refusal(self._path, error) from None

    def readall(self) -> bytes:
        try:
            return super().readall()
        except OSError as error:
            raise _descriptor_refusal(self._path, error) from None

    def seek(self, offset: int, whence: int = os.SEEK_SET, /) -> int:
        try:
            return super().seek(offset, whence)
        except OSError as error:
            raise _descriptor_refusal(self._path, error) from None

    def tell(self) -> int:
        try:
            return super().tell()
        except OSError as error:
            raise _descriptor_refusal(self._path, error) from None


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
        If nothing is at `path`.
    UnreadableFileError
        If `path` is not a regular file, is not a valid path or cannot be
        opened. Also if it is a symbolic link that is not to be followed.
    """
    flags = _READ_FLAGS
    if not follow_symlinks:
        flags |= _NO_FOLLOW_FLAG
        if not _NO_FOLLOW_FLAG:
            validate_path(path, "file", follow_symlinks=False)
    try:
        descriptor = os.open(path, flags)
    except (OSError, ValueError) as error:
        # A link refused by the open is found by the second look, whatever error
        # the system gives for it, while a loop of links on the way keeps its own.
        status = _PathStatus.from_error(path, error, follow_symlinks=follow_symlinks)
        raise status.error("file") from None
    try:
        try:
            mode = os.fstat(descriptor).st_mode
        except OSError as error:
            raise _descriptor_refusal(path, error) from None
        status = _PathStatus(path, mode=mode)
        if status.problem_as("file") is not None:
            raise status.error("file")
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
        If nothing is at `path`.
    UnreadableFileError
        If `path` is not a regular file, is not a valid path or cannot be
        opened.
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
        If nothing is at `path`.
    UnreadableFileError
        If `path` is not a regular file, is not a valid path or cannot be read.
        Also if it is a symbolic link that is not to be followed.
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
        If nothing is at `path`.
    UnreadableFileError
        If `path` is not a regular file, is not a valid path or cannot be read.
        Also if it is a symbolic link that is not to be followed.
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


def _descriptor_refusal(
    path: Path, error: OSError
) -> MissingFileError | UnreadableFileError:
    """Return the refusal of the file opened at `path`, whose descriptor failed."""
    # The file was opened, so the error is the descriptor's own, whatever the
    # path leads to now.
    return _PathStatus._unreadable(path, error).error("file")
