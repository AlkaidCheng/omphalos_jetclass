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

# The prefix of YAML's own tags, written "!!" in a file
# (https://yaml.org/spec/1.2.2/#691-node-tags).
_STANDARD_TAG_PREFIX = "tag:yaml.org,2002:"


class _CanonicalDumper(yaml.SafeDumper):
    """Writes a YAML value without anchors, so a repeated value is written out."""

    def ignore_aliases(self, data: Any) -> bool:
        return True


class _MarkedSafeLoader(yaml.SafeLoader):
    """PyYAML's safe loader with source locations for invalid tagged values.

    PyYAML makes a tagged value without checking its text first, so a value
    such as ``!!int ""`` or ``!!bool maybe`` raises ``IndexError``,
    ``KeyError``, ``AttributeError`` or ``ValueError``
    (``SafeConstructor.construct_yaml_*`` in
    https://github.com/yaml/pyyaml/blob/6.0.3/lib/yaml/constructor.py). This
    loader raises a ``ConstructorError`` in their place, with the line and
    column of the value, as PyYAML does for the errors that it checks.
    """

    def construct_object(self, node: yaml.Node, deep: bool = False) -> Any:
        try:
            return super().construct_object(node, deep=deep)
        except (IndexError, KeyError, AttributeError, ValueError):
            if not isinstance(node, yaml.ScalarNode):
                raise
            tag = node.tag.replace(_STANDARD_TAG_PREFIX, "!!")
            raise yaml.constructor.ConstructorError(
                problem=f"cannot read {node.value!r} as {tag}",
                problem_mark=node.start_mark,
            ) from None


class _UniqueKeyLoader(_MarkedSafeLoader):
    """Reject repeated explicit scalar keys before PyYAML expands merge keys."""

    case_sensitive: ClassVar[bool] = True

    def compose_mapping_node(self, anchor: Any) -> yaml.MappingNode:
        node = super().compose_mapping_node(anchor)
        seen: dict[tuple[str, str], str] = {}
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode):
                continue
            name = key.value
            if not self.case_sensitive and key.tag == self.DEFAULT_SCALAR_TAG:
                name = name.casefold()
            identity = (key.tag, name)
            if identity in seen:
                problem = f"repeated key {key.value!r}"
                if seen[identity] != key.value:
                    problem += f" (first written as {seen[identity]!r})"
                raise yaml.constructor.ConstructorError(
                    problem=problem, problem_mark=key.start_mark
                )
            seen[identity] = key.value
        return node


class _CaseInsensitiveKeyLoader(_UniqueKeyLoader):
    """Compare string keys without regard to case, keeping their spelling."""

    case_sensitive = False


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
    def read(
        cls: type[_YAMLFileT],
        path: Path,
        *,
        check_duplicate_keys: bool = True,
        case_sensitive: bool = True,
    ) -> _YAMLFileT:
        """Return the value of the YAML file at `path`, read as UTF-8 text.

        Parameters
        ----------
        path : Path
            The file to read.
        check_duplicate_keys : bool, optional
            Reject repeated keys by default. Pass False to keep the last
            value, as in :meth:`from_text`.
        case_sensitive : bool, optional
            Pass False to ignore case when checking string keys for duplicates.

        Raises
        ------
        MissingFileError
            If nothing is at `path`.
        UnreadableFileError
            If `path` is not a regular file, such as a directory or a named
            pipe, or cannot be read.
        InvalidFileError
            If the file is not UTF-8 text or :meth:`from_text` rejects it.
        """
        text = read_text(path)
        with cls.parsing(path):
            return cls.from_text(
                text,
                check_duplicate_keys=check_duplicate_keys,
                case_sensitive=case_sensitive,
            )

    @classmethod
    def from_text(
        cls: type[_YAMLFileT],
        text: str,
        *,
        check_duplicate_keys: bool = True,
        case_sensitive: bool = True,
    ) -> _YAMLFileT:
        """Return the value that `text`, the text of a YAML file, holds.

        Parameters
        ----------
        text : str
            A YAML document.
        check_duplicate_keys : bool, optional
            Reject repeated explicit scalar keys in each mapping by default.
            Pass False to keep the last value. An explicit key can always
            override a value inherited through a YAML merge.
        case_sensitive : bool, optional
            Compare string keys exactly by default. Pass False to reject
            keys such as ``PTJ`` and ``ptj`` in the same mapping. This option
            preserves the original keys and has no effect when
            ``check_duplicate_keys=False``.

        Raises
        ------
        ValueError
            If the text is invalid YAML, repeats a key with checking enabled,
            or holds an invalid value such as the date 2026-02-30 or
            ``!!bool maybe``. The message gives the line and column.
        """
        loader = _MarkedSafeLoader
        if check_duplicate_keys:
            loader = _UniqueKeyLoader if case_sensitive else _CaseInsensitiveKeyLoader
        try:
            value = yaml.load(text, Loader=loader)
        except yaml.YAMLError as error:
            raise ValueError(_describe_yaml_error(error)) from None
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
