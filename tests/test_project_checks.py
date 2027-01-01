import importlib.metadata
import json
import os
import re
import shlex
import shutil
import stat
import sys
from collections.abc import Mapping
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import ClassVar

import click
import numpy as np
import pytest
from catalogue_edits import edited_catalogue
from click.testing import CliRunner

from omphjc.cli import cli
from omphjc.config_paths import catalogue_path
from omphjc.exceptions import FileReadError
from omphjc.file_access import validate_path
from omphjc.formats.binary_file import BinaryFile
from omphjc.jobs import TASK_REGISTRY, JobIdentity, Task, TaskRecord, TaskRegistry
from omphjc.programs import Program
from omphjc.project_checks import (
    CheckResult,
    ProjectObservation,
    RegistryCheck,
    check_project,
)
from omphjc.projects import Finding, JobSpecification, MCProduction
from omphjc.software import PythonPackage, SoftwareDependency
from omphjc.stages import Stage
from omphjc.tasks import MadGraphGeneration, PythiaShower

NO_CATALOGUE = "the catalogue cannot be read"

needs_permissions = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)


def _file_problem(path: Path) -> str:
    """Return what keeps `path` from being read as a file."""
    with pytest.raises(FileReadError) as refusal:
        validate_path(path, "file")
    return refusal.value.problem


def _results(production: MCProduction) -> dict[str, CheckResult]:
    """Return what each check of `production` found, by the title of the check."""
    return {result.title: result for result in check_project(production)}


def _make_writable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IWUSR)


