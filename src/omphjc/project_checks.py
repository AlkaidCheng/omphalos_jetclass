"""ProjectCheck, a check that ``omphjc doctor`` makes of a project."""

from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import ClassVar

from omphjc.exceptions import FileReadError
from omphjc.file_access import validate_path
from omphjc.jobs import TASK_REGISTRY, PathInput, Task
from omphjc.processes import CatalogueError
from omphjc.programs import Program, command_line
from omphjc.projects import (
    CataloguePath,
    ChangedConfigurationError,
    Finding,
    MCProduction,
    ProjectRegistry,
    RecordedJobs,
)
from omphjc.schema import key_path, place_subject

# What keeps the tasks of a project from being read: a task class that cannot
# be imported, a record that is refused, or a file that cannot be read.
_TASK_READING_ERRORS = (ImportError, ValueError, FileReadError)


@dataclass(frozen=True)
class CheckResult:
    """What one check of a project found.

    Parameters
    ----------
    title : str
        What was checked, such as ``"Registry"``.
    subject_name : str
        What each finding is about, such as ``"file"``.
    findings : tuple of Finding, optional
        The problems found. A check that found none passed.
    remedy_lines : tuple of str, optional
        How to put the findings right, as the lines of a text. The report
        writes each on a line of its own, and a line break within one as its
        escape. A line that begins with spaces is a command to copy, which
        the report keeps on one line however long it is.
    header : tuple of str, optional
        The header of the table of what was looked at.
    rows : tuple of tuple, optional
        The rows of that table, each cell a text or a flag. A check that lists
        nothing has none.
    skip_reason : str or None, optional
        Why the check was not made, or ``None`` when it was.
    note : str, optional
        What the check could not look at, and why.
    """

    title: str
    subject_name: str
    findings: tuple[Finding, ...] = ()
    remedy_lines: tuple[str, ...] = ()
    header: tuple[str, ...] = ()
    rows: tuple[tuple[str | bool, ...], ...] = ()
    skip_reason: str | None = None
    note: str = ""


@dataclass(frozen=True)
class ProjectObservation:
    """What ``omphjc doctor`` reads of a project, shared by its checks.

    Each reading is made once, when a check first asks for it, and a check
    that asks again is given the same result, or the same error.

    Reading the catalogue checks every file of ``config`` against its
    fingerprint (:attr:`MCProduction.processes`), so each file is read once. A
    production that has read its catalogue before is not checked again.

    Parameters
    ----------
    production : MCProduction
        The project that is checked.
    """

    production: MCProduction

    @property
    def catalogue_error(self) -> ChangedConfigurationError | CatalogueError | None:
        """Why the catalogue cannot be read, or ``None`` when it can.

        The error is a :class:`ChangedConfigurationError` when a file of
        ``config`` differs from its record, and a :class:`CatalogueError` when
        this version of omphjc cannot read the catalogue.
        """
        reading = self._catalogue_reading
        return reading if isinstance(reading, ValueError) else None

    def catalogue_paths(self) -> list[CataloguePath]:
        """Return the paths that the catalogue names.

        They are those of :meth:`MCProduction.catalogue_paths`.

        Raises
        ------
        ChangedConfigurationError, CatalogueError
            If the catalogue cannot be read (:attr:`catalogue_error`).
        """
        reading = self._catalogue_reading
        if isinstance(reading, ValueError):
            raise reading
        return reading

    def recorded_jobs(self) -> RecordedJobs:
        """Return the jobs that have a ``job.json``, by whether they are specified.

        They are those of :meth:`MCProduction.recorded_jobs`, read once for
        every check, so that each check judges the same jobs.

        Raises
        ------
        ChangedConfigurationError, CatalogueError
            If the catalogue cannot be read (:attr:`catalogue_error`): the jobs
            are then not read.
        ValueError, FileReadError
            If a job or a specification cannot be read
            (:meth:`MCProduction.recorded_jobs`).
        """
        reading = self._recorded_jobs_reading
        if isinstance(reading, Exception):
            raise reading
        return reading

    def tasks(self) -> list[Task]:
        """Return the tasks that have a record, in the specified jobs.

        They are those of :meth:`RecordedJobs.tasks`, for the jobs of
        :meth:`recorded_jobs`.

        Raises
        ------
        ChangedConfigurationError, CatalogueError
            If the catalogue cannot be read (:attr:`catalogue_error`): the jobs
            are then not read.
        ImportError, ValueError, FileReadError
            If a job or a task cannot be read (:meth:`recorded_jobs`,
            :meth:`RecordedJobs.tasks`).
        """
        reading = self._task_reading
        if isinstance(reading, Exception):
            raise reading
        return reading

    @cached_property
    def _catalogue_reading(
        self,
    ) -> list[CataloguePath] | ChangedConfigurationError | CatalogueError:
        """The paths that the catalogue names, or the refusal of the catalogue."""
        try:
            return self.production.catalogue_paths()
        except (ChangedConfigurationError, CatalogueError) as error:
            return error

    @cached_property
    def _recorded_jobs_reading(self) -> RecordedJobs | ValueError | FileReadError:
        """The jobs that have a ``job.json``, or the error of the reading."""
        if self.catalogue_error is not None:
            return self.catalogue_error
        try:
            return self.production.recorded_jobs()
        except (ValueError, FileReadError) as error:
            return error

    @cached_property
    def _task_reading(self) -> list[Task] | ImportError | ValueError | FileReadError:
        """The tasks of the project, or the error that refused them."""
        recorded_jobs = self._recorded_jobs_reading
        if isinstance(recorded_jobs, Exception):
            return recorded_jobs
        try:
            return recorded_jobs.tasks()
        except _TASK_READING_ERRORS as error:
            return error


