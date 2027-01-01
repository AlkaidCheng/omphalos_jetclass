"""The job, one process run under one job number in a directory of its own.

::

    <project_dir>/<process>/job_<n>/
      job.json           the process, the job number and the seed (omphjc.jobs.identity)
      <stage>-<tool>/    one directory per task, named after its identity
                         (omphjc.jobs.identity)
        task.json        what the task ran with and what came out (omphjc.jobs.task_record)
        logs/<run_id>.log   the log of each run of the task
        logs/<run_id>.heartbeat   touched while the run works (omphjc.heartbeat)
        omphjc-lock      locked while a process runs the task or cleans it
                         (omphjc.jobs.task_lock)

Every program in the job runs with the seed of the job. A new job takes it from
its job number and the catalogue (:func:`job_seed`), and ``job.json`` keeps it.
Each ``task.json`` states the seed that its task ran with, and a job refuses the
record of a task that ran with another one (:meth:`Job.get_task_record`).
``docs/reproducibility.md`` lists what else the events of a repeated job depend
on.

Paths are built from screened names (:mod:`omphjc.safe_paths`). A process
name from a catalogue therefore cannot place a job outside `project_dir`.
"""

from contextlib import ExitStack, suppress
from pathlib import Path
from typing import Literal, overload

from omphjc.comparison import Difference
from omphjc.exceptions import FileReadError, InvalidFileError
from omphjc.file_access import validate_path
from omphjc.heartbeat import LOST_AFTER_SECONDS, Heartbeat
from omphjc.jobs.identity import JobIdentity, TaskIdentity
from omphjc.jobs.task import LOGS_DIR, Task
from omphjc.jobs.task_lock import TaskLock
from omphjc.jobs.task_record import TaskRecord, TaskStatus
from omphjc.jobs.task_registry import TASK_REGISTRY
from omphjc.numeric import require_number
from omphjc.processes.catalogue import ProcessSpec, find_process
from omphjc.projects import MCProduction
from omphjc.safe_paths import BaseDirectories, inside
from omphjc.stamps import SetAsideFolder, clear_set_aside_folders, set_aside_folders

# The largest seed of a job. MadGraph, Pythia and Delphes all receive the seed,
# and Pythia has the tightest limit known: 900000000 for Random:seed
# (PYTHIA_SEED_LIMIT in omphjc/tools/pythia/cmnd.py, which cites Pythia's
# settings database). The limits of MadGraph's iseed and of Delphes's
# RandomSeed have not been looked up.
MAX_JOB_SEED = 900_000_000


