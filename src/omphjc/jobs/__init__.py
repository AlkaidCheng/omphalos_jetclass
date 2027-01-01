"""Jobs and the tasks that each job runs.

A job is one process with one job number, run in a directory of its own. A
job lives in a project, which makes it
(:meth:`omphjc.projects.MCProduction.job`). A job directory,
``<project_dir>/<process>/job_<n>/``, holds ``job.json`` and one directory
per task. A task is one piece of the work of a stage in the job, done with one
tool. Its directory is named after its identity, such as ``shower-pythia``,
and holds its record, ``task.json``. A stage can have several tasks.

Every program in the job runs with the seed of the job, which a new job takes
from its job number and ``job.json`` keeps. ``docs/reproducibility.md`` lists
what else the events of a repeated job depend on.

The modules, by what they hold::

    job.py            Job, a job with its directory, its seed and its tasks,
                      and JobRecords, the records of its tasks as one step
                      reads them
    task.py           Task, the base class of a task, and InputSource, the
                      upstream task that an input is read from
    task_record.py    TaskRecord, the content of task.json
    task_registry.py  TaskRegistry, which finds the class of a task from its
                      record
    task_file.py      TaskFile, a file that a task makes or reads, and TaskIO,
                      the files of one task
    task_lock.py      TaskLock, the lock that one process at a time holds to
                      run a task or clean it
    task_input.py     TaskInput, what a class of task reads: an UpstreamInput
                      or a PathInput
    identity.py       JobIdentity, the content of job.json, and TaskIdentity,
                      the stage, the tool and the tag of a task

The classes of the tasks are in :mod:`omphjc.tasks`. The base class of the
JSON files, :class:`omphjc.projects.RecordFile`, is in :mod:`omphjc.projects`.

How a task is recorded:

1. :meth:`Task.run` takes the lock of the task (:class:`TaskLock`), clears
   and stamps the directory of the task, and calls
   :meth:`Task.run_protocol`, which carries out the work of the task's class
   (:meth:`Task.execute`), while the run touches its heartbeat file
   (:class:`~omphjc.heartbeat.Heartbeat`). The directory is sealed when the run ends.
2. :meth:`Task.run_protocol` returns the result of the run
   (:class:`RunResult`): the task's outputs by name and its metadata
   (:meth:`Task.metadata`). Each output is a :class:`TaskFile` from
   :attr:`Task.outputs`, fingerprinted when the run ends.
3. :meth:`Task.run` records the run as a :class:`TaskRun`, with its status,
   its start and finish times, its heartbeat interval, what it used and its
   set-aside folder, however the run ended. It writes the identity of the
   task, its run options, the run, the parameters, its inputs (a
   :class:`TaskFile` each) and the result to ``task.json`` as a
   :class:`TaskRecord`, with each path relative to a directory that it names
   (:attr:`Task.base_dirs`).
"""

from omphjc.jobs.identity import JobIdentity, TaskIdentity
from omphjc.jobs.job import MAX_JOB_SEED, Job, JobRecords, job_seed
from omphjc.jobs.task import (
    EVENTS_INPUT,
    EVENTS_OUTPUT,
    InputSource,
    ReplacedRunError,
    SoftwareVersionWarning,
    Task,
    run_option,
    unrecorded,
)
from omphjc.jobs.task_file import TaskFile, TaskIO
from omphjc.jobs.task_input import PathInput, TaskInput, UpstreamInput
from omphjc.jobs.task_lock import TaskLock, TaskLockedError
from omphjc.jobs.task_record import (
    AcceptedInput,
    RunResult,
    RunStatus,
    TaskRecord,
    TaskRun,
    TaskStatus,
)
from omphjc.jobs.task_registry import TASK_REGISTRY, TaskRegistry

__all__ = [
    "EVENTS_INPUT",
    "EVENTS_OUTPUT",
    "MAX_JOB_SEED",
    "TASK_REGISTRY",
    "AcceptedInput",
    "InputSource",
    "Job",
    "JobIdentity",
    "JobRecords",
    "PathInput",
    "ReplacedRunError",
    "RunResult",
    "RunStatus",
    "SoftwareVersionWarning",
    "Task",
    "TaskFile",
    "TaskIO",
    "TaskIdentity",
    "TaskInput",
    "TaskLock",
    "TaskLockedError",
    "TaskRecord",
    "TaskRegistry",
    "TaskRun",
    "TaskStatus",
    "UpstreamInput",
    "job_seed",
    "run_option",
    "unrecorded",
]