class ProjectCheck(ABC):
    """A check of a project, which looks and changes nothing.

    A subclass states what it checks in :attr:`title` and what its findings
    are about in :attr:`subject_name`, and makes the check in :meth:`examine`.
    """

    title: ClassVar[str]
    subject_name: ClassVar[str]

    @abstractmethod
    def examine(self, observation: ProjectObservation) -> CheckResult:
        """Return what the check finds in the project of `observation`."""

    def result(
        self,
        findings: Iterable[Finding] = (),
        remedy_lines: Iterable[str] = (),
        *,
        header: tuple[str, ...] = (),
        rows: Iterable[tuple[str | bool, ...]] = (),
        note: str = "",
    ) -> CheckResult:
        """Return a result of this check, with its title and subject name.

        The arguments are the fields of :class:`CheckResult` of the same names.
        """
        return CheckResult(
            self.title,
            self.subject_name,
            tuple(findings),
            tuple(remedy_lines),
            header,
            tuple(rows),
            note=note,
        )

    def skipped_without_catalogue(self) -> CheckResult:
        """Return the result of this check when the catalogue cannot be read.

        A project whose catalogue cannot be read reads neither its catalogue
        nor its jobs, so a check of either is not made. :class:`ConfigFilesCheck`
        reports why.
        """
        return CheckResult(
            self.title,
            self.subject_name,
            skip_reason="the catalogue cannot be read",
        )


