"""Check paths and read regular files.

* To read a file, call its format's ``read(path)`` or use
  :func:`open_regular_file` for a stream. The reader checks what it opens.
* To check a path without reading it, call :func:`validate_path` with the
  expected kind. Use ``required=False`` when absence alone is acceptable.
  :func:`validated_stat` checks it in the same way and returns what it looked
  at, such as the modification time.
  To check whether a name is taken, even by a dangling link, use
  :func:`~omphjc.safe_paths.is_occupied`.
* Wrap a single metadata operation such as ``path.stat()`` in
  ``with reading(path)``. For directory listings use the helpers in
  :mod:`omphjc.filetree`.
* Catch :class:`~omphjc.exceptions.FileReadError` where the caller can add
  a subject or remedy with ``with_context``. A system failure reports the
  system's reason and takes no remedy.
"""

import gzip
import os
import stat
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from io import BufferedReader, FileIO, RawIOBase
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeAlias, get_args, overload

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

    The path is looked at once (:func:`validated_stat`). Code that goes on to
    read the file needs no check first: the readers of this module refuse a
    path in the same way.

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
        How to put a refusal right, which ends its message. A path that
        cannot be looked at, or is not a valid path, takes none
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
    ValueError
        If `kind` is none of the three.

    Examples
    --------
    >>> print(validate_path(Path("."), "directory"))
    .
    >>> validate_path(Path("missing.dat"), "file", required=False) is None
    True
    """
    status = validated_stat(
        path,
        kind,
        required=required,
        follow_symlinks=follow_symlinks,
        subject=subject,
        remedy=remedy,
    )
    return None if status is None else path


@overload
def validated_stat(
    path: Path,
    kind: PathKind,
    *,
    required: Literal[True] = True,
    follow_symlinks: bool = True,
    subject: str | None = None,
    remedy: str | None = None,
) -> os.stat_result: ...


@overload
def validated_stat(
    path: Path,
    kind: PathKind,
    *,
    required: bool,
    follow_symlinks: bool = True,
    subject: str | None = None,
    remedy: str | None = None,
) -> os.stat_result | None: ...


def validated_stat(
    path: Path,
    kind: PathKind,
    *,
    required: bool = True,
    follow_symlinks: bool = True,
    subject: str | None = None,
    remedy: str | None = None,
) -> os.stat_result | None:
    """Return the status of `path` if it leads to an entry of `kind`, and refuse it otherwise.

    The path is checked as :func:`validate_path` checks it, and with the same
    parameters. The status that the check looked at is returned, so that a
    caller reads the size or the modification time of the entry that was
    checked, with one look at the path.

    Returns
    -------
    os.stat_result or None
        The status of the entry, or ``None`` when nothing is at `path` and
        it is not required.

    Raises
    ------
    MissingFileError
        If nothing is at `path` and it is required.
    UnreadableFileError
        If `path` leads to an entry of another kind, is not a valid path or
        cannot be looked at.
    ValueError
        If `kind` is none of the three.

    Examples
    --------
    >>> stat.S_ISDIR(validated_stat(Path("."), "directory").st_mode)
    True
    >>> validated_stat(Path("missing.dat"), "file", required=False) is None
    True
    """
    if kind not in get_args(PathKind):
        raise ValueError(
            f"{kind!r} is not a kind of path: give 'file', 'directory' or 'any'"
        )
    # From Python 3.14 on, Path.exists, Path.is_file and Path.is_dir return
    # False where stat fails, such as for a denied permission, since they call
    # os.path (https://github.com/python/cpython/blob/3.14/Lib/pathlib/__init__.py).
    try:
        status = os.stat(path, follow_symlinks=follow_symlinks)
    except (OSError, ValueError) as error:
        refusal = _lookup_error(path, error)
        if not required and isinstance(refusal, MissingFileError):
            return None
    else:
        problem = _kind_problem(status.st_mode, kind)
        if problem is None:
            return status
        refusal = UnreadableFileError(path, problem)
    # Raised outside the handler, so that an error which the caller is handling
    # stays the context of the refusal.
    raise refusal.with_context(subject=subject, remedy=remedy)


def _kind_problem(mode: int, kind: PathKind) -> str | None:
    """Return what keeps an entry of file mode `mode` from being of `kind`, or ``None``."""
    if kind == "any":
        return None
    if kind == "directory":
        if stat.S_ISDIR(mode):
            return None
        return "is a symbolic link" if stat.S_ISLNK(mode) else "is not a directory"
    if stat.S_ISREG(mode):
        return None
    if stat.S_ISDIR(mode):
        return "is a directory"
    if stat.S_ISFIFO(mode):
        return "is a named pipe"
    if stat.S_ISSOCK(mode):
        return "is a socket"
    if stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
        return "is a device"
    if stat.S_ISLNK(mode):
        return "is a symbolic link"
    return "is not a file"


def _lookup_error(
    path: Path, error: OSError | ValueError
) -> MissingFileError | UnreadableFileError:
    """Return the error of a look at `path` that raised `error`.

    Nothing is at a path under a regular file, as at one whose folder is
    missing. A path that is not valid, such as one with a null byte, cannot be
    looked at any more than one that the system refuses.
    """
    if isinstance(error, (FileNotFoundError, NotADirectoryError)):
        return MissingFileError(path, "does not exist")
    if isinstance(error, ValueError):
        # Some versions of Python start the reason with the name of the function.
        function, separator, rest = str(error).partition(": ")
        reason = rest if separator and function.isidentifier() else str(error)
        return UnreadableFileError(
            path, f"is not a valid path ({reason})", from_system=True
        )
    return _system_refusal(path, error)


def _system_refusal(path: Path, error: OSError) -> UnreadableFileError:
    """Return the error of a call on `path` that the system refused with `error`."""
    return UnreadableFileError(
        path, f"cannot be read ({error.strerror or error})", from_system=True
    )


def _open_error(
    path: Path,
    error: OSError | ValueError,
    kind: PathKind,
    *,
    follow_symlinks: bool = True,
) -> MissingFileError | UnreadableFileError:
    """Return the error of an open of `path` as `kind` that raised `error`.

    The system's error for an entry of another kind differs between operating
    systems, so the path is looked at again when the error does not say that
    nothing is there, and an entry of another kind is named by what it is.
    """
    if isinstance(error, (ValueError, FileNotFoundError)):
        return _lookup_error(path, error)
    # For the listing of a directory, ENOTDIR may be about the path itself.
    # For the open of a file it is about a folder on the way.
    if isinstance(error, NotADirectoryError) and kind == "file":
        return _lookup_error(path, error)
    try:
        mode = os.stat(path, follow_symlinks=follow_symlinks).st_mode
    except (OSError, ValueError) as lookup:
        if isinstance(error, NotADirectoryError):
            return _lookup_error(path, lookup)
    else:
        # Windows denies the permission to open a directory as a file.
        if problem := _kind_problem(mode, kind):
            return UnreadableFileError(path, problem)
    return _system_refusal(path, error)


@contextmanager
def reading(path: str | os.PathLike[str], kind: PathKind = "any") -> Iterator[None]:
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
    path : str or path-like
        The path that the block reads.
    kind : {"any", "file", "directory"}, optional
        The default reports the failure without looking at the path again.
        Specify a kind only when opening a file or directory, so a failure
        can name an entry of the wrong kind.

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
        path = Path(path)
        if kind == "any":
            raise _lookup_error(path, error) from None
        raise _open_error(path, error, kind) from None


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
            raise _system_refusal(self._path, error) from None

    def readall(self) -> bytes:
        try:
            return super().readall()
        except OSError as error:
            raise _system_refusal(self._path, error) from None

    def seek(self, offset: int, whence: int = os.SEEK_SET, /) -> int:
        try:
            return super().seek(offset, whence)
        except OSError as error:
            raise _system_refusal(self._path, error) from None

    def tell(self) -> int:
        try:
            return super().tell()
        except OSError as error:
            raise _system_refusal(self._path, error) from None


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
        raise _open_error(
            path, error, "file", follow_symlinks=follow_symlinks
        ) from None
    try:
        try:
            mode = os.fstat(descriptor).st_mode
        except OSError as error:
            raise _system_refusal(path, error) from None
        if problem := _kind_problem(mode, "file"):
            raise UnreadableFileError(path, problem)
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
