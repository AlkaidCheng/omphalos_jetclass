"""Jobs: one process and one job number, run in a directory of their own.

A job lives in a project, which makes it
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

    job.py          Job: the job directory, its seed, its tasks and its
                    manifest
    task.py         Task, the base class of a task, which runs the task and
                    writes its record; TaskRegistry and TASK_REGISTRY, the
                    registry of the task classes; TaskRecord, the content
                    of task.json, with a TaskRun for each run and its
                    RunStatus, and TaskRecordError, the refusal of a
                    task.json that cannot be read; TaskOutcome and
                    RunResult, what a run made
    task_file.py    TaskFile, a file that a task makes or reads
    identity.py     JobIdentity, the content of job.json, and TaskIdentity, the
                    stage, the tool and the tag of a task
    manifest.py     Manifest, the content of manifest.json, which lists a
                    TaskSummary of each task's record

The classes of the tasks are in :mod:`omphjc.tasks`. The base class of the
JSON files, :class:`omphjc.projects.RecordFile`, is in :mod:`omphjc.projects`.

How a task is recorded:

1. :meth:`Task.run` calls :meth:`Task.run_protocol`, which clears and
   stamps the directory of the task, carries out the work of the task's
   class (:meth:`Task.execute`) and seals the files that the run made.
2. :meth:`Task.run_protocol` returns a :class:`TaskOutcome`: the result of
   the run (:class:`RunResult`) and its usage. The result holds
   the task's outputs by name and its metadata (:meth:`Task.metadata`). Each
   output is a :class:`TaskFile`, fingerprinted at the path that the task
   gives for it (:meth:`Task.output_records`).
3. :meth:`Task.run` records the run as a :class:`TaskRun`, with its status,
   start and finish times and usage. It writes the identity of the task, its
   settings, the run, the parameters, its inputs (an
   :class:`InputRecord` each) and the result to ``task.json`` as a
   :class:`TaskRecord`, with every path relative to the job directory.
"""

from omphjc.jobs.identity import JobIdentity, TaskIdentity
from omphjc.jobs.job import MAX_JOB_SEED, Job, exception_on_termination, job_seed
from omphjc.jobs.manifest import Manifest, TaskSummary
from omphjc.jobs.task import (
    EVENTS_INPUT,
    EVENTS_OUTPUT,
    TASK_REGISTRY,
    AcceptedInput,
    InputRecord,
    PathInput,
    ProgramNotFoundError,
    ReplacedRunError,
    RunResult,
    RunStatus,
    Task,
    TaskInput,
    TaskOutcome,
    TaskOutput,
    TaskRecord,
    TaskRecordError,
    TaskRegistry,
    TaskRun,
    TaskStatus,
    TerminationError,
    UpstreamInput,
)
from omphjc.jobs.task_file import TaskFile

__all__ = [
    "EVENTS_INPUT",
    "EVENTS_OUTPUT",
    "MAX_JOB_SEED",
    "TASK_REGISTRY",
    "AcceptedInput",
    "InputRecord",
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
    "TaskIdentity",
    "TaskInput",
    "TaskOutput",
    "TaskOutcome",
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
