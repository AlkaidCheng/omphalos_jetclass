"""JSONFile, the format of a JSON file that no tool's class reads."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields
from pathlib import Path, PurePath
from typing import Any, ClassVar

from omphjc.file_access import read_text
from omphjc.formats.file_content import FileContent
from omphjc.schema.schema import Schema, _collection_args, _without_none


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

    @staticmethod
    def as_json_value(value: Any, *, value_type: Any = None) -> Any:
        """Return the JSON representation of a value.

        A schema contributes its constructor fields. Relative paths use
        forward slashes so a project can move between systems. Absolute
        paths keep their native spelling. Sequences become lists and
        mappings become dictionaries with JSON keys.

        Parameters
        ----------
        value
            The value to write.
        value_type : optional
            The declared type of a recorded field. A record has no class tag,
            so its reader reconstructs each schema from the declaration.

        Raises
        ------
        TypeError
            If a schema has a different class from its recorded type.
        """
        if isinstance(value, Schema):
            if value_type is not None:
                expected = _without_none(value_type).value_type
                if type(value) is not expected:
                    name = getattr(expected, "__name__", str(expected))
                    raise TypeError(
                        f"Cannot record {type(value).__name__} as {name}. "
                        "Declare the field with the schema class it records."
                    )
            types = type(value).__schema_types__()
            return {
                item.name: JSONFile.as_json_value(
                    getattr(value, item.name), value_type=types[item.name].value_type
                )
                for item in fields(value)
                if item.init
            }
        if isinstance(value, PurePath):
            return str(value) if value.is_absolute() else value.as_posix()
        if isinstance(value, Mapping):
            args = _collection_args(value_type, Mapping, dict)
            item_type = args[1] if len(args) == 2 else None
            return {
                json.dumps(key) if isinstance(key, int | float | None) else key: (
                    JSONFile.as_json_value(item, value_type=item_type)
                )
                for key, item in value.items()
            }
        if isinstance(value, list | tuple):
            args = _collection_args(value_type, list, tuple, Sequence)
            if len(args) > 1 and args[-1] is not Ellipsis:
                return [
                    JSONFile.as_json_value(item, value_type=kind)
                    for item, kind in zip(value, args, strict=True)
                ]
            item_type = args[0] if args else None
            return [
                JSONFile.as_json_value(item, value_type=item_type) for item in value
            ]
        return value

    @staticmethod
    def values_equal(left: Any, right: Any) -> bool:
        """Return whether two values of JSON data are the same value.

        Python counts ``True`` equal to ``1``, while JSON and the programs that
        read the values tell them apart, so a boolean equals only a boolean. A
        number equals a number of the same value, written with a decimal point or
        not (``20`` and ``20.0``). Lists are compared item by item and mappings
        key by key. Other values use ``==``.

        Examples
        --------
        >>> JSONFile.values_equal({"use_syst": True}, {"use_syst": 1})
        False
        >>> JSONFile.values_equal({"ptj": 20}, {"ptj": 20.0})
        True
        """
        if isinstance(left, bool) or isinstance(right, bool):
            return isinstance(left, bool) and isinstance(right, bool) and left is right
        if isinstance(left, Mapping) and isinstance(right, Mapping):
            return left.keys() == right.keys() and all(
                JSONFile.values_equal(left[key], right[key]) for key in left
            )
        if isinstance(left, list | tuple) and isinstance(right, list | tuple):
            return len(left) == len(right) and all(
                map(JSONFile.values_equal, left, right)
            )
        return bool(left == right)
