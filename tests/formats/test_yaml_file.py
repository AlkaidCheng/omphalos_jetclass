import re
from pathlib import Path

import pytest
import yaml

from omphjc.config_paths import catalogue_path
from omphjc.formats.yaml_file import YAMLFile

_UNCHECKED_TAG_PROBLEM = (
    "a value tagged !!bool that is not a boolean, or one tagged !!timestamp that "
    "is not a date"
)


def test_a_yaml_file_is_its_value_whatever_its_layout(tmp_path: Path) -> None:
    commented = tmp_path / "commented.yaml"
    commented.write_text("# the order\nb: [1, 2]\na: x  # a letter\n")
    block = tmp_path / "block.yaml"
    block.write_text("a: x\nb:\n  - 1\n  - 2\n")
    assert YAMLFile.read(commented) == YAMLFile({"a": "x", "b": [1, 2]})
    assert YAMLFile.read(commented).fingerprint() == YAMLFile.read(block).fingerprint()
    assert YAMLFile.read(block).fingerprint().startswith("yaml-v1:")


def test_a_yaml_file_keeps_the_types_that_json_lacks_apart(tmp_path: Path) -> None:
    def fingerprint(text: str) -> str:
        path = tmp_path / "settings.yaml"
        path.write_text(text)
        return YAMLFile.read(path).fingerprint()

    assert fingerprint("cut: {25: 450.0}\n") == fingerprint("cut:\n  25: 450.0\n")
    assert fingerprint("cut: {25: 450.0}\n") != fingerprint("cut: {'25': 450.0}\n")
    assert fingerprint("on: 2026-11-26\n") != fingerprint("on: '2026-11-26'\n")
    repeated = "a: &cut {pt: 20}\nb: *cut\n"
    assert fingerprint(repeated) == fingerprint("a: {pt: 20}\nb: {pt: 20}\n")


def test_yaml_bytes_hold_one_value_whatever_their_line_ends(tmp_path: Path) -> None:
    text = "note: |\n  two\n  lines\nlabel: 'a\n  b'\n"
    path = tmp_path / "settings.yaml"
    path.write_bytes(text.encode())
    expected = YAMLFile({"note": "two\nlines\n", "label": "a b"})
    assert YAMLFile.read(path) == expected
    for line_end in ("\r\n", "\r"):
        content = text.replace("\n", line_end).encode()
        assert YAMLFile.from_bytes(content) == expected
        assert YAMLFile.from_bytes(content).fingerprint() == expected.fingerprint()


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        ("date: 2026-02-30", "day is out of range for month"),
        ("flag: !!bool maybe", _UNCHECKED_TAG_PROBLEM),
        ("date: !!timestamp soon", _UNCHECKED_TAG_PROBLEM),
    ],
)
def test_a_value_that_yaml_cannot_make_is_refused_as_yaml(
    tmp_path: Path, line: str, problem: str
) -> None:
    path = tmp_path / "values.yaml"
    path.write_text(f"{line}\n")
    message = f"Invalid YAML value: {problem}"
    with pytest.raises(yaml.YAMLError, match=f"^{re.escape(message)}$"):
        YAMLFile.read(path)


def test_the_shipped_catalogue_reads_as_a_yaml_file() -> None:
    catalogue = YAMLFile.read(catalogue_path())
    assert "HToBB" in catalogue.value["processes"]


def test_two_yaml_files_differ_by_the_dotted_path_of_each_value() -> None:
    copy = YAMLFile({"common": {"pythia": {"Tune:pp": 14}}, "label": "Hbb"})
    given = YAMLFile({"common": {"pythia": {"Tune:pp": 5}}, "extra": 1, "label": "Hbb"})
    assert [str(difference) for difference in given.differences(copy)] == [
        "common.pythia.Tune:pp: expected 14, got 5",
        "unexpected extra: 1",
    ]
    assert copy.differences(YAMLFile(dict(copy.value))) == []
    assert [str(difference) for difference in YAMLFile([1]).differences(copy)] == [
        "value: expected {'common': {'pythia': {'Tune:pp': 14}}, 'label': 'Hbb'}, "
        "got [1]"
    ]
