"""TaskFile, a file that a task makes or reads."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from omphjc.formats.file_content import FileContent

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
    as ``task.json`` does, without a format: a file to read is taken from
    the outputs or the inputs of a task, which give its format.

    Parameters
    ----------
    task : str or None
        The name of the task that makes the file. It is ``None`` for a file
        that no task made, such as a card given by its path.
    path : Path
        Where the file is, as an absolute path. A directory, such as a UFO
        model, is a file of a format that reads directories.
    format : type[FileContent] or None, optional
        The class that reads the file.
    fingerprint : str or None, optional
        The fingerprint of the file's content in its format
        (:meth:`FileContent.fingerprint`).
    n_bytes : int or None, optional
        The size of the file in bytes when it was fingerprinted
        (:meth:`FileContent.n_bytes`). A job compares it with the file to tell
        whether the file has changed since.
    """

    task: str | None
    path: Path
    format: type[FileContent] | None = None
    fingerprint: str | None = None
    n_bytes: int | None = None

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
        """Return what ``task.json`` keeps of the file: its path, size and fingerprint.

        The record names the task, and the task gives the format, so the
        record holds neither.
        """
        return {
            "path": self.path,
            "n_bytes": self.n_bytes,
            "fingerprint": self.fingerprint,
        }

    @classmethod
    def from_record(
        cls, record: Mapping[str, Any], root_dir: Path, task: str
    ) -> "TaskFile":
        """Return the file that `record` holds, made by `task`.

        `record` is the file as :meth:`as_record` writes it, with its path
        relative to `root_dir`.

        Raises
        ------
        ValueError
            If the record holds no size or no fingerprint, as a record edited
            by hand may.
        """
        path = root_dir / record["path"]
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
        return cls(task=task, path=path, fingerprint=fingerprint, n_bytes=n_bytes)

    def _format_class(self) -> type[FileContent]:
        """Return the format of the file, which must be known."""
        if self.format is None:
            raise ValueError(
                f"no format is given to read {self.path}; take the file from the "
                "outputs or the inputs of a task, which give its format"
            )
        return self.format
