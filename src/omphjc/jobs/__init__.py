"""Jobs and the tasks that each job runs.

A job is one process with one job number, run in a directory of its own. A
job lives in a project, which makes it
(:meth:`omphjc.projects.MCProduction.job`). A job directory,
``<project_dir>/<process>/job_<n>/``, holds ``job.json``,
``manifest.json`` and one directory per task. A task is one piece of the work
of a stage in the job, done with one tool. Its directory is named after its
identity, such as ``shower-pythia``, and holds its record, ``task.json``. A
stage can have several tasks.

The job number fixes the seed of every program in the job.
``docs/reproducibility.md`` lists what else the events of a repeated job
depend on.

The modules, by what they hold::

    job.py            Job, a job with its directory, its seed, its tasks and
                      its manifest
    task.py           Task, the base class of a task
    task_record.py    TaskRecord, the content of task.json
    task_registry.py  TaskRegistry, which finds the class of a task from its
                      record
    task_file.py      TaskFile, a file that a task makes or reads, and TaskIO,
                      the files of one task
    task_input.py     TaskInput, what a class of task reads: an UpstreamInput
                      or a PathInput
    identity.py       JobIdentity, the content of job.json, and TaskIdentity,
                      the stage, the tool and the tag of a task
    manifest.py       Manifest, the content of manifest.json, which lists a
                      TaskSummary of each task's record

The classes of the tasks are in :mod:`omphjc.tasks`. The base class of the
JSON files, :class:`omphjc.projects.RecordFile`, is in :mod:`omphjc.projects`.

How a task is recorded:

1. :meth:`Task.run` clears and stamps the directory of the task, and calls
   :meth:`Task.run_protocol`, which carries out the work of the task's class
   (:meth:`Task.execute`). The directory is sealed when the run ends.
2. :meth:`Task.run_protocol` returns the result of the run
   (:class:`RunResult`): the task's outputs by name and its metadata
   (:meth:`Task.metadata`). Each output is a :class:`TaskFile` from
   :attr:`Task.outputs`, fingerprinted when the run ends.
3. :meth:`Task.run` records the run as a :class:`TaskRun`, with its status,
   its start and finish times, what it used and its set-aside folder,
   however the run ended. It writes the identity of the task, its
   settings, the run, the parameters, its inputs (a :class:`TaskFile` each)
   and the result to ``task.json`` as a :class:`TaskRecord`, with each path
   relative to a directory that it names (:attr:`Task.base_dirs`).
"""

from omphjc.jobs.identity import JobIdentity, TaskIdentity
from omphjc.jobs.job import MAX_JOB_SEED, Job, exception_on_termination, job_seed
from omphjc.jobs.manifest import Manifest, TaskSummary
from omphjc.jobs.task import (
    EVENTS_INPUT,
    EVENTS_OUTPUT,
    ProgramNotFoundError,
    ReplacedRunError,
    Task,
    TerminationError,
)
from omphjc.jobs.task_file import TaskFile, TaskIO
from omphjc.jobs.task_input import PathInput, TaskInput, UpstreamInput
from omphjc.jobs.task_record import (
    AcceptedInput,
    RunResult,
    RunStatus,
    TaskRecord,
    TaskRecordError,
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
    "Job",
    "JobIdentity",
    "Manifest",
    "PathInput",
    "ProgramNotFoundError",
    "ReplacedRunError",
    "RunResult",
    "RunStatus",
    "Task",
    "TaskFile",
    "TaskIO",
    "TaskIdentity",
    "TaskInput",
    "TaskRecord",
    "TaskRecordError",
    "TaskRegistry",
    "TaskRun",
    "TaskStatus",
    "TaskSummary",
    "TerminationError",
    "UpstreamInput",
    "exception_on_termination",
    "job_seed",
]
