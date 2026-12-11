"""JSONFile, the format of a JSON file that no tool's class reads."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from omphjc.file_access import open_regular_file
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
    record_version: ClassVar[int] = 1

    value: Any

    @classmethod
    def read(cls, path: Path) -> "JSONFile":
        """Return the value of the JSON file at `path`, read as UTF-8 text.

        Raises
        ------
        FileNotFoundError
            If no file is at `path`.
        UnreadableFileError
            If `path` is not a regular file, such as a directory or a named
            pipe, or cannot be read.
        ValueError
            If the file is not UTF-8 text or not JSON.
        """
        with open_regular_file(path) as stream:
            content = stream.read()
        return cls(json.loads(content.decode("utf-8")))

    def content_record(self) -> Any:
        """Return the value."""
        return self.value
