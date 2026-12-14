import importlib.metadata
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import ClassVar

import pytest

from omphjc.programs import Program, VersionSource
from omphjc.software import (
    InstalledSoftware,
    PythonPackage,
    SoftwareDependency,
    SoftwareNotFoundError,
    SoftwareRecord,
    SoftwareStatus,
)
from omphjc.version import Version

FOUND = SoftwareStatus.FOUND
MISSING = SoftwareStatus.MISSING
UNREADABLE = SoftwareStatus.UNREADABLE

WRITER = Program(
    name="omphjc-writer", software="the writer kit", installation="pip install kit"
)
MISSING_PACKAGE = PythonPackage("omphjc-no-such-distribution")


@dataclass(frozen=True)
class StatedSoftware(SoftwareDependency):
    """Software whose installation states the versions that it is given."""

    kind: ClassVar[str] = "stated"
    absence: ClassVar[str] = "not stated"

    versions: Mapping[str, str] | None = None
    searches: list[str] = field(default_factory=list, compare=False)

    def find_installed(self, path: Path | None = None) -> SoftwareRecord:
        self.searches.append(self.name)
        if self.versions is None:
            return self.record(MISSING)
        return self.record(FOUND, versions=self.versions)

    def remedy(self, path_option: str | None = None) -> str:
        return "State it."


@dataclass(frozen=True)
class RefusedSource(VersionSource):
    def read_versions(self, program_path: Path) -> dict[str, str]:
        raise FileNotFoundError(2, "No such file or directory", "kit.version")


@dataclass(frozen=True)
class KitSource(VersionSource):
    def read_versions(self, program_path: Path) -> dict[str, str]:
        return {"the writer kit": "1.0"}


def _executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


def _record(name: str, versions: Mapping[str, str] | None) -> SoftwareRecord:
    return SoftwareRecord(kind="stated", name=name, status=FOUND, versions=versions)


def test_a_python_package_is_recorded_with_the_version_of_its_distribution(
    distribution: Path,
) -> None:
    assert PythonPackage("plot-kit").find_installed() == SoftwareRecord(
        kind="python-package",
        name="plot-kit",
        status=FOUND,
        versions={"plot-kit": "1.0"},
    )
    untracked = PythonPackage("plot-kit", track_version=False)
    assert untracked.find_installed().versions is None
    assert MISSING_PACKAGE.find_installed() == SoftwareRecord(
        kind="python-package", name="omphjc-no-such-distribution", status=MISSING
    )


@pytest.mark.parametrize(
    "metadata",
    [
        b"Name: plot-kit\n",
        b"Name: plot-kit\nVersion: \xff\n",
        b"Name: plot-kit\nVersion: nightly\n",
    ],
    ids=["no-version", "invalid-text", "not-pep-440"],
)
def test_a_version_that_cannot_be_read_is_unknown(
    distribution: Path, metadata: bytes
) -> None:
    distribution.write_bytes(metadata)
    record = PythonPackage("plot-kit").find_installed()
    assert (record.status, record.versions) == (FOUND, {})


def test_the_names_of_one_distribution_are_one_package(distribution: Path) -> None:
    identities = {
        PythonPackage(name).identity for name in ("Plot_Kit", "plot.kit", "plot--kit")
    }
    assert identities == {("python-package", "plot-kit")}
    assert PythonPackage("Plot_Kit").find_installed().versions == {"Plot_Kit": "1.0"}
    assert Program("Writer", "kit", "pip").identity == ("program", "Writer")


