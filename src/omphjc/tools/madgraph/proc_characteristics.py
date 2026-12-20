"""Read the process characteristics that MadGraph writes during export."""

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from omphjc.file_access import read_text
from omphjc.formats.file_content import FileContent


@dataclass(frozen=True)
class ProcCharacteristics(FileContent):
    """Matching information in MadGraph's ``SubProcesses/proc_characteristics``.

    Parameters
    ----------
    max_n_matched_jets : int
        Maximum number of matched jets across the generated subprocesses.
        MadGraph uses this as the default for Pythia's ``JetMatching:nJetMax``.
    """

    format_name: ClassVar[str] = "proc_characteristics"
    format_title: ClassVar[str] = "MadGraph process characteristics file"
    record_version: ClassVar[int] = 1

    max_n_matched_jets: int

    @classmethod
    def read(cls, path: Path) -> "ProcCharacteristics":
        """Read the jet count at `path`, ignoring comments and unrelated entries.

        Raises
        ------
        MissingFileError
            If nothing is at `path`.
        UnreadableFileError
            If `path` is not a regular file or cannot be read.
        InvalidFileError
            If the text is not UTF-8 or does not give exactly one
            nonnegative integer for ``max_n_matched_jets``.
        """
        count = None
        with cls.parsing(path):
            for line in read_text(path).splitlines():
                name, _, value = line.partition("#")[0].partition("=")
                if name.strip().lower() != "max_n_matched_jets":
                    continue
                if count is not None:
                    raise ValueError("duplicate max_n_matched_jets")
                value = value.strip()
                if not (value.isascii() and value.isdecimal()):
                    raise ValueError(
                        f"max_n_matched_jets must be a nonnegative integer, got {value!r}"
                    )
                count = int(value)
            if count is None:
                raise ValueError("missing max_n_matched_jets")
            return cls(count)

    def content_record(self) -> dict[str, int]:
        """Return the matching information read from the file."""
        return {"max_n_matched_jets": self.max_n_matched_jets}
