import re
from pathlib import Path

import pytest

from omphjc.exceptions import InvalidFileError
from omphjc.tools.madgraph.version_file import MadGraphVersionFile

VERSION = """\
version = 3.1.1
date = 2021-06-25

"""


def _installation(root_dir: Path, version_text: str | None) -> Path:
    """Make a MadGraph installation in `root_dir` and return its ``bin/mg5_aMC``."""
    program_path = root_dir / "bin" / "mg5_aMC"
    program_path.parent.mkdir(parents=True)
    program_path.write_text("#!/bin/sh\n")
    if version_text is not None:
        version_path = root_dir / "madgraph" / "VERSION"
        version_path.parent.mkdir()
        version_path.write_text(version_text)
    return program_path


def test_a_version_file_holds_each_entry_by_its_name(tmp_path: Path) -> None:
    path = tmp_path / "VERSION"
    path.write_text(VERSION)
    version_file = MadGraphVersionFile.read(path)
    assert version_file.entries == {"version": "3.1.1", "date": "2021-06-25"}
    assert version_file.version == "3.1.1"
    assert version_file.content_record() == {"version": "3.1.1", "date": "2021-06-25"}
    path.write_text("date = 2021-06-25\n")
    assert MadGraphVersionFile.read(path).version is None


def test_a_line_that_is_not_an_entry_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "VERSION"
    path.write_text("version = 3.1.1\nreleased in June\n")
    problem = 'line 2: "released in June" is not an entry of the form "name = value"'
    with pytest.raises(ValueError, match=f"^{re.escape(problem)}$"):
        MadGraphVersionFile.from_text(path.read_text())
    message = f"{path} is not a valid MadGraph version file: {problem}"
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"):
        MadGraphVersionFile.read(path)


def test_the_version_file_is_found_from_the_program_through_a_link(
    tmp_path: Path,
) -> None:
    program_path = _installation(tmp_path / "MG5_aMC_v3_1_1", VERSION)
    link_path = tmp_path / "bin" / "mg5_aMC"
    link_path.parent.mkdir()
    link_path.symlink_to(program_path)
    assert MadGraphVersionFile.path_for_program(link_path) == (
        (tmp_path / "MG5_aMC_v3_1_1" / "madgraph" / "VERSION").resolve()
    )
