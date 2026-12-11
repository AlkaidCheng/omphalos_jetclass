import re
from pathlib import Path

import pytest

from omphjc.exceptions import InvalidFileError
from omphjc.formats.json_file import JSONFile


def test_a_json_file_is_its_value_whatever_its_layout(tmp_path: Path) -> None:
    compact = tmp_path / "compact.json"
    compact.write_text('{"b": [1, 2], "a": "x"}')
    spread = tmp_path / "spread.json"
    spread.write_text('{\n  "a": "x",\n  "b": [\n    1,\n    2\n  ]\n}\n')
    assert JSONFile.read(compact) == JSONFile({"a": "x", "b": [1, 2]})
    assert JSONFile.read(compact).fingerprint() == JSONFile.read(spread).fingerprint()
    assert JSONFile.read(compact).fingerprint().startswith("json-v1:")


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (
            b"\xff{}",
            "is not UTF-8 text (byte 0xff at position 0: invalid start byte)",
        ),
        (
            b'{"a": ',
            "is not a valid JSON file: Expecting value: line 1 column 7 (char 6)",
        ),
        (
            b'{\r\n  "a": 1,\r\n?}',
            "is not a valid JSON file: Expecting property name enclosed in double "
            "quotes: line 3 column 1 (char 14)",
        ),
    ],
)
def test_a_file_that_is_not_utf8_json_is_refused(
    content: bytes, problem: str, tmp_path: Path
) -> None:
    path = tmp_path / "record.json"
    path.write_bytes(content)
    with pytest.raises(InvalidFileError, match=f"^{re.escape(f'{path} {problem}')}$"):
        JSONFile.read(path)
