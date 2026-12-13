"""The lock of a task, which one process at a time holds to run the task or clean it."""

from contextlib import suppress
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING

from omphjc.exceptions import FileReadError
from omphjc.file_lock import FileLock, LockingUnsupportedError
from omphjc.filetree import MAKE_DIRS_RESTARTS, make_missing_dirs, remove_empty_dirs
from omphjc.jobs.task_record import RunStatus, TaskRecord, TaskRun
from omphjc.safe_paths import inside, is_occupied

if TYPE_CHECKING:
    from omphjc.jobs.job import Job

LOCK_FILE = "omphjc-lock"
"""The file in a task's directory whose lock a process holds to change the task."""


class TaskLockedError(RuntimeError):
    """Another process holds the lock of a task.

    The message names the task. When the record of the task shows its latest
    run going on, the message also names that run, its host and when it
    started.

    Parameters
    ----------
    task_dir : Path
        The directory of the task.
    run : TaskRun or None
        The latest recorded run of the task, when the record shows it going
        on.
    """

    def __init__(self, task_dir: Path, run: TaskRun | None) -> None:
        details = ""
        if run is not None:
            details = (
                f" (latest recorded run: {run.run_id} on {run.host}, started "
                f"{run.start_time:%Y-%m-%d %H:%M} UTC)"
            )
        super().__init__(
            f'The task "{task_dir.name}" of {task_dir.parent} is in use by another '
            f"process{details}. Wait for it to end, or stop it."
        )


class TaskLock:
    """The lock of a task, held while a process runs the task or cleans it.

    A `TaskLock` is a context manager. Entering it takes the lock without
    waiting, and leaving it releases the lock; an object is entered once at a
    time. The lock is a lock of the
    operating system on ``omphjc-lock`` in the directory of the task
    (:class:`omphjc.file_lock.FileLock`), so one process at a time holds it,
    and the system releases it when that process ends.

    Entering makes the directory of the task when it is missing, with each
    missing directory above it in the project, and refuses a directory on the
    way that is a symbolic link. When entering fails or the block raises, the
    lock is released, the lock file is removed when entering created it and
    the task has no record, and the directories that entering made are
    removed again, so that a refused request leaves the project as it was.
    On Windows, which cannot remove an open file, the lock file stays,
    unlocked, with the directories above it
    (:meth:`omphjc.file_lock.FileLock.remove`).

    Parameters
    ----------
    job : Job
        The job of the task.
    name : str
        The name of the task.
    locked : bool, optional
        Whether to take the lock of the operating system. Without it, for a
        file system that has no locks, the directory of the task is made,
        checked and removed again in the same way, and nothing keeps another
        process out.

    Raises
    ------
    TaskLockedError
        On entering, if another process holds the lock.
    RuntimeError
        On entering, if the object is entered already.
    LockingUnsupportedError
        On entering, if the system cannot lock the file, as on a file system
        without locks. The message gives the system's reason and names
        ``--no-lock``.
    OSError
        On entering, if the lock file cannot be opened or created, or is a
        symbolic link or not a regular file.

    Examples
    --------
    >>> with TaskLock(job, "generate-madgraph"):
    ...     ...  # no other process changes the task here
    """

    def __init__(self, job: "Job", name: str, *, locked: bool = True) -> None:
        self.job = job
        self.name = name
        self.task_dir = inside(job.job_dir, name)
        self._file_lock = FileLock(self.task_dir / LOCK_FILE) if locked else None
        self._made_dirs: set[Path] = set()
        self._is_entered = False

    def __enter__(self) -> "TaskLock":
        if self._is_entered:
            raise RuntimeError(
                f'The TaskLock of the task "{self.name}" of {self.job.job_dir} is '
                "already entered"
            )
        self._made_dirs.clear()
        try:
            if not self._acquire():
                raise TaskLockedError(self.task_dir, self._running_run())
        except BaseException:
            self._roll_back()
            raise
        self._is_entered = True
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._is_entered = False
        if exc_type is not None:
            self._roll_back()
        elif self._file_lock is not None:
            self._file_lock.release()

    def _acquire(self) -> bool:
        """Make the directory of the task and take the lock; return whether it was taken.

        The directory is made again when it disappears before the lock file
        is opened, as when another process removes what it made for a request
        that was refused.
        """
        restarts = 0
        while True:
            self._made_dirs.update(
                make_missing_dirs(self.task_dir, self.job.project_dir)
            )
            if self._file_lock is None:
                return True
            try:
                return self._file_lock.acquire()
            except FileNotFoundError:
                if restarts == MAKE_DIRS_RESTARTS:
                    raise
                restarts += 1
            except LockingUnsupportedError as error:
                reason = error.strerror or str(error)
                raise LockingUnsupportedError(
                    f'The task "{self.name}" of {self.job.job_dir} cannot be '
                    f"locked: {reason} ({self._file_lock.path}). Run the command "
                    "again with --no-lock to go on without the lock, if no other "
                    "process can run the task at the same time."
                ) from error

    def _roll_back(self) -> None:
        """Undo what entering did: release the lock and remove what it created.

        The lock file is removed only while this object holds it, when its
        acquire created it and the task has no record. The lock is released
        before the directories that entering made are removed, also when the
        removal of the file fails.
        """
        file_lock = self._file_lock
        try:
            record_path = self.task_dir / TaskRecord.file_name
            if file_lock is not None and file_lock.held and file_lock.created:
                with suppress(OSError):
                    if not is_occupied(record_path):
                        file_lock.remove()
        finally:
            if file_lock is not None:
                file_lock.release()
            remove_empty_dirs(self._made_dirs)

    def _running_run(self) -> TaskRun | None:
        """Return the latest run of the task when its record shows it going on.

        A record that cannot be read gives ``None``, since the run is only a
        detail of the message.
        """
        try:
            record = self.job.get_task_record(self.name, required=False)
        except (FileReadError, ValueError):
            return None
        if record is None or record.latest_run.status is not RunStatus.RUNNING:
            return None
        return record.latest_run
