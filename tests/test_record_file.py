"""Tests of the text that a record file writes."""

import json
from dataclasses import dataclass
from typing import Any, ClassVar

import pytest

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


def test_the_text_of_a_record_file_is_its_record_with_its_schema() -> None:
    text = _Note({"n": 1}).json_text()
    assert text.endswith("}\n")
    assert json.loads(text) == {"schema": 3, "value": {"n": 1}}


def test_a_record_that_json_cannot_write_has_no_text() -> None:
    with pytest.raises(TypeError, match="set is not JSON serializable"):
        _Note({1, 2}).json_text()
    looped: list[Any] = []
    looped.append(looped)
    with pytest.raises(ValueError, match="Circular reference"):
        _Note(looped).json_text()
