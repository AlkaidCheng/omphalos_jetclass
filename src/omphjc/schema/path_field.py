"""Fields whose value is the path of a file or of a directory."""

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, ClassVar, Literal, TypeVar, overload

from omphjc.safe_paths import lexical_path
from omphjc.schema.schema import Field

_PathFieldT = TypeVar("_PathFieldT", bound="PathField")


class PathKind(Enum):
    """What a path field names: a file or a directory."""

    FILE = "file"
    DIRECTORY = "directory"

    def matches(self, path: Path) -> bool:
        """Whether `path` is a file or a directory, as this kind says."""
        return path.is_file() if self is PathKind.FILE else path.is_dir()


@dataclass(frozen=True)
class PathField(Field):
    """The base class of a field whose value is a path, kept as a file writes it.

    A field is a :class:`FilePathField` or a :class:`DirectoryPathField`. It
    holds the path as written and looks for nothing: the code that uses the
    path asks for it with :meth:`resolved_path`, and says which directory a
    relative path is relative to.

    Parameters
    ----------
    raw_path : str
        The path as the file writes it, absolute or relative.
    """

    description: ClassVar[str] = "a string"
    kind: ClassVar[PathKind]

    raw_path: str

    def __post_init__(self) -> None:
        if not hasattr(type(self), "kind"):
            raise TypeError(
                "PathField is a base class. Use FilePathField or DirectoryPathField."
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
            Whether the path must exist. When it need not, a path that is not
            of its kind gives ``None``. Defaults to ``True``.

        Returns
        -------
        Path or None
            The path with ``..`` removed as text. A symbolic link in the path
            is kept: the result names the link, not what it points to.

        Raises
        ------
        FileNotFoundError
            If the path is required and does not exist, or is not a file or
            directory of its kind. The message says which, with the path as
            written and the path that it names.
        """
        path = lexical_path(base_dir / self.raw_path)
        if self.kind.matches(path):
            return path
        if not required:
            return None
        problem = f"is not a {self.kind.value}" if path.exists() else "does not exist"
        raise FileNotFoundError(f"{self.raw_path!r} names {path}, which {problem}")


class FilePathField(PathField):
    """A field whose value is the path of a file."""

    kind: ClassVar[PathKind] = PathKind.FILE


class DirectoryPathField(PathField):
    """A field whose value is the path of a directory."""

    kind: ClassVar[PathKind] = PathKind.DIRECTORY
