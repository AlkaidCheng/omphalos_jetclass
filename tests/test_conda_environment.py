import json
import os
import re
from pathlib import Path

import pytest
from conda_environments import install_program, write_package_record

from omphjc.conda_environment import (
    CondaEnvironment,
    CondaPackageRecord,
    CondaVersionSource,
)


def test_a_record_holds_the_name_the_version_and_the_files_of_its_package(
    tmp_path: Path,
) -> None:
    record_path = write_package_record(
        tmp_path, "delphes", "3.5.1", ["bin/DelphesROOT", "lib/libDelphes.so"]
    )
    assert CondaPackageRecord.read(record_path) == CondaPackageRecord(
        "delphes", "3.5.1", "h0_0", ("bin/DelphesROOT", "lib/libDelphes.so")
    )


@pytest.mark.parametrize(
    "value",
    [
        [],
        {"version": "3.5.1", "build": "h0_0", "files": []},
        {"name": "delphes", "version": "3.5.1", "files": []},
        {"name": "delphes", "version": 3.5, "build": "h0_0", "files": []},
        {"name": "delphes", "version": "3.5.1", "build": "h0_0", "files": "bin/a"},
        {"name": "delphes", "version": "3.5.1", "build": "h0_0", "files": [1]},
    ],
    ids=[
        "a list",
        "no name",
        "no build",
        "a number",
        "a text of files",
        "a number among files",
    ],
)
def test_a_file_that_is_not_the_record_of_a_package_is_refused(
    tmp_path: Path, value: object
) -> None:
    path = tmp_path / "record.json"
    path.write_text(json.dumps(value))
    message = (
        f"{path} is not the record of a conda package: it needs the texts "
        '"name", "version" and "build" and the list "files"'
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        CondaPackageRecord.read(path)


def test_the_environment_of_a_path_is_the_nearest_folder_with_records(
    tmp_path: Path,
) -> None:
    environment_dir = tmp_path / "env"
    program_path = install_program(environment_dir, "DelphesROOT")
    assert CondaEnvironment.find_environment_dir(program_path) is None
    (environment_dir / "conda-meta").mkdir()
    assert CondaEnvironment.find_environment_dir(program_path) == environment_dir
    assert CondaEnvironment.find_environment_dir(environment_dir) == environment_dir
    inner_dir = environment_dir / "envs" / "inner"
    (inner_dir / "conda-meta").mkdir(parents=True)
    inner_path = install_program(inner_dir, "DelphesROOT")
    assert CondaEnvironment.find_environment_dir(inner_path) == inner_dir


def test_a_program_has_the_environment_whose_package_installed_it(
    tmp_path: Path,
) -> None:
    environment_dir = tmp_path / "env"
    program_path = install_program(environment_dir, "DelphesROOT")
    write_package_record(environment_dir, "delphes", "3.5.1", ["bin/DelphesROOT"])
    environment = CondaEnvironment.for_program(program_path, ["root_base", "delphes"])
    assert environment == CondaEnvironment(environment_dir)
    link_path = tmp_path / "bin" / "DelphesROOT"
    link_path.parent.mkdir()
    link_path.symlink_to(program_path)
    assert CondaEnvironment.for_program(link_path, ["delphes"]) == environment


def test_a_program_linked_into_the_package_cache_has_its_environment(
    tmp_path: Path,
) -> None:
    cached_path = install_program(
        tmp_path / "pkgs" / "delphes-3.5.1-h0_0", "DelphesROOT"
    )
    program_path = tmp_path / "env" / "bin" / "DelphesROOT"
    program_path.parent.mkdir(parents=True)
    program_path.symlink_to(cached_path)
    write_package_record(tmp_path / "env", "delphes", "3.5.1", ["bin/DelphesROOT"])
    environment = CondaEnvironment.for_program(program_path, ["delphes"])
    assert environment == CondaEnvironment(tmp_path / "env")


def test_a_program_reached_through_a_chain_of_links_has_its_environment(
    tmp_path: Path,
) -> None:
    cached_path = install_program(
        tmp_path / "pkgs" / "delphes-3.5.1-h0_0", "DelphesROOT"
    )
    environment_dir = tmp_path / "env"
    (environment_dir / "bin").mkdir(parents=True)
    (environment_dir / "bin" / "DelphesROOT").symlink_to(cached_path)
    write_package_record(environment_dir, "delphes", "3.5.1", ["bin/DelphesROOT"])
    link_path = tmp_path / "path" / "DelphesROOT"
    link_path.parent.mkdir()
    link_path.symlink_to(environment_dir / "bin" / "DelphesROOT")
    environment = CondaEnvironment.for_program(link_path, ["delphes"])
    assert environment == CondaEnvironment(environment_dir)
    (tmp_path / "linked_env").symlink_to(environment_dir)
    (environment_dir / "lib").mkdir()
    program_path = tmp_path / "linked_env" / "lib" / ".." / "bin" / "DelphesROOT"
    assert CondaEnvironment.for_program(program_path, ["delphes"]) == environment


def test_a_program_in_another_folder_of_the_environment_has_it(
    tmp_path: Path,
) -> None:
    program_path = install_program(tmp_path / "Library", "DelphesROOT.exe")
    write_package_record(tmp_path, "delphes", "3.5.1", ["Library/bin/DelphesROOT.exe"])
    environment = CondaEnvironment.for_program(program_path, ["delphes"])
    assert environment == CondaEnvironment(tmp_path)


def test_a_record_lists_a_program_whatever_its_separators(tmp_path: Path) -> None:
    program_path = install_program(tmp_path / "Library", "DelphesROOT.exe")
    write_package_record(
        tmp_path, "delphes", "3.5.1", ["Library\\bin\\DelphesROOT.exe"]
    )
    environment = CondaEnvironment.for_program(program_path, ["delphes"])
    assert environment == CondaEnvironment(tmp_path)


def test_a_name_in_another_case_is_the_program_where_the_filesystem_ignores_case(
    tmp_path: Path,
) -> None:
    install_program(tmp_path, "DelphesROOT")
    write_package_record(tmp_path, "delphes", "3.5.1", ["bin/DelphesROOT"])
    variant_path = tmp_path / "bin" / "delphesroot"
    environment = CondaEnvironment.for_program(variant_path, ["delphes"])
    assert (environment is not None) == variant_path.exists()


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_program_under_a_folder_that_cannot_be_searched_has_no_environment(
    tmp_path: Path,
) -> None:
    program_path = install_program(tmp_path / "locked", "DelphesROOT")
    (tmp_path / "locked").chmod(0o600)
    try:
        assert CondaEnvironment.for_program(program_path, ["delphes"]) is None
    finally:
        (tmp_path / "locked").chmod(0o755)


def test_a_program_that_none_of_the_packages_installed_has_no_environment(
    tmp_path: Path,
) -> None:
    program_path = install_program(tmp_path, "DelphesROOT")
    assert CondaEnvironment.for_program(program_path, ["delphes"]) is None
    write_package_record(tmp_path, "delphes-tools", "1.0", ["bin/DelphesROOT"])
    write_package_record(tmp_path, "delphes", "3.5.1", ["bin/DelphesPythia8"])
    assert CondaEnvironment.for_program(program_path, ["delphes"]) is None


def test_the_record_of_a_package_is_found_by_its_name(tmp_path: Path) -> None:
    environment = CondaEnvironment(tmp_path)
    assert environment.package_record("pythia8") is None
    write_package_record(tmp_path, "pythia8-data", "1.0", [])
    (tmp_path / "conda-meta" / "pythia8-broken-0.json").write_text("{")
    assert environment.package_record("pythia8") is None
    write_package_record(tmp_path, "pythia8", "8.312", ["lib/libpythia8.dylib"])
    assert environment.package_record("pythia8") == CondaPackageRecord(
        "pythia8", "8.312", "h0_0", ("lib/libpythia8.dylib",)
    )


def test_a_record_whose_file_name_is_not_its_package_is_passed_over(
    tmp_path: Path,
) -> None:
    record_path = write_package_record(tmp_path, "delphes", "2.0", ["bin/DelphesROOT"])
    record_path.rename(record_path.with_name("delphes-0-old.json"))
    write_package_record(tmp_path, "delphes", "3.5.1", ["bin/DelphesROOT"])
    record = CondaPackageRecord.find(tmp_path, "delphes")
    assert record is not None and record.version == "3.5.1"


def test_a_version_source_gives_the_version_of_each_package_by_its_software(
    tmp_path: Path,
) -> None:
    program_path = install_program(tmp_path, "omphjc-writer")
    write_package_record(tmp_path, "writer", "2.0", ["bin/omphjc-writer"])
    write_package_record(tmp_path, "reader", "0.9", [])
    source = CondaVersionSource(
        {"the writer": "writer", "the reader": "reader", "the checker": "checker"}
    )
    assert source.read_versions(program_path) == {
        "the writer": "2.0",
        "the reader": "0.9",
    }


def test_a_version_source_gives_no_version_of_a_program_that_conda_did_not_install(
    tmp_path: Path,
) -> None:
    program_path = install_program(tmp_path, "omphjc-writer")
    write_package_record(tmp_path, "writer", "2.0", ["bin/omphjc-reader"])
    source = CondaVersionSource({"the writer": "writer"})
    assert source.read_versions(program_path) == {}
