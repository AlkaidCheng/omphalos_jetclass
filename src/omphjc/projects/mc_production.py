"""MCProduction, the project of a Monte Carlo production that omphjc runs."""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from enum import Enum
from functools import cached_property
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar, NamedTuple

from omphjc.config_paths import user_home_dir
from omphjc.exceptions import FileReadError, InvalidFileError
from omphjc.file_access import validate_path
from omphjc.filetree import IMPORT_CACHE_PATTERNS, matching_paths
from omphjc.formats.yaml_file import YAMLFile
from omphjc.integer_ranges import IntegerRanges
from omphjc.processes import (
    CatalogueError,
    CatalogueFile,
    ProcessSpec,
    find_process,
    read_catalogue,
)
from omphjc.programs import command_line
from omphjc.projects.job_specification import JobSpecification
from omphjc.projects.project import CONFIG_DIR_NAME, Project, ProjectRecord
from omphjc.projects.registry import ProjectRegistry
from omphjc.safe_paths import inside
from omphjc.schema import PathField

if TYPE_CHECKING:
    # The jobs layer imports this module, so a method that makes a job imports
    # that layer when it is called.
    from omphjc.jobs.identity import JobIdentity
    from omphjc.jobs.job import Job
    from omphjc.jobs.task import Task

JOB_DIR_PREFIX = "job_"
SPECIFICATIONS_DIR_NAME = "specifications"


class CopyState(Enum):
    """How a project holds a path that its catalogue names.

    A path that leads to nothing of its kind is missing, even when the
    catalogue writes it as an absolute path.
    """

    RELATIVE = "relative"
    """A relative path that leads to its file or directory, which the project copies."""
    ABSOLUTE = "absolute"
    """An absolute path that leads to its file or directory, read where it is."""
    MISSING = "missing"
    """A path that leads to no file or directory of its kind, so nothing is copied."""


class CataloguePath(NamedTuple):
    """A path that the catalogue of a project names, and where it leads.

    Parameters
    ----------
    key : str
        The key of the path in the catalogue, such as ``"delphes.detector_card"``.
    path_field : PathField
        The path as the catalogue writes it, with its kind.
    location : Path
        The absolute path that the catalogue names, with ``..`` removed.
        Symbolic links are kept, so the path of a file that the project links
        to (``project init --symlink``) is in the project.
    exists : bool
        Whether `location` names an entry of the path's kind.
    in_project : bool
        Whether `location` is inside the project directory.
    problem : str or None, optional
        What is wrong with the path, said of it, such as ``"is a directory"``
        or ``"cannot be read (Permission denied)"``. There is none when the
        path exists, or when it need not exist and nothing is there.
    remedy : str or None, optional
        How to put the problem right. A path that the system does not let
        omphjc look at has none.
    """

    key: str
    path_field: PathField
    location: Path
    exists: bool
    in_project: bool
    problem: str | None = None
    remedy: str | None = None

    @property
    def copy_state(self) -> CopyState:
        """How the project holds the path."""
        if not self.exists:
            return CopyState.MISSING
        if self.path_field.is_absolute:
            return CopyState.ABSOLUTE
        return CopyState.RELATIVE

    @property
    def is_copied(self) -> bool:
        """Whether the project holds a copy of the path in its ``config`` directory."""
        return self.copy_state is CopyState.RELATIVE

    @property
    def uncopied_reason(self) -> str | None:
        """Why the project holds no copy of the path, or ``None`` if it holds one."""
        match self.copy_state:
            case CopyState.MISSING:
                return f"no such {self.path_field.kind}"
            case CopyState.ABSOLUTE:
                return "absolute path, read where it is"
        return None


