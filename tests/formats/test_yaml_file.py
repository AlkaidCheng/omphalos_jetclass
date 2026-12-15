import re
from pathlib import Path

import pytest

from omphjc.config_paths import catalogue_path
from omphjc.exceptions import InvalidFileError
from omphjc.formats.yaml_file import YAMLFile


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


def test_explicit_yaml_keys_can_override_inherited_values() -> None:
    document = YAMLFile.from_text(
        "defaults: &cuts {ptj: 10, etaj: 5}\nlocal: {<<: *cuts, ptj: 20}\n"
    )
    assert document.value["local"] == {"ptj": 20, "etaj": 5}


def test_duplicate_key_check_can_be_disabled_for_one_read(tmp_path: Path) -> None:
    text = "cuts: {ptj: 10, ptj: 20, etaj: 5}\n"
    path = tmp_path / "cuts.yaml"
    path.write_text(text)
    expected = YAMLFile({"cuts": {"ptj": 20, "etaj": 5}})
    assert YAMLFile.from_text(text, check_duplicate_keys=False) == expected
    assert YAMLFile.read(path, check_duplicate_keys=False) == expected
    with pytest.raises(ValueError, match="repeated key 'ptj'"):
        YAMLFile.from_text(text)
    with pytest.raises(InvalidFileError, match="repeated key 'ptj'"):
        YAMLFile.read(path)


def test_string_keys_are_case_sensitive_by_default(tmp_path: Path) -> None:
    text = "cuts:\n  PTJ: 10\n  ptj: 20\n"
    path = tmp_path / "cuts.yaml"
    path.write_text(text)
    message = re.escape("repeated key 'ptj' (first written as 'PTJ'): line 3 column 3")
    with pytest.raises(ValueError, match=message):
        YAMLFile.from_text(text, case_sensitive=False)
    with pytest.raises(InvalidFileError, match=message):
        YAMLFile.read(path, case_sensitive=False)
    expected = YAMLFile({"cuts": {"PTJ": 10, "ptj": 20}})
    assert YAMLFile.from_text(text) == expected
    assert YAMLFile.read(path) == expected


def test_ignoring_case_preserves_key_spelling_types_and_yaml_merges() -> None:
    document = YAMLFile.from_text(
        "defaults: &cuts {PtJ: 10, EtaJ: 5}\n"
        "local: {<<: *cuts, PtJ: 20, 25: 1, '25': 2}\n",
        case_sensitive=False,
    )
    assert document.value["local"] == {"PtJ": 20, "EtaJ": 5, 25: 1, "25": 2}


def test_case_option_has_no_effect_when_duplicate_checks_are_off() -> None:
    document = YAMLFile.from_text(
        "PTJ: 10\nptj: 20\nptj: 30\n", check_duplicate_keys=False, case_sensitive=False
    )
    assert document.value == {"PTJ": 10, "ptj": 30}


def test_allowing_duplicate_keys_keeps_tagged_value_errors() -> None:
    with pytest.raises(
        ValueError, match="cannot read 'maybe' as !!bool: line 2 column 4"
    ):
        YAMLFile.from_text("a: 1\na: !!bool maybe\n", check_duplicate_keys=False)


def test_yaml_text_holds_one_value_whatever_its_line_ends(tmp_path: Path) -> None:
    text = "note: |\n  two\n  lines\nlabel: 'a\n  b'\n"
    path = tmp_path / "settings.yaml"
    path.write_bytes(text.encode())
    expected = YAMLFile({"note": "two\nlines\n", "label": "a b"})
    assert YAMLFile.read(path) == expected
    for line_end in ("\r\n", "\r"):
        path.write_bytes(text.replace("\n", line_end).encode())
        assert YAMLFile.read(path) == expected
        assert YAMLFile.from_text(text.replace("\n", line_end)) == expected


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("a: b: c\n", "mapping values are not allowed here: line 1 column 5"),
        ("ptj: 10\n'ptj': 20\n", "repeated key 'ptj': line 2 column 1"),
        (
            "processes: [unclosed\n",
            "expected ',' or ']', but got '<stream end>': line 2 column 1 "
            "(while parsing a flow sequence: line 1 column 12)",
        ),
        (
            "date: 2026-02-30\n",
            "cannot read '2026-02-30' as !!timestamp: line 1 column 7",
        ),
        ("flag: !!bool maybe\n", "cannot read 'maybe' as !!bool: line 1 column 7"),
        (
            "date: !!timestamp soon\n",
            "cannot read 'soon' as !!timestamp: line 1 column 7",
        ),
        ("seeds:\n  offset: !!int ''\n", "cannot read '' as !!int: line 2 column 11"),
        ("ptj: !!float ''\n", "cannot read '' as !!float: line 1 column 6"),
        ("ptj: !!int 0x\n", "cannot read '0x' as !!int: line 1 column 6"),
    ],
)
def test_a_file_that_is_not_valid_yaml_is_refused(
    tmp_path: Path, text: str, problem: str
) -> None:
    path = tmp_path / "values.yaml"
    path.write_text(text)
    message = f"{path} is not a valid YAML file: {problem}"
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"):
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
