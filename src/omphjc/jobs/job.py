"""A job: one process and one job number, in a directory of its own.

::

    <project_dir>/<process>/job_<n>/
      job.json           the process, the job number and the seed (omphjc.jobs.identity)
      manifest.json      an index of the tasks and their records (omphjc.jobs.manifest)
      <stage>-<tool>/    one directory per task, named after its identity
                         (omphjc.jobs.identity)
        task.json        what the task ran with and what came out (omphjc.jobs.task)
        logs/<run_id>.log   the log of each run of the task

The job number fixes the seed of every program in the job
(:func:`job_seed`). ``docs/reproducibility.md`` lists what else the events of
a repeated job depend on.

Paths are built from screened names (:mod:`omphjc.safe_paths`). A process
name from a catalogue therefore cannot place a job outside `project_dir`.
"""

import signal
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import FrameType

from omphjc.jobs.identity import JobIdentity, TaskIdentity
from omphjc.jobs.manifest import Manifest, TaskSummary
from omphjc.jobs.task import TASK_REGISTRY, Task, TaskRecord, TerminationError
from omphjc.processes.catalogue import ProcessSpec
from omphjc.projects import MCProduction, RecordFileError
from omphjc.safe_paths import inside, normalize_path, working_directory
from omphjc.stamps import SetAsideFolder, clear_set_aside_folders, set_aside_folders

JOB_DIR_PREFIX = "job_"
# The largest seed of a job. MadGraph, Pythia and Delphes all receive the seed,
# and Pythia has the tightest limit known: 900000000 for Random:seed
# (PYTHIA_SEED_LIMIT in omphjc/tools/pythia/cmnd.py, which cites Pythia's
# settings database). The limits of MadGraph's iseed and of Delphes's
# RandomSeed have not been looked up.
MAX_JOB_SEED = 900_000_000


def job_seed(spec: ProcessSpec, job_id: int) -> int:
    """Return the seed of job `job_id` of `spec`: ``seed_offset + job_id``.

    MadGraph (``iseed``), Pythia (``Random:seed``) and Delphes (``RandomSeed``)
    all receive it.

    Raises
    ------
    ValueError
        If `job_id` is not positive or the seed is larger than
        :data:`MAX_JOB_SEED`.
    """
    if job_id <= 0:
        raise ValueError(f"job_id must be positive, got {job_id}")
    seed = spec.seed_offset + job_id
    if seed > MAX_JOB_SEED:
        raise ValueError(
            f"Seed {seed} is larger than {MAX_JOB_SEED}, the largest seed of a job. "
            "Use a smaller job ID."
        )
    return seed


