import re
from pathlib import Path, PureWindowsPath

import pytest

from omphjc.exceptions import InvalidFileError, UnreadableFileError
from omphjc.formats.json_file import JSONFile


def test_a_json_file_is_its_value_whatever_its_layout(tmp_path: Path) -> None:
    compact = tmp_path / "compact.json"
    compact.write_text('{"b": [1, 2], "a": "x"}')
    spread = tmp_path / "spread.json"
    spread.write_text('{\n  "a": "x",\n  "b": [\n    1,\n    2\n  ]\n}\n')
    assert JSONFile.read(compact) == JSONFile({"a": "x", "b": [1, 2]})
    assert JSONFile.read(compact).fingerprint() == JSONFile.read(spread).fingerprint()
    assert JSONFile.read(compact).fingerprint().startswith("json-v1:")


def test_a_link_is_read_only_where_links_are_followed(tmp_path: Path) -> None:
    file_path = tmp_path / "record.json"
    file_path.write_text('{"a": 1}')
    link_path = tmp_path / "link.json"
    link_path.symlink_to(file_path)
    assert JSONFile.read(link_path) == JSONFile({"a": 1})
    message = f"{link_path} is a symbolic link"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        JSONFile.read(link_path, follow_symlinks=False)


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


@pytest.mark.parametrize(
    ("left", "right", "equal"),
    [
        (True, 1, False),
        (False, 0, False),
        (True, True, True),
        (20, 20.0, True),
        ("on", "on", True),
        (None, None, True),
        ([1, True], [1.0, True], True),
        ([1, True], [1, 1], False),
        ([1], [1, 2], False),
        ({"a": {"b": True}}, {"a": {"b": True}}, True),
        ({"a": {"b": True}}, {"a": {"b": 1}}, False),
        ({"a": 1}, {"a": 1, "b": 2}, False),
        ({"a": 1}, [1], False),
    ],
)
def test_json_equality_distinguishes_booleans_from_numbers(
    left: object, right: object, equal: bool
) -> None:
    assert JSONFile.values_equal(left, right) is equal
    assert JSONFile.values_equal(right, left) is equal


def test_relative_paths_use_the_same_separators_on_both_systems() -> None:
    locations = {"models_dir": PureWindowsPath("config", "models")}
    assert JSONFile.as_json_value(locations) == {"models_dir": "config/models"}
    external = PureWindowsPath("C:/models")
    assert JSONFile.as_json_value(external) == str(external)
