from pathlib import Path

from conda_environments import install_program, write_package_record

from omphjc.tools.delphes.program import DELPHES_ROOT
from omphjc.version import Version


def test_delphes_has_the_version_of_the_conda_package_that_installed_it(
    tmp_path: Path,
) -> None:
    program_path = install_program(tmp_path / "env", "DelphesROOT")
    write_package_record(tmp_path / "env", "delphes", "3.5.1", ["bin/DelphesROOT"])
    assert DELPHES_ROOT.versions(program_path) == {"Delphes": Version("3.5.1")}


def test_delphes_installed_without_conda_has_no_version(tmp_path: Path) -> None:
    program_path = install_program(tmp_path, "DelphesROOT")
    assert DELPHES_ROOT.versions(program_path) == {}