def job_seed(spec: ProcessSpec, job_id: int) -> int:
    """Return the seed of a new job `job_id` of `spec`.

    The seed is ``seed_offset + job_id``. MadGraph (``iseed``), Pythia
    (``Random:seed``) and Delphes (``RandomSeed``) all receive it. A job that
    has a ``job.json`` has the seed that the file holds (:class:`Job`).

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
    """One job of a process, with its directory, its identity and its tasks.

    A project makes its jobs: ``production.job("HToBB", 1)`` gives one job, and
    ``production.jobs()`` every job that is specified
    (:class:`omphjc.projects.MCProduction`). A job must be specified before it
    is made (:meth:`omphjc.projects.MCProduction.specify_jobs`). Two jobs are
    equal when they have the same directory.

    Parameters
    ----------
    project : MCProduction
        The project of the job, whose directory holds the jobs of every
        process.
    process : str
        The name of the process that the job generates, a process of the
        project's catalogue.
    job_id : int
        Positive job number within the process, one that is specified.

    Attributes
    ----------
    project : MCProduction
    spec : ProcessSpec
        The settings of the process, as the project's catalogue states them.
    job_id : int
    project_dir : Path
        The directory of the project.
    job_dir : Path
        The job directory, where the project places the job
        (:meth:`omphjc.projects.MCProduction.job_dir`). The first task that
        runs creates it.
    identity : JobIdentity
        The process, the job number and the seed. The first task that runs
        writes it to ``job.json`` in the job directory.

    Raises
    ------
    KeyError
        If the project's catalogue has no process `process`. The message lists
        the processes that it has.
    ChangedConfigurationError
        If the catalogue or another file of the project's ``config`` has
        changed since the project was made.
    ValueError
        If `job_id` is not positive, or :func:`job_seed` gives no seed for
        it. If the project has no specification of the job; the message gives
        the command that specifies it.
    FileReadError
        If the directory holds a ``job.json`` that cannot be read or that
        identifies another job (:meth:`omphjc.projects.MCProduction.job_identity`).
    """

    def __init__(
        self,
        project: MCProduction,
        process: str,
        job_id: int,
        *,
        _recorded: JobIdentity | None = None,
    ) -> None:
        spec = find_process(project.processes, process)
        self.project = project
        self.spec = spec
        self.job_id = job_id
        new_identity = JobIdentity(
            process=spec.name, job_id=job_id, seed=job_seed(spec, job_id)
        )
        project.require_specified_job(spec.name, job_id)
        # The project gives the content of job.json when it has just read it
        # (MCProduction.recorded_jobs), so that the file is read once.
        recorded = _recorded or project.job_identity(spec.name, job_id)
        self.identity = recorded or new_identity

    @property
    def seed(self) -> int:
        """The seed of every program the job runs.

        It is the one in the ``job.json`` of the job, or :func:`job_seed` for
        a job that has no such file yet.
        """
        # It has no value of its own: the programs take the seed from here,
        # while job.json and task.json record the one of the identity. Two
        # values could differ, and a file would then name a seed that the
        # events were not made with.
        return self.identity.seed

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Job):
            return NotImplemented
        return self.job_dir == other.job_dir

    def __hash__(self) -> int:
        return hash(self.job_dir)

    def __repr__(self) -> str:
        return f"Job({self.identity.process!r}, {self.job_id}, job_dir={str(self.job_dir)!r})"

    @property
    def project_dir(self) -> Path:
        return self.project.project_dir

    @property
    def job_dir(self) -> Path:
        return self.project.job_dir(self.identity.process, self.job_id)

    @property
    def identity_path(self) -> Path:
        return self.job_dir / JobIdentity.file_name

    def task_dir(self, identity: TaskIdentity) -> Path:
        """Return the directory of the task `identity`, ``<job_dir>/<task name>``."""
        return inside(self.job_dir, identity.name)

    def heartbeat_path(self, identity: TaskIdentity, run_id: str) -> Path:
        """Return the heartbeat file of run `run_id` of the task `identity`.

        It is ``logs/<run_id>.heartbeat`` in the directory of the task, which
        the run touches while it works (:class:`~omphjc.heartbeat.Heartbeat`).

        Raises
        ------
        ValueError
            If `run_id` is not a plain name.
        """
        return inside(self.task_dir(identity), LOGS_DIR, f"{run_id}.heartbeat")

    def base_dirs(self, identity: TaskIdentity) -> BaseDirectories:
        """Return the directories that a path in the record of the task `identity` is relative to.

        They are the project directory, the job directory and the directory of
        the task, by the names that ``task.json`` writes beside a path:
        ``"project"``, ``"job"`` and ``"task"``.
        """
        return BaseDirectories(
            {
                "project": self.project_dir,
                "job": self.job_dir,
                "task": self.task_dir(identity),
            }
        )

    def relative_path(self, path: Path) -> str:
        """Return `path` as a POSIX path relative to the job directory."""
        return path.relative_to(self.job_dir).as_posix()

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
        FileReadError
            If a ``task.json`` cannot be read as a record, or its directory
            is not named after the task it identifies. If a directory of the
            job cannot be listed or searched, or a ``task.json`` is a symbolic
            link to nothing.
        ValueError
            If one of the tasks to return cannot be made from its record.
        """
        return [self.get_task(record) for record in self._task_records(stage)]

    def task_names(self, of: type[Task]) -> list[str]:
        """Return the names of the tasks of the class `of` that have a record, sorted.

        A task is of the class when the class registered for the stage and
        the tool of its record (:data:`~omphjc.jobs.task_registry.TASK_REGISTRY`)
        is `of` or a subclass of it, such as a :class:`~omphjc.tasks.PythiaShower`
        for :class:`~omphjc.tasks.ShowerTask`. Every record of the job is read,
        as :meth:`tasks` reads them, but only its identity is used and no task
        is made, so a record whose values do not fit its class is still
        listed. A record of another stage than that of `of` is passed over
        before its class is looked up.

        Raises
        ------
        FileReadError
            As :meth:`tasks`.
        ValueError
            If no class is registered for the stage and the tool of a record
            of the stage of `of`.
        ImportError
            As :meth:`get_task`.
        """
        return self.records().task_names(of)

    def task_statuses(
        self, *, lost_after_seconds: float = LOST_AFTER_SECONDS
    ) -> dict[str, tuple[TaskStatus, str]]:
        """Return the status of each task of the job now, with its reason.

        A status is judged from the records of the job, the sizes of the
        output files and the heartbeat of a running run
        (:meth:`JobRecords.status`). No task is made, so the classes of the
        tasks need not be installed, and no input or output file is opened.

        Parameters
        ----------
        lost_after_seconds : float, optional
            The time after the last heartbeat of a running run at which it is
            lost (:class:`JobRecords`).

        Returns
        -------
        dict[str, tuple[TaskStatus, str]]
            The status and its reason, by the name of the task, sorted by
            name: one for each task that has a record, and one for each task
            that an input names and that has none.

        Raises
        ------
        FileReadError
            If a record cannot be read, the size of an output file, or the
            modification time of the heartbeat file of a running run. If a
            directory of the job cannot be listed or searched, or a
            ``task.json`` is a symbolic link to nothing.
        ValueError
            If an input names a task by a name that is not a plain name. If a
            record keeps an output in a base directory that is not one of
            :meth:`base_dirs`, as one that the class of its task adds. If
            `lost_after_seconds` is not finite and positive.
        TypeError
            If `lost_after_seconds` is not a number.
        """
        return JobRecords(self, lost_after_seconds=lost_after_seconds).statuses()

    def records(self) -> "JobRecords":
        """Return the records of the job's tasks, each read once (:class:`JobRecords`).

        Each call returns a new object, which has read nothing yet.
        """
        return JobRecords(self)

    def has_task(self, name: str) -> bool:
        """Return whether the job holds the record of a task named `name`.

        The record is the file ``<job_dir>/<name>/task.json``, which is not
        read: a record that cannot be read, or a directory in its place, is
        still there.

        Raises
        ------
        ValueError
            If the name is not a plain name.
        UnreadableFileError
            If whether the record is there cannot be told, as where the
            directory of the task cannot be searched.
        """
        record_path = inside(self.job_dir, name, TaskRecord.file_name)
        return validate_path(record_path, "any", required=False) is not None

    def get_task(self, key: str | TaskRecord) -> Task:
        """Return a task of the job, as an object of its class.

        Parameters
        ----------
        key : str or TaskRecord
            The name of the task, whose record is then read from its
            directory (:meth:`get_task_record`), or a record of the job already
            read.

        Returns
        -------
        Task
            The task, an object of the class registered for the stage and the
            tool in its record (:data:`~omphjc.jobs.task_registry.TASK_REGISTRY`,
            :meth:`Task.from_record`).

        Raises
        ------
        ValueError
            If the name is not a plain name, or the job holds no record of a
            task of that name. If no class is registered for the stage and the
            tool in the record, or the values in the record are not those of
            the class.
        FileReadError
            If the record cannot be read, or is not that of a task that ran
            in this job (:meth:`get_task_record`).
        ImportError
            If an entry point of the group ``omphjc.tasks`` cannot be loaded
            (:meth:`~omphjc.jobs.task_registry.TaskRegistry.get`).
        """
        if isinstance(key, TaskRecord):
            record = key
            # A record already read, as Task.read gives it, has not passed the
            # check of get_task_record. Without it, the task would be given the
            # seed of this job, whatever seed it ran with.
            self._validate_record(record)
        else:
            record = self.get_task_record(key)
        task_class = TASK_REGISTRY.get(record.identity)
        return task_class.from_record(self, record)

    @overload
    def get_task_record(
        self, name: str, *, required: Literal[True] = ...
    ) -> TaskRecord: ...

    @overload
    def get_task_record(self, name: str, *, required: bool) -> TaskRecord | None: ...

    def get_task_record(self, name: str, *, required: bool = True) -> TaskRecord | None:
        """Return the record of the task named `name`, read from its directory.

        Each path is kept as ``task.json`` holds it, relative to a base
        directory that the record names. The task makes it full
        (:attr:`Task.record`).

        Parameters
        ----------
        name : str
            The name of the task.
        required : bool, optional
            Whether the job must hold the record. If not, ``None`` is returned
            where nothing is at the path of the record.

        Raises
        ------
        ValueError
            If the name is not a plain name, or the job holds no record of a
            task of that name and the record is required. If the record has
            another seed than the job because the ``job.json`` was written
            after the job was made.
        UnreadableFileError
            If the file cannot be read.
        InvalidFileError
            If the content of the file is not a record
            (:meth:`TaskRecord.read`), or it is the record of a task of
            another name or of another job, or of a task that ran with
            another seed.
        """
        record_path = inside(self.job_dir, name, TaskRecord.file_name)
        record = TaskRecord.read(record_path, required=False)
        if record is None:
            if not required:
                return None
            raise self._missing_task_error(name)
        self._validate_record(record)
        return record

    def _validate_record(self, record: TaskRecord) -> None:
        """Refuse the record of a task that did not run in this job, with its seed.

        Raises
        ------
        InvalidFileError
            If it is the record of a task of another job, or of a task that
            ran with another seed.
        ValueError
            If the seeds differ because the ``job.json`` was written after the
            job was made.
        """
        record_path = inside(self.job_dir, record.identity.name, TaskRecord.file_name)
        if (record.process, record.job_id) != (self.identity.process, self.job_id):
            raise InvalidFileError(
                record_path,
                f"is the record of a task of job {record.job_id} of "
                f"{record.process}, but it is in the directory of job "
                f"{self.job_id} of {self.identity.process}",
                remedy="Move it back to its job, or remove it and run the task again.",
            )
        # The process and the number are not enough: job 1 of a process has
        # another seed in a project with another seed_offset. A task directory
        # copied from there, or a job whose job.json was lost or edited, would
        # have its events kept and reported with a seed they were not made
        # with, and the next task would run on them with that seed.
        if record.seed != self.seed:
            # The record can be right and this job out of date, when another
            # process wrote job.json since. The advice below would then have
            # the user remove a good result, so this case is refused first.
            self._validate_current_identity()
            raise InvalidFileError(
                record_path,
                f"is the record of a task that ran with the seed {record.seed}, but "
                f"the seed of its job is {self.seed}",
                remedy=f"Restore the {JobIdentity.file_name} that has the seed "
                f"{record.seed}, or remove the directory of the task and run it "
                "again.",
            )

    def _missing_task_error(self, name: str) -> ValueError:
        """Return the refusal of a task `name` that the job holds no record of."""
        return ValueError(
            f"{self.job_dir} has no task named {name}: there is no "
            f"{TaskRecord.file_name} in {self.job_dir / name}. Run that "
            "task first, or name another."
        )

    def _task_records(self, stage: str | None) -> list[TaskRecord]:
        """Return the records of the job's tasks of the stage `stage`, sorted by name.

        Every record of the job is read before any is returned, so a record
        that cannot be read is refused first. With `stage` ``None``, every
        record is returned.
        """
        return [
            record
            for record in self.records().read_all()
            if stage is None or record.identity.stage == stage
        ]

    def _task_dirs(self) -> list[Path]:
        """Return the directory of each task that has a record, sorted by name.

        Raises
        ------
        FileReadError
            If a directory of the job cannot be listed or searched, or a
            ``task.json`` is a symbolic link to nothing.
        """
        try:
            record_paths = TaskRecord.find_paths(self.job_dir, "*")
        except FileReadError as error:
            tasks = f"The tasks of job {self.job_id} of {self.identity.process}"
            raise error.with_context(subject=f"{tasks} cannot all be found") from None
        return [record_path.parent for record_path in record_paths]

    def set_aside_folders(self) -> list[SetAsideFolder]:
        """Return what earlier runs of the job's tasks set aside, oldest first.

        A run does not delete an artifact that it cannot confirm as an
        earlier run's own. It moves the artifact into
        ``<task>/omphjc-set-aside/`` (:mod:`omphjc.stamps`). This happens,
        for example, when the earlier run was killed before it sealed its
        artifacts.

        The folders stay until :meth:`clear_set_aside_folders` or the user
        deletes them.

        Raises
        ------
        FileReadError
            If a directory of the job cannot be listed or searched, or a
            ``task.json`` is a symbolic link to nothing.
        """
        found = [
            folder
            for task_dir in self._task_dirs()
            for folder in set_aside_folders(task_dir)
        ]
        return sorted(found, key=lambda folder: (folder.created, folder.path))

    def clear_set_aside_folders(
        self, *, locked: bool = True, dry_run: bool = False
    ) -> dict[SetAsideFolder, int]:
        """Delete what earlier runs of the job's tasks set aside, and return it.

        The lock of each task that has a record
        (:class:`~omphjc.jobs.task_lock.TaskLock`) is taken first and held
        until its folders are deleted, so that nothing of a task is deleted
        while another process runs it. A task directory that is a symbolic
        link is refused. The folders are then listed and measured once, and
        exactly those are deleted.

        Parameters
        ----------
        locked : bool, optional
            Take the lock of each task. It is set to ``False`` only where the
            file system has no locks; the task directories are checked all
            the same.
        dry_run : bool, optional
            List and measure the folders without taking a lock or deleting
            anything.

        Returns
        -------
        dict of SetAsideFolder to int
            Each folder, oldest first, with the bytes that its files held.

        Raises
        ------
        TaskLockedError
            If another process holds the lock of a task. Nothing is deleted.
        OSError
            If the lock of a task cannot be taken, as on a file system without
            locks. Nothing is deleted.
        StampError
            If a task directory holds set-aside folders but no stamp. Nothing
            in that directory is changed.
        FileReadError
            If a directory of the job cannot be listed or searched, a
            ``task.json`` is a symbolic link to nothing, or the directory of a
            task is a symbolic link. Nothing is deleted.
        """
        task_dirs = self._task_dirs()
        with ExitStack() as locks:
            for task_dir in task_dirs:
                if dry_run:
                    validate_path(task_dir, "directory", follow_symlinks=False)
                else:
                    locks.enter_context(TaskLock(self, task_dir.name, locked=locked))
            folders = {task_dir: set_aside_folders(task_dir) for task_dir in task_dirs}
            sizes = {
                folder: folder.size()
                for task_folders in folders.values()
                for folder in task_folders
            }
            if not dry_run:
                for task_dir, task_folders in folders.items():
                    clear_set_aside_folders(task_dir, task_folders)
        return {
            folder: sizes[folder]
            for folder in sorted(
                sizes, key=lambda folder: (folder.created, folder.path)
            )
        }

    def record_identity(self) -> None:
        """Write the ``job.json`` of the job, or validate the one that is there.

        The first task that runs writes it, with the job directory. It is
        written again when it is gone.

        Raises
        ------
        ValueError
            If a ``job.json`` with another seed was written after the job was
            made.
        FileReadError
            If the ``job.json`` of the directory cannot be read, or the
            project refuses it
            (:meth:`omphjc.projects.MCProduction.job_identity`).
        """
        if not validate_path(self.identity_path, "file", required=False):
            self.job_dir.mkdir(parents=True, exist_ok=True)
            # Another process that starts the same job can write the file
            # first. Its file is then compared below, as any other.
            with suppress(FileExistsError):
                self.identity.create(self.identity_path)
        # Compare at every run, not only when the job is made: the file can be
        # replaced between two tasks of one Job. The next task would then run
        # with a seed that the job.json beside it does not have.
        self._validate_current_identity()

    def _validate_current_identity(self) -> None:
        """Refuse a ``job.json`` written after the job was made, with another seed.

        A job that has no such file yet is accepted.

        Raises
        ------
        ValueError
            If the file has another seed than the job.
        FileReadError
            If the file cannot be read, or the project refuses it.
        """
        # The project reads the file, since it refuses one that no job can
        # have. "Run the command again" would be wrong advice for such a file.
        current = self.project.job_identity(self.identity.process, self.job_id)
        if current is None or current == self.identity:
            return
        raise ValueError(
            f"{self.identity_path} was written after this job was made, with "
            "other values:\n"
            + Difference.format_lines(self.identity.differences(current), indent=2)
            + "\nRun the command again to use the job that the file identifies."
        )


