from pathlib import Path

import pytest

from omphjc.tools.madgraph.program import MG5_AMC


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


def test_mg5_amc_reads_the_version_of_madgraph_from_the_version_file(
    tmp_path: Path,
) -> None:
    program_path = _installation(tmp_path, "version = 3.1.1\ndate = 2021-06-25\n")
    assert MG5_AMC.versions(program_path) == {"MadGraph5_aMC@NLO": "3.1.1"}


@pytest.mark.parametrize(
    "version_text",
    [None, "date = 2021-06-25\n", "3.1.1\n"],
    ids=["no file", "no version", "not entries"],
)
def test_a_version_file_without_a_readable_version_gives_none(
    tmp_path: Path, version_text: str | None
) -> None:
    assert MG5_AMC.versions(_installation(tmp_path, version_text)) == {}
