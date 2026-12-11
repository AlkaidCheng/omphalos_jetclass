"""The JSON files in which a project and its jobs keep their records.

Each kind of file has one class, and every such class is a
:class:`RecordFile`. An object of the class holds the content of one file.
The class states how the content is built from JSON values
(:meth:`RecordFile.from_record`) and, when its fields hold other values, how
the content is written down as JSON values (:meth:`RecordFile.as_record`).
Writing and reading are the same for every kind of file.

Every file holds the field ``schema``, which numbers the layout of its class
of file. A class takes the next number when the layout of its files changes,
and a file of another schema is refused.

A file that cannot be read is refused with a :class:`RecordFileError`, which
names the file and what is wrong with it. A class of file may refuse a file
whose content is invalid with a subclass that also says how to go on.
"""

import dataclasses
import json
from abc import ABC, abstractmethod
from pathlib import Path, PurePath
from typing import Any, ClassVar, TypeVar

from omphjc.exceptions import InvalidFileError, UnreadableFileError
from omphjc.filetree import matching_paths, write_text_atomically
from omphjc.formats.json_file import JSONFile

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
        The likely cause and the ways to go on. Defaults to
        :attr:`default_remedy`.

    Attributes
    ----------
    default_remedy : str or None
        The remedy of an error that is given none. A subclass for one kind of
        file states it; the base class has none.
    """

    default_remedy: ClassVar[str | None] = None

    def __init__(self, path: Path, problem: str, remedy: str | None = None) -> None:
        if remedy is None:
            remedy = self.default_remedy
        super().__init__(path, problem, remedy)
        self.path = path
        self.problem = problem
        self.remedy = remedy

    def __str__(self) -> str:
        message = f"{self.path} {self.problem}"
        return message if self.remedy is None else f"{message}.\n{self.remedy}"


class RecordFile(ABC):
    """The content of one JSON file of a project or a job.

    A subclass is a dataclass.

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
        of this class whose content is invalid.
    """

    __dataclass_fields__: ClassVar[dict[str, dataclasses.Field[Any]]]

    file_name: ClassVar[str]
    schema_version: ClassVar[int] = 1
    read_error: ClassVar[type[RecordFileError]] = RecordFileError

    def as_record(self) -> dict[str, Any]:
        """Return the content as a mapping of JSON values.

        The base class gives the fields by name (:func:`dataclasses.asdict`),
        for a class whose fields hold JSON values or dataclasses of them. A
        class with other values, such as a path, writes them down itself.

        Raises
        ------
        ValueError
            If a field holds a value that contains itself, such as a list that
            holds itself, or that is nested too deeply.
        """
        try:
            return dataclasses.asdict(self)
        except RecursionError:
            raise ValueError(
                f"{type(self).__name__} holds a value that contains itself or is "
                "nested too deeply"
            ) from None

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

        A write that fails or a crash leaves the earlier file as it was
        (:func:`~omphjc.filetree.write_text_atomically`).
        """
        write_text_atomically(path, self.json_text())

    @classmethod
    def find_paths(cls, base_dir: Path, dir_pattern: str) -> list[Path]:
        """Return the path of each file of this class in the directories that match a pattern.

        The directories are those under `base_dir` that match the glob
        `dir_pattern`, such as ``"*/job_*"``, or `base_dir` itself when the
        pattern is ``""``; :func:`~omphjc.filetree.matching_paths` gives the
        rules of a pattern. A directory that does not hold the file is passed
        over. The paths are sorted.

        Raises
        ------
        ValueError
            If `dir_pattern` is absolute or has a ``**`` part.
        OSError
            If a directory on the way cannot be listed or searched, so that a
            file of this class could be missed, or a file of this class is a
            symbolic link to nothing.
        """
        pattern_path = PurePath(dir_pattern) / cls.file_name
        return matching_paths(base_dir, pattern_path.as_posix())

    @classmethod
    def read(cls: type[_RecordFileT], path: Path) -> _RecordFileT:
        """Return the content of the file at `path`.

        Raises
        ------
        FileNotFoundError
            If no file is at `path`.
        RecordFileError
            If `path` is not a regular file, such as a directory or a named
            pipe, or cannot be read, with a message that says only what is
            wrong; or, as a :attr:`read_error`, if the file is not UTF-8 text
            or not JSON, has no ``schema`` field, was written with another
            schema, or does not hold the fields of this class.
        """
        try:
            record = JSONFile.read(path).value
        except UnreadableFileError as error:
            raise RecordFileError(path, error.problem) from None
        except InvalidFileError as error:
            raise cls.read_error(path, error.problem) from None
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
        """Return the content as the JSON text of the file, with its schema.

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