class RegistryCheck(ProjectCheck):
    """Check the registry's entry of the project and its record of the active project.

    The entry must give the project's directory under the project's name. The
    record of the active project must be readable and name a registered
    project, which may be another one.
    """

    title: ClassVar[str] = "Registry"
    subject_name: ClassVar[str] = "project"

    def examine(self, observation: ProjectObservation) -> CheckResult:
        production = observation.production
        name, project_dir = production.name, production.project_dir
        registry = production.registry()
        subject = f'"{name}"'
        register_command = command_line(
            ["omphjc", "project", "register", str(project_dir)]
        )
        findings = []
        remedy_lines = []
        try:
            registered_dir = registry.directory(name)
        except FileReadError as error:
            findings.append(Finding(subject, "has an entry that cannot be read"))
            remedy_lines += str(error).splitlines()
        except ValueError:
            findings.append(Finding(subject, "is not registered"))
            remedy_lines.append(f"Register it with: {register_command}")
        else:
            if registered_dir != project_dir:
                findings.append(
                    Finding(subject, f"is registered with {registered_dir}")
                )
                remedy_lines.append(
                    "To register this directory instead, run: "
                    f"{command_line(['omphjc', 'project', 'unregister', name])}, "
                    f"then: {register_command}"
                )
        active_findings, active_remedy_lines = self._active_project_findings(
            registry, name
        )
        return self.result(
            findings + active_findings, remedy_lines + active_remedy_lines
        )

    @staticmethod
    def _active_project_findings(
        registry: ProjectRegistry, name: str
    ) -> tuple[list[Finding], list[str]]:
        """Return the findings about the active project, with the lines of their remedy.

        The project `name` may be active even when its own entry is missing,
        cannot be read or names another directory, which :meth:`examine`
        reports.
        """
        subject = "active project"
        switch = "Name the active project again with: omphjc project switch NAME"
        try:
            active_name = registry.active_name()
        except FileReadError as error:
            return (
                [Finding(subject, "is named in a file that cannot be read")],
                str(error).splitlines(),
            )
        if active_name is None or active_name == name:
            return [], []
        try:
            registry.directory(active_name)
        except FileReadError as error:
            return (
                [Finding(subject, f'is "{active_name}", whose entry cannot be read')],
                str(error).splitlines(),
            )
        except ValueError:
            return (
                [Finding(subject, f'is "{active_name}", which is not registered')],
                [switch],
            )
        return [], []


class ConfigFilesCheck(ProjectCheck):
    """Check the files of ``config`` against their records, and that omphjc reads them.

    Each file is checked against its fingerprint in ``project.json``, and
    the catalogue must be one that this version of omphjc reads.
    """

    title: ClassVar[str] = "Files of config/"
    subject_name: ClassVar[str] = "file"

    def examine(self, observation: ProjectObservation) -> CheckResult:
        error = observation.catalogue_error
        if isinstance(error, ChangedConfigurationError):
            return self.result(
                error.findings, [] if error.remedy is None else [error.remedy]
            )
        if isinstance(error, CatalogueError):
            record = observation.production.record
            return self.result(
                [
                    Finding(
                        record.configuration.file_name,
                        "is not a catalogue that this version of omphjc reads",
                    )
                ],
                [
                    f"Catalogue {error.path}:",
                    *(f"  {line}" for line in error.reason.splitlines()),
                    "Start a new project from a catalogue that this version reads, "
                    "or run this project with the version that made it, omphjc "
                    f"{record.omphjc_version}.",
                ],
            )
        return self.result()


class CataloguePathsCheck(ProjectCheck):
    """Check that each path of the catalogue is in the project and is what it names.

    A path must lead to a file or a directory, as its key names. A path that
    need not exist, such as the models directory, may also lead to nothing.
    Each path with a problem is to be restored, apart from one that cannot be
    looked at, which is given no remedy. The check is not made when the
    catalogue cannot be read.
    """

    title: ClassVar[str] = "Paths of the catalogue"
    subject_name: ClassVar[str] = "key"

    def examine(self, observation: ProjectObservation) -> CheckResult:
        if observation.catalogue_error is not None:
            return self.skipped_without_catalogue()
        paths = observation.catalogue_paths()
        production = observation.production
        remedy_lines = [
            f"Restore the {path.path_field.kind} of {path.key}: "
            f"{self._shown_location(path, production)}"
            for path in paths
            if path.remedy is not None
        ]
        if any(not path.in_project for path in paths):
            remedy_lines.append(
                "To keep a copy of a file in the project, name it in the catalogue "
                "by a path relative to the catalogue, then start a new project from "
                "that catalogue with: omphjc project init NAME"
            )
        return self.result(
            [finding for path in paths for finding in self._findings(path)],
            remedy_lines,
            header=("key", "as written", "resolves to", "exists", "in project"),
            rows=[
                (
                    path.key,
                    path.path_field.raw_path,
                    self._shown_location(path, production),
                    path.exists,
                    path.in_project,
                )
                for path in paths
            ],
        )

    @staticmethod
    def _findings(path: CataloguePath) -> list[Finding]:
        """Return what is wrong with one path of the catalogue."""
        raw_path = f'"{path.path_field.raw_path}"'
        findings = []
        if path.problem is not None:
            findings.append(Finding(path.key, f"{raw_path} {path.problem}"))
        if not path.in_project:
            findings.append(Finding(path.key, f"{raw_path} is outside the project"))
        return findings

    @staticmethod
    def _shown_location(path: CataloguePath, production: MCProduction) -> str:
        """Return where a path leads, relative to the project when it is inside."""
        if path.in_project:
            return path.location.relative_to(production.project_dir).as_posix()
        return str(path.location)