def test_a_python_package_is_not_found_by_a_path() -> None:
    refusal = (
        'The Python package "numpy" is found by its metadata, not by a path such '
        "as np."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        PythonPackage("numpy").find_installed(Path("np"))


def test_a_blank_name_is_refused() -> None:
    with pytest.raises(ValueError, match="name of a PythonPackage must not be blank"):
        PythonPackage("")
    with pytest.raises(ValueError, match="name of a Program must not be blank"):
        Program(" ", "kit", "pip")


def test_a_program_is_recorded_with_its_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program_path = _executable(tmp_path / "bin" / "omphjc-writer")
    monkeypatch.setenv("PATH", str(program_path.parent))
    assert WRITER.find_installed() == SoftwareRecord(
        kind="program",
        name="omphjc-writer",
        status=FOUND,
        path=str(program_path),
        versions={},
    )
    given = Path(sys.executable)
    untracked = replace(WRITER, track_version=False)
    assert untracked.find_installed(given) == SoftwareRecord(
        kind="program", name="omphjc-writer", status=FOUND, path=str(given)
    )
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert WRITER.find_installed() == SoftwareRecord(
        kind="program", name="omphjc-writer", status=MISSING
    )


def test_a_version_source_that_cannot_be_read_is_passed_over(tmp_path: Path) -> None:
    program = replace(WRITER, version_sources=(RefusedSource(), KitSource()))
    program_path = _executable(tmp_path / "omphjc-writer")
    assert program.versions(program_path) == {"the writer kit": Version("1.0")}


@dataclass(frozen=True)
class StatedVersions(VersionSource):
    """A version source that holds its versions in a mapping, which has no hash."""

    versions: dict[str, str]

    def read_versions(self, program_path: Path) -> dict[str, str]:
        return self.versions


def test_one_declaration_stands_for_the_declarations_of_a_program() -> None:
    kit = StatedVersions({"the writer kit": "1.0"})
    extra = StatedVersions({"extra": "2.0"})
    optional = replace(WRITER, required=False, version_sources=(kit,))
    untracked = replace(WRITER, track_version=False, version_sources=(kit, extra))
    combined = Program.combined([optional, untracked])
    assert (combined.required, combined.track_version) == (True, True)
    assert combined.version_sources == (kit, extra)


def test_the_remedy_names_the_installation_and_the_option() -> None:
    assert WRITER.remedy() == (
        "Install the writer kit (pip install kit), or put omphjc-writer on PATH."
    )
    assert WRITER.remedy("--writer") == (
        "Install the writer kit (pip install kit), or give the path of "
        "omphjc-writer with --writer."
    )
    assert MISSING_PACKAGE.remedy() == (
        'Install the Python package "omphjc-no-such-distribution".'
    )


def test_the_software_of_a_task_is_found_and_refused_when_required(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    software = {
        "writer": WRITER,
        "numpy": PythonPackage("numpy"),
        "extras": PythonPackage("omphjc-no-such-distribution", required=False),
    }
    given = Path(sys.executable)
    installed = InstalledSoftware.find("note", software, {"writer": given})
    assert installed.program_paths == {"writer": given}
    assert set(installed.found) == {"writer", "numpy"}
    assert installed.records["extras"].status is MISSING
    installed.validate()
    installed = InstalledSoftware.find("note", software, {})
    assert set(installed.errors) == {"writer", "extras"}
    refusal = (
        "note needs omphjc-writer, which is not on PATH. Install the writer kit "
        '(pip install kit), or give the path of omphjc-writer with program_paths["writer"].'
    )
    with pytest.raises(SoftwareNotFoundError, match=f"^{re.escape(refusal)}$"):
        installed.validate()
    assert installed.errors["writer"].message(None) == (
        "note needs omphjc-writer, which is not on PATH. Install the writer kit "
        "(pip install kit), or put omphjc-writer on PATH."
    )


def test_a_path_that_cannot_be_run_is_refused_for_optional_software(
    tmp_path: Path,
) -> None:
    software = {"writer": replace(WRITER, required=False)}
    missing = tmp_path / "missing"
    installed = InstalledSoftware.find("note", software, {"writer": missing})
    assert installed.records == {}
    error = installed.errors["writer"]
    assert error.message("--writer") == (
        f"note needs omphjc-writer, but {missing} does not exist. Correct "
        "--writer, or leave it out to use the omphjc-writer on PATH."
    )
    assert (
        error.message(None)
        == f"note needs omphjc-writer, but {missing} does not exist."
    )
    with pytest.raises(SoftwareNotFoundError):
        installed.validate()
    InstalledSoftware.find("note", software, {}).validate()


def test_a_refused_search_gives_the_system_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(name: str) -> importlib.metadata.Distribution:
        raise PermissionError(13, "Permission denied", "site-packages")

    monkeypatch.setattr(importlib.metadata, "distribution", refuse)
    installed = InstalledSoftware.find("note", {"api": PythonPackage("click")}, {})
    assert installed.records["api"].status is UNREADABLE
    refusal = (
        "note needs click, but it cannot be looked up: [Errno 13] Permission "
        "denied: 'site-packages'."
    )
    with pytest.raises(SoftwareNotFoundError, match=f"^{re.escape(refusal)}$"):
        installed.validate()
    optional = {"api": PythonPackage("click", required=False)}
    InstalledSoftware.find("note", optional, {}).validate()


def test_a_kept_result_is_compared_by_the_name_of_each_software() -> None:
    software = {
        "writer": StatedSoftware("writer-kit", {"Shared": "2.0"}),
        "reader": StatedSoftware("reader-kit", {"Shared": "2.0", "Extra": "1"}),
        "torch": StatedSoftware("torch", {"torch": "2.6"}),
    }
    recorded = {
        "writer": _record("writer-kit", {"Shared": "1.0"}),
        "reader": _record("reader-kit", {"Shared": "1.0"}),
        "torch": _record("torch", {"torch": "2.5"}),
    }
    changes = InstalledSoftware.version_changes("note", software, {}, recorded)
    assert [str(change) for change in changes] == [
        "Shared 1.0 (writer), where a run would now use 2.0",
        "Shared 1.0 (reader), where a run would now use 2.0",
        "torch 2.5, where a run would now use 2.6",
    ]


def test_only_software_with_a_recorded_version_of_its_identity_is_looked_up() -> None:
    software = {
        "unknown": StatedSoftware("a", {"a": "2.0"}),
        "untracked": StatedSoftware("b", {"b": "2.0"}, track_version=False),
        "replaced": StatedSoftware("c-new", {"c": "2.0"}),
        "gone": StatedSoftware("d", None),
        "nightly": StatedSoftware("e", {"e": "2.0"}),
    }
    recorded = {
        "unknown": _record("a", {}),
        "untracked": _record("b", {"b": "1.0"}),
        "replaced": _record("c", {"c": "1.0"}),
        "gone": _record("d", {"d": "1.0"}),
        "nightly": _record("e", {"e": "nightly"}),
        "dropped": _record("f", {"f": "1.0"}),
    }
    assert InstalledSoftware.version_changes("note", software, {}, recorded) == []
    searched = [
        name for dependency in software.values() for name in dependency.searches
    ]
    assert searched == ["d", "e"]


def test_the_names_of_one_distribution_are_compared_as_one(distribution: Path) -> None:
    recorded = {
        "api": SoftwareRecord(
            kind="python-package",
            name="Plot_Kit",
            status=FOUND,
            versions={"Plot_Kit": "0.9"},
        )
    }
    software = {"api": PythonPackage("plot-kit")}
    changes = InstalledSoftware.version_changes("note", software, {}, recorded)
    assert [str(change) for change in changes] == [
        "plot-kit 0.9 (api), where a run would now use 1.0"
    ]
