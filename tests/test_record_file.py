"""Tests of the text that a record file writes."""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import pytest

from omphjc.exceptions import InvalidFileError, MissingFileError, UnreadableFileError
from omphjc.projects.record_file import RecordFile


@dataclass(frozen=True)
class _Note(RecordFile):
    """A record file that holds one value."""

    file_name: ClassVar[str] = "note.json"
    schema_version: ClassVar[int] = 3

    value: Any

    def as_record(self) -> dict[str, Any]:
        return {"value": self.value}

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "_Note":
        return cls(record["value"])


@dataclass(frozen=True)
class _Pointer(RecordFile):
    """A record file that names another file, which it reads."""

    file_name: ClassVar[str] = "pointer.json"
    schema_version: ClassVar[int] = 1
    remedy: ClassVar[str] = "Write the pointer again."

    note: _Note

    def as_record(self) -> dict[str, Any]:
        return {"note_path": "note.json"}

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "_Pointer":
        return cls(_Note.read(Path(record["note_path"])))


def test_the_error_of_a_file_that_a_record_names_keeps_its_own_path(
    tmp_path: Path,
) -> None:
    note_path = tmp_path / "note.json"
    note_path.write_text("not JSON")
    pointer_path = tmp_path / "pointer.json"
    pointer_path.write_text(json.dumps({"schema": 1, "note_path": str(note_path)}))
    with pytest.raises(InvalidFileError) as refusal:
        _Pointer.read(pointer_path)
    assert refusal.value.path == note_path
    assert refusal.value.remedy != _Pointer.remedy
    note_path.unlink()
    with pytest.raises(MissingFileError, match=f"^{re.escape(str(note_path))} does"):
        _Pointer.read(pointer_path, required=False)


def test_the_text_of_a_record_file_is_its_record_with_its_schema() -> None:
    text = _Note({"n": 1}).json_text()
    assert text.endswith("}\n")
    assert json.loads(text) == {"schema": 3, "value": {"n": 1}}


def test_the_files_of_a_class_are_found_in_the_directories_of_a_pattern(
    tmp_path: Path,
) -> None:
    (tmp_path / "a").mkdir()
    for path in (tmp_path / _Note.file_name, tmp_path / "a" / _Note.file_name):
        path.write_text("{}")
    assert _Note.find_paths(tmp_path, "*") == [tmp_path / "a" / _Note.file_name]
    assert _Note.find_paths(tmp_path, "") == [tmp_path / _Note.file_name]


@dataclass(frozen=True)
class _Range:
    low: int
    high: int


@dataclass(frozen=True)
class _Tally(RecordFile):
    """A record file of plain values, which writes its fields by name."""

    file_name: ClassVar[str] = "tally.json"

    label: str
    counts: list[int]
    window: _Range

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "_Tally":
        return cls(record["label"], record["counts"], _Range(**record["window"]))


def test_a_record_file_of_plain_values_writes_its_fields_by_name(
    tmp_path: Path,
) -> None:
    tally = _Tally("runs", [3, 1], _Range(0, 10))
    assert json.loads(tally.json_text()) == {
        "schema": 1,
        "label": "runs",
        "counts": [3, 1],
        "window": {"low": 0, "high": 10},
    }
    tally.create(tmp_path / _Tally.file_name)
    assert _Tally.read(tmp_path / _Tally.file_name) == tally


def test_a_record_that_json_cannot_write_has_no_text() -> None:
    with pytest.raises(TypeError, match="set is not JSON serializable"):
        _Note({1, 2}).json_text()
    looped: list[Any] = []
    looped.append(looped)
    with pytest.raises(ValueError, match="Circular reference"):
        _Note(looped).json_text()
    with pytest.raises(ValueError, match="^_Tally holds a value that contains itself"):
        _Tally("runs", looped, _Range(0, 10)).json_text()


def test_a_failed_write_keeps_the_earlier_file_and_no_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / _Note.file_name
    _Note(1).write(path)

    def refuse_replace(source: str, target: Path) -> None:
        raise PermissionError("replace refused")

    monkeypatch.setattr(os, "replace", refuse_replace)
    with pytest.raises(PermissionError, match="replace refused"):
        _Note(2).write(path)
    assert list(tmp_path.iterdir()) == [path]
    assert json.loads(path.read_text())["value"] == 1


@dataclass(frozen=True)
class _CheckedTally(_Tally):
    """A record file that refuses invalid content with a remedy."""

    remedy: ClassVar[str | None] = "Remove the file."


def test_only_a_record_with_invalid_content_is_refused_with_a_remedy(
    tmp_path: Path,
) -> None:
    path = tmp_path / _CheckedTally.file_name
    message = f"{path} does not exist"
    with pytest.raises(MissingFileError, match=f"^{re.escape(message)}$"):
        _CheckedTally.read(path)
    path.mkdir()
    message = f"{path} is a directory"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        _CheckedTally.read(path)
    path.rmdir()
    for text, problem in (
        ("{", "is not a valid JSON file: "),
        ("{}", "has no schema field"),
        ('{"schema": 2}', "was written with schema 2; this version of omphjc reads"),
        ('{"schema": 1, "label": "runs"}', "has invalid content: 'counts'"),
    ):
        path.write_text(text)
        with pytest.raises(InvalidFileError) as refusal:
            _CheckedTally.read(path)
        assert str(refusal.value).startswith(f"{path} {problem}")
        assert str(refusal.value).endswith(".\nRemove the file.")
    # A class that states no remedy refuses the content without one.
    path.write_text("{}")
    with pytest.raises(InvalidFileError, match=" has no schema field$"):
        _Tally.read(path)
    assert str(_CheckedTally.invalid_file_error(path, "is misplaced")) == (
        f"{path} is misplaced.\nRemove the file."
    )


def test_a_record_that_need_not_be_there_is_none_only_where_nothing_is(
    tmp_path: Path,
) -> None:
    path = tmp_path / _Note.file_name
    assert _Note.read(path, required=False) is None
    (tmp_path / "dangling.json").symlink_to(path)
    assert _Note.read(tmp_path / "dangling.json", required=False) is None
    _Note(4).write(path)
    assert _Note.read(path, required=False) == _Note(4)
    with pytest.raises(UnreadableFileError, match=" is a directory$"):
        _Note.read(tmp_path, required=False)
    path.write_text("{}")
    with pytest.raises(InvalidFileError, match=" has no schema field$"):
        _Note.read(path, required=False)