class JobSpecificationsCheck(ProjectCheck):
    """Check that each job that has a directory is specified.

    A job has a directory once a task of it has run. A project that was made
    before jobs were specified holds such jobs, and each is refused until it
    is specified. The check is not made when the catalogue cannot be read,
    since the jobs are then not read.
    """

    title: ClassVar[str] = "Specifications of the jobs"
    subject_name: ClassVar[str] = "process"

    def examine(self, observation: ProjectObservation) -> CheckResult:
        if observation.catalogue_error is not None:
            return self.skipped_without_catalogue()
        try:
            unspecified_job_ids = observation.recorded_jobs().unspecified_job_ids
        except (ValueError, FileReadError) as error:
            return self.result(
                [Finding("jobs", "cannot all be read")], str(error).splitlines()
            )
        production = observation.production
        return self.result(
            [
                Finding(process, f"has jobs that are not specified: {job_ids}")
                for process, job_ids in unspecified_job_ids.items()
            ],
            [
                "Specify them with:",
                *(
                    f"    {production.specify_jobs_command(process, job_ids)}"
                    for process, job_ids in unspecified_job_ids.items()
                ),
            ],
        )


class InputPathsCheck(ProjectCheck):
    """Check the path that each task was given for each of its inputs.

    A path is checked as its input reads it: it must name what the format of
    the input reads, a file or a directory
    (:attr:`omphjc.formats.FileContent.path_kind`). A path is looked for as the
    task reads it, so a relative path is relative to the current directory.
    Each path with a problem is to be restored or replaced, apart from one
    that cannot be looked at, which is given no remedy. A path given to a task
    as its program is checked by :class:`ProgramsCheck`. The check is not made
    when the catalogue cannot be read, since the jobs are then not read.
    """

    title: ClassVar[str] = "Input paths of the tasks"
    subject_name: ClassVar[str] = "task"

    def examine(self, observation: ProjectObservation) -> CheckResult:
        if observation.catalogue_error is not None:
            return self.skipped_without_catalogue()
        try:
            tasks = observation.tasks()
        except _TASK_READING_ERRORS as error:
            return self.result(
                [Finding("jobs", "cannot all be read")], str(error).splitlines()
            )
        project_dir = observation.production.project_dir
        findings = []
        remedy_lines: dict[Path, str] = {}
        for task in tasks:
            for name, declaration in PathInput.declared_in(task.requires).items():
                path = task.input_paths.get(name)
                if path is None:
                    continue
                remedy = (
                    f"Restore {path}, or run the tasks given it again with --force "
                    "and a valid input path."
                )
                try:
                    validate_path(path, declaration.format.path_kind, remedy=remedy)
                except FileReadError as error:
                    findings.append(
                        Finding(
                            task.task_dir.relative_to(project_dir).as_posix(),
                            f"{place_subject(key_path('input_paths', name))}: "
                            f"{path} {error.problem}",
                        )
                    )
                    if error.remedy is not None:
                        remedy_lines.setdefault(path, error.remedy)
        return self.result(findings, remedy_lines.values())


