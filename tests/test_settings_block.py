import re
from pathlib import Path

import pytest

from omphjc.processes import SettingsBlock
from omphjc.schema import DirectoryPathField, FilePathField

BASE_DIR = Path("/catalogue")


def block(values: dict[object, object], location: str = "Process 'X'") -> SettingsBlock:
    return SettingsBlock(location, values, BASE_DIR)


def test_a_value_is_returned_when_it_has_the_type_asked_for() -> None:
    entry = block({"label": "Hbb", "seed_offset": 3, "matching": False})
    assert entry.value("label", str) == "Hbb"
    assert entry.value("seed_offset", int) == 3
    assert entry.value("matching", bool) is False


def test_an_absent_key_gives_its_default_or_is_refused() -> None:
    entry = block({})
    assert entry.value("seed_offset", int, default=0) == 0
    with pytest.raises(
        ValueError, match="^Process 'X' lacks the required key 'label'$"
    ):
        entry.value("label", str)


@pytest.mark.parametrize(
    ("found", "kind", "expected"),
    [
        (1.7, int, "an integer"),
        (True, int, "an integer"),
        (True, float, "a number"),
        ("1", int, "an integer"),
        (5, str, "a string"),
        ("yes", bool, "true or false"),
    ],
)
def test_a_value_of_another_type_is_refused_and_never_converted(
    found: object, kind: type, expected: str
) -> None:
    message = f"Process 'X': key must be {expected}, got {found!r}"
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        block({"key": found}).value("key", kind)


def test_an_integer_is_taken_for_a_number() -> None:
    value = block({"cut": 450}).value("cut", float)
    assert value == 450.0 and type(value) is float


def test_the_keys_of_a_block_are_validated_together() -> None:
    entry = block({"labl": "Hbb", "model": "sm"})
    message = (
        "Process 'X' lacks the required key 'label', and has an unknown key 'labl'"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        entry.validate_keys(required={"label", "model"})
    entry.validate_keys(required={"model"}, optional={"labl"})


def test_several_keys_are_named_in_a_list() -> None:
    entry = block({"labl": "Hbb", "modl": "sm"})
    message = (
        "Process 'X' lacks the required keys 'label' and 'model', and has unknown keys "
        "'labl' and 'modl'"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        entry.validate_keys(required={"model", "label"})


def test_a_nested_block_names_where_it_is() -> None:
    entry = block({"pythia": {"PartonLevel:MPI": "off"}})
    pythia = entry.block("pythia")
    assert pythia.location == "Process 'X': pythia"
    assert pythia.scalars() == {"PartonLevel:MPI": "off"}
    assert entry.block("run_card").values == {}
    with pytest.raises(ValueError, match="^Process 'X': pythia must be a mapping"):
        block({"pythia": ["off"]}).block("pythia")
    with pytest.raises(
        ValueError, match="^Process 'X': pythia: A must be true or false"
    ):
        block({"A": [1]}, "Process 'X': pythia").scalars()


def test_a_block_of_the_whole_file_names_the_file_and_its_keys_alone() -> None:
    with pytest.raises(ValueError, match=r"^The file must be a mapping, got \['X'\]$"):
        SettingsBlock("", ["X"], BASE_DIR)
    document = SettingsBlock("", {"common": {"models_dir": 5}}, BASE_DIR)
    with pytest.raises(
        ValueError, match="^common: models_dir must be a string, got 5$"
    ):
        document.block("common").value("models_dir", str)


def test_a_path_is_kept_as_written_and_named_by_its_place() -> None:
    common = block({"delphes_card": "delphes/card.tcl", "empty": None}, "common")
    assert common.path("delphes_card", FilePathField) == FilePathField(
        "common: delphes_card", "delphes/card.tcl", BASE_DIR
    )
    assert common.path("empty", FilePathField) is None
    assert common.path("absent", DirectoryPathField) is None
    with pytest.raises(ValueError, match="^common: cards must be a string, got 5$"):
        block({"cards": 5}, "common").path("cards", DirectoryPathField)


def test_strings_are_a_list_of_strings_or_nothing() -> None:
    entry = block({"definitions": ["p = g u d"], "processes": "p p > z"})
    assert entry.strings("definitions") == ("p = g u d",)
    assert entry.strings("absent") == ()
    with pytest.raises(
        ValueError, match="^Process 'X': processes must be a list of strings"
    ):
        entry.strings("processes")
