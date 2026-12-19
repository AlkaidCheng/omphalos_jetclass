"""The errors that several modules of omphjc raise and no class owns.

An error that one class raises is defined beside that class, such as
:class:`~omphjc.stamps.StampError`.
"""

import copy
import errno
from pathlib import Path
from typing import Any, TypeVar

_FileReadErrorT = TypeVar("_FileReadErrorT", bound="FileReadError")


class FileReadError(Exception):
    """A file or directory that could not be read.

    The message names the path and says what is wrong with it. It starts with
    the subject of the error, when it has one, and ends with its remedy::

        `processes.TTBar.madgraph.madspin_card`: /work/madspin/TTBar.dat does not exist.
        Restore the file, or change the path in the catalogue.

    The code that finds the problem raises the error with what it knows, and a
    caller that knows more adds it (:meth:`with_context`). A caller that
    reports the error catches this class, and one to which a missing file is
    normal catches :class:`MissingFileError`.

    Parameters
    ----------
    path : Path
        The path of the file or directory.
    problem : str
        What is wrong, said of the path, such as ``"does not exist"`` or
        ``"is a directory"``.
    subject : str, optional
        What the path is to the code that reads it, such as the key of the
        catalogue that names it.
    remedy : str, optional
        How to put the problem right, as one or more sentences. An error that
        is :attr:`from_system` keeps none.

    Attributes
    ----------
    from_system : bool
        Whether the path could not be looked at: the operating system refused
        the read, as it does for a denied permission, or the path is not a
        valid one. A remedy for a file that is missing or of another kind
        would not put this right, so the error takes none. Only an
        :class:`UnreadableFileError` can be from the system.
    """

    from_system: bool = False

    def __init__(
        self,
        path: Path,
        problem: str,
        *,
        subject: str | None = None,
        remedy: str | None = None,
    ) -> None:
        super().__init__(path, problem)
        self._set_fields(path, problem, subject, remedy)

    def __str__(self) -> str:
        message = f"{self.path} {self.problem}"
        if self.subject is not None:
            message = f"{self.subject}: {message}"
        if self.remedy is not None:
            message = f"{message}.\n{self.remedy}"
        return message

    def __reduce__(self) -> tuple[Any, ...]:
        # The reduction of an OSError would make the error again from its errno,
        # strerror and filename, which are not the arguments of this class.
        return type(self), (self.path, self.problem), vars(self)

    def with_context(
        self: _FileReadErrorT,
        *,
        subject: str | None = None,
        remedy: str | None = None,
    ) -> _FileReadErrorT:
        """Return a copy of the error with a subject and a remedy added.

        A subject or a remedy that the error already has is kept, since the
        code nearer the file knows it better.
        """
        error = copy.copy(self)
        error._set_fields(
            self.path, self.problem, self.subject or subject, self.remedy or remedy
        )
        return error

    def _set_fields(
        self, path: Path, problem: str, subject: str | None, remedy: str | None
    ) -> None:
        self.path = path
        self.problem = problem
        self.subject = subject
        self.remedy = None if self.from_system else remedy


class MissingFileError(FileReadError, FileNotFoundError):
    """A path at which nothing is, such as a path under a regular file.

    As a :class:`FileNotFoundError`, it has the ``errno`` ``ENOENT``, the
    problem as ``strerror`` and the path as ``filename``.
    """

    def __init__(
        self,
        path: Path,
        problem: str,
        *,
        subject: str | None = None,
        remedy: str | None = None,
    ) -> None:
        # An OSError takes its fields from the arguments of OSError.__init__
        # when a subclass defines __init__ (oserror_use_init in
        # https://github.com/python/cpython/blob/3.12/Objects/exceptions.c).
        OSError.__init__(self, errno.ENOENT, problem, str(path))
        self._set_fields(path, problem, subject, remedy)


class UnreadableFileError(FileReadError, OSError):
    """A path that leads to something that cannot be read as asked.

    The problem names an entry of another kind, such as ``"is a directory"``,
    or gives the system's words for its refusal, such as ``"cannot be read
    (Permission denied)"``. As an :class:`OSError`, it has the problem as
    ``strerror``, the path as ``filename`` and no ``errno``.

    Parameters
    ----------
    from_system : bool, optional
        Whether the path could not be looked at
        (:attr:`FileReadError.from_system`).
    """

    def __init__(
        self,
        path: Path,
        problem: str,
        *,
        subject: str | None = None,
        remedy: str | None = None,
        from_system: bool = False,
    ) -> None:
        # As for MissingFileError, the fields come from OSError.__init__.
        OSError.__init__(self, None, problem, str(path))
        self.from_system = from_system
        self._set_fields(path, problem, subject, remedy)


class InvalidFileError(FileReadError, ValueError):
    """A file whose content is not of the format that it is read as.

    The problem names the format and what is wrong with the content, such as
    ``"is not UTF-8 text"``.
    """