class ProgramsCheck(ProjectCheck):
    """Check that the program of each registered task class can be found.

    The classes are those of every installed package
    (:meth:`omphjc.jobs.TaskRegistry.classes`). A program is looked for on
    PATH and at each path that a task of the project was given for it
    (:meth:`omphjc.programs.Program.find`). The table has a row for PATH and
    one for each other file found, with the versions of the software that the
    program runs (:meth:`omphjc.programs.Program.versions`). The programs are
    in the order of their names.

    A program that is not on PATH is a finding when a task of the project
    runs it from PATH, or when it is found nowhere. A path given to a task
    that cannot be run is a finding too, such as a path that does not exist,
    a directory, or a file that is not executable; one that cannot be looked
    at is given no remedy.
    When the tasks cannot be read, only PATH is checked, and the note of the
    result says so.
    """

    title: ClassVar[str] = "Programs"
    subject_name: ClassVar[str] = "program"

    def examine(self, observation: ProjectObservation) -> CheckResult:
        try:
            programs = self._programs(TASK_REGISTRY.classes())
        except ImportError as error:
            return self.result(
                [Finding("task classes", "cannot all be imported")],
                str(error).splitlines(),
            )
        try:
            program_paths = self._program_paths(observation.tasks())
            note = ""
        except _TASK_READING_ERRORS:
            program_paths = {}
            unread = "catalogue" if observation.catalogue_error is not None else "tasks"
            note = (
                "The paths given to the tasks were not checked, since the "
                f"{unread} cannot be read."
            )
        findings = []
        remedy_lines = []
        rows = []
        for name in sorted(programs, key=str.casefold):
            program = programs[name]
            on_path = program.find()
            rows.append(self._row(program, on_path))
            found_files = set() if on_path is None else {on_path}
            for program_path in program_paths.get(name, ()):
                if program_path is None:
                    continue
                try:
                    program_file = program.find(program_path)
                except FileReadError as error:
                    error = error.with_context(
                        remedy=(
                            f"Run the tasks given {program_path} again with "
                            "--force and the path of the program file."
                        )
                    )
                    findings.append(Finding(name, f"{program_path} {error.problem}"))
                    if error.remedy is not None:
                        remedy_lines.append(error.remedy)
                    continue
                if program_file is not None and program_file not in found_files:
                    found_files.add(program_file)
                    rows.append(self._row(program, program_file))
            runs_on_path = None in program_paths.get(name, ())
            if on_path is None and (runs_on_path or not found_files):
                findings.append(Finding(name, "is not on PATH"))
                remedy_lines.append(
                    f"Install {program.software} ({program.installation}), or put "
                    f"{name} on PATH."
                )
        return self.result(
            findings,
            remedy_lines,
            header=("program", "path", "versions"),
            rows=rows,
            note=note,
        )

    @staticmethod
    def _programs(task_classes: list[type[Task]]) -> dict[str, Program]:
        """Return the program of each class in `task_classes`, by its name."""
        programs: dict[str, Program] = {}
        for task_class in task_classes:
            if task_class.program is not None:
                programs.setdefault(task_class.program.name, task_class.program)
        return programs

    @staticmethod
    def _program_paths(tasks: list[Task]) -> dict[str, list[Path | None]]:
        """Return the program path of each task, by the name of its program.

        A task that runs its program from PATH gives ``None``. Each path is
        given once.
        """
        program_paths: dict[str, list[Path | None]] = {}
        for task in tasks:
            if task.program is None:
                continue
            paths = program_paths.setdefault(task.program.name, [])
            if task.program_path not in paths:
                paths.append(task.program_path)
        return program_paths

    @staticmethod
    def _row(program: Program, program_file: Path | None) -> tuple[str, str, str]:
        """Return the row of `program_file` in the table.

        The versions are ``unknown`` when none can be read. A file of ``None``
        is the row of a program that is not on PATH, with no versions.
        """
        if program_file is None:
            return (program.name, "not on PATH", "")
        versions = program.versions(program_file)
        versions_text = ", ".join(
            f"{software}: {version}" for software, version in versions.items()
        )
        return (program.name, str(program_file), versions_text or "unknown")


PROJECT_CHECKS: tuple[ProjectCheck, ...] = (
    RegistryCheck(),
    ConfigFilesCheck(),
    CataloguePathsCheck(),
    JobSpecificationsCheck(),
    InputPathsCheck(),
    ProgramsCheck(),
)
"""The checks that ``omphjc doctor`` makes, in the order of its report."""


def check_project(production: MCProduction) -> list[CheckResult]:
    """Make every check of :data:`PROJECT_CHECKS` and return what each found.

    The checks share one :class:`ProjectObservation`. Nothing is changed on
    disk.
    """
    observation = ProjectObservation(production)
    return [check.examine(observation) for check in PROJECT_CHECKS]
