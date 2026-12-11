"""TextFile, the format of a text file that no tool's class reads."""

from dataclasses import dataclass
from io import TextIOWrapper
from pathlib import Path
from typing import ClassVar

from omphjc.file_access import open_regular_file
from omphjc.formats.file_content import FileContent


@dataclass(frozen=True)
class TextFile(FileContent):
    """The text of a file.

    Parameters
    ----------
    text : str
        The text of the file, read as UTF-8.
    """

    format_name: ClassVar[str] = "text"
    record_version: ClassVar[int] = 1

    text: str

    @classmethod
    def read(cls, path: Path) -> "TextFile":
        """Return the text of the file at `path`, read as UTF-8.

        Raises
        ------
        FileNotFoundError
            If no file is at `path`.
        UnreadableFileError
            If `path` is not a regular file, such as a directory or a named
            pipe, or cannot be read.
        UnicodeDecodeError
            If the file is not UTF-8 text.
        """
        with TextIOWrapper(open_regular_file(path), encoding="utf-8") as stream:
            return cls(stream.read())

    def content_record(self) -> str:
        """Return the text."""
        return self.text
