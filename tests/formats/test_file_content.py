import hashlib
import re
from collections.abc import Callable
from pathlib import Path

import pytest
from settings_card import SettingsCard

from omphjc.exceptions import InvalidFileError, UnreadableFileError
from omphjc.formats import BinaryFile, FileContent, JSONFile, TextFile, YAMLFile
from omphjc.tools.madgraph.banner import Banner
from omphjc.tools.madgraph.lhe_file import LHEFile
from omphjc.tools.madgraph.run_card import RunCard
from omphjc.tools.madgraph.version_file import MadGraphVersionFile


def test_a_fingerprint_is_the_format_the_version_and_the_content_hash() -> None:
    card = SettingsCard.from_text("ptj = 20\niseed = 42\n")
    canonical = b'{"iseed":"42","ptj":"20"}'
    assert card.fingerprint() == f"settings-v1:{hashlib.sha256(canonical).hexdigest()}"


def test_files_with_equal_content_records_have_one_fingerprint() -> None:
    card = SettingsCard.from_text("ptj = 20\niseed = 42\n")
    reordered = SettingsCard.from_text("# cuts\niseed=42   # seed\n\nptj   =   20\n")
    assert reordered.fingerprint() == card.fingerprint()


def test_a_changed_value_changes_the_fingerprint() -> None:
    card = SettingsCard.from_text("ptj = 20\n")
    assert SettingsCard.from_text("ptj = 30\n").fingerprint() != card.fingerprint()


def test_a_format_without_a_check_of_its_own_accepts_its_content() -> None:
    SettingsCard.from_text("ptj = 20\n").validate()


def test_the_size_of_a_file_is_its_size_on_disk(tmp_path: Path) -> None:
    path = tmp_path / "card.dat"
    path.write_text("ptj = 20  # cut\n")
    assert SettingsCard.n_bytes(path) == 16


def test_a_value_that_a_parser_refuses_is_invalid_content(tmp_path: Path) -> None:
    path = tmp_path / "settings.yaml"
    message = f"{path} is not a valid YAML file: a value tagged !!int is empty"
    with (
        pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"),
        YAMLFile.parsing(path),
    ):
        raise ValueError("a value tagged !!int is empty")


def test_an_error_of_another_file_passes_through_parsing(tmp_path: Path) -> None:
    child_path = tmp_path / "cards"
    message = f"{child_path} is a directory"
    with (
        pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"),
        YAMLFile.parsing(tmp_path / "settings.yaml"),
    ):
        raise UnreadableFileError(child_path, "is a directory")


@pytest.mark.parametrize("format_class", [BinaryFile, JSONFile, TextFile, YAMLFile])
def test_a_format_that_no_tool_owns_reads_only_a_regular_file(
    format_class: type[FileContent], tmp_path: Path
) -> None:
    with pytest.raises(FileNotFoundError):
        format_class.read(tmp_path / "missing.dat")
    message = f"{tmp_path} is a directory"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        format_class.read(tmp_path)


@pytest.mark.parametrize(
    ("read", "file_name"),
    [
        (RunCard.read, "run_card.dat"),
        (Banner.read, "unweighted_events.lhe.gz"),
        (Banner.read, "run_01_tag_1_banner.txt"),
        (LHEFile.read, "unweighted_events.lhe.gz"),
        (LHEFile.read, "unweighted_events.lhe"),
        (MadGraphVersionFile.read, "VERSION"),
    ],
    ids=[
        "card",
        "gzipped-banner",
        "banner",
        "gzipped-lhe",
        "lhe",
        "madgraph-version",
    ],
)
def test_a_format_of_a_tool_reads_only_a_regular_file(
    read: Callable[[Path], object], file_name: str, tmp_path: Path
) -> None:
    path = tmp_path / file_name
    with pytest.raises(FileNotFoundError):
        read(path)
    path.mkdir()
    message = f"{path} is a directory"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        read(path)
