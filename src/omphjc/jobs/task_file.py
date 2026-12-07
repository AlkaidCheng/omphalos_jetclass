"""TaskFile, a file that a task makes or reads."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from omphjc.formats.file_content import FileContent
from omphjc.safe_paths import BaseDirectories, NameRule, require_name

# A fingerprint, as FileContent.fingerprint writes it: lhe-v1:<hash>.
_FINGERPRINT_PATTERN = re.compile(r"[^:]+-v\d+:.+")


@dataclass(frozen=True)
class TaskFile:
    """A file that a task makes or reads.

    A task gives its outputs and its inputs as task files, by name
    (:attr:`Task.outputs <omphjc.jobs.task.Task.outputs>`,
    :attr:`Task.inputs <omphjc.jobs.task.Task.inputs>`). A program takes a
    file by its path, and Python code reads it with :meth:`load`::

        events = self.inputs["events"]
        events.path         # the file, for a program that reads it
        events.load()       # its content, as an object of its format class
        events.fingerprint  # the fingerprint of that content

    A field that is not known yet is ``None``. An output has no fingerprint
    and no size until a run makes it. The record of a task holds its files
    without a format: a file to read is taken from the outputs or the inputs
    of a task, which give its format. It holds each path relative to a
    directory that it names, its base (:attr:`Task.base_dirs
    <omphjc.jobs.task.Task.base_dirs>`).

    Parameters
    ----------
    task : str or None
        The name of the task that makes the file. It is ``None`` for a file
        that no task made, such as a card given by its path.
    path : Path
        Where the file is, as an absolute path. As :meth:`as_record` writes
        it and :meth:`from_record` reads it, the path is relative to the
        directory that `base` names. A directory, such as a UFO model, is a
        file of a format that reads directories.
    format : type[FileContent] or None, optional
        The class that reads the file.
    fingerprint : str or None, optional
        The fingerprint of the file's content in its format
        (:meth:`FileContent.fingerprint`).
    n_bytes : int or None, optional
        The size of the file in bytes when it was fingerprinted
        (:meth:`FileContent.n_bytes`). A job compares it with the file to tell
        whether the file has changed since.
    base : str or None, optional
        The name of the directory that `path` is relative to, such as
        ``"task"``, in a file as the record of a task holds it. It is
        ``None`` when `path` is absolute.
    """

    task: str | None
    path: Path
    format: type[FileContent] | None = None
    fingerprint: str | None = None
    n_bytes: int | None = None
    base: str | None = None

    def exists(self) -> bool:
        """Whether the file is there."""
        return self.path.exists()

    def load(self) -> FileContent:
        """Read the file and return its content, an object of :attr:`format`.

        Raises
        ------
        ValueError
            If the file has no format.
        """
        return self._format_class().read(self.path)

    def fingerprinted(self) -> "TaskFile":
        """Return a copy with the fingerprint and the size of the file as it is now.

        The format class reads the file once.

        Raises
        ------
        FileNotFoundError
            If the file does not exist.
        ValueError
            If the file has no format.
        """
        if not self.exists():
            raise FileNotFoundError(f"{self.path} does not exist")
        format_class = self._format_class()
        return replace(
            self,
            fingerprint=format_class.read(self.path).fingerprint(),
            n_bytes=format_class.n_bytes(self.path),
        )

    def as_record(self) -> dict[str, Any]:
        """Return what ``task.json`` keeps of the file: base, path, size, fingerprint.

        The record names the task, and the task gives the format, so the
        record holds neither.

        Raises
        ------
        ValueError
            If the file names no base, or its path is absolute: a record
            holds each path relative to a base directory that it names
            (:meth:`relative_to`).
            Also if the file has no size or no fingerprint, as a file has
            until it is fingerprinted (:meth:`fingerprinted`).
        """
        if self.base is None or self.path.is_absolute():
            raise ValueError(
                "the record of a task holds each path relative to a base "
                f"directory that it names, got {self.path}"
            )
        if self.n_bytes is None or self.fingerprint is None:
            raise ValueError(
                f"the record of {self.path} must hold its size and its "
                "fingerprint, which TaskFile.fingerprinted() gives, got "
                f"{self.n_bytes!r} and {self.fingerprint!r}"
            )
        return {
            "base": self.base,
            "path": self.path.as_posix(),
            "n_bytes": self.n_bytes,
            "fingerprint": self.fingerprint,
        }

    @classmethod
    def from_record(cls, record: Mapping[str, Any], task: str | None) -> "TaskFile":
        """Return the file that `record` holds, made by `task`, or by no task.

        `record` is the file as :meth:`as_record` writes it, and its base and
        its path are kept as written (:meth:`resolved` makes the path full).

        Raises
        ------
        ValueError
            If the record holds no size or no fingerprint, a base that is not
            a plain name, or a path that leaves its base directory, such as
            one with ``..``, as a record edited by hand may.
        """
        written_base = record["base"]
        if not isinstance(written_base, str):
            raise ValueError(
                f"the record of a file must name its base as text, got {written_base!r}"
            )
        file_base = require_name(written_base, NameRule.PLAIN, what="base")
        written_path = record["path"]
        if not isinstance(written_path, str):
            raise ValueError(
                f"the record of a file must hold its path as text, got {written_path!r}"
            )
        path = Path(
            *(
                require_name(name, NameRule.CONTAINED, what="path component")
                for name in written_path.split("/")
            )
        )
        n_bytes = record["n_bytes"]
        fingerprint = record["fingerprint"]
        if isinstance(n_bytes, bool) or not isinstance(n_bytes, int) or n_bytes < 0:
            raise ValueError(
                f"the record of {path} must hold its size in bytes, got {n_bytes!r}"
            )
        if not (
            isinstance(fingerprint, str) and _FINGERPRINT_PATTERN.fullmatch(fingerprint)
        ):
            raise ValueError(
                f"the record of {path} must hold a fingerprint such as "
                f'"lhe-v1:<hash>", got {fingerprint!r}'
            )
        return cls(
            task=task,
            path=path,
            fingerprint=fingerprint,
            n_bytes=n_bytes,
            base=file_base,
        )

    def resolved(self, base_dirs: BaseDirectories) -> "TaskFile":
        """Return the file with its full path, made from its base and its path.

        Its base is the name of one of `base_dirs`. A file without a base is
        returned as it is.

        Raises
        ------
        ValueError
            If `base_dirs` has no base of that name.
        """
        if self.base is None:
            return self
        return replace(
            self, path=base_dirs.resolved_path(self.base, self.path), base=None
        )

    def relative_to(self, base_dirs: BaseDirectories) -> "TaskFile":
        """Return the file with its path relative to the nearest of `base_dirs`.

        The name of that directory becomes the base of the file.

        Raises
        ------
        ValueError
            If the file is in none of `base_dirs`.
        """
        file_base, path = base_dirs.relative_path(self.path)
        return replace(self, path=path, base=file_base)

    def _format_class(self) -> type[FileContent]:
        """Return the format of the file, which must be known."""
        if self.format is None:
            raise ValueError(
                f"no format is given to read {self.path}; take the file from the "
                "outputs or the inputs of a task, which give its format"
            )
        return self.format
