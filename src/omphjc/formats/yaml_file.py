"""YAMLFile, the format of a YAML file that no tool's class reads."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, TypeVar

import yaml

from omphjc.comparison import Difference
from omphjc.file_access import read_text
from omphjc.formats.file_content import FileContent

_YAMLFileT = TypeVar("_YAMLFileT", bound="YAMLFile")


class _CanonicalDumper(yaml.SafeDumper):
    """Writes a YAML value without anchors, so a repeated value is written out."""

    def ignore_aliases(self, data: Any) -> bool:
        return True


@dataclass(frozen=True)
class YAMLFile(FileContent):
    """The parsed value of a YAML file.

    The content record is the value written back as YAML in one form, with
    the keys of each mapping sorted. Two files that hold the same value have
    the same record, whatever their layout and comments. YAML's tags keep the
    types apart, so the key ``25`` and the key ``"25"``, or a date and a quoted
    date, give two records.

    Parameters
    ----------
    value : Any
        The value that the file holds, as :func:`yaml.safe_load` returns it.
    """

    format_name: ClassVar[str] = "yaml"
    format_title: ClassVar[str] = "YAML file"
    record_version: ClassVar[int] = 1

    value: Any

    @classmethod
    def read(cls: type[_YAMLFileT], path: Path) -> _YAMLFileT:
        """Return the value of the YAML file at `path`, read as UTF-8 text.

        Raises
        ------
        MissingFileError
            If nothing is at `path`.
        UnreadableFileError
            If `path` is not a regular file, such as a directory or a named
            pipe, or cannot be read.
        InvalidFileError
            If the file is not UTF-8 text or not YAML, or holds a value that
            YAML cannot make, as :meth:`from_text` says.
        """
        text = read_text(path)
        with cls.parsing(path):
            return cls.from_text(text)

    @classmethod
    def from_text(cls: type[_YAMLFileT], text: str) -> _YAMLFileT:
        """Return the value that `text`, the text of a YAML file, holds.

        Raises
        ------
        ValueError
            If the text is not YAML, with the line and column where PyYAML
            stopped, or holds a value that YAML cannot make, such as the date
            2026-02-30 or ``!!bool maybe``.
        """
        try:
            value = yaml.safe_load(text)
        except yaml.YAMLError as error:
            raise ValueError(_describe_yaml_error(error)) from None
        except (KeyError, AttributeError):
            # The loader makes a value tagged !!bool or !!timestamp without
            # checking it first, so one that it cannot make raises KeyError or
            # AttributeError (SafeConstructor.construct_yaml_bool and
            # construct_yaml_timestamp in
            # https://github.com/yaml/pyyaml/blob/6.0.3/lib/yaml/constructor.py).
            raise ValueError(
                "a value tagged !!bool is not a boolean, or one tagged "
                "!!timestamp is not a date"
            ) from None
        return cls(value)

    def content_record(self) -> str:
        """Return the value written as YAML, with the keys of each mapping sorted."""
        return yaml.dump(self.value, Dumper=_CanonicalDumper, sort_keys=True)

    def differences(self, reference: "YAMLFile") -> list[Difference]:
        """Return one difference for each value that `reference` holds differently.

        Two mappings are compared key by key, and a difference inside them is
        named by the dotted path of its keys, such as
        ``processes.HToBB.seed_offset``. Any other value is compared whole.
        """
        if isinstance(self.value, Mapping) and isinstance(reference.value, Mapping):
            return Difference.between_nested_mappings(self.value, reference.value)
        if self.value == reference.value:
            return []
        return [Difference("value", str(reference.value), str(self.value))]


def _describe_yaml_error(error: yaml.YAMLError) -> str:
    """Return what PyYAML says of the text, on one line, with where it says it."""
    if not isinstance(error, yaml.MarkedYAMLError) or error.problem is None:
        return " ".join(str(error).split())
    words = _append_place(error.problem, error.problem_mark)
    if error.context is not None:
        words += f" ({_append_place(error.context, error.context_mark)})"
    return words


def _append_place(words: str, mark: yaml.Mark | None) -> str:
    """Return `words` followed by the line and column of `mark`, if there is one.

    PyYAML counts a line and a column from 0 and writes them counted from 1
    (``Mark.__str__`` in https://github.com/yaml/pyyaml/blob/6.0.3/lib/yaml/error.py).
    """
    if mark is None:
        return words
    return f"{words}: line {mark.line + 1} column {mark.column + 1}"
