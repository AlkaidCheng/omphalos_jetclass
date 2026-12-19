"""Fields whose value is the path of a file or of a directory."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, TypeVar, get_args

from omphjc.file_access import PathKind
from omphjc.safe_paths import lexical_path
from omphjc.schema.schema import Field

_PathFieldT = TypeVar("_PathFieldT", bound="PathField")


@dataclass(frozen=True)
class PathField(Field):
    """The base class of a field whose value is a path, kept as a file writes it.

    A subclass states the kind of entry that the path names, `kind`. omphjc
    defines two: :class:`FilePathField` and :class:`DirectoryPathField`. A
    field holds the path as written and looks for nothing: the code that uses
    the path takes its :meth:`location`, saying which directory a relative
    path is relative to, and checks it as the field's kind
    (:func:`omphjc.file_access.validate_path`).

    Parameters
    ----------
    raw_path : str
        The path as the file writes it, absolute or relative.

    Attributes
    ----------
    kind : {"file", "directory", "any"}
        What the path names.

    Raises
    ------
    TypeError
        If the class does not state one of the kinds.
    """

    description: ClassVar[str] = "a string"
    kind: ClassVar[PathKind]

    raw_path: str

    def __post_init__(self) -> None:
        kinds = get_args(PathKind)
        if getattr(type(self), "kind", None) not in kinds:
            raise TypeError(
                f"{type(self).__name__} does not state its kind. Set its class "
                f"attribute kind to one of {', '.join(map(repr, kinds))}."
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

    def to_value(self) -> str:
        """Return the path as written, without resolving it."""
        return self.raw_path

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


class FilePathField(PathField):
    """A field whose value is the path of a file."""

    kind: ClassVar[PathKind] = "file"


class DirectoryPathField(PathField):
    """A field whose value is the path of a directory."""

    kind: ClassVar[PathKind] = "directory"
