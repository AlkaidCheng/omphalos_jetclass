from pathlib import Path

from conda_environments import install_program, write_package_record

from omphjc.tools.pythia.program import DELPHES_PYTHIA8
from omphjc.version import Version


def test_delphes_pythia8_has_the_versions_of_its_conda_environment(
    tmp_path: Path,
) -> None:
    program_path = install_program(tmp_path, "DelphesPythia8")
    write_package_record(tmp_path, "delphes", "3.5.1", ["bin/DelphesPythia8"])
    write_package_record(tmp_path, "pythia8", "8.312", ["lib/libpythia8.dylib"])
    assert DELPHES_PYTHIA8.versions(program_path) == {
        "Delphes": Version("3.5.1"),
        "Pythia 8": Version("8.312"),
    }


def test_delphes_pythia8_that_conda_did_not_install_has_no_version(
    tmp_path: Path,
) -> None:
    program_path = install_program(tmp_path, "DelphesPythia8")
    write_package_record(tmp_path, "pythia8", "8.312", ["lib/libpythia8.dylib"])
    assert DELPHES_PYTHIA8.versions(program_path) == {}
