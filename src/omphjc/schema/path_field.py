"""Fields whose value is the path of a file or of a directory."""

from dataclasses import dataclass, replace
from enum import Enum
from functools import cached_property
from pathlib import Path
from typing import Any, ClassVar, Literal, TypeVar, overload

from omphjc.schema.schema import Field, Schema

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

    A field is a :class:`FilePathField` or a :class:`DirectoryPathField`.
    Reading the file checks nothing: the code that uses the path asks for it
    with :meth:`resolved_path`, which checks it.

    A relative path resolves against `base_dir`. A schema that holds path
    fields states that directory, as an absolute path, in a field of its
    own named ``base_dir``, and each path field takes it from there when an
    object is made.

    Parameters
    ----------
    name : str
        The field, with where the file holds it, such as
        ``"Process 'HToBB': madspin_card"``.
    raw_path : str
        The path as the file writes it, absolute or relative.
    base_dir : Path, optional
        The directory that a relative path resolves against. Defaults to the
        current directory.
    """

    description: ClassVar[str] = "a string"
    kind: ClassVar[PathKind]

    name: str
    raw_path: str
    base_dir: Path = Path()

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

        The path is not looked for. A path field of the class is returned as
        it is, and any other value gives ``None``.

        Parameters
        ----------
        value
            The path as a file writes it, or a path field.
        place : str
            Where the path is written, which becomes the name of the field.
        """
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            return None
        return cls(place, value)

    def schema_post_init(self: _PathFieldT, schema: Schema) -> _PathFieldT:
        """Return the path field with the directory of the schema that holds it.

        The directory is the field ``base_dir`` of `schema`. A schema without
        one leaves the path field as it is.

        Raises
        ------
        ValueError
            If the directory is a relative path. It would resolve against the
            directory that the path is first used from.
        """
        base_dir = getattr(schema, "base_dir", None)
        if base_dir is None:
            return self
        if not Path(base_dir).is_absolute():
            raise ValueError(f"base_dir must be an absolute path, got {base_dir!r}")
        return self if base_dir == self.base_dir else replace(self, base_dir=base_dir)

    @overload
    def resolved_path(self, *, required: Literal[True] = ...) -> Path: ...

    @overload
    def resolved_path(self, *, required: bool) -> Path | None: ...

    def resolved_path(self, *, required: bool = True) -> Path | None:
        """Return the absolute path, checked to be a file or directory of its kind.

        A relative path is taken relative to :attr:`base_dir`, and ``..`` and
        symbolic links are resolved. The path is resolved once, and checked
        on every call.

        Parameters
        ----------
        required : bool, optional
            Whether the path must exist. When it need not, a path that is not
            of its kind gives ``None``. Defaults to ``True``.

        Raises
        ------
        FileNotFoundError
            If the path is required and is not of its kind. The message names
            the field and the path as written.
        """
        path = self._absolute_path
        if self.kind.matches(path):
            return path
        if not required:
            return None
        kind = self.kind.value
        raise FileNotFoundError(
            f"{self.name} {self.raw_path!r} names {path}, which is not a {kind}. "
            f"Restore the {kind}, or change the path in the catalogue."
        )

    @cached_property
    def _absolute_path(self) -> Path:
        return (self.base_dir / self.raw_path).resolve()


class FilePathField(PathField):
    """A field whose value is the path of a file."""

    kind: ClassVar[PathKind] = PathKind.FILE


class DirectoryPathField(PathField):
    """A field whose value is the path of a directory."""

    kind: ClassVar[PathKind] = PathKind.DIRECTORY
