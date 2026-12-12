"""Fields whose value is the path of a file or of a directory."""

from abc import abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Literal, TypeVar, overload

from omphjc.exceptions import UnreadableFileError
from omphjc.file_access import PathProblem, PathStatus
from omphjc.safe_paths import lexical_path
from omphjc.schema.schema import Field

_PathFieldT = TypeVar("_PathFieldT", bound="PathField")


@dataclass(frozen=True)
class PathField(Field):
    """The base class of a field whose value is a path, kept as a file writes it.

    A subclass states the kind of entry that the path names, `kind`, and
    checks that a path is of that kind (:meth:`matches_kind`). It may also say
    what keeps a path from being of the kind (:meth:`kind_problem`). omphjc
    defines two: :class:`FilePathField` and :class:`DirectoryPathField`. A
    field holds the path as written and looks for nothing: the code that uses
    the path asks for it with :meth:`resolved_path`, and says which directory
    a relative path is relative to.

    Parameters
    ----------
    raw_path : str
        The path as the file writes it, absolute or relative.

    Attributes
    ----------
    kind : str
        What the path names, as a message writes it, such as ``"file"``.

    Raises
    ------
    TypeError
        If the class does not state its kind as a string.
    """

    description: ClassVar[str] = "a string"
    kind: ClassVar[str]

    raw_path: str

    def __post_init__(self) -> None:
        if not isinstance(getattr(type(self), "kind", None), str):
            raise TypeError(
                f"{type(self).__name__} does not state its kind. Set its class "
                'attribute kind to a string, such as "file".'
            )

    @classmethod
    def from_value(
        cls: type[_PathFieldT], value: Any, place: str
    ) -> _PathFieldT | None:
        """Return the path field for a path written as a string.

        A path field of the class is returned as it is, and any other value
        gives ``None``.

        Parameters
        ----------
        value
            The path as a file writes it, or a path field.
        place : str
            Where the path is written. A path field does not keep it.
        """
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            return None
        return cls(value)

    @property
    def is_absolute(self) -> bool:
        """Whether the file writes the path as an absolute path."""
        return Path(self.raw_path).is_absolute()

    def location(self, base_dir: Path) -> Path:
        """Return the absolute path that the field names, whether or not it exists.

        A relative path is relative to `base_dir`. The filesystem is not read
        (:func:`omphjc.safe_paths.lexical_path`): ``..`` is removed as text, and
        a symbolic link in the path is kept.
        """
        return lexical_path(base_dir / self.raw_path)

    @staticmethod
    @abstractmethod
    def matches_kind(path: Path) -> bool:
        """Whether `path` names an entry of the field's kind.

        For a file or a directory, a symbolic link counts as what it points
        to.
        """

    @overload
    def resolved_path(
        self, base_dir: Path, *, required: Literal[True] = ...
    ) -> Path: ...

    @overload
    def resolved_path(self, base_dir: Path, *, required: bool) -> Path | None: ...

    def resolved_path(self, base_dir: Path, *, required: bool = True) -> Path | None:
        """Return the absolute path, checked to be a file or directory of its kind.

        Parameters
        ----------
        base_dir : Path
            The directory that a relative path is relative to, such as the
            directory of the file that names the path. An absolute path does
            not use it.
        required : bool, optional
            Whether the path must exist. When it need not, a path where nothing
            is (:attr:`omphjc.file_access.PathStatus.is_absent`) gives ``None``.
            Defaults to ``True``.

        Returns
        -------
        Path or None
            The path with ``..`` removed as text. A symbolic link in the path
            is kept: the result names the link, not what it points to.

        Raises
        ------
        UnreadableFileError
            If the path cannot be read, such as a path in a directory that
            cannot be searched.
        FileNotFoundError
            If the path is not a file or directory of its kind, such as a
            required path that does not exist or a directory where a file is
            expected. The message says which (:meth:`problem`), with the path as
            written and the path that it names.
        """
        path = self.location(base_dir)
        if self.matches_kind(path):
            return path
        status = PathStatus.observe(path)
        if status.is_absent and not required:
            return None
        problem = self.kind_problem(status)
        if status.problem is PathProblem.UNREADABLE:
            raise UnreadableFileError(path, problem)
        raise FileNotFoundError(f"{self.raw_path!r} names {path}, which {problem}")

    def problem(self, path: Path, *, required: bool = True) -> str | None:
        """Return what is wrong with `path` as the path of the field, or ``None``.

        The path must name an entry of the field's kind, apart from a path that
        is not `required`, where nothing may be
        (:attr:`omphjc.file_access.PathStatus.is_absent`). The problem is said
        of the path, such as ``"does not exist"``, ``"is a directory"`` or
        ``"cannot be read (Permission denied)"``.
        """
        if self.matches_kind(path):
            return None
        status = PathStatus.observe(path)
        if status.is_absent and not required:
            return None
        return self.kind_problem(status)

    def kind_problem(self, status: PathStatus) -> str:
        """Return what keeps the path that `status` looked at from being of the kind.

        It is asked only of a path that :meth:`matches_kind` refused. The
        problem is said of the path, such as ``"does not exist"``. The base class
        says what keeps the path from being used at all
        (:meth:`omphjc.file_access.PathStatus.describe`), else that it is not of
        the kind, as in ``"is not a symbolic link"``.
        """
        return status.describe() or f"is not a {self.kind}"


class FilePathField(PathField):
    """A field whose value is the path of a file."""

    kind: ClassVar[str] = "file"

    @staticmethod
    def matches_kind(path: Path) -> bool:
        return PathStatus.observe(path).problem_as("file") is None

    def kind_problem(self, status: PathStatus) -> str:
        return status.describe("file") or super().kind_problem(status)


class DirectoryPathField(PathField):
    """A field whose value is the path of a directory."""

    kind: ClassVar[str] = "directory"

    @staticmethod
    def matches_kind(path: Path) -> bool:
        return PathStatus.observe(path).problem_as("directory") is None

    def kind_problem(self, status: PathStatus) -> str:
        return status.describe("directory") or super().kind_problem(status)