class Job:
    """One job of a process: its directory, its identity and its tasks.

    Parameters
    ----------
    spec : ProcessSpec
        The process the job generates.
    project_dir : Path
        The project directory, which holds the jobs of every process.
    job_id : int
        Positive job number within the process.

    Attributes
    ----------
    spec : ProcessSpec
    job_id : int
    root_dir : Path
        The job directory, ``<project_dir>/<process>/job_<n>``. The first task
        that runs creates it.
    seed : int
        The seed of every program the job runs. A task that uses it records
        it among its parameters.
    identity : JobIdentity
        The process, the job number and the seed. The first task that runs
        writes it to ``job.json`` in the job directory.

    A job is made in one of two ways. A caller makes it from a process of a
    catalogue, as in ``Job(spec, project_dir, 1)``. A job that has a directory
    is made again from it (:meth:`from_dir`), with the process of its
    project's catalogue.

    Two jobs are equal when they are the same process in the same job
    directory.

    Raises
    ------
    ValueError
        If `job_id` is not positive. If the seed is larger than
        :data:`MAX_JOB_SEED`. If
        `project_dir` is a filesystem root. If the directory holds the
        ``job.json`` of another job.
    """

    def __init__(self, spec: ProcessSpec, project_dir: Path, job_id: int) -> None:
        self.spec = spec
        self.job_id = job_id
        self.seed = job_seed(spec, job_id)
        self.root_dir = inside(
            working_directory(project_dir), spec.name, f"{JOB_DIR_PREFIX}{job_id}"
        )
        self.identity = JobIdentity(process=spec.name, job_id=job_id, seed=self.seed)
        self._identity_is_validated = False
        if self.identity_path.exists():
            self._validate_identity()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Job):
            return NotImplemented
        return (self.spec, self.root_dir) == (other.spec, other.root_dir)

    def __hash__(self) -> int:
        return hash(self.root_dir)

    def __repr__(self) -> str:
        return (
            f"Job({self.spec.name!r}, {self.job_id}, root_dir={str(self.root_dir)!r})"
        )

    @classmethod
    def from_dir(cls, root_dir: Path) -> "Job":
        """Return the job whose directory is `root_dir`.

        A job directory is ``<project_dir>/<process>/job_<n>``. Its
        ``job.json`` names the process, the job number and the seed, and the
        process is the one that the catalogue of the project, two levels
        above, defines.

        Raises
        ------
        FileNotFoundError
            If `root_dir` holds no ``job.json``. A job has one from its first
            task on.
        NotAProjectError
            If the directory two levels above `root_dir` is not a project.
        ChangedConfigurationError
            If the project's copy of the catalogue has changed.
        RecordFileError
            If ``job.json`` cannot be read, names a process that the
            project's catalogue does not define, or is in a directory that is
            not named after its process and job number.
        ValueError
            If ``job.json`` describes a job that :class:`Job` refuses, such as
            one whose seed is not the one that its process and job number give.
        """
        root_dir = normalize_path(root_dir)
        identity_path = root_dir / JobIdentity.file_name
        if not identity_path.is_file():
            raise FileNotFoundError(
                f"{root_dir} is not the directory of a job: it holds no "
                f"{JobIdentity.file_name}.\nA job directory, "
                "<project_dir>/<process>/job_<n>, holds one once a task of the "
                "job has run."
            )
        identity = JobIdentity.read(identity_path)
        production = MCProduction.from_dir(root_dir.parent.parent)
        specs = production.processes()
        if identity.process not in specs:
            raise RecordFileError(
                identity_path,
                f"names the process {identity.process}, which the catalogue of "
                f"its project, {production.configuration_path}, does not define",
                "Move the job to the project that it was made in.",
            )
        job = cls(specs[identity.process], production.root_dir, identity.job_id)
        if job.root_dir != root_dir:
            expected_dir = job.root_dir.relative_to(production.root_dir)
            raise RecordFileError(
                identity_path,
                f"identifies job {identity.job_id} of {identity.process}, whose "
                f"directory is named {expected_dir}",
                f"Name the directory {expected_dir} again, or remove it.",
            )
        return job

    @property
    def identity_path(self) -> Path:
        return self.root_dir / JobIdentity.file_name

    @property
    def manifest_path(self) -> Path:
        return self.root_dir / Manifest.file_name

    def task_dir(self, identity: TaskIdentity) -> Path:
        """Return the directory of the task `identity`, ``<root>/<task name>``."""
        return inside(self.root_dir, identity.name)

    def relative_path(self, path: Path) -> str:
        """Return `path` as a POSIX path relative to the job directory."""
        return path.relative_to(self.root_dir).as_posix()

    def tasks(self, stage: str | None = None) -> list[Task]:
        """Return the tasks that have a record, in the order of their names.

        A task has a record when its directory holds a ``task.json``. Only the
        directories directly inside the job directory are looked at.

        Each task is made from its record (:meth:`get_task`).

        Parameters
        ----------
        stage : str or None, optional
            The name of a stage. When it is given, only the tasks of that
            stage are returned. A stage can have none, one or several.

        Raises
        ------
        ValueError
            If a ``task.json`` cannot be read as a record, or its directory
            is not named after the task it identifies. If one of the tasks to
            return cannot be made from its record.
        """
        records = [
            TaskRecord.read(record_path, root_dir=self.root_dir)
            for record_path in self._task_record_paths().values()
        ]
        return [
            self.get_task(record)
            for record in records
            if stage is None or record.identity.stage == stage
        ]

    def get_task(self, key: str | TaskRecord) -> Task:
        """Return a task of the job, as an object of its class.

        Parameters
        ----------
        key : str or TaskRecord
            The name of the task, whose record is then read from its
            directory, or a record of the job already read.

        Returns
        -------
        Task
            The task, an object of the class registered for the stage and the
            tool in its record (:data:`~omphjc.jobs.task.TASK_REGISTRY`,
            :meth:`Task.from_record`).

        Raises
        ------
        ValueError
            If the name is not a plain name, or the job holds no record of a
            task of that name. As :meth:`tasks` refuses a record. If no class
            is registered for the stage and the tool in the record, or the
            settings in the record are not those of the class.
        """
        if isinstance(key, TaskRecord):
            record = key
        else:
            record_path = inside(self.root_dir, key, TaskRecord.file_name)
            if not record_path.is_file():
                raise ValueError(
                    f"{self.root_dir} has no task named {key}: there is no "
                    f"{TaskRecord.file_name} in {record_path.parent}. Run that "
                    "task first, or name another."
                )
            record = TaskRecord.read(record_path, root_dir=self.root_dir)
        task_class = TASK_REGISTRY.get(record.identity)
        return task_class.from_record(self, record)

    def _task_record_paths(self) -> dict[str, Path]:
        """Return the path of the record of each task that has one, by the task's name.

        The tasks are in the alphabetical order of their names.
        """
        record_paths = sorted(self.root_dir.glob(f"*/{TaskRecord.file_name}"))
        return {record_path.parent.name: record_path for record_path in record_paths}

    def _task_dirs(self) -> list[Path]:
        """Return the directory of each task that has a record."""
        return [
            record_path.parent for record_path in self._task_record_paths().values()
        ]

    def set_aside_folders(self) -> list[SetAsideFolder]:
        """Return what earlier runs of the job's tasks set aside, oldest first.

        A run does not delete an artifact that it cannot confirm as an
        earlier run's own. It moves the artifact into
        ``<task>/omphjc-set-aside/`` (:mod:`omphjc.stamps`). This happens,
        for example, when the earlier run was killed before it sealed its
        artifacts.

        The folders stay until :meth:`clear_set_aside_folders` or the user
        deletes them.
        """
        found = [
            folder
            for task_dir in self._task_dirs()
            for folder in set_aside_folders(task_dir)
        ]
        return sorted(found, key=lambda folder: (folder.created, folder.path))

    def clear_set_aside_folders(self) -> list[SetAsideFolder]:
        """Delete what earlier runs of the job's tasks set aside; return it.

        Raises
        ------
        StampError
            If a task directory holds set-aside folders but no stamp; nothing
            in that directory is changed.
        """
        removed = [
            folder
            for task_dir in self._task_dirs()
            for folder in clear_set_aside_folders(task_dir)
        ]
        return sorted(removed, key=lambda folder: (folder.created, folder.path))

    def record_identity(self) -> None:
        """Create the job directory with its ``job.json``, or validate the one it holds.

        A job reads and compares the file once. A later call does nothing
        while the file is there, and writes it again when it is gone.

        Raises
        ------
        ValueError
            If the ``job.json`` of the directory identifies another job.
        """
        if self._identity_is_validated and self.identity_path.exists():
            return
        self.root_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.identity.create(self.identity_path)
        except FileExistsError:
            self._validate_identity()
        self._identity_is_validated = True

    def _validate_identity(self) -> None:
        """Refuse a job directory whose ``job.json`` identifies another job."""
        recorded = JobIdentity.read(self.identity_path)
        if recorded != self.identity:
            differences = self.identity.differences(recorded)
            raise ValueError(
                "The current configuration is inconsistent with that of the "
                f"existing job in {self.root_dir} ({JobIdentity.file_name}):"
                + "".join(f"\n  {difference}" for difference in differences)
                + "\nRerun with the configuration the job was created with, or "
                "choose another output directory."
            )
        self._identity_is_validated = True

    def write_manifest(self, written_record: TaskRecord | None = None) -> None:
        """Write the manifest from the record of every task that has one.

        Parameters
        ----------
        written_record : TaskRecord or None, optional
            A record that was written just before the call. It is used as it
            is, and its file is not read again.

        Raises
        ------
        ValueError
            If a ``task.json`` of the job cannot be read as a record.
        """
        tasks = {}
        for task_name, record_path in self._task_record_paths().items():
            if written_record is not None and written_record.identity.name == task_name:
                record = written_record
            else:
                record = TaskRecord.read(record_path, root_dir=self.root_dir)
            tasks[task_name] = TaskSummary(
                record.latest_run.status,
                record.latest_run.run_id,
                len(record.runs),
                record_path,
            )
        Manifest(self.identity, tasks).write(self.manifest_path)


@contextmanager
def exception_on_termination() -> Iterator[None]:
    """Raise :class:`TerminationError` on ``SIGTERM`` while the block runs.

    A batch system ends a job that exceeds its time limit with ``SIGTERM``.
    By default the signal ends the process without executing any ``finally``
    block. Raised as an exception, it stops the program, records the run as
    interrupted and leaves the run's files sealed.
    """

    def raise_terminated(signum: int, frame: FrameType | None) -> None:
        raise TerminationError(f"terminated by signal {signum}")

    previous = signal.signal(signal.SIGTERM, raise_terminated)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)
