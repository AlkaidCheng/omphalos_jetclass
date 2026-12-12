"""MCProduction, the project of a Monte Carlo production that omphjc runs."""

from collections.abc import Mapping
from enum import Enum
from functools import cached_property
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar, NamedTuple

from omphjc.config_paths import user_home_dir
from omphjc.exceptions import FileReadError, InvalidFileError
from omphjc.formats.yaml_file import YAMLFile
from omphjc.processes import (
    CatalogueError,
    CatalogueFile,
    ProcessSpec,
    find_process,
    read_catalogue,
)
from omphjc.projects.project import CONFIG_DIR_NAME, Project, ProjectRecord
from omphjc.projects.registry import ProjectRegistry
from omphjc.safe_paths import inside
from omphjc.schema import PathField
from omphjc.tools.madgraph.ufo_model import UFOModel

if TYPE_CHECKING:
    # The jobs layer imports this module, so a method that makes a job imports
    # that layer when it is called.
    from omphjc.jobs.job import Job
    from omphjc.jobs.task import Task

JOB_DIR_PREFIX = "job_"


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
        The key of the path in the catalogue, such as ``"delphes_card"``.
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


class MCProduction(Project[CatalogueFile]):
    """The project of a Monte Carlo production, which runs a process catalogue.

    Its jobs generate, shower and simulate the processes of the catalogue
    (:mod:`omphjc.jobs`). :meth:`job` makes one job, :meth:`jobs` returns
    the jobs that have a directory and :meth:`tasks` the tasks of those jobs
    that have a record. The project keeps the catalogue as
    ``config/catalogue.yaml``, with the files and directories that the
    catalogue names beside it, so a relative path of the catalogue leads to
    the project's own files. A named directory is copied without the files
    that are not part of a model (:attr:`UFOModel.excluded_patterns`), such
    as hidden files and the caches that MadGraph writes into a model folder.
    """

    kind: ClassVar[str] = "mc-production"
    configuration_class: ClassVar[type[YAMLFile]] = CatalogueFile
    configuration_file_name: ClassVar[str] = "catalogue.yaml"
    excluded_patterns: ClassVar[tuple[str, ...]] = UFOModel.excluded_patterns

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
        entry_names = {CONFIG_DIR_NAME, ProjectRecord.file_name}
        for name in read_catalogue(source_path):
            if name.casefold() in entry_names:
                raise ValueError(
                    f'The process name "{name}" is taken by an entry of the project '
                    f"directory. Rename the process in {source_path}."
                )

    @classmethod
    def _named_paths(cls, source_path: Path) -> list[str]:
        """Return the paths of the catalogue that the project copies, as written.

        They are the paths that :attr:`CataloguePath.is_copied` says a project
        holds a copy of.

        Raises
        ------
        MissingFileError, UnreadableFileError
            If a process names a path that is not a file or directory of its
            kind, apart from one that need not exist and does not
            (:meth:`omphjc.processes.ProcessSpec.resolved_path`). The first
            such path is refused.
        """
        paths = cls._find_catalogue_paths(
            read_catalogue(source_path), source_path.parent.resolve(), refuse=True
        )
        return list(
            dict.fromkeys(path.path_field.raw_path for path in paths if path.is_copied)
        )

    def catalogue_paths(self) -> list[CataloguePath]:
        """Return each path that the catalogue names, and where it leads.

        A path that several processes name under the same key is given once,
        in the order in which the catalogue first names it. A path that is
        not a file or directory of its kind has its problem and its remedy.

        Raises
        ------
        ChangedConfigurationError, CatalogueError
            If the catalogue cannot be read (:attr:`processes`).
        """
        return self._find_catalogue_paths(
            self.processes, self.project_dir, refuse=False
        )

    @staticmethod
    def _find_catalogue_paths(
        processes: Mapping[str, ProcessSpec], project_dir: Path, *, refuse: bool
    ) -> list[CataloguePath]:
        """Return each path that `processes` name, and where it leads.

        Each path is looked at once
        (:meth:`omphjc.processes.ProcessSpec.resolved_path`), and a path that
        several processes name under the same key is given once. A path is in
        the project when it leads inside `project_dir`.

        A path that is not a file or directory of its kind is given with its
        problem and its remedy. With `refuse`, the first such path is refused
        instead, with the error of the look.
        """
        paths: dict[tuple[str, str], CataloguePath] = {}
        for spec in processes.values():
            for key, path_field in spec.path_fields().items():
                if (key, path_field.raw_path) in paths:
                    continue
                exists, problem, remedy = False, None, None
                try:
                    required = spec.is_required_path(key)
                    exists = spec.resolved_path(key, required=required) is not None
                except FileReadError as error:
                    if refuse:
                        raise
                    problem, remedy = error.problem, error.remedy
                location = path_field.location(spec.base_dir)
                paths[key, path_field.raw_path] = CataloguePath(
                    key=key,
                    path_field=path_field,
                    location=location,
                    exists=exists,
                    in_project=location.is_relative_to(project_dir),
                    problem=problem,
                    remedy=remedy,
                )
        return list(paths.values())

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

    def job(self, process: str, job_id: int) -> "Job":
        """Return job `job_id` of the process `process`.

        Nothing is written until a task of the job runs.

        Raises
        ------
        KeyError
            If the catalogue has no process `process`. The message lists the
            processes that it has.
        ChangedConfigurationError
            If the catalogue or another file of ``config`` has changed since
            the production was made.
        ValueError
            If :class:`omphjc.jobs.Job` refuses the job, such as one whose
            `job_id` is not positive.
        """
        from omphjc.jobs.job import Job

        return Job(self, process, job_id)

    def job_dir(self, process: str, job_id: int) -> Path:
        """Return the directory of job `job_id` of the process `process`.

        It is ``<project_dir>/<process>/job_<n>``, where :meth:`jobs` finds
        the jobs.
        """
        return inside(self.project_dir, process, f"{JOB_DIR_PREFIX}{job_id}")

    def jobs(self, process: str | None = None) -> "list[Job]":
        """Return the jobs that have a directory, by process and job number.

        A job has a directory, ``<project_dir>/<process>/job_<n>``, from its
        first task on. Each job is read from the ``job.json`` in its
        directory.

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
            If a ``job.json`` cannot be read, names a process that the
            catalogue does not define, or is in a directory that is not
            named after its process and job number. If a directory that may
            hold jobs cannot be listed or searched, or a ``job.json`` is a
            symbolic link to nothing.
        ValueError
            If a ``job.json`` describes a job that :class:`omphjc.jobs.Job`
            refuses.
        """
        from omphjc.jobs.identity import JobIdentity

        if process is None:
            search_dir, dir_pattern = self.project_dir, f"*/{JOB_DIR_PREFIX}*"
        else:
            process_name = find_process(self.processes, process).name
            search_dir = inside(self.project_dir, process_name)
            dir_pattern = f"{JOB_DIR_PREFIX}*"
        try:
            identity_paths = JobIdentity.find_paths(search_dir, dir_pattern)
        except FileReadError as error:
            subject = f'The jobs of the project "{self.name}" cannot all be found'
            raise error.with_context(subject=subject) from None
        jobs = [self._recorded_job(path.parent) for path in identity_paths]
        return sorted(jobs, key=lambda job: (job.spec.name, job.job_id))

    def tasks(self) -> "list[Task]":
        """Return the tasks that have a record, in every job of the project.

        The jobs are in the order of :meth:`jobs` and the tasks of a job in
        the order of their names (:meth:`omphjc.jobs.Job.tasks`). Each task is
        an object of the class registered for it
        (:data:`omphjc.jobs.TASK_REGISTRY`).

        Raises
        ------
        ChangedConfigurationError, CatalogueError
            If the catalogue cannot be read (:attr:`processes`).
        FileReadError, ValueError
            If a job cannot be read (:meth:`jobs`), or a task of a job cannot
            be made from its record (:meth:`omphjc.jobs.Job.tasks`).
        ImportError
            If an entry point of the group ``omphjc.tasks`` cannot be loaded
            (:meth:`omphjc.jobs.Job.get_task`).
        """
        return [task for job in self.jobs() for task in job.tasks()]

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

    def _recorded_job(self, job_dir: Path) -> "Job":
        """Return the job that the ``job.json`` in `job_dir` identifies.

        Raises
        ------
        FileReadError
            If ``job.json`` cannot be read, names a process that the catalogue
            does not define, or identifies a job with another directory.
        """
        from omphjc.jobs.identity import JobIdentity
        from omphjc.jobs.job import Job

        identity_path = job_dir / JobIdentity.file_name
        identity = JobIdentity.read(identity_path)
        if identity.process not in self.processes:
            raise InvalidFileError(
                identity_path,
                f"names the process {identity.process}, which the catalogue of "
                f"its project, {self.configuration_path}, does not define",
                remedy="Move the job to the project that it was made in.",
            )
        job = Job(
            self, identity.process, identity.job_id, _record=(identity_path, identity)
        )
        if job.job_dir != job_dir:
            expected_dir = job.job_dir.relative_to(self.project_dir)
            raise InvalidFileError(
                identity_path,
                f"identifies job {identity.job_id} of {identity.process}, whose "
                f"directory is named {expected_dir}",
                remedy=f"Name the directory {expected_dir} again, or remove it.",
            )
        return job
