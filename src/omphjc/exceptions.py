"""The errors that several modules of omphjc raise and no class owns.

An error that one class raises is defined beside that class, such as
:class:`~omphjc.projects.record_file.RecordFileError`.
"""

from pathlib import Path


class UnreadableFileError(ValueError):
    """A path that does not lead to a regular file that can be read.

    The message names the path and says what is wrong with it.

    Parameters
    ----------
    path : Path
        The path.
    problem : str
        What is wrong with the path, said of it, such as ``"is a directory"``
        or ``"cannot be read (Permission denied)"``
        (:meth:`omphjc.file_access.PathStatus.describe`).
    """

    def __init__(self, path: Path, problem: str) -> None:
        super().__init__(path, problem)
        self.path = path
        self.problem = problem

    def __str__(self) -> str:
        return f"{self.path} {self.problem}"
