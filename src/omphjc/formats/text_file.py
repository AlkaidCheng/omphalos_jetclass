"""TextFile, the format of a text file that no tool's class reads."""

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from omphjc.file_access import read_text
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

        Each line ends in ``"\\n"``, as :meth:`pathlib.Path.read_text` gives it.

        Raises
        ------
        MissingFileError
            If nothing is at `path`.
        UnreadableFileError
            If `path` is not a regular file, such as a directory or a named
            pipe, or cannot be read.
        InvalidFileError
            If the file is not UTF-8 text.
        """
        text = read_text(path)
        return cls(text.replace("\r\n", "\n").replace("\r", "\n"))

    def content_record(self) -> str:
        """Return the text."""
        return self.text
