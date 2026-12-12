"""The errors that several modules of omphjc raise and no class owns.

An error that one class raises is defined beside that class, such as
:class:`~omphjc.projects.record_file.RecordFileError`.
"""

import errno
from pathlib import Path


class FileReadError(Exception):
    """A file that could not be read.

    The message names the path and says what kept the file from being read. A
    caller that reports the error catches this class, and one to which a
    missing file is normal catches :class:`FileNotFoundError`.

    Parameters
    ----------
    path : Path
        The path of the file.
    problem : str
        What kept the file from being read, said of its path, such as
        ``"does not exist"`` or ``"is a directory"``.
    """

    def __init__(self, path: Path, problem: str) -> None:
        super().__init__(path, problem)
        self.path = path
        self.problem = problem

    def __str__(self) -> str:
        return f"{self.path} {self.problem}"

    def __reduce__(self) -> tuple[type["FileReadError"], tuple[Path, str]]:
        # The reduction of an OSError would make the error again from its errno,
        # strerror and filename, which are not the arguments of this class.
        return type(self), (self.path, self.problem)


class MissingFileError(FileReadError, FileNotFoundError):
    """A path at which nothing is, with only directories on the way to it.

    As a :class:`FileNotFoundError`, it has the ``errno`` ``ENOENT``, the
    problem as ``strerror`` and the path as ``filename``.
    """

    def __init__(self, path: Path, problem: str) -> None:
        # An OSError takes its fields from the arguments of OSError.__init__
        # when a subclass defines __init__ (oserror_use_init in
        # https://github.com/python/cpython/blob/3.12/Objects/exceptions.c).
        OSError.__init__(self, errno.ENOENT, problem, str(path))
        self.path = path
        self.problem = problem


class UnreadableFileError(FileReadError, OSError):
    """A path that does not lead to a regular file that can be read.

    The problem is that of the path, such as ``"is a directory"`` or ``"cannot
    be read (Permission denied)"`` (:meth:`omphjc.file_access.PathStatus.describe`).
    As an :class:`OSError`, it has the problem as ``strerror``, the path as
    ``filename`` and no ``errno``.
    """

    def __init__(self, path: Path, problem: str) -> None:
        # As for MissingFileError, the fields come from OSError.__init__.
        OSError.__init__(self, None, problem, str(path))
        self.path = path
        self.problem = problem


class InvalidFileError(FileReadError, ValueError):
    """A file whose content is not of the format that it is read as.

    The problem names the format and what is wrong with the content, such as
    ``"is not UTF-8 text"``.
    """
