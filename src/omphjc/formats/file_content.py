"""FileContent, the base class of the file formats, and their fingerprints."""

import hashlib
import json
from abc import ABC, abstractmethod
from collections.abc import Iterator
from io import BufferedIOBase
from pathlib import Path
from typing import Any, ClassVar, TypeVar

_FileContentT = TypeVar("_FileContentT", bound="FileContent")

# Number of bytes read at a time from a file too large to keep in memory.
_BLOCK_BYTES = 1 << 20


class FileContent(ABC):
    """The content of a file in one format, as the format reads it.

    Attributes
    ----------
    format_name : str
        The name of the file format, such as ``"lhe"`` or ``"run_card"``.
    record_version : int
        The version of the way :meth:`content_record` writes the content
        down. A class gets the next number whenever that way changes, so that
        fingerprints made in two ways never match.
    """

    format_name: ClassVar[str]
    record_version: ClassVar[int]

    @classmethod
    @abstractmethod
    def read(cls: type[_FileContentT], path: Path) -> _FileContentT:
        """Return the content of the file at `path`."""

    @abstractmethod
    def content_record(self) -> Any:
        """Return the content as values that :func:`json.dumps` accepts.

        Each format chooses what its record holds. A format that parses its
        file leaves out the layout and the comments, so two such files that
        differ only in them have equal records.
        """

    # The body is empty and the method is not abstract: a format without a
    # check of its own inherits it.
    def validate(self) -> None:  # noqa: B027
        """Check the content against its format.

        :meth:`read` refuses only a file that it cannot read. A format puts
        every other check of its content in this method. Nothing calls the
        method on its own: a task calls it on a file that it depends on.

        The base class checks nothing. A format that adds a check also calls
        the method of its base class.

        Raises
        ------
        ValueError
            If the content is not valid.
        """

    def fingerprint(self) -> str:
        """Return a short string that stands for the content.

        Two objects have the same fingerprint when their content records are
        equal. The order of the keys in a mapping of the record does not
        count.

        Returns
        -------
        str
            The name :attr:`format_name`, the letters ``-v``, the number
            :attr:`record_version`, a colon, and the SHA-256 hash of the
            content record in hexadecimal, as in ``lhe-v1:<hash>``.
        """
        canonical = json.dumps(
            self.content_record(), sort_keys=True, separators=(",", ":")
        )
        content_sha256 = hashlib.sha256(canonical.encode()).hexdigest()
        return f"{self.format_name}-v{self.record_version}:{content_sha256}"

    @classmethod
    def n_bytes(cls, path: Path) -> int:
        """Return the size in bytes of the file at `path`, which a task records.

        A format that reads a directory gives the total size of the files
        that it reads.
        """
        return path.stat().st_size

    @staticmethod
    def _read_blocks(stream: BufferedIOBase) -> Iterator[bytes]:
        """Yield the rest of `stream` one block at a time, for a file too large to hold."""
        while block := stream.read(_BLOCK_BYTES):
            yield block
