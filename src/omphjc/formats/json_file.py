"""JSONFile, the format of a JSON file that no tool's class reads."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from omphjc.file_access import read_text
from omphjc.formats.file_content import FileContent


@dataclass(frozen=True)
class JSONFile(FileContent):
    """The parsed value of a JSON file.

    Parameters
    ----------
    value : Any
        The value that the file holds, as :func:`json.loads` returns it.
    """

    format_name: ClassVar[str] = "json"
    format_title: ClassVar[str] = "JSON file"
    record_version: ClassVar[int] = 1

    value: Any

    @classmethod
    def read(cls, path: Path, *, follow_symlinks: bool = True) -> "JSONFile":
        """Return the value of the JSON file at `path`, read as UTF-8 text.

        Parameters
        ----------
        path : Path
            The path of the file.
        follow_symlinks : bool, optional
            Whether a symbolic link at `path` is followed, as for
            :func:`~omphjc.file_access.open_regular_file`.

        Raises
        ------
        MissingFileError
            If nothing is at `path`.
        UnreadableFileError
            If `path` is not a regular file, such as a directory or a named
            pipe, or cannot be read. Also if it is a symbolic link that is not
            to be followed.
        InvalidFileError
            If the file is not UTF-8 text or not JSON.
        """
        text = read_text(path, follow_symlinks=follow_symlinks)
        with cls.parsing(path):
            return cls(json.loads(text))

    def content_record(self) -> Any:
        """Return the value."""
        return self.value
