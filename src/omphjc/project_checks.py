"""ProjectCheck, a check that ``omphjc doctor`` makes of a project."""

from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import ClassVar

from omphjc.exceptions import FileReadError
from omphjc.file_access import validate_path
from omphjc.jobs import (
    TASK_REGISTRY,
    Job,
    PathInput,
    Task,
    TaskIdentity,
    TaskRecord,
)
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
from omphjc.software import (
    PythonPackage,
    SoftwareDependency,
    SoftwareRecord,
    SoftwareStatus,
)
from omphjc.tasks import MCProductionTask

# What keeps the tasks of a project from being read: a task class that cannot
# be imported, a record that is refused, or a file that cannot be read.
_TASK_READING_ERRORS = (ImportError, ValueError, FileReadError)

# What keeps the records of the tasks from being read.
_RECORD_READING_ERRORS = (ValueError, FileReadError)

# The kinds of software that omphjc defines, by which the doctor reads a record
# of a run when no task class declares its kind any more.
_OMPHJC_SOFTWARE_KINDS: tuple[type[SoftwareDependency], ...] = (Program, PythonPackage)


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

    def task_records(self) -> list[tuple[Job, TaskRecord]]:
        """Return the record of each task of the specified jobs, with its job.

        Each record is read once for every check, so that each check judges
        the same records. The jobs are those of :meth:`recorded_jobs`, and the
        records of a job are in the order of the names of the tasks.

        Raises
        ------
        ChangedConfigurationError, CatalogueError
            If the catalogue cannot be read (:attr:`catalogue_error`): the jobs
            are then not read.
        ValueError, FileReadError
            If a job or a record cannot be read (:meth:`recorded_jobs`,
            :meth:`omphjc.jobs.JobRecords.read_all`).
        """
        reading = self._task_record_reading
        if isinstance(reading, Exception):
            raise reading
        return reading

    def tasks(self) -> list[Task]:
        """Return the tasks that have a record, in the specified jobs.

        Each task is made from its record of :meth:`task_records`
        (:meth:`omphjc.jobs.Job.get_task`).

        Raises
        ------
        ChangedConfigurationError, CatalogueError
            If the catalogue cannot be read (:attr:`catalogue_error`): the jobs
            are then not read.
        ImportError, ValueError, FileReadError
            If a job or a record cannot be read (:meth:`task_records`), or a
            task cannot be made from its record.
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
    def _task_record_reading(
        self,
    ) -> list[tuple[Job, TaskRecord]] | ValueError | FileReadError:
        """The records of the tasks of the project, or the error of the reading."""
        recorded_jobs = self._recorded_jobs_reading
        if isinstance(recorded_jobs, Exception):
            return recorded_jobs
        try:
            return [
                (job, record)
                for job in recorded_jobs.specified_jobs
                for record in job.records().read_all()
            ]
        except _RECORD_READING_ERRORS as error:
            return error

    @cached_property
    def _task_reading(self) -> list[Task] | ImportError | ValueError | FileReadError:
        """The tasks of the project, or the error that refused them."""
        task_records = self._task_record_reading
        if isinstance(task_records, Exception):
            return task_records
        try:
            return [job.get_task(record) for job, record in task_records]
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


class ProcessSettingsCheck(ProjectCheck):
    """Check that the tasks accept the settings that the catalogue gives each process.

    Each registered class that derives from
    :class:`~omphjc.tasks.MCProductionTask` judges the processes with its
    ``validate_process``, as for a task that is given no settings of its own.
    Processes that are refused for the same reason share one remedy. The check
    is not made when the catalogue cannot be read or a task class cannot be
    imported, which :class:`ConfigFilesCheck` and :class:`SoftwareCheck` report.
    """

    title: ClassVar[str] = "Settings of the processes"
    subject_name: ClassVar[str] = "process"

    def examine(self, observation: ProjectObservation) -> CheckResult:
        if observation.catalogue_error is not None:
            return self.skipped_without_catalogue()
        try:
            task_classes = [
                task_class
                for task_class in TASK_REGISTRY.classes()
                if issubclass(task_class, MCProductionTask)
            ]
        except ImportError:
            return CheckResult(
                self.title,
                self.subject_name,
                skip_reason="the task classes cannot all be imported",
            )
        findings = []
        refused_processes: dict[str, list[str]] = {}
        for process, spec in observation.production.processes.items():
            for task_class in task_classes:
                try:
                    task_class.validate_process(spec)
                except ValueError as error:
                    task = TaskIdentity(task_class.stage.name, task_class.tool).name
                    findings.append(
                        Finding(process, f"has settings that the {task} task refuses")
                    )
                    refused_processes.setdefault(str(error), []).append(process)
        remedy_lines = [
            f"{', '.join(dict.fromkeys(processes))}: {reason}"
            for reason, processes in refused_processes.items()
        ]
        if findings:
            remedy_lines.append(
                "Correct the catalogue that the project was made from, then start a "
                "new project from it with: omphjc project init NAME"
            )
        return self.result(findings, remedy_lines)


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
    that cannot be looked at, which is given no remedy. The software of a task
    is checked by :class:`SoftwareCheck`. The check is not made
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


class SoftwareCheck(ProjectCheck):
    """Check that the software of each registered task class can be found.

    The classes are those of every installed package
    (:meth:`omphjc.jobs.TaskRegistry.classes`), and their software is what
    each states in :attr:`Task.software <omphjc.jobs.task.Task.software>`.
    Each software is looked for as a task with no path given finds it
    (:meth:`omphjc.software.SoftwareDependency.find_installed`): a program on
    PATH, since every task that is not given the path of its program starts
    the one on PATH, a task made from its record included. The declarations
    of one software (:attr:`~omphjc.software.SoftwareDependency.identity`)
    are looked for once, as one declaration
    (:meth:`~omphjc.software.SoftwareDependency.combined`).

    Required software that is not found is a finding, and so is required
    software whose search the operating system refused, with the system's
    reason. The table has a row for each software as installed now, marked
    required or optional, and below it a row for each other file, other
    versions or absence that the latest run of a task of the project
    recorded (:meth:`~omphjc.software.SoftwareDependency.record_key`), so
    that the table shows which installations made the results.
    Software that only a run recorded is listed too. The software is in the
    order of its names. When the records cannot be read, only the
    installations are checked, and the note of the result says so.
    """

    title: ClassVar[str] = "Software"
    subject_name: ClassVar[str] = "name"

    def examine(self, observation: ProjectObservation) -> CheckResult:
        try:
            declared = self._declared_software(TASK_REGISTRY.classes())
        except ImportError as error:
            return self.result(
                [Finding("task classes", "cannot all be imported")],
                str(error).splitlines(),
            )
        kinds = {kind.kind: kind for kind in _OMPHJC_SOFTWARE_KINDS}
        kinds.update(
            (dependency.kind, type(dependency))
            for dependencies in declared.values()
            for dependency in dependencies
        )
        try:
            recorded = self._recorded_software(observation.task_records(), kinds)
            note = ""
        except _RECORD_READING_ERRORS:
            recorded = {}
            unread = "catalogue" if observation.catalogue_error is not None else "tasks"
            note = (
                "The software that the runs of the project used is not listed, "
                f"since the {unread} cannot be read."
            )
        groups: dict[tuple[str, str], list[tuple[str, ...]]] = {}
        current: dict[tuple[str, str], SoftwareRecord] = {}
        findings = []
        remedy_lines = []
        for identity, dependencies in sorted(
            declared.items(), key=lambda item: item[1][0].name.casefold()
        ):
            dependency = type(dependencies[0]).combined(dependencies)
            try:
                record = dependency.find_installed()
            except OSError as error:
                record = dependency.record(SoftwareStatus.UNREADABLE)
                if dependency.required:
                    findings.append(
                        Finding(dependency.name, f"cannot be looked up: {error}")
                    )
            else:
                if dependency.required and record.status is SoftwareStatus.MISSING:
                    findings.append(
                        Finding(dependency.name, f"is {dependency.absence}")
                    )
                    remedy_lines.append(dependency.remedy())
            current[identity] = record
            source = "required" if dependency.required else "optional"
            groups[identity] = [
                (dependency.name, source, *self._details(record, kinds))
            ]
        self._add_recorded_rows(groups, current, recorded, kinds)
        return self.result(
            findings,
            remedy_lines,
            header=("name", "source", "path", "versions"),
            rows=[
                row
                for rows in sorted(
                    groups.values(), key=lambda rows: rows[0][0].casefold()
                )
                for row in rows
            ],
            note=note,
        )

    @staticmethod
    def _declared_software(
        task_classes: list[type[Task]],
    ) -> dict[tuple[str, str], list[SoftwareDependency]]:
        """Return the software of the classes in `task_classes`, by identity.

        Each declaration is given once, in the order of the classes.
        """
        declared: dict[tuple[str, str], list[SoftwareDependency]] = {}
        for task_class in task_classes:
            for dependency in task_class.software.values():
                dependencies = declared.setdefault(dependency.identity, [])
                if dependency not in dependencies:
                    dependencies.append(dependency)
        return declared

    @classmethod
    def _add_recorded_rows(
        cls,
        groups: dict[tuple[str, str], list[tuple[str, ...]]],
        current: Mapping[tuple[str, str], SoftwareRecord],
        recorded: Mapping[tuple[str, str], list[SoftwareRecord]],
        kinds: Mapping[str, type[SoftwareDependency]],
    ) -> None:
        """Add to `groups` a row for each record of `recorded` that says something new.

        A record is new when it says another thing than the software as
        installed now, in `current`, and than the records before it
        (:meth:`~omphjc.software.SoftwareDependency.record_key`).
        """
        for identity, records in recorded.items():
            kind = kinds.get(identity[0], SoftwareDependency)
            seen = (
                {kind.record_key(current[identity])} if identity in current else set()
            )
            rows = groups.setdefault(identity, [])
            for record in records:
                if kind.record_key(record) not in seen:
                    seen.add(kind.record_key(record))
                    rows.append((record.name, "recorded", *cls._details(record, kinds)))

    @staticmethod
    def _recorded_software(
        task_records: list[tuple[Job, TaskRecord]],
        kinds: Mapping[str, type[SoftwareDependency]],
    ) -> dict[tuple[str, str], list[SoftwareRecord]]:
        """Return what the latest runs of `task_records` recorded, by identity.

        The identity of a record is its kind and its name as the class of its
        kind in `kinds` compares names, as they are for a kind that no class
        declares.
        """
        recorded: dict[tuple[str, str], list[SoftwareRecord]] = {}
        for _, task_record in task_records:
            for record in task_record.latest_run.software.values():
                name = kinds.get(record.kind, SoftwareDependency).name_key(record.name)
                recorded.setdefault((record.kind, name), []).append(record)
        return recorded

    @staticmethod
    def _details(
        record: SoftwareRecord, kinds: Mapping[str, type[SoftwareDependency]]
    ) -> tuple[str, str]:
        """Return the path and the versions of `record` as the table shows them.

        The path is empty for software found without one, such as a Python
        package, how its kind reports an absence for software that is
        missing, and ``cannot be looked up`` for a refused search. The
        versions are ``unknown`` when none was read, and ``not tracked`` when
        the task does not read them.
        """
        if record.status is SoftwareStatus.UNREADABLE:
            return ("cannot be looked up", "")
        if record.status is SoftwareStatus.MISSING:
            kind = kinds.get(record.kind)
            return ("missing" if kind is None else kind.absence, "")
        if record.versions is None:
            versions = "not tracked"
        else:
            versions = _versions_text(record.versions) or "unknown"
        return (record.path or "", versions)


def _versions_text(versions: Mapping[str, str]) -> str:
    """Return `versions` as one line, such as ``"Delphes: 3.5.1, Pythia 8: 8.312"``."""
    return ", ".join(
        f"{software}: {version}" for software, version in sorted(versions.items())
    )


PROJECT_CHECKS: tuple[ProjectCheck, ...] = (
    RegistryCheck(),
    ConfigFilesCheck(),
    CataloguePathsCheck(),
    ProcessSettingsCheck(),
    JobSpecificationsCheck(),
    InputPathsCheck(),
    SoftwareCheck(),
)
"""The checks that ``omphjc doctor`` makes, in the order of its report."""


def check_project(production: MCProduction) -> list[CheckResult]:
    """Make every check of :data:`PROJECT_CHECKS` and return what each found.

    The checks share one :class:`ProjectObservation`. Nothing is changed on
    disk.
    """
    observation = ProjectObservation(production)
    return [check.examine(observation) for check in PROJECT_CHECKS]