class JobRecords:
    """The records of the tasks of a job, each read from disk once.

    A step that looks at several tasks of a job, such as the preparation of a
    task (:meth:`Task.prepare <omphjc.jobs.task.Task.prepare>`), makes one with
    :meth:`Job.records` and reads every record through it::

        records = job.records()
        shower_record = records["shower-pythia"]

    A record is read at its first use and kept, so everything in the step
    sees one version of it. A task that had no record then is kept as having
    none. What is written afterwards is not seen: a new step makes a new
    object. The status of a task (:meth:`status`) is judged once too.

    Each path of a record is as ``task.json`` holds it
    (:meth:`Job.get_task_record`).

    Parameters
    ----------
    job : Job
        The job whose records are read.
    lost_after_seconds : float, optional
        The time after the last heartbeat of a running run at which the
        status of its task is lost, unless four intervals of the run are
        longer (:meth:`Heartbeat.is_overdue
        <omphjc.heartbeat.Heartbeat.is_overdue>`). Defaults to
        :data:`~omphjc.heartbeat.LOST_AFTER_SECONDS`, two hours.

    Raises
    ------
    TypeError
        If `lost_after_seconds` is not a number.
    ValueError
        If `lost_after_seconds` is not finite and positive.
    """

    def __init__(
        self, job: Job, *, lost_after_seconds: float = LOST_AFTER_SECONDS
    ) -> None:
        self.job = job
        self.lost_after_seconds = require_number(
            lost_after_seconds, what="lost_after_seconds", positive=True
        )
        self._records: dict[str, TaskRecord | None] = {}
        self._tasks: dict[str, Task] = {}
        self._is_searched = False
        self._statuses: dict[str, tuple[TaskStatus, str]] = {}

    def get(self, name: str) -> TaskRecord | None:
        """Return the record of the task `name`, or ``None`` when the job holds none.

        Raises
        ------
        ValueError
            If the name is not a plain name.
        FileReadError
            If the record cannot be read (:meth:`Job.get_task_record`).
        """
        if name not in self._records:
            self._records[name] = self.job.get_task_record(name, required=False)
        return self._records[name]

    def __getitem__(self, name: str) -> TaskRecord:
        """Return the record of the task `name`.

        Raises
        ------
        ValueError
            If the job holds no record of a task of that name. Also as
            :meth:`get`.
        FileReadError
            As :meth:`get`.
        """
        record = self.get(name)
        if record is None:
            raise self.job._missing_task_error(name)
        return record

    def read_all(self) -> list[TaskRecord]:
        """Return the record of every task that has one, sorted by the names of the tasks.

        The job directory is searched once, at the first call, and each
        record found is read unless the task was looked at before. What was
        read before stays as it was: a task that had no record still has none,
        and a record is kept when its file is gone. Every record is read
        before any is returned, so a record that cannot be read is refused
        first.

        Raises
        ------
        FileReadError
            If a ``task.json`` cannot be read as a record. If a directory of
            the job cannot be listed or searched, or a ``task.json`` is a
            symbolic link to nothing.
        ValueError
            If a record that the search found is gone when it is read.
        """
        if not self._is_searched:
            for task_dir in self.job._task_dirs():
                name = task_dir.name
                if name not in self._records:
                    self._records[name] = self.job.get_task_record(name)
            self._is_searched = True
        return [
            record
            for name in sorted(self._records)
            if (record := self._records[name]) is not None
        ]

    def task(self, name: str) -> Task:
        """Restore a supplier once for all its files and parameters in this step.

        The next preparation uses fresh records and fresh task objects.
        A missing or invalid record raises the same error as `Job.get_task`.
        """
        if name not in self._tasks:
            self._tasks[name] = self.job.get_task(self[name])
        return self._tasks[name]

    def task_class(self, name: str) -> type[Task]:
        """Return the class of the task `name`.

        It is the class registered for the stage and the tool of its record
        (:data:`~omphjc.jobs.task_registry.TASK_REGISTRY`). The task is not
        made, so its recorded values need not fit the class.

        Raises
        ------
        ValueError
            If no class is registered for that stage and tool. Also as
            :meth:`__getitem__`.
        FileReadError
            As :meth:`get`.
        ImportError
            If an entry point of the group ``omphjc.tasks`` cannot be loaded.
        """
        return TASK_REGISTRY.get(self[name].identity)

    def task_names(self, of: type[Task]) -> list[str]:
        """Return the names of the tasks of the class `of` that have a record, sorted.

        A task is of the class when its class (:meth:`task_class`) is `of` or
        a subclass of it. Every record of the job is read (:meth:`read_all`).
        A record of another stage than that of `of` is passed over before its
        class is looked up.

        Raises
        ------
        FileReadError
            As :meth:`read_all`.
        ValueError
            If no class is registered for the stage and the tool of a record
            of the stage of `of`. Also as :meth:`read_all`.
        ImportError
            As :meth:`task_class`.
        """
        return [
            record.identity.name
            for record in self.read_all()
            if record.identity.stage == of.stage.name
            and issubclass(TASK_REGISTRY.get(record.identity), of)
        ]

    def status(self, name: str) -> tuple[TaskStatus, str]:
        """Return the status of the task `name` now, with its reason.

        The task has the first status of :class:`TaskStatus` that applies:

        - not run, when it has no record;
        - the status that its record gives with its output files
          (:meth:`TaskRecord.current_status`) unless that is done;
        - lost in place of running, when the heartbeat of the run is
          overdue. The heartbeat is the modification time of the heartbeat
          file of the run (:meth:`Job.heartbeat_path`), or the start of the
          run when the file is not there;
        - upstream stale, when a task that an input was read from is neither
          done nor accepted, or reads back from this task;
        - stale, when a task that an input was read from now holds, as the
          output read, a file that the task neither read nor was accepted
          for, or holds no such output;
        - accepted, when an input was accepted for the file that holds the
          output read now (``--accept-input``);
        - done.

        Each task before it is judged in the same way, once. An input given
        by its path is not compared, and neither are the parameters.

        Returns
        -------
        tuple[TaskStatus, str]
            The status, and its reason: what the record gives, the time of
            the last heartbeat and the host of a lost run, the task before it
            with its status, or the output read, with the fingerprint
            accepted for an accepted task. The reason of a done task, and of
            a task that has no record, is empty.

        Raises
        ------
        FileReadError
            As :meth:`Job.task_statuses`.
        ValueError
            As :meth:`Job.task_statuses`.
        """
        return self._status(name, ())

    def statuses(self) -> dict[str, tuple[TaskStatus, str]]:
        """Return the status of each task of the job now, with its reason.

        The tasks are those that have a record and those that an input of a
        record names, sorted by name. Each is judged as :meth:`status` judges
        it.

        Raises
        ------
        FileReadError
            As :meth:`Job.task_statuses`.
        ValueError
            As :meth:`Job.task_statuses`.
        """
        names: set[str] = set()
        for record in self.read_all():
            names.add(record.identity.name)
            names.update(
                input_file.task
                for input_file in record.inputs.values()
                if input_file.task is not None
            )
        return {name: self.status(name) for name in sorted(names)}

    def _status(self, name: str, readers: tuple[str, ...]) -> tuple[TaskStatus, str]:
        """Return the status of the task `name`.

        `readers` are the tasks being judged that lead to it, each reading the
        next and the last reading `name`.
        """
        if name not in self._statuses:
            self._statuses[name] = self._judged_status(name, (*readers, name))
        return self._statuses[name]

    def _judged_status(
        self, name: str, chain: tuple[str, ...]
    ) -> tuple[TaskStatus, str]:
        """Judge the task `name`, the last of `chain`, each task of which reads the next."""
        record = self.get(name)
        if record is None:
            return TaskStatus.NOT_RUN, ""
        if record.is_done:
            record = self._with_resolved_outputs(record)
        status, reason = record.current_status()
        if status is TaskStatus.RUNNING:
            return self._lost_status(record) or (status, reason)
        if status is not TaskStatus.DONE:
            return status, reason
        return self._upstream_status(record, chain) or self._read_output_status(record)

    def _lost_status(self, record: TaskRecord) -> tuple[TaskStatus, str] | None:
        """Return the status lost when the heartbeat of the run of `record` is overdue.

        The heartbeat file is looked at once. Without the file, the start of
        the run counts as its last beat. A run removes its file when it ends,
        so a run that ended after `record` was read has none either; the
        record of the task is then read again, and the run is lost only
        while that record still shows it going on. The result is ``None``
        when the run is not lost.
        """
        run = record.latest_run
        beat = Heartbeat.last_beat(self.job.heartbeat_path(record.identity, run.run_id))
        last_seen = beat or run.start_time
        if not Heartbeat.is_overdue(
            last_seen, run.heartbeat_seconds, self.lost_after_seconds
        ):
            return None
        if beat is None and not self._is_still_running(record):
            return None
        return (
            TaskStatus.LOST,
            f"no heartbeat since {last_seen:%Y-%m-%d %H:%M} UTC, on {run.host}",
        )

    def _is_still_running(self, record: TaskRecord) -> bool:
        """Return whether the record of the task, read again, still shows the run of `record`.

        A record that cannot be read again gives ``False``: the next status
        of the job reports it.
        """
        try:
            current = self.job.get_task_record(record.identity.name, required=False)
        except (FileReadError, ValueError):
            return False
        return current is not None and current.latest_run == record.latest_run

    def _upstream_status(
        self, record: TaskRecord, chain: tuple[str, ...]
    ) -> tuple[TaskStatus, str] | None:
        """Return the status upstream stale when a task that `record` read from is not in order.

        Such a task is neither done nor accepted, or is one of `chain`, the
        tasks that read the task of `record` in turn. The result is ``None``
        when every task that it read from is in order.
        """
        for _, input_file in sorted(record.inputs.items()):
            upstream_name = input_file.task
            if upstream_name is None:
                continue
            if upstream_name in chain:
                loop = ", ".join([*chain[chain.index(upstream_name) :], upstream_name])
                return (
                    TaskStatus.UPSTREAM_STALE,
                    f"{upstream_name} reads back from it ({loop})",
                )
            upstream_status, _ = self._status(upstream_name, chain)
            if upstream_status not in (TaskStatus.DONE, TaskStatus.ACCEPTED):
                return (
                    TaskStatus.UPSTREAM_STALE,
                    f'{upstream_name} has status "{upstream_status.value}"',
                )
        return None

    def _read_output_status(self, record: TaskRecord) -> tuple[TaskStatus, str]:
        """Compare each output that `record` read with what its task holds now.

        The status is stale, accepted or done, as :meth:`status` gives them.
        """
        accepted_reason = ""
        for input_name, input_file in sorted(record.inputs.items()):
            upstream_name, output_name = input_file.task, input_file.output
            if upstream_name is None or output_name is None:
                continue
            output_file = self[upstream_name].outputs.get(output_name)
            if output_file is None or output_file.fingerprint is None:
                return TaskStatus.STALE, f"{upstream_name} holds no {output_name} now"
            fingerprint = output_file.fingerprint
            holds = f"{upstream_name} holds {output_name} with"
            if not record.is_input_kept_for(input_name, fingerprint):
                return (
                    TaskStatus.STALE,
                    f"{holds} another fingerprint than the one read",
                )
            if fingerprint != input_file.fingerprint and not accepted_reason:
                accepted_reason = (
                    f'{holds} fingerprint "{fingerprint}", accepted for the '
                    f"{input_name} input"
                )
        if accepted_reason:
            return TaskStatus.ACCEPTED, accepted_reason
        return TaskStatus.DONE, ""

    def _with_resolved_outputs(self, record: TaskRecord) -> TaskRecord:
        """Return `record`, which is done, with the full path of each output.

        The paths are made with the base directories of the job
        (:meth:`Job.base_dirs`), since no task is made.

        Raises
        ------
        ValueError
            If an output is in another base directory, as one that the class of
            the task adds.
        """
        name = record.identity.name
        try:
            return record.with_resolved_outputs(self.job.base_dirs(record.identity))
        except ValueError as error:
            raise ValueError(
                f"The status of the {name} task of {self.job.job_dir} cannot be "
                f"judged without its class: {error}"
            ) from None
