"""A setting whose value is a path, and whether it names a file or a directory."""

from dataclasses import dataclass
from enum import Enum
from functools import cached_property
from pathlib import Path
from typing import Literal, overload


class PathKind(Enum):
    """What a path setting names: a file or a directory."""

    FILE = "file"
    DIRECTORY = "directory"

    def matches(self, path: Path) -> bool:
        """Whether `path` is a file or a directory, as this kind says."""
        return path.is_file() if self is PathKind.FILE else path.is_dir()


@dataclass(frozen=True)
class PathSetting:
    """A setting whose value is a path, kept as the catalogue writes it.

    It holds the directory that a relative path resolves against, the
    directory of the catalogue, and whether the path names a file or a
    directory. Reading the catalogue checks nothing: the code that uses the
    path asks for it with :meth:`resolved_path`, which checks it.

    Parameters
    ----------
    name : str
        The setting, with where the catalogue holds it, such as
        ``"Process 'HToBB': madspin_card"``.
    raw_path : str
        The path as the catalogue writes it, absolute or relative.
    base_dir : Path
        The directory that a relative path resolves against.
    kind : PathKind
        Whether the path names a file or a directory.
    """

    name: str
    raw_path: str
    base_dir: Path
    kind: PathKind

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
            the setting and the path as written.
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
