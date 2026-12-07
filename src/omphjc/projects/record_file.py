"""The JSON files in which a project and its jobs keep their records.

Each kind of file has one class, and every such class is a
:class:`RecordFile`. An object of the class holds the content of one file.
The class states how the content is written down as JSON values
(:meth:`RecordFile.as_record`) and how it is built from them
(:meth:`RecordFile.from_record`). Writing and reading are the same for every
kind of file.

Every file holds the field ``schema``, which numbers the layout of its class
of file. A class takes the next number when the layout of its files changes,
and a file of another schema is refused.

A file that cannot be read is refused with a :class:`RecordFileError`, which
names the file and what is wrong with it. A class of file may refuse its files
with a subclass that also says how to go on.
"""

import json
import os
import tempfile
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, ClassVar, TypeVar

_RecordFileT = TypeVar("_RecordFileT", bound="RecordFile")


class RecordFileError(ValueError):
    """A file of a project or a job that cannot be read as the content of its class.

    The message names the file and says what is wrong with it. When the error
    knows how to go on, the message ends with that.

    Parameters
    ----------
    path : Path
        The file.
    problem : str
        What is wrong with the file, said of it, such as ``"has no schema field"``.
    remedy : str, optional
        The likely cause and the ways to go on.
    """

    def __init__(self, path: Path, problem: str, remedy: str | None = None) -> None:
        super().__init__(path, problem, remedy)
        self.path = path
        self.problem = problem
        self.remedy = remedy

    def __str__(self) -> str:
        message = f"{self.path} {self.problem}"
        return message if self.remedy is None else f"{message}.\n{self.remedy}"


class RecordFile(ABC):
    """The content of one JSON file of a project or a job.

    Attributes
    ----------
    file_name : str
        The name of the file, such as ``"manifest.json"``.
    schema_version : int
        The number of the layout of the files of this class, written as the
        field ``schema``. A class takes the next number when the layout of
        its files changes.
    read_error : type
        The :class:`RecordFileError` class with which :meth:`read` refuses a file
        of this class.
    """

    file_name: ClassVar[str]
    schema_version: ClassVar[int] = 1
    read_error: ClassVar[type[RecordFileError]] = RecordFileError

    @abstractmethod
    def as_record(self) -> dict[str, Any]:
        """Return the content as a mapping of JSON values."""

    @classmethod
    @abstractmethod
    def from_record(cls: type[_RecordFileT], record: dict[str, Any]) -> _RecordFileT:
        """Return the content that `record` describes.

        Parameters
        ----------
        record : dict
            The mapping read from the file, without its ``schema`` field.
        """

    def create(self, path: Path) -> None:
        """Write the content to `path`, which must not exist yet.

        Raises
        ------
        FileExistsError
            If something is already at `path`, a symbolic link included.
        """
        text = self.json_text()
        with path.open("x", encoding="utf-8") as stream:
            stream.write(text)

    def write(self, path: Path) -> None:
        """Write the content to `path`, replacing the file in one step.

        A crash during the write leaves the earlier file as it was.
        """
        text = self.json_text()
        descriptor, temporary_path = tempfile.mkstemp(
            dir=path.parent, prefix=f".{path.name}-"
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary_path, path)

    @classmethod
    def read(cls: type[_RecordFileT], path: Path) -> _RecordFileT:
        """Return the content of the file at `path`.

        Raises
        ------
        RecordFileError
            If the file is not JSON, has no ``schema`` field, was written
            with another schema, or does not hold the fields of this class.
            The error is a :attr:`read_error`.
        """
        try:
            record: Any = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise cls.read_error(path, f"is not valid JSON: {error}") from None
        if not isinstance(record, dict) or "schema" not in record:
            raise cls.read_error(path, "has no schema field")
        schema = record.pop("schema")
        if schema != cls.schema_version:
            raise cls.read_error(
                path,
                f"was written with schema {schema}; this version of omphjc reads "
                f"schema {cls.schema_version}",
            )
        try:
            return cls.from_record(record)
        except (KeyError, TypeError, ValueError) as error:
            raise cls.read_error(path, f"has invalid content: {error}") from None

    def json_text(self) -> str:
        """Return the text of the file: the content as JSON, with its schema.

        Raises
        ------
        TypeError
            If the content holds a value that JSON cannot write, such as a set.
        ValueError
            If :meth:`as_record` refuses the content, or the content contains
            itself, such as a list that holds itself.
        """
        record = {"schema": self.schema_version, **self.as_record()}
        return json.dumps(record, indent=2) + "\n"
