"""MadGraphVersionFile, the format of the VERSION file of a MadGraph installation."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from omphjc.formats.file_content import FileContent
from omphjc.formats.text_file import TextFile

# One entry of the file, as MadGraph reads it: parse_info_str in
# madgraph/various/misc.py of MadGraph 3.1.1, which get_pkg_info calls on
# madgraph/VERSION. The flags that MadGraph adds, IGNORECASE and VERBOSE, change
# nothing in this pattern.
_ENTRY_PATTERN = re.compile(r"(?P<name>\w*)\s*=\s*(?P<value>.*)")


@dataclass(frozen=True)
class MadGraphVersionFile(FileContent):
    """The ``madgraph/VERSION`` file of a MadGraph installation.

    MadGraph takes its version from this file. Each line that is not empty is
    one entry, ``name = value``, such as ``version = 3.1.1``.

    Parameters
    ----------
    entries : Mapping[str, str]
        The value of each entry, by its name.
    """

    format_name: ClassVar[str] = "madgraph_version"
    format_title: ClassVar[str] = "MadGraph version file"
    record_version: ClassVar[int] = 1

    entries: Mapping[str, str]

    @classmethod
    def read(cls, path: Path) -> "MadGraphVersionFile":
        """Return the entries of the file at `path`.

        Raises
        ------
        MissingFileError
            If nothing is at `path`.
        UnreadableFileError
            If `path` is not a regular file, such as a directory or a named
            pipe, or cannot be read.
        InvalidFileError
            If the file is not UTF-8 text, or :meth:`from_text` refuses it.
        """
        text = TextFile.read(path).text
        with cls.parsing(path):
            return cls.from_text(text)

    @classmethod
    def from_text(cls, text: str) -> "MadGraphVersionFile":
        """Return the entries of a version file given as text.

        Raises
        ------
        ValueError
            If a line is neither empty nor an entry, which MadGraph refuses too.
        """
        entries = {}
        for line_number, line in enumerate(text.splitlines(), start=1):
            entry = line.strip()
            if not entry:
                continue
            match = _ENTRY_PATTERN.match(entry)
            if match is None:
                raise ValueError(
                    f'line {line_number}: "{entry}" is not an entry of the form '
                    '"name = value"'
                )
            entries[match["name"]] = match["value"]
        return cls(entries)

    @classmethod
    def path_for_program(cls, program_path: Path) -> Path:
        """Return the file of the installation whose ``mg5_aMC`` is at `program_path`.

        The program is ``bin/mg5_aMC`` of its installation and the file is
        ``madgraph/VERSION``. A symbolic link to the program, such as one on
        PATH, is followed.
        """
        return program_path.resolve().parent.parent / "madgraph" / "VERSION"

    def content_record(self) -> dict[str, str]:
        """Return the entries."""
        return dict(self.entries)

    @property
    def version(self) -> str | None:
        """The version of MadGraph, or ``None`` when the file states none."""
        return self.entries.get("version")
