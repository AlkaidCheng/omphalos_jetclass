"""YAMLFile, the format of a YAML file that no tool's class reads."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, TypeVar

import yaml

from omphjc.comparison import Difference
from omphjc.file_access import open_regular_file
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
    record_version: ClassVar[int] = 1

    value: Any

    @classmethod
    def read(cls: type[_YAMLFileT], path: Path) -> _YAMLFileT:
        """Return the value of the YAML file at `path`, read as UTF-8 text.

        Raises
        ------
        FileNotFoundError
            If no file is at `path`.
        UnreadableFileError
            If `path` is not a regular file, such as a directory or a named
            pipe, or cannot be read.
        yaml.YAMLError
            If the file is not YAML, or holds a value that YAML cannot make,
            such as the date 2026-02-30 or ``!!bool maybe``.
        """
        with open_regular_file(path) as stream:
            content = stream.read()
        return cls.from_bytes(content)

    @classmethod
    def from_bytes(cls: type[_YAMLFileT], content: bytes) -> _YAMLFileT:
        """Return the value that `content`, the bytes of a UTF-8 YAML file, holds.

        Raises
        ------
        yaml.YAMLError
            If the bytes are not YAML, or hold a value that YAML cannot make,
            such as the date 2026-02-30 or ``!!bool maybe``.
        """
        text = content.decode("utf-8")
        try:
            value = yaml.safe_load(text)
        except ValueError as error:
            # The loader raises ValueError for a value that it parses but cannot
            # make, such as a date that the calendar does not have.
            raise yaml.YAMLError(f"Invalid YAML value: {error}") from None
        except (KeyError, AttributeError):
            # The loader makes a value tagged !!bool or !!timestamp without
            # checking it first, so one that it cannot make raises KeyError or
            # AttributeError (SafeConstructor.construct_yaml_bool and
            # construct_yaml_timestamp in
            # https://github.com/yaml/pyyaml/blob/6.0.3/lib/yaml/constructor.py).
            raise yaml.YAMLError(
                "Invalid YAML value: a value tagged !!bool that is not a boolean, "
                "or one tagged !!timestamp that is not a date"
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