@dataclass(frozen=True)
class RecordedJobs:
    """The jobs of a project that have a ``job.json``, by whether they are specified.

    A job has a ``job.json`` once a task of it has run. A project that an
    earlier version of omphjc made has such jobs that are not specified, and
    so does a project into which a job directory was copied; each runs no
    task until it is specified (:meth:`MCProduction.specify_jobs`).

    Attributes
    ----------
    specified_jobs : tuple of Job
        The jobs that are specified, in the order of their processes and job
        numbers.
    unspecified_job_ids : dict of str to IntegerRanges
        The numbers of the jobs that are not specified, by process, for each
        process that has one.
    """

    specified_jobs: "tuple[Job, ...]"
    unspecified_job_ids: dict[str, IntegerRanges]

    def tasks(self) -> "list[Task]":
        """Return the tasks that have a record, in the specified jobs.

        The tasks of a job are in the order of their names
        (:meth:`omphjc.jobs.Job.tasks`).

        Raises
        ------
        FileReadError, ValueError, ImportError
            As :meth:`omphjc.jobs.Job.tasks` raises them.
        """
        return [task for job in self.specified_jobs for task in job.tasks()]


class MCProduction(Project[CatalogueFile]):
    """The project of a Monte Carlo production, which runs a process catalogue.

    Its jobs generate, shower and simulate the processes of the catalogue
    (:mod:`omphjc.jobs`). :meth:`specify_jobs` says which jobs the project is
    to run, :meth:`job` makes one of them, :meth:`jobs` returns all of them
    and :meth:`tasks` the tasks of those jobs that have a record. The project
    keeps the record of each specified range of jobs in ``specifications``
    (:class:`JobSpecification`). It keeps the catalogue as
    ``config/catalogue.yaml``, with the files and directories that the
    catalogue names beside it, so a relative path of the catalogue leads to
    the project's own files. A named directory is copied without hidden files
    and import caches.
    """

    kind: ClassVar[str] = "mc-production"
    configuration_class: ClassVar[type[YAMLFile]] = CatalogueFile
    configuration_file_name: ClassVar[str] = "catalogue.yaml"
    excluded_patterns: ClassVar[tuple[str, ...]] = (
        *Project.excluded_patterns,
        *IMPORT_CACHE_PATTERNS,
    )

    @classmethod
    def registry(cls) -> ProjectRegistry:
        """Return the registry in the user's omphjc directory."""
        return ProjectRegistry(user_home_dir())

    @classmethod
    def _validate_source(cls, source_path: Path) -> None:
        """Refuse a file that the production cannot run, before it is copied.

        Raises
        ------
        CatalogueError
            If the file is not a catalogue (:func:`omphjc.processes.read_catalogue`).
        ValueError
            If a process has the name of an entry of the project directory,
            where the jobs of the process would go.
        """
        entry_names = {
            CONFIG_DIR_NAME,
            SPECIFICATIONS_DIR_NAME,
            ProjectRecord.file_name,
        }
        for name in read_catalogue(source_path):
            if name.casefold() in entry_names:
                raise ValueError(
                    f'The process name "{name}" is taken by an entry of the project '
                    f"directory. Rename the process in {source_path}."
                )

    @classmethod
    def _named_paths(cls, source_path: Path) -> list[str]:
        """Return the paths of the catalogue that the project copies, as written.

        They are the relative paths at which something is. An absolute path is
        read where it is, and the models directory need not exist.

        Raises
        ------
        MissingFileError, UnreadableFileError
            If a process names a path that is not a file or directory of its
            kind, apart from one that need not exist and does not
            (:meth:`omphjc.processes.ProcessSpec.resolved_path`). The first
            such path is refused.
        """
        named_paths: dict[str, None] = {}
        for spec, key, path_field in cls._catalogue_fields(read_catalogue(source_path)):
            found = spec.resolved_path(key, required=spec.is_required_path(key))
            if found is not None and not path_field.is_absolute:
                named_paths[path_field.raw_path] = None
        return list(named_paths)

    def catalogue_paths(self) -> list[CataloguePath]:
        """Return each path that the catalogue names, and where it leads.

        A path that several processes name under the same key is given once,
        in the order in which the catalogue first names it. Each path is
        looked at once (:meth:`omphjc.processes.ProcessSpec.resolved_path`),
        and one that is not a file or directory of its kind has its problem
        and its remedy.

        Raises
        ------
        ChangedConfigurationError, CatalogueError
            If the catalogue cannot be read (:attr:`processes`).
        """
        paths = []
        for spec, key, path_field in self._catalogue_fields(self.processes):
            exists, problem, remedy = False, None, None
            try:
                found = spec.resolved_path(key, required=spec.is_required_path(key))
                exists = found is not None
            except FileReadError as error:
                problem, remedy = error.problem, error.remedy
            location = path_field.location(spec.base_dir)
            paths.append(
                CataloguePath(
                    key=key,
                    path_field=path_field,
                    location=location,
                    exists=exists,
                    in_project=location.is_relative_to(self.project_dir),
                    problem=problem,
                    remedy=remedy,
                )
            )
        return paths

    @staticmethod
    def _catalogue_fields(
        processes: Mapping[str, ProcessSpec],
    ) -> Iterator[tuple[ProcessSpec, str, PathField]]:
        """Yield each path that `processes` name, with its process and its key.

        A path that several processes name under the same key is given once,
        in the order in which the catalogue first names it.
        """
        seen: set[tuple[str, str]] = set()
        for spec in processes.values():
            for key, path_field in spec.path_fields().items():
                if (key, path_field.raw_path) not in seen:
                    seen.add((key, path_field.raw_path))
                    yield spec, key, path_field

    @cached_property
    def processes(self) -> Mapping[str, ProcessSpec]:
        """The processes of the project's catalogue, by name, read-only.

        A project object reads and checks its catalogue once, the first time
        this is used, so it does not see an edit of ``config`` made after
        that; a project opened again refuses such an edit. A relative path of
        the catalogue leads into the ``config`` directory of the project.

        Raises
        ------
        ChangedConfigurationError
            If the catalogue or another file of ``config`` has changed since
            the production was made.
        CatalogueError
            If this version of omphjc cannot read the catalogue, for the
            reasons that :func:`omphjc.processes.read_catalogue` lists.
        """
        catalogue = self.configuration()
        try:
            return MappingProxyType(catalogue.processes(self.config_dir))
        except ValueError as error:
            raise CatalogueError(self.configuration_path, str(error)) from error

    def specify_jobs(
        self, process: str, job_ids: "IntegerRanges | Iterable[int]"
    ) -> IntegerRanges:
        """Specify jobs of the process `process`, so that their tasks can run.

        A job number that is specified already is passed over, so the call
        can be repeated. For each range of new job numbers one record is
        written to ``specifications/<process>/<first>-<last>.json``
        (:class:`JobSpecification`), complete as soon as it is there. Nothing
        is written into the directory of a job.

        Parameters
        ----------
        process : str
            The name of a process of the catalogue.
        job_ids : IntegerRanges or iterable of int
            The job numbers, such as ``range(1, 501)`` or
            ``IntegerRanges("1-500,640")``.

        Returns
        -------
        IntegerRanges
            The job numbers that the call specified, which are none when all
            of `job_ids` were specified before.

        Raises
        ------
        KeyError
            If the catalogue has no process `process`. The message lists the
            processes that it has.
        ChangedConfigurationError, CatalogueError
            If the catalogue cannot be read (:attr:`processes`).
        ValueError
            If a job number cannot be that of a job: it is not positive, or
            its seed is larger than :data:`omphjc.jobs.job.MAX_JOB_SEED`. If
            a record cannot be written, as in a project that the user may
            only read.
        FileReadError
            If a specification of the process cannot be read
            (:meth:`specified_job_ids`).
        """
        from omphjc.jobs.job import job_seed

        spec = find_process(self.processes, process)
        requested = IntegerRanges(job_ids)
        if requested:
            # The seed grows with the job number, so the two ends tell whether
            # every number can be that of a job.
            job_seed(spec, requested.ranges[0][0])
            job_seed(spec, requested.ranges[-1][-1])
        new_job_ids = requested - self.specified_job_ids(spec.name)
        for job_range in new_job_ids.ranges:
            specification = JobSpecification(
                process=spec.name,
                first_job_id=job_range[0],
                last_job_id=job_range[-1],
            )
            specification_path = self._specification_path(specification)
            try:
                specification_path.parent.mkdir(parents=True, exist_ok=True)
                specification.write(specification_path)
            except OSError as error:
                raise ValueError(
                    f"{specification_path} cannot be written "
                    f"({error.strerror or error})"
                ) from error
        self._kept_job_ids[spec.name] |= new_job_ids
        return new_job_ids

    def specified_job_ids(self, process: str) -> IntegerRanges:
        """Return the job numbers that are specified for the process `process`.

        They are those of every record in ``specifications/<process>``, read
        each time this is called. A process without a record has none.

        Raises
        ------
        KeyError
            If the catalogue has no process `process`.
        ChangedConfigurationError, CatalogueError
            If the catalogue cannot be read (:attr:`processes`).
        FileReadError
            If a record cannot be read, is not where the project keeps the
            record of its range, or holds a job number whose seed is larger
            than :data:`omphjc.jobs.job.MAX_JOB_SEED`. If ``specifications``
            or the directory of the process in it is not a directory, a
            symbolic link included, or cannot be listed.
        """
        from omphjc.jobs.job import MAX_JOB_SEED, job_seed

        spec = find_process(self.processes, process)
        name = spec.name
        specifications_root = inside(self.project_dir, SPECIFICATIONS_DIR_NAME)
        specifications_dir = inside(specifications_root, name)
        try:
            # A link would read, and let specify_jobs write, the specifications
            # of another directory, such as those of another project.
            for directory in (specifications_root, specifications_dir):
                validate_path(
                    directory,
                    "directory",
                    required=False,
                    follow_symlinks=False,
                    remedy="The project keeps the specifications of its jobs in "
                    "a directory of its own there: move what is there away.",
                )
            paths = matching_paths(specifications_dir, "*.json")
        except FileReadError as error:
            subject = f'The jobs specified for the process "{name}" cannot all be found'
            raise error.with_context(subject=subject) from None
        ranges = []
        for path in paths:
            specification = JobSpecification.read(path)
            kept_path = self._specification_path(specification)
            if kept_path != path:
                raise InvalidFileError(
                    path,
                    f"specifies jobs {specification.first_job_id} to "
                    f"{specification.last_job_id} of the process "
                    f'"{specification.process}", whose record the project keeps '
                    f"as {kept_path.relative_to(self.project_dir).as_posix()}",
                    remedy="Move the file there, or remove it.",
                )
            try:
                job_seed(spec, specification.last_job_id)
            except ValueError:
                raise InvalidFileError(
                    path,
                    f"specifies job {specification.last_job_id} of the process "
                    f'"{name}", whose seed would be larger than {MAX_JOB_SEED}, '
                    "the largest seed of a job",
                    remedy="Remove the file, and specify the jobs again.",
                ) from None
            ranges.append(specification.job_ids)
        job_ids = IntegerRanges(ranges)
        self._kept_job_ids[name] = job_ids
        return job_ids

    def require_specified_job(self, process: str, job_id: int) -> None:
        """Refuse job `job_id` of the process `process` unless it is specified.

        The project keeps the job numbers that it has read for a process. A
        number that they do not hold is looked for in the project directory
        again, since another command may have specified it meanwhile.

        Raises
        ------
        ValueError
            If no specification of the process holds `job_id`. The message
            gives the command that specifies the job.
        KeyError, ChangedConfigurationError, CatalogueError, FileReadError
            As :meth:`specified_job_ids` raises them.
        """
        if job_id in self._kept_job_ids.get(process, ()):
            return
        if job_id in self.specified_job_ids(process):
            return
        raise ValueError(
            f'Job {job_id} of the process "{process}" is not specified in the '
            f'project "{self.name}".\nSpecify it first:\n'
            f"    {self.specify_jobs_command(process, job_id)}"
        )

    def specify_jobs_command(self, process: str, job_ids: "IntegerRanges | int") -> str:
        """Return the command that specifies `job_ids` of `process` in this project.

        The command names the project by its directory, so it specifies the
        jobs here from any directory, whichever project is active or named by
        ``OMPHJC_PROJECT``. It is written for the shell of the user's system
        (:func:`omphjc.programs.command_line`).
        """
        arguments = ["omphjc", "job", "specify", process, "--jobs", str(job_ids)]
        return command_line([*arguments, "--project-dir", str(self.project_dir)])

    def recorded_jobs(self) -> RecordedJobs:
        """Return the jobs that have a ``job.json``, by whether they are specified.

        Each ``job.json`` and each specification of a process that has such a
        job is read once, so the time follows the jobs that have run, not the
        jobs that are specified.

        Raises
        ------
        ChangedConfigurationError, CatalogueError
            If the catalogue cannot be read (:attr:`processes`).
        FileReadError
            If a ``job.json`` cannot be read, names a process that the
            catalogue does not define, a job number or a seed that no job can
            have, or is in a directory that is not named after its process and
            job number. If a directory that may hold jobs cannot be listed or
            searched, or a ``job.json`` is a symbolic link to nothing. If a
            specification cannot be read (:meth:`specified_job_ids`).
        ValueError
            If :class:`omphjc.jobs.Job` refuses a specified job.
        """
        from omphjc.jobs.identity import JobIdentity
        from omphjc.jobs.job import Job

        try:
            identity_paths = JobIdentity.find_paths(
                self.project_dir, f"*/{JOB_DIR_PREFIX}*"
            )
        except FileReadError as error:
            subject = f'The jobs of the project "{self.name}" cannot all be found'
            raise error.with_context(subject=subject) from None
        identities = []
        for path in identity_paths:
            identity = JobIdentity.read(path)
            self._validate_identity(identity, path)
            identities.append(identity)
        identities.sort(key=lambda identity: (identity.process, identity.job_id))
        specified_job_ids: dict[str, IntegerRanges] = {}
        specified_jobs = []
        unspecified_job_ids: dict[str, list[int]] = {}
        for identity in identities:
            name = identity.process
            if name not in specified_job_ids:
                specified_job_ids[name] = self.specified_job_ids(name)
            if identity.job_id in specified_job_ids[name]:
                job = Job(self, name, identity.job_id, _recorded=identity)
                specified_jobs.append(job)
            else:
                unspecified_job_ids.setdefault(name, []).append(identity.job_id)
        return RecordedJobs(
            tuple(specified_jobs),
            {
                name: IntegerRanges(job_ids)
                for name, job_ids in unspecified_job_ids.items()
            },
        )

    def job(self, process: str, job_id: int) -> "Job":
        """Return job `job_id` of the process `process`, which must be specified.

        Nothing is written until a task of the job runs.

        Raises
        ------
        KeyError
            If the catalogue has no process `process`. The message lists the
            processes that it has.
        ChangedConfigurationError
            If the catalogue or another file of ``config`` has changed since
            the production was made.
        FileReadError
            If the ``job.json`` of the job cannot be read, or is refused
            (:meth:`job_identity`).
        ValueError
            If :class:`omphjc.jobs.Job` refuses the job, such as one whose
            `job_id` is not positive or not specified
            (:meth:`require_specified_job`).
        """
        from omphjc.jobs.job import Job

        return Job(self, process, job_id)

    def job_identity(self, process: str, job_id: int) -> "JobIdentity | None":
        """Return the content of the ``job.json`` of job `job_id` of `process`.

        It is ``None`` when the job has no such file, as before its first task
        runs.

        Raises
        ------
        FileReadError
            If the file cannot be read, identifies another job, or holds a
            seed that no job can have.
        """
        from omphjc.jobs.identity import JobIdentity

        identity_path = self.job_dir(process, job_id) / JobIdentity.file_name
        identity = JobIdentity.read(identity_path, required=False)
        if identity is not None:
            self._validate_identity(identity, identity_path)
        return identity

    def job_dir(self, process: str, job_id: int) -> Path:
        """Return the directory of job `job_id` of the process `process`.

        It is ``<project_dir>/<process>/job_<n>``. The first task of the job
        that runs creates it.
        """
        return inside(self.project_dir, process, f"{JOB_DIR_PREFIX}{job_id}")

    def jobs(self, process: str | None = None) -> "list[Job]":
        """Return the specified jobs, by process and job number.

        There is one job for each specified job number
        (:meth:`specified_job_ids`), whether or not a task of it has run.

        Parameters
        ----------
        process : str or None, optional
            The name of a process. When it is given, only the jobs of that
            process are returned.

        Raises
        ------
        KeyError
            If `process` is given and the catalogue has no such process.
        ChangedConfigurationError
            If the catalogue or another file of ``config`` has changed since
            the production was made.
        CatalogueError
            If this version of omphjc cannot read the catalogue
            (:attr:`processes`).
        FileReadError
            If a specification cannot be read (:meth:`specified_job_ids`),
            or the ``job.json`` of a job cannot be read or is refused
            (:meth:`job_identity`).
        ValueError
            If :class:`omphjc.jobs.Job` refuses a job, such as one whose seed
            would be too large (:func:`omphjc.jobs.job.job_seed`).
        """
        from omphjc.jobs.job import Job

        if process is None:
            names = sorted(self.processes)
        else:
            names = [find_process(self.processes, process).name]
        return [
            Job(self, name, job_id)
            for name in names
            for job_id in self.specified_job_ids(name)
        ]

    def tasks(self) -> "list[Task]":
        """Return the tasks that have a record, in every specified job of the project.

        Only the jobs that have a ``job.json`` are looked at
        (:meth:`recorded_jobs`), and a job that is not specified is passed
        over. The jobs are in the order of their processes and job numbers
        and the tasks of a job in the order of their names
        (:meth:`omphjc.jobs.Job.tasks`). Each task is an object of the class
        registered for it (:data:`omphjc.jobs.TASK_REGISTRY`).

        Raises
        ------
        ChangedConfigurationError, CatalogueError
            If the catalogue cannot be read (:attr:`processes`).
        FileReadError, ValueError
            If the jobs cannot be read (:meth:`recorded_jobs`), or a task of a
            job cannot be made from its record (:meth:`omphjc.jobs.Job.tasks`).
        ImportError
            If an entry point of the group ``omphjc.tasks`` cannot be loaded
            (:meth:`omphjc.jobs.Job.get_task`).
        """
        return self.recorded_jobs().tasks()

    def task(self, process: str, job_id: int, name: str) -> "Task":
        """Return the task `name` of job `job_id` of the process `process`.

        The name of a task is its stage and its tool, with its tag when it
        has one, as in ``shower-pythia``. The task is made from its record,
        so it must have run.

        Raises
        ------
        KeyError
            If the catalogue has no process `process`.
        ValueError
            If the job is refused (:meth:`job`). If the job has no record of
            a task of that name, or refuses the record
            (:meth:`omphjc.jobs.Job.get_task`).
        """
        return self.job(process, job_id).get_task(name)

    def _specification_path(self, specification: JobSpecification) -> Path:
        """Return the path of the record of `specification`.

        It is ``<project_dir>/specifications/<process>/<first>-<last>.json``.
        """
        return inside(
            self.project_dir,
            SPECIFICATIONS_DIR_NAME,
            specification.process,
            f"{specification.first_job_id}-{specification.last_job_id}.json",
        )

    @cached_property
    def _kept_job_ids(self) -> dict[str, IntegerRanges]:
        """The job numbers that this object has read for each process, by its name."""
        return {}

    def _validate_identity(self, identity: "JobIdentity", identity_path: Path) -> None:
        """Refuse an `identity` that the ``job.json`` at `identity_path` cannot have.

        Raises
        ------
        InvalidFileError
            If it names a process that the catalogue does not define, holds a
            job number or a seed that no job can have, or identifies a job
            with another directory.
        """
        from omphjc.jobs.job import MAX_JOB_SEED

        if identity.process not in self.processes:
            raise InvalidFileError(
                identity_path,
                f'names the process "{identity.process}", which the catalogue of '
                f"its project, {self.configuration_path}, does not define",
                remedy="Move the job to the project that it was made in.",
            )
        if identity.job_id < 1 or not 1 <= identity.seed <= MAX_JOB_SEED:
            raise InvalidFileError(
                identity_path,
                f'identifies job {identity.job_id} of the process "{identity.process}" '
                f"with the seed {identity.seed}, which no job can be: a job number is "
                f"positive and a seed is from 1 to {MAX_JOB_SEED}",
                remedy="Move the directory of the job out of the project, or remove it.",
            )
        job_dir = self.job_dir(identity.process, identity.job_id)
        if job_dir != identity_path.parent:
            expected_dir = job_dir.relative_to(self.project_dir)
            raise InvalidFileError(
                identity_path,
                f'identifies job {identity.job_id} of the process "{identity.process}", '
                f"whose directory is named {expected_dir}",
                remedy=f"Name the directory {expected_dir} again, or remove it.",
            )
