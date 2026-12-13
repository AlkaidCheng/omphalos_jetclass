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

A file that cannot be read is refused as any file is
(:class:`~omphjc.exceptions.FileReadError`). A class of file may state how to
go on from a file whose content is invalid (:attr:`RecordFile.remedy`).
"""

import dataclasses
import json
from abc import ABC, abstractmethod
from pathlib import Path, PurePath
from typing import Any, ClassVar, Literal, TypeVar, overload

from omphjc.exceptions import FileReadError, InvalidFileError, MissingFileError
from omphjc.filetree import (
    create_text_atomically,
    matching_paths,
    write_text_atomically,
)
from omphjc.formats.json_file import JSONFile

_RecordFileT = TypeVar("_RecordFileT", bound="RecordFile")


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
    remedy : str or None
        The likely cause of a file of this class with invalid content and the
        ways to go on, which end the message of its refusal (:meth:`read`).
        The base class has none.
    """

    __dataclass_fields__: ClassVar[dict[str, dataclasses.Field[Any]]]

    file_name: ClassVar[str]
    schema_version: ClassVar[int] = 1
    remedy: ClassVar[str | None] = None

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

        The file is complete as soon as it is there, so a reader that finds
        it can read it (:func:`~omphjc.filetree.create_text_atomically`).

        Raises
        ------
        FileExistsError
            If something is already at `path`, a symbolic link included.
        OSError
            If the file system cannot link a file to a second name.
        """
        create_text_atomically(path, self.json_text())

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
        MissingFileError
            If a file of this class is a symbolic link to nothing.
        UnreadableFileError
            If a directory on the way cannot be listed or searched, so that a
            file of this class could be missed.
        """
        pattern_path = PurePath(dir_pattern) / cls.file_name
        return matching_paths(base_dir, pattern_path.as_posix())

    @overload
    @classmethod
    def read(
        cls: type[_RecordFileT], path: Path, *, required: Literal[True] = True
    ) -> _RecordFileT: ...

    @overload
    @classmethod
    def read(
        cls: type[_RecordFileT], path: Path, *, required: bool
    ) -> _RecordFileT | None: ...

    @classmethod
    def read(
        cls: type[_RecordFileT], path: Path, *, required: bool = True
    ) -> _RecordFileT | None:
        """Return the content of the file at `path`.

        Parameters
        ----------
        path : Path
            The path of the file.
        required : bool, optional
            Whether the file must be there. If false, a path at which nothing
            is gives ``None``.

        Raises
        ------
        MissingFileError
            If nothing is at `path` and the file is required.
        UnreadableFileError
            If `path` is not a regular file, such as a directory or a named
            pipe, or cannot be read.
        InvalidFileError
            If the file is not UTF-8 text or not JSON, has no ``schema``
            field, was written with another schema, or does not hold the
            fields of this class. The message ends with the :attr:`remedy` of
            the class.
        """
        try:
            record = JSONFile.read(path).value
        except MissingFileError:
            if required:
                raise
            return None
        except InvalidFileError as error:
            raise error.with_context(remedy=cls.remedy) from None
        if not isinstance(record, dict) or "schema" not in record:
            raise cls.invalid_file_error(path, "has no schema field")
        schema = record.pop("schema")
        if schema != cls.schema_version:
            raise cls.invalid_file_error(
                path,
                f"was written with schema {schema}; this version of omphjc reads "
                f"schema {cls.schema_version}",
            )
        try:
            return cls.from_record(record)
        except FileReadError:
            # The error of another file that the record names keeps its own path.
            raise
        except (KeyError, TypeError, ValueError) as error:
            problem = f"has invalid content: {error}"
            raise cls.invalid_file_error(path, problem) from None

    @classmethod
    def invalid_file_error(cls, path: Path, problem: str) -> InvalidFileError:
        """Return the refusal of the file at `path`, whose content has `problem`.

        The error has the :attr:`remedy` of the class.
        """
        return InvalidFileError(path, problem, remedy=cls.remedy)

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