@pytest.fixture(autouse=True)
def _plain_80_column_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the reports of these tests 80 columns and no colour, on any terminal."""
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.delenv("NO_COLOR", raising=False)


@pytest.fixture
def programs_dir(
    monkeypatch: pytest.MonkeyPatch,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
) -> Path:
    """Make the directory of the fake programs the only directory of PATH."""
    monkeypatch.setenv("PATH", str(mg5_path.parent))
    return mg5_path.parent


def test_a_project_that_is_set_up_passes_every_check(
    production: MCProduction, programs_dir: Path, tmp_path: Path
) -> None:
    (tmp_path / "madgraph").mkdir()
    (tmp_path / "madgraph" / "VERSION").write_text("version = 3.1.1\n")
    results = check_project(production)
    assert [result.title for result in results] == [
        "Registry",
        "Files of config/",
        "Paths of the catalogue",
        "Settings of the processes",
        "Specifications of the jobs",
        "Input paths of the tasks",
        "Software",
    ]
    assert all(result.findings == () for result in results)
    assert all(result.skip_reason is None for result in results)
    paths = results[2]
    assert paths.header == ("key", "as written", "resolves to", "exists", "in project")
    assert paths.rows[0] == (
        "madgraph.models_dir",
        "models",
        "config/models",
        True,
        True,
    )
    assert results[6].header == ("name", "source", "path", "versions")
    assert results[6].rows == (
        ("DelphesPythia8", "required", str(programs_dir / "DelphesPythia8"), "unknown"),
        ("DelphesROOT", "required", str(programs_dir / "DelphesROOT"), "unknown"),
        (
            "mg5_aMC",
            "required",
            str(programs_dir / "mg5_aMC"),
            "MadGraph5_aMC@NLO: 3.1.1",
        ),
    )


def test_a_program_that_is_not_on_path_is_a_finding(
    production: MCProduction, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    programs = _results(production)["Software"]
    assert programs.findings == (
        Finding("DelphesPythia8", "is not on PATH"),
        Finding("DelphesROOT", "is not on PATH"),
        Finding("mg5_aMC", "is not on PATH"),
    )
    assert programs.rows[2] == ("mg5_aMC", "required", "not on PATH", "")
    assert programs.remedy_lines[2] == (
        "Install MadGraph5_aMC@NLO (https://launchpad.net/mg5amcnlo), or put "
        "mg5_aMC on PATH."
    )


def test_a_python_package_of_a_task_class_is_listed_with_its_version(
    production: MCProduction, programs_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class PackageTask(MadGraphGeneration):
        software: ClassVar[Mapping[str, SoftwareDependency]] = {
            "numpy": PythonPackage("numpy"),
            "extras": PythonPackage(
                "omphjc-no-such-distribution",
                installation="pip install omphjc-no-such-distribution",
            ),
            "plots": PythonPackage("omphjc-no-such-plots", required=False),
            "numbers": PythonPackage("NumPy", required=False, track_version=False),
        }

    classes = TASK_REGISTRY.classes()
    monkeypatch.setattr(TASK_REGISTRY, "classes", lambda: [*classes, PackageTask])
    software = _results(production)["Software"]
    assert software.findings == (
        Finding("omphjc-no-such-distribution", "is not installed"),
    )
    assert software.remedy_lines == (
        'Install the Python package "omphjc-no-such-distribution" '
        "(pip install omphjc-no-such-distribution).",
    )
    assert software.rows[2:] == (
        ("mg5_aMC", "required", str(programs_dir / "mg5_aMC"), "unknown"),
        ("numpy", "required", "", f"numpy: {np.__version__}"),
        ("omphjc-no-such-distribution", "required", "not installed", ""),
        ("omphjc-no-such-plots", "optional", "not installed", ""),
    )


def _with_task_class(
    monkeypatch: pytest.MonkeyPatch, software: Mapping[str, SoftwareDependency]
) -> None:
    """Register one more task class, which uses `software`."""

    class SoftwareTask(MadGraphGeneration):
        pass

    SoftwareTask.software = software
    classes = TASK_REGISTRY.classes()
    monkeypatch.setattr(TASK_REGISTRY, "classes", lambda: [*classes, SoftwareTask])


def test_the_names_of_one_python_distribution_are_one_row(
    production: MCProduction,
    programs_dir: Path,
    distribution: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with_task_class(
        monkeypatch,
        {
            "api": PythonPackage("Plot_Kit", required=False),
            "backend": PythonPackage("plot-kit"),
        },
    )
    software = _results(production)["Software"]
    assert software.findings == ()
    # The row names the declaration that requires the package.
    assert software.rows[3:] == (("plot-kit", "required", "", "plot-kit: 1.0"),)


def test_the_declarations_of_one_software_are_looked_up_once(
    production: MCProduction,
    programs_dir: Path,
    distribution: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with_task_class(
        monkeypatch,
        {
            "plots": PythonPackage("plot-kit", required=False),
            "graphs": PythonPackage("Plot_Kit", installation="pip install plot-kit"),
        },
    )
    searched: list[str] = []
    distribution_of = importlib.metadata.distribution

    def counted_distribution(name: str) -> importlib.metadata.Distribution:
        searched.append(name)
        return distribution_of(name)

    monkeypatch.setattr(importlib.metadata, "distribution", counted_distribution)
    software = _results(production)["Software"]
    assert searched == ["Plot_Kit"]
    assert software.rows[3:] == (("Plot_Kit", "required", "", "Plot_Kit: 1.0"),)


def test_another_name_of_one_python_distribution_is_not_a_recorded_row(
    production: MCProduction,
    programs_dir: Path,
    distribution: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    software = MadGraphGeneration.software
    with monkeypatch.context() as patch:
        patch.setattr(
            MadGraphGeneration,
            "software",
            {**software, "plots": PythonPackage("Plot_Kit")},
        )
        MadGraphGeneration(production.job("HToBB", 1), n_events=1).run()
    distribution.write_text("Name: plot-kit\nVersion: 1.0.0\n")
    _with_task_class(monkeypatch, {"plots": PythonPackage("plot-kit")})
    rows = _results(production)["Software"].rows
    assert rows[3:] == (("plot-kit", "required", "", "plot-kit: 1.0.0"),)


def test_the_names_of_a_python_distribution_that_only_runs_recorded_are_one_row(
    production: MCProduction,
    programs_dir: Path,
    distribution: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    software = MadGraphGeneration.software
    with monkeypatch.context() as patch:
        for job_id, name in [(1, "Plot_Kit"), (2, "plot-kit")]:
            plots = {**software, "plots": PythonPackage(name)}
            patch.setattr(MadGraphGeneration, "software", plots)
            MadGraphGeneration(production.job("HToBB", job_id), n_events=1).run()
    rows = _results(production)["Software"].rows
    assert rows[3:] == (("Plot_Kit", "recorded", "", "Plot_Kit: 1.0"),)


def test_a_program_and_a_python_package_of_one_name_are_two_rows(
    production: MCProduction,
    programs_dir: Path,
    distribution: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with_task_class(
        monkeypatch,
        {
            "api": PythonPackage("plot-kit"),
            "cli": Program("plot-kit", "the plot kit", "pip install plot-kit"),
        },
    )
    software = _results(production)["Software"]
    assert software.findings == (Finding("plot-kit", "is not on PATH"),)
    assert software.rows[3:] == (
        ("plot-kit", "required", "", "plot-kit: 1.0"),
        ("plot-kit", "required", "not on PATH", ""),
    )


def test_a_refused_search_is_reported_with_the_reason_of_the_system(
    production: MCProduction, programs_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_task_class(
        monkeypatch,
        {"numpy": PythonPackage("numpy"), "plots": PythonPackage("x", required=False)},
    )

    def refuse(name: str) -> importlib.metadata.Distribution:
        raise PermissionError(13, "Permission denied", "site-packages")

    monkeypatch.setattr(importlib.metadata, "distribution", refuse)
    software = _results(production)["Software"]
    assert software.findings == (
        Finding(
            "numpy",
            "cannot be looked up: [Errno 13] Permission denied: 'site-packages'",
        ),
    )
    assert software.remedy_lines == ()
    assert software.rows[3:] == (
        ("numpy", "required", "cannot be looked up", ""),
        ("x", "optional", "cannot be looked up", ""),
    )


def test_software_that_only_a_run_recorded_is_listed(
    production: MCProduction, programs_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        software = {**MadGraphGeneration.software, "cli": PythonPackage("click")}
        patch.setattr(MadGraphGeneration, "software", software)
        MadGraphGeneration(production.job("HToBB", 1), n_events=1).run()
    rows = _results(production)["Software"].rows
    assert rows[0] == (
        "click",
        "recorded",
        "",
        f"click: {importlib.metadata.version('click')}",
    )


def test_the_programs_that_the_runs_started_are_listed_beside_the_one_on_path(
    production: MCProduction,
    programs_dir: Path,
    tmp_path: Path,
) -> None:
    (tmp_path / "madgraph").mkdir()
    (tmp_path / "madgraph" / "VERSION").write_text("version = 3.1.1\n")
    job = production.job("HToBB", 1)
    on_path = programs_dir / "mg5_aMC"
    MadGraphGeneration(job, n_events=1).run()
    assert len(_results(production)["Software"].rows) == 3
    other_path = tmp_path / "other" / "bin" / "mg5_aMC"
    other_path.parent.mkdir(parents=True)
    shutil.copy2(on_path, other_path)
    MadGraphGeneration(
        job, tag="other", n_events=1, program_paths={"madgraph": other_path}
    ).run()
    other_path.unlink()
    programs = _results(production)["Software"]
    assert programs.findings[2:] == ()
    assert programs.rows[2:] == (
        ("mg5_aMC", "required", str(on_path), "MadGraph5_aMC@NLO: 3.1.1"),
        ("mg5_aMC", "recorded", str(other_path), "unknown"),
    )


def test_a_program_that_is_not_on_path_is_a_finding_though_a_run_started_another(
    production: MCProduction,
    programs_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given_path = tmp_path / "other" / "bin" / "mg5_aMC"
    given_path.parent.mkdir(parents=True)
    shutil.copy2(programs_dir / "mg5_aMC", given_path)
    job = production.job("HToBB", 1)
    MadGraphGeneration(job, n_events=1, program_paths={"madgraph": given_path}).run()
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    programs = _results(production)["Software"]
    assert programs.findings[2:] == (Finding("mg5_aMC", "is not on PATH"),)
    assert programs.rows[2:] == (
        ("mg5_aMC", "required", "not on PATH", ""),
        ("mg5_aMC", "recorded", str(given_path), "unknown"),
    )


def test_a_report_reads_each_task_record_of_the_project_once(
    production: MCProduction, mg5_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for job_id in (1, 2):
        MadGraphGeneration(
            production.job("HToBB", job_id),
            n_events=1,
            program_paths={"madgraph": mg5_path},
        ).run()
    read_paths: list[Path] = []
    read_record = TaskRecord.read

    def counted_read(path: Path, *, required: bool = True) -> TaskRecord | None:
        read_paths.append(path)
        return read_record(path, required=required)

    monkeypatch.setattr(TaskRecord, "read", counted_read)
    _results(production)
    assert len(read_paths) == 2
    assert len(set(read_paths)) == 2


def test_a_report_reads_what_tells_the_jobs_that_have_run_once(
    production: MCProduction, mg5_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    production.specify_jobs("HToBB", range(10, 100_001))
    job = production.job("HToBB", 500)
    MadGraphGeneration(job, n_events=1, program_paths={"madgraph": mg5_path}).run()
    read_paths: list[Path] = []
    read_identity = JobIdentity.read
    read_specification = JobSpecification.read

    def counted_identity_read(
        path: Path, *, required: bool = True
    ) -> JobIdentity | None:
        read_paths.append(path)
        return read_identity(path, required=required)

    def counted_specification_read(path: Path) -> JobSpecification:
        read_paths.append(path)
        return read_specification(path)

    monkeypatch.setattr(JobIdentity, "read", counted_identity_read)
    monkeypatch.setattr(JobSpecification, "read", counted_specification_read)
    results = _results(MCProduction(production.project_dir))
    assert [path.name for path in read_paths] == [
        "job.json",
        "1-9.json",
        "10-100000.json",
    ]
    assert results["Specifications of the jobs"].findings == ()
    assert results["Input paths of the tasks"].findings == ()


def test_the_checks_of_a_report_judge_the_same_jobs(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    job.record_identity()
    record_path = job.job_dir / "generate-madgraph" / "task.json"
    record_path.parent.mkdir()
    record_path.write_text("{}")
    read = JobSpecification.read

    def read_and_remove(path: Path) -> JobSpecification:
        specification = read(path)
        path.unlink()
        return specification

    monkeypatch.setattr(JobSpecification, "read", read_and_remove)
    results = _results(MCProduction(production.project_dir))
    assert results["Specifications of the jobs"].findings == ()
    assert results["Input paths of the tasks"].findings == (
        Finding("jobs", "cannot all be read"),
    )


def test_a_job_number_that_no_job_can_have_is_reported_without_a_command(
    production: MCProduction,
) -> None:
    for job_id in (0, 10):
        identity_path = production.job_dir("HToBB", job_id) / JobIdentity.file_name
        identity_path.parent.mkdir(parents=True)
        seed = production.processes["HToBB"].seed_offset + job_id
        JobIdentity(process="HToBB", job_id=job_id, seed=seed).create(identity_path)
    entry = _results(production)["Specifications of the jobs"]
    assert entry.findings == (Finding("jobs", "cannot all be read"),)
    assert "identifies job 0 of the process" in entry.remedy_lines[0]
    assert not any("omphjc job specify" in line for line in entry.remedy_lines)


def test_a_project_missing_from_the_registry_or_registered_elsewhere_is_a_finding(
    production: MCProduction, tmp_path: Path
) -> None:
    registry = MCProduction.registry()
    registry.unregister("test")
    entry = _results(production)["Registry"]
    assert entry.findings == (Finding('"test"', "is not registered"),)
    assert entry.remedy_lines == (
        f"Register it with: omphjc project register {tmp_path}",
    )
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    registry.register("test", other_dir)
    entry = _results(production)["Registry"]
    assert entry.findings == (Finding('"test"', f"is registered with {other_dir}"),)
    assert entry.remedy_lines == (
        "To register this directory instead, run: omphjc project unregister test, "
        f"then: omphjc project register {tmp_path}",
    )


@pytest.mark.parametrize(
    ("platform", "quoted_dir"),
    [("linux", "'{project_dir}'"), ("win32", '"{project_dir}"')],
)
def test_the_register_command_quotes_the_project_directory_for_the_system(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    quoted_dir: str,
) -> None:
    project_dir = tmp_path / "study directory"
    production = MCProduction.init("study", catalogue_path(), project_dir=project_dir)
    MCProduction.registry().unregister("study")
    monkeypatch.setattr(sys, "platform", platform)
    entry = RegistryCheck().examine(ProjectObservation(production))
    command = f"omphjc project register {quoted_dir.format(project_dir=project_dir)}"
    assert entry.remedy_lines == (f"Register it with: {command}",)


def test_an_active_project_record_that_cannot_be_read_is_a_finding(
    production: MCProduction, omphjc_home: Path
) -> None:
    active_path = omphjc_home / "active_project.json"
    active_path.write_text("not JSON")
    registry = _results(production)["Registry"]
    assert registry.findings == (
        Finding("active project", "is named in a file that cannot be read"),
    )
    assert registry.remedy_lines[0].startswith(
        f"{active_path} is not a valid JSON file: "
    )
    assert registry.remedy_lines[-1] == (
        "Name the active project again with: omphjc project switch NAME"
    )
    # A directory in its place keeps omphjc project switch from writing it.
    active_path.unlink()
    active_path.mkdir()
    registry = _results(production)["Registry"]
    assert registry.findings == (
        Finding("active project", "is named in a file that cannot be read"),
    )
    assert registry.remedy_lines == (f"{active_path} is a directory",)


def test_an_entry_of_the_registry_that_cannot_be_read_is_a_finding(
    production: MCProduction, omphjc_home: Path, tmp_path: Path
) -> None:
    entry_path = omphjc_home / "projects" / "test.json"
    entry_path.unlink()
    entry_path.mkdir()
    registry = _results(production)["Registry"]
    assert registry.findings == (Finding('"test"', "has an entry that cannot be read"),)
    assert registry.remedy_lines == (f"{entry_path} is a directory",)
    entry_path.rmdir()
    MCProduction.registry().register("test", tmp_path)
    MCProduction.registry().register("other", tmp_path / "other")
    MCProduction.registry().make_active("other")
    other_entry_path = omphjc_home / "projects" / "other.json"
    other_entry_path.unlink()
    other_entry_path.mkdir()
    registry = _results(production)["Registry"]
    assert registry.findings == (
        Finding("active project", 'is "other", whose entry cannot be read'),
    )
    assert registry.remedy_lines == (f"{other_entry_path} is a directory",)


def test_an_active_project_that_is_not_registered_is_a_finding(
    production: MCProduction, omphjc_home: Path, tmp_path: Path
) -> None:
    active_path = omphjc_home / "active_project.json"
    active_path.write_text(json.dumps({"schema": 1, "name": "ghost"}))
    registry = _results(production)["Registry"]
    assert registry.findings == (
        Finding("active project", 'is "ghost", which is not registered'),
    )
    assert registry.remedy_lines == (
        "Name the active project again with: omphjc project switch NAME",
    )
    MCProduction.registry().register("other", tmp_path / "other")
    MCProduction.registry().make_active("other")
    assert _results(production)["Registry"].findings == ()


@pytest.mark.parametrize("n_jobs", [0, 1])
def test_a_changed_file_of_config_is_a_finding_and_the_paths_are_not_checked(
    production: MCProduction, mg5_path: Path, n_jobs: int
) -> None:
    if n_jobs:
        MadGraphGeneration(
            production.job("HToBB", 1), n_events=1, program_paths={"madgraph": mg5_path}
        ).run()
    card_path = production.config_dir / "madspin" / "TTBar.dat"
    _make_writable(card_path)
    card_path.write_text("edited\n")
    results = _results(MCProduction(production.project_dir))
    files = results["Files of config/"]
    assert files.findings == (Finding("madspin/TTBar.dat", "has been modified"),)
    assert files.remedy_lines == (
        "Restore the file, or start a new project in another directory.",
    )
    assert results["Paths of the catalogue"].skip_reason == NO_CATALOGUE
    assert results["Settings of the processes"].skip_reason == NO_CATALOGUE
    assert results["Input paths of the tasks"].skip_reason == NO_CATALOGUE


@pytest.mark.parametrize(
    ("value", "tag"), [("maybe", "!!bool"), ("soon", "!!timestamp")]
)
def test_a_value_that_yaml_cannot_make_is_a_finding_beside_the_others(
    production: MCProduction, value: str, tag: str
) -> None:
    copy_path = production.configuration_path
    _make_writable(copy_path)
    text = f"{copy_path.read_text()}probe: {tag} {value}\n"
    copy_path.write_text(text)
    line_number = text.count("\n")
    card_path = production.config_dir / "madspin" / "TTBar.dat"
    _make_writable(card_path)
    card_path.write_text("edited\n")
    files = _results(production)["Files of config/"]
    assert files.findings == (
        Finding(
            copy_path.name,
            f"is not a valid YAML file: cannot read '{value}' as {tag}: "
            f"line {line_number} column 8",
        ),
        Finding("madspin/TTBar.dat", "has been modified"),
    )


def test_a_project_that_is_set_up_has_each_file_of_config_read_once(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    read_paths: list[Path] = []
    read = BinaryFile.read

    def counted_read(path: Path) -> BinaryFile:
        read_paths.append(path)
        return read(path)

    monkeypatch.setattr(BinaryFile, "read", counted_read)
    production = MCProduction(production.project_dir)
    _results(production)
    recorded_files = production.record.configuration.files
    assert sorted(read_paths) == sorted(
        production.config_dir / relative_path for relative_path in recorded_files
    )


def test_every_file_of_config_that_differs_is_a_finding_and_is_read_once(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy_path = production.configuration_path
    _make_writable(copy_path)
    copy_path.unlink()
    copy_path.mkdir()
    card_path = production.config_dir / "madspin" / "TTBar.dat"
    _make_writable(card_path)
    card_path.unlink()
    read_paths: list[Path] = []
    read = BinaryFile.read

    def counted_read(path: Path) -> BinaryFile:
        read_paths.append(path)
        return read(path)

    monkeypatch.setattr(BinaryFile, "read", counted_read)
    files = _results(production)["Files of config/"]
    assert files.findings == (
        Finding(copy_path.name, "is a directory"),
        Finding("madspin/TTBar.dat", "does not exist"),
    )
    recorded_paths = [
        production.config_dir / relative_path
        for relative_path in production.record.configuration.files
    ]
    assert sorted(read_paths) == sorted(recorded_paths)


def test_a_catalogue_that_this_version_cannot_read_is_a_finding(
    production: MCProduction,
) -> None:
    copy_path = production.configuration_path
    _make_writable(copy_path)
    copy_path.write_text(
        copy_path.read_text().replace(
            "detector_card: delphes/delphes_card_JetClass.tcl", "detector_card: 5", 1
        )
    )
    record_path = production.project_dir / "project.json"
    _make_writable(record_path)
    record = json.loads(record_path.read_text())
    fingerprint = production.configuration_class.read(copy_path).fingerprint()
    record["configuration"]["fingerprint"] = fingerprint
    record_path.write_text(json.dumps(record))
    results = _results(MCProduction(production.project_dir))
    files = results["Files of config/"]
    assert files.findings == (
        Finding(copy_path.name, "is not a catalogue that this version of omphjc reads"),
    )
    assert files.remedy_lines[:2] == (
        f"Catalogue {copy_path}:",
        "  `common.delphes.detector_card` must be a string, got 5",
    )
    assert results["Paths of the catalogue"].skip_reason == NO_CATALOGUE


def test_a_production_that_has_read_its_catalogue_is_reported_as_it_read_it(
    production: MCProduction,
) -> None:
    production = MCProduction(production.project_dir)
    paths = production.catalogue_paths()
    card_path = production.config_dir / "madspin" / "TTBar.dat"
    _make_writable(card_path)
    card_path.write_text("edited\n")
    results = _results(production)
    assert results["Files of config/"].findings == ()
    assert len(results["Paths of the catalogue"].rows) == len(paths)


def test_a_path_of_the_catalogue_outside_the_project_is_a_finding(
    tmp_path: Path,
) -> None:
    card_path = tmp_path / "cards" / "detector.tcl"
    card_path.parent.mkdir()
    card_path.write_text("set ExecutionPath {}\n")
    catalogue = edited_catalogue(
        tmp_path / "config",
        "detector_card: delphes/delphes_card_JetClass.tcl",
        f"detector_card: {card_path}",
    )
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    paths = _results(production)["Paths of the catalogue"]
    outside = Finding("delphes.detector_card", f'"{card_path}" is outside the project')
    assert paths.findings == (outside,)
    assert paths.rows[1] == (
        "delphes.detector_card",
        str(card_path),
        str(card_path),
        True,
        False,
    )
    assert paths.remedy_lines[0].startswith("To keep a copy of a file in the project")
    card_path.unlink()
    paths = _results(MCProduction(tmp_path / "dev"))["Paths of the catalogue"]
    assert paths.findings == (
        Finding("delphes.detector_card", f'"{card_path}" does not exist'),
        outside,
    )
    assert (
        paths.remedy_lines[0]
        == f"Restore the file of delphes.detector_card: {card_path}"
    )
    card_path.mkdir()
    paths = _results(MCProduction(tmp_path / "dev"))["Paths of the catalogue"]
    assert paths.findings[0] == Finding(
        "delphes.detector_card", f'"{card_path}" is a directory'
    )
    assert (
        paths.remedy_lines[0]
        == f"Restore the file of delphes.detector_card: {card_path}"
    )


@needs_permissions
def test_only_the_paths_to_restore_are_named_when_two_paths_share_a_key(
    tmp_path: Path,
) -> None:
    locked_path = tmp_path / "locked" / "TTBar.dat"
    missing_path = tmp_path / "TTBarLep.dat"
    locked_path.parent.mkdir()
    for card_path in (locked_path, missing_path):
        card_path.write_text("set seed 1\n")
    catalogue = edited_catalogue(
        tmp_path / "config", "madspin/TTBar.dat", str(locked_path)
    )
    catalogue.write_text(
        catalogue.read_text().replace("madspin/TTBarLep.dat", str(missing_path))
    )
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    missing_path.unlink()
    locked_path.parent.chmod(0)
    try:
        paths = _results(production)["Paths of the catalogue"]
    finally:
        locked_path.parent.chmod(0o755)
    assert {finding.subject for finding in paths.findings} == {"madgraph.madspin_card"}
    assert (
        paths.remedy_lines[0]
        == f"Restore the file of madgraph.madspin_card: {missing_path}"
    )
    assert not any(str(locked_path) in line for line in paths.remedy_lines)


@needs_permissions
def test_a_path_of_the_catalogue_that_cannot_be_looked_at_is_a_finding(
    tmp_path: Path,
) -> None:
    card_path = tmp_path / "cards" / "detector.tcl"
    card_path.parent.mkdir()
    card_path.write_text("set ExecutionPath {}\n")
    catalogue = edited_catalogue(
        tmp_path / "config",
        "detector_card: delphes/delphes_card_JetClass.tcl",
        f"detector_card: {card_path}",
    )
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    card_path.parent.chmod(0)
    try:
        paths = _results(production)["Paths of the catalogue"]
    finally:
        card_path.parent.chmod(0o755)
    assert paths.findings[0] == Finding(
        "delphes.detector_card", f'"{card_path}" cannot be read (Permission denied)'
    )
    assert paths.rows[1][3] is False
    assert not any(line.startswith("Restore") for line in paths.remedy_lines)


def test_an_optional_path_of_another_kind_is_a_finding(tmp_path: Path) -> None:
    catalogue = edited_catalogue(
        tmp_path / "config", "models_dir: models", "models_dir: no_models"
    )
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    assert _results(production)["Paths of the catalogue"].findings == ()
    (production.config_dir / "no_models").write_text("not a directory\n")
    paths = _results(MCProduction(tmp_path / "dev"))["Paths of the catalogue"]
    assert paths.findings == (
        Finding("madgraph.models_dir", '"no_models" is not a directory'),
    )


def test_settings_that_a_task_refuses_are_findings_with_one_remedy_for_each_reason(
    tmp_path: Path,
) -> None:
    setting = "      JetMatching:setMad: off\n"
    catalogue = edited_catalogue(
        tmp_path / "config", setting, f"{setting}      JetMatching:coneRadius: 0.8\n"
    )
    blank_tune = "  HToCC:\n    pythia:\n      settings:\n        Tune:pp: ''\n"
    text = catalogue.read_text(encoding="utf-8")
    assert text.count("  HToCC:\n") == 1
    catalogue.write_text(text.replace("  HToCC:\n", blank_tune), encoding="utf-8")
    production = MCProduction.init("study", catalogue, project_dir=tmp_path / "study")
    settings = _results(production)["Settings of the processes"]
    # ZJetsToNuNu is the one process that requests MLM matching.
    refused = [name for name in production.processes if name != "ZJetsToNuNu"]
    assert settings.findings == tuple(
        Finding(name, "has settings that the shower-pythia task refuses")
        for name in refused
    )
    matching, tune, advice = settings.remedy_lines
    others = ", ".join(name for name in refused if name != "HToCC")
    assert matching.startswith(f"{others}: `madgraph.run_card` did not request MLM")
    assert "JetMatching:coneRadius" in matching
    assert tune.startswith("HToCC: `pythia.settings`")
    assert advice.endswith("omphjc project init NAME")


def test_only_the_tasks_of_an_mc_production_judge_the_processes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class NoteTask(Task):
        """A task for the tests that knows no process."""

        stage: ClassVar[Stage] = Stage("note")
        tool: ClassVar[str] = "plain"

    registry = TaskRegistry()
    registry.register(NoteTask)
    registry.register(PythiaShower)
    monkeypatch.setattr("omphjc.project_checks.TASK_REGISTRY", registry)
    setting = "      JetMatching:setMad: off\n"
    catalogue = edited_catalogue(
        tmp_path / "config", setting, f"{setting}      JetMatching:coneRadius: 0.8\n"
    )
    production = MCProduction.init("study", catalogue, project_dir=tmp_path / "study")
    settings = _results(production)["Settings of the processes"]
    assert {finding.problem for finding in settings.findings} == {
        "has settings that the shower-pythia task refuses"
    }


def _with_madspin_card(task: MadGraphGeneration, card_path: Path) -> None:
    """Record in the record of `task` that it was given `card_path` as its MadSpin card."""
    record = json.loads(task.record_path.read_text())
    record["parameters"]["given"]["uses_madspin"] = True
    record["run_options"]["input_paths"] = {"madspin_card": str(card_path)}
    task.record_path.write_text(json.dumps(record))


@pytest.mark.parametrize(
    ("entry", "problem"),
    [("missing", "does not exist"), ("directory", "is a directory")],
)
def test_an_input_path_of_a_task_that_cannot_be_read_as_its_input_is_a_finding(
    production: MCProduction, mg5_path: Path, tmp_path: Path, entry: str, problem: str
) -> None:
    task = MadGraphGeneration(
        production.job("HToBB", 1), n_events=1, program_paths={"madgraph": mg5_path}
    )
    task.run()
    assert _results(production)["Input paths of the tasks"].findings == ()
    card_path = tmp_path / "cards" / "madspin_card.dat"
    if entry == "directory":
        card_path.mkdir(parents=True)
    _with_madspin_card(task, card_path)
    paths = _results(production)["Input paths of the tasks"]
    assert paths.findings == (
        Finding(
            "HToBB/job_1/generate-madgraph",
            f"`input_paths.madspin_card`: {card_path} {problem}",
        ),
    )
    assert paths.remedy_lines == (
        f"Restore {card_path}, or run the tasks given it again with --force and a "
        "valid input path.",
    )


@needs_permissions
def test_an_input_path_of_a_task_that_cannot_be_looked_at_is_given_no_remedy(
    production: MCProduction, mg5_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    task = MadGraphGeneration(
        production.job("HToBB", 1), n_events=1, program_paths={"madgraph": mg5_path}
    )
    task.run()
    # Outside the project, so that the jobs can still be listed.
    card_path = tmp_path_factory.mktemp("cards") / "madspin_card.dat"
    card_path.write_text("set seed 1\n")
    _with_madspin_card(task, card_path)
    card_path.parent.chmod(0)
    try:
        paths = _results(production)["Input paths of the tasks"]
    finally:
        card_path.parent.chmod(0o755)
    assert paths.findings == (
        Finding(
            "HToBB/job_1/generate-madgraph",
            f"`input_paths.madspin_card`: {card_path} cannot be read "
            "(Permission denied)",
        ),
    )
    assert paths.remedy_lines == ()


def test_a_task_that_cannot_be_read_is_a_finding(
    production: MCProduction, mg5_path: Path
) -> None:
    task = MadGraphGeneration(
        production.job("HToBB", 1), n_events=1, program_paths={"madgraph": mg5_path}
    )
    task.run()
    task.record_path.write_text("{}")
    results = _results(production)
    paths = results["Input paths of the tasks"]
    assert paths.findings == (Finding("jobs", "cannot all be read"),)
    assert paths.remedy_lines[0].startswith(f"{task.record_path} ")
    assert results["Software"].note == (
        "The software that the runs of the project used is not listed, since the "
        "tasks cannot be read."
    )


def test_a_job_record_that_cannot_be_read_is_a_finding(
    production: MCProduction,
) -> None:
    record_path = production.job_dir("HToBB", 1) / "job.json"
    record_path.mkdir(parents=True)
    paths = _results(production)["Input paths of the tasks"]
    assert paths.findings == (Finding("jobs", "cannot all be read"),)
    assert paths.remedy_lines[0].startswith(f"{record_path} is a directory")


@pytest.mark.parametrize("value", ["absent_study_tasks", "json:absent_study_task"])
def test_an_entry_point_that_cannot_be_loaded_is_a_finding(
    production: MCProduction,
    mg5_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    task = MadGraphGeneration(
        production.job("HToBB", 1), n_events=1, program_paths={"madgraph": mg5_path}
    )
    task.run()
    study_dir = task.task_dir.with_name("generate-study")
    shutil.copytree(task.task_dir, study_dir)
    record_path = study_dir / task.record_path.name
    record = json.loads(record_path.read_text())
    record["identity"]["tool"] = "study"
    record_path.write_text(json.dumps(record))
    entry_point = EntryPoint(name="study", value=value, group="omphjc.tasks")

    def broken_entry_points(*, group: str) -> list[EntryPoint]:
        return [entry_point]

    monkeypatch.setattr("omphjc.jobs.task_registry.entry_points", broken_entry_points)
    results = _results(production)
    refusal = f'Cannot load "{value}", which the entry point "study"'
    programs = results["Software"]
    assert programs.findings == (Finding("task classes", "cannot all be imported"),)
    assert programs.remedy_lines[0].startswith(refusal)
    paths = results["Input paths of the tasks"]
    assert paths.findings == (Finding("jobs", "cannot all be read"),)
    assert paths.remedy_lines[0].startswith(refusal)
    settings = results["Settings of the processes"]
    assert settings.skip_reason == "the task classes cannot all be imported"


@needs_permissions
def test_a_job_directory_that_cannot_be_searched_is_a_finding(
    production: MCProduction, mg5_path: Path
) -> None:
    job = production.job("HToBB", 1)
    MadGraphGeneration(job, n_events=1, program_paths={"madgraph": mg5_path}).run()
    job.job_dir.chmod(0)
    try:
        results = _results(production)
    finally:
        job.job_dir.chmod(0o755)
    paths = results["Input paths of the tasks"]
    specifications = results["Specifications of the jobs"]
    unreadable = (
        f'The jobs of the project "{production.name}" cannot all be found: '
        f"{job.identity_path} cannot be read (Permission denied)"
    )
    assert paths.findings == (Finding("jobs", "cannot all be read"),)
    assert paths.remedy_lines == (unreadable,)
    assert specifications.findings == (Finding("jobs", "cannot all be read"),)
    assert specifications.remedy_lines == (unreadable,)


def test_a_job_that_has_run_without_a_specification_is_a_finding(
    tmp_path: Path, mg5_path: Path
) -> None:
    project_dir = tmp_path / "dev"
    production = MCProduction.init("dev", catalogue_path(), project_dir=project_dir)
    production.specify_jobs("HToBB", range(1, 11))
    production.specify_jobs("TTBar", [2])
    for process, job_id in [("HToBB", 3), ("HToBB", 9), ("HToBB", 10), ("TTBar", 2)]:
        task = MadGraphGeneration(
            production.job(process, job_id),
            n_events=1,
            program_paths={"madgraph": mg5_path},
        )
        task.run()
    assert _results(production)["Specifications of the jobs"].findings == ()
    shutil.rmtree(project_dir / "specifications")
    results = _results(MCProduction(project_dir))
    specifications = results["Specifications of the jobs"]
    assert specifications.findings == (
        Finding("HToBB", "has jobs that are not specified: 3,9-10"),
        Finding("TTBar", "has jobs that are not specified: 2"),
    )
    assert specifications.remedy_lines == (
        "Specify them with:",
        f"    omphjc job specify HToBB --jobs 3,9-10 --project-dir {project_dir}",
        f"    omphjc job specify TTBar --jobs 2 --project-dir {project_dir}",
    )
    assert results["Input paths of the tasks"].findings == ()
    result = CliRunner().invoke(cli, ["doctor", "--project-dir", str(project_dir)])
    assert result.exit_code == 1, result.output
    assert (
        "[fail] Specifications of the jobs  2 problems\n"
        "       process  problem\n"
        "       -------  ---------------------------------------\n"
        "       HToBB    has jobs that are not specified: 3,9-10\n"
        "       TTBar    has jobs that are not specified: 2\n"
        "\n"
        "       Specify them with:\n"
        f"           omphjc job specify HToBB --jobs 3,9-10 --project-dir {project_dir}\n"
        f"           omphjc job specify TTBar --jobs 2 --project-dir {project_dir}\n"
    ) in result.output
    for line in specifications.remedy_lines[1:]:
        command = shlex.split(line)
        assert command[0] == "omphjc"
        specified = CliRunner().invoke(cli, command[1:])
        assert specified.exit_code == 0, specified.output
    results = _results(MCProduction(project_dir))
    assert results["Specifications of the jobs"].findings == ()
    assert len(MCProduction(project_dir).tasks()) == 4


def test_the_specifications_are_not_checked_when_the_catalogue_cannot_be_read(
    production: MCProduction,
) -> None:
    card_path = production.config_dir / "madspin" / "TTBar.dat"
    _make_writable(card_path)
    card_path.unlink()
    specifications = _results(production)["Specifications of the jobs"]
    assert specifications.skip_reason == NO_CATALOGUE


def test_an_input_path_of_a_task_that_is_not_valid_is_a_finding(
    production: MCProduction, mg5_path: Path
) -> None:
    task = MadGraphGeneration(
        production.job("HToBB", 1), n_events=1, program_paths={"madgraph": mg5_path}
    )
    task.run()
    card_path = Path("madspin\0card.dat")
    _with_madspin_card(task, card_path)
    paths = _results(production)["Input paths of the tasks"]
    problem = _file_problem(card_path)
    assert paths.findings == (
        Finding(
            "HToBB/job_1/generate-madgraph",
            f"`input_paths.madspin_card`: {card_path} {problem}",
        ),
    )
    assert paths.remedy_lines == ()


def test_doctor_reports_each_check_and_exits_with_0_when_nothing_is_found(
    production: MCProduction, programs_dir: Path, tmp_path: Path
) -> None:
    result = CliRunner().invoke(cli, ["doctor", "--project-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[:5] == [
        f'Project "test": {tmp_path}',
        "",
        "[ ok ] Registry",
        "[ ok ] Files of config/",
        "[ ok ] Paths of the catalogue",
    ]
    assert lines[5].split() == [
        "key",
        "as",
        "written",
        "resolves",
        "to",
        "exists",
        "in",
        "project",
    ]
    assert lines[7].split() == [
        "madgraph.models_dir",
        "models",
        "config/models",
        "yes",
        "yes",
    ]
    assert "[ ok ] Software" in lines
    assert lines[-1] == "No problem found."


def test_doctor_lists_the_findings_of_a_check_and_exits_with_1(
    production: MCProduction, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    card_path = production.config_dir / "madspin" / "TTBar.dat"
    _make_writable(card_path)
    card_path.unlink()
    result = CliRunner().invoke(cli, ["doctor", "--project-dir", str(tmp_path)])
    assert result.exit_code == 1, result.output
    output = result.output
    files_line = re.search(r"^\[fail\] Files of config/ +1 problem$", output, re.M)
    paths_line = re.search(
        rf"^\[skip\] Paths of the catalogue +{NO_CATALOGUE}$", output, re.M
    )
    assert files_line and paths_line
    assert files_line[0].index("1 problem") == paths_line[0].index(NO_CATALOGUE)
    assert (
        "       file               problem\n"
        "       -----------------  --------------\n"
        "       madspin/TTBar.dat  does not exist\n"
        "\n"
        "       Restore the file, or start a new project in another directory.\n"
    ) in output
    assert re.search(
        r"^\[fail\] Software +3 problems\n"
        r"       name            source    path         versions\n",
        output,
        re.M,
    )
    assert (
        "\n\n"
        "       name            problem\n"
        "       --------------  --------------\n"
        "       DelphesPythia8  is not on PATH\n"
    ) in output
    assert (
        "\n       Install MadGraph5_aMC@NLO (https://launchpad.net/mg5amcnlo), or put\n"
        "       mg5_aMC on PATH.\n"
        "\n"
        "       The software that the runs of the project used is not listed, since "
        "the\n"
        "       catalogue cannot be read.\n"
    ) in output
    assert output.endswith("\n4 problems found.\n")


def test_doctor_reports_every_check_when_a_task_cannot_be_made_from_its_record(
    production: MCProduction, mg5_path: Path, programs_dir: Path, tmp_path: Path
) -> None:
    task = MadGraphGeneration(
        production.job("HToBB", 1), n_events=1, program_paths={"madgraph": mg5_path}
    )
    task.run()
    record = json.loads(task.record_path.read_text())
    record["run_options"]["timeout_seconds"] = 10**400
    task.record_path.write_text(json.dumps(record))
    result = CliRunner().invoke(cli, ["doctor", "--project-dir", str(tmp_path)])
    assert result.exit_code == 1, result.output
    output = result.output
    assert re.search(r"^\[ ok \] Paths of the catalogue$", output, re.M)
    assert re.search(r"^\[fail\] Input paths of the tasks +1 problem$", output, re.M)
    assert "       jobs  cannot all be read\n" in output
    assert "must be a number within the range of a float" in " ".join(output.split())
    assert output.endswith("\n1 problem found.\n")


@pytest.mark.parametrize(
    ("charset", "recorded", "shown"),
    [
        # A lone surrogate stands for a byte of a file name that is not UTF-8.
        ("utf-8", "mg5\udcff\naMC", "mg5\\udcff\\naMC"),
        ("cp1252", "粒子.card", "\\u7c92\\u5b50.card"),
        ("utf-8", "粒子.card", "粒子.card"),
    ],
)
def test_doctor_writes_a_character_that_its_output_cannot_show_as_its_escape(
    production: MCProduction,
    mg5_path: Path,
    programs_dir: Path,
    tmp_path: Path,
    charset: str,
    recorded: str,
    shown: str,
) -> None:
    task = MadGraphGeneration(
        production.job("HToBB", 1), n_events=1, program_paths={"madgraph": mg5_path}
    )
    task.run()
    _with_madspin_card(task, Path(recorded))
    doctor = ["doctor", "--project-dir", str(tmp_path)]
    result = CliRunner(charset=charset).invoke(cli, doctor)
    assert result.exit_code == 1, result.output
    problem = _file_problem(Path(recorded))
    assert (
        "       HToBB/job_1/generate-madgraph  "
        f"`input_paths.madspin_card`: {shown} {problem}\n" in result.output
    )
    assert f"Restore {shown}, or run" in result.output
    assert result.output.endswith("\n1 problem found.\n")


def test_doctor_writes_a_line_break_in_a_path_of_a_remedy_as_its_escape(
    production: MCProduction, mg5_path: Path, tmp_path: Path
) -> None:
    task = MadGraphGeneration(
        production.job("HToBB", 1), n_events=1, program_paths={"madgraph": mg5_path}
    )
    task.run()
    card_path = tmp_path / "cards" / "madspin\ncard.dat"
    _with_madspin_card(task, card_path)
    result = CliRunner().invoke(cli, ["doctor", "--project-dir", str(tmp_path)])
    shown = str(card_path).replace("\n", "\\n")
    assert f"Restore {shown}, or run" in " ".join(result.output.split())


def test_doctor_colours_the_mark_of_each_check_on_a_terminal(
    production: MCProduction, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    card_path = production.config_dir / "madspin" / "TTBar.dat"
    _make_writable(card_path)
    card_path.unlink()
    doctor = ["doctor", "--project-dir", str(tmp_path)]
    output = CliRunner().invoke(cli, doctor, color=True).output
    assert f"\n{click.style('[ ok ]', fg='green')} Registry\n" in output
    assert f"\n{click.style('[fail]', fg='red')} Files of config/" in output
    monkeypatch.setenv("NO_COLOR", "1")
    output = CliRunner().invoke(cli, doctor, color=True).output
    assert "\n[ ok ] Registry\n" in output


def test_doctor_changes_nothing_in_the_project(
    production: MCProduction, tmp_path: Path
) -> None:
    before = sorted(
        (path, path.stat().st_mtime_ns)
        for path in tmp_path.rglob("*")
        if path.is_file()
    )
    CliRunner().invoke(cli, ["doctor", "--project-dir", str(tmp_path)])
    after = sorted(
        (path, path.stat().st_mtime_ns)
        for path in tmp_path.rglob("*")
        if path.is_file()
    )
    assert after == before
