"""The base class of a task, and the record that a task keeps of its runs.

A task is one piece of the work of a stage in a job, done with one tool.
The tasks that do the same work, such as showering events with Pythia, are
objects of one class, a subclass of :class:`Task`. The classes of omphjc's
tasks are in :mod:`omphjc.tasks`.

A task has a directory of its own in the job directory. Its record is the
file ``task.json`` in that directory, written as::

    {
      "schema": 9,
      "process": "HToBB",
      "job_id": 1,
      "identity": {"stage": "generate", "tool": "madgraph", "tag": null},
      "settings": {
        "timeout_seconds": null, "program_path": null, "n_events": 1000, "n_cores": null
      },
      "parameters": {"n_events": 1000, "seed": 10000001},
      "inputs": {},
      "accepted": {},
      "result": {
        "outputs": {
          "events": {
            "root": "task",
            "path": "HToBB/Events/run_01/unweighted_events.lhe.gz",
            "n_bytes": 12345678,
            "fingerprint": "lhe-v1:<sha256>"
          },
          "run_card": {
            "root": "task",
            "path": "HToBB/Cards/run_card.dat",
            "n_bytes": 18446,
            "fingerprint": "run_card-v1:<sha256>"
          }
        },
        "metadata": {
          "n_events": 1000,
          "madgraph_version": "3.8.1",
          "cross_section_pb": 1.23,
          "cross_section_error_pb": 0.01
        }
      },
      "runs": [
        {
          "run_id": "20261023T010000Z-4f9c2a1e",
          "status": "failed",
          "started": "2026-10-23T01:00:00+00:00",
          "host": "node01",
          "finished": "2026-10-23T01:05:00+00:00",
          "usage": {
            "wall_seconds": 301.2, "cpu_seconds": 2104.9, "peak_memory_mib": 790.1
          },
          "set_aside": null,
          "message": "MadGraph exited with status 1"
        },
        {
          "run_id": "20261023T020000Z-b81d07c3",
          "status": "done",
          "started": "2026-10-23T02:00:00+00:00",
          "host": "node01",
          "finished": "2026-10-23T02:20:00+00:00",
          "usage": {
            "wall_seconds": 1203.4, "cpu_seconds": 9012.7, "peak_memory_mib": 812.5
          },
          "set_aside": null,
          "message": null
        }
      ]
    }

Each path in the file is relative to a directory that the file names
beside it, its root: ``"project"``, ``"job"`` or ``"task"``
(:attr:`Task.root_dirs`). The task makes each path full when it reads its
record (:attr:`Task.record`). The top-level keys are:

``schema``
    The layout version of the file (:mod:`omphjc.projects.record_file`).
``process``, ``job_id``
    The job of the task: the name of its process and its job number, as the
    ``job.json`` of the job has them. A project finds the job from these two
    values (:meth:`omphjc.projects.MCProduction.job`).
``identity``
    The stage, the tool and the tag of the task
    (:class:`~omphjc.jobs.identity.TaskIdentity`). The directory of the task
    is named after them.
``settings``
    What the task was made with: the fields of its class, such as the event
    count of a generation or the time limit of its program
    (:meth:`Task.settings`). A job makes the task again from them
    (:meth:`omphjc.jobs.Job.get_task`).
``parameters``
    What fixes the files of the task apart from its inputs, including the
    seed when the task uses one (:meth:`Task.parameters`). A later request
    compares its own parameters with these to decide whether the result can
    be kept. A setting that does not change the files, such as the time
    limit, is not among them.
``inputs``
    The files that the task read, by the name of the input
    (:attr:`Task.requires`). The mapping is empty for a task without an input.
``accepted``
    The inputs whose changed files the task was kept for, by name. The
    mapping is empty when no change was accepted.
``result``
    What the task made (:class:`RunResult`). It is ``null`` unless the latest
    run is done.
``runs``
    The runs of the task, oldest first.

**The result.** ``outputs`` holds the files the task made, under the names
its class gives them. The next task reads the output named ``events``. Each
output has:

- its ``root`` and its ``path`` relative to that root;
- ``n_bytes``, its size in bytes;
- the ``fingerprint`` of its content, which names the format of the file
  (:class:`~omphjc.jobs.task_file.TaskFile`).

The fingerprint of a card, such as a run card, is that of its settings as
its program reads them (:class:`~omphjc.formats.card.Card`), so two cards that
differ only in comments and layout have one fingerprint.

``metadata`` is what is known about the task and the sample it made. The
class of the task chooses its keys. A task that makes events gives their
number, ``n_events``.

**The runs.** Repeating a task with the same parameters adds a run to the
record. This happens after a failure, an interruption or the loss of an
output. A run with other parameters, or under ``force``, starts a new record
with one run, and the logs of the earlier runs are removed.

The programs of a run write their output to a log of its own,
``logs/<run_id>.log`` in the directory of the task (:meth:`Task.log_path`).
The file is missing when no program of the run started.

The status of the previous run tells why a task was repeated: that run
failed, was interrupted, or was ``"done"`` and an output went missing
afterwards.

Each run has these keys:

``run_id``
    The start time of the run in UTC, followed by eight random hexadecimal
    digits. The IDs of a task's runs therefore sort by start time.
``status``
    How the run ended: ``"running"``, ``"done"``, ``"failed"`` or
    ``"interrupted"`` (:class:`RunStatus`). A run is ``"failed"`` when its
    program or omphjc failed. It is ``"interrupted"`` when a signal ended
    it, and ``message`` then names the signal. A run that a killed process
    left ``"running"`` is marked ``"interrupted"`` when the next run starts.
    Its ``message`` then says that it was still recorded as running.
``started``, ``finished``
    The times at which the run started and ended, in UTC. ``finished`` is
    ``null`` for a run whose end was not recorded.
``host``
    The name of the machine the run was on.
``usage``
    What the run took, by name. The mapping is empty for a run whose end
    was not recorded.

    - ``wall_seconds`` is the time from the clearing of the directory of
      the task to its sealing.
    - ``cpu_seconds`` and ``peak_memory_mib`` are the CPU time and the peak
      memory, in MiB, of the processes of its programs. A value that the
      platform does not report is left out.
``set_aside``
    The folder into which the run moved files, relative to the job
    directory. A run first clears the paths that it writes. It deletes a
    file there only when it can confirm that an earlier run of the task
    made the file and nobody changed it since (:mod:`omphjc.stamps`). It
    moves any other file into a new folder under ``omphjc-set-aside/`` in
    the directory of the task. The folder is recorded when it is made. The
    value is ``null`` when the run moved nothing.
``message``
    Text about how the run ended. The value is ``null`` for a run that is
    running or done.

    - For a failed run, it is the error.
    - For a run that a signal ended, it names the signal.
    - For a run that a killed process left ``"running"``, it says that the
      run was still recorded as running when the next run started.

**The inputs.** Each input holds the name of the ``task`` that made its
file, where the task read the file, its size and its fingerprint, as an
output does. The ``task`` of an input given by its path, such as a detector
card, is ``null``.

A file in the project is read where it is. A file from outside the project
is read from its copy or its link in the directory of the task
(:attr:`Task.link_inputs`). Every file that a task reads is therefore in the
project, and its path is written relative to the nearest root
(:meth:`Task.rooted_path`). The record of a shower holds::

    "inputs": {
      "events": {
        "task": "generate-madgraph",
        "root": "job",
        "path": "generate-madgraph/HToBB/Events/run_01/unweighted_events.lhe.gz",
        "n_bytes": 12345678,
        "fingerprint": "lhe-v1:<sha256>"
      }
    }

A later request compares the fingerprint of the file of each input with
the recorded one, as it compares the parameters. The task, the path and the
size are not compared.

An entry of ``accepted`` is added when the task was kept for another file of
an input than the one it read (:meth:`Task.run`). It holds the
``fingerprint`` of that file and the time of the acceptance,
``accepted_at``. A further run of the task clears the mapping.

**Making a record.** These methods of :class:`TaskRecord` return a new
record:

- :meth:`TaskRecord.running` starts the record of a task.
- :meth:`TaskRecord.rerun` adds a run to it.
- :meth:`TaskRecord.with_accepted_inputs` records an acceptance.
- :meth:`TaskRecord.with_set_aside` records the set-aside folder of the
  latest run.
- :meth:`TaskRecord.failed`, :meth:`TaskRecord.interrupted` and
  :meth:`TaskRecord.done` record how the latest run ended, with what it
  used. ``done`` also stores the result that :meth:`Task.run_protocol`
  returned. The outputs of that result are stored without their format,
  as ``task.json`` keeps them.

**Record and status.** A record only says how each run of the task ended.
Whether the task is done at this moment also depends on its output files,
because they may have been deleted or changed since. The status of a task
(:attr:`Task.status`, a :class:`TaskStatus`) takes the record and the files
into account. A task whose latest run is done has :attr:`TaskStatus.DONE`
only while its outputs are intact.
"""

import os
import secrets
import shutil
import socket
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timezone
from enum import Enum
from functools import cached_property
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar, get_type_hints

from omphjc.comparison import Difference
from omphjc.formats.file_content import FileContent
from omphjc.jobs.identity import JobIdentity, TaskIdentity
from omphjc.jobs.task_file import TaskFile
from omphjc.programs import Program, ProgramSession, find_program
from omphjc.projects.mc_production import MCProduction
from omphjc.projects.record_file import RecordFile, RecordFileError
from omphjc.safe_paths import (
    NameRule,
    inside,
    normalize_path,
    remove_inside,
    require_file,
)
from omphjc.schema import Schema, as_json_value, convert
from omphjc.stages import Stage
from omphjc.stamps import (
    COMPACT_UTC_FORMAT,
    clear_artifacts,
    present_artifacts,
    read_stamp,
    seal,
    write_stamp,
)

if TYPE_CHECKING:
    from omphjc.jobs.job import Job

_RUN_ID_RANDOM_BYTES = 4
"""Random bytes in a run ID, written as twice as many hexadecimal digits."""


@dataclass(frozen=True)
class RunResult:
    """The outputs and the metadata that a run of a task made.

    Parameters
    ----------
    outputs : dict[str, TaskFile]
        The files that the run made, by the name of the output, each with its
        size and its fingerprint. The events of the run are the output named
        :data:`EVENTS_OUTPUT`. A run that makes no events has no such output.
    metadata : dict
        What is known about the run and the sample it made, as JSON values.
        The class of the task chooses the keys. A run that makes events
        gives their number as ``n_events``.
    """

    outputs: dict[str, TaskFile] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_record(self) -> dict[str, Any]:
        """Return the outputs and the metadata as ``task.json`` holds them."""
        return {
            "outputs": {
                name: output.as_record() for name, output in self.outputs.items()
            },
            "metadata": self.metadata,
        }

    @classmethod
    def from_record(cls, record: Mapping[str, Any], task: str) -> "RunResult":
        """Return the result that `record` holds, made by the task `task`.

        The paths of the outputs are kept as written, each with its root
        (:meth:`TaskRecord.resolved` makes them full). The outputs have no
        format: the task that reads one gives it.

        Raises
        ------
        ValueError
            If an output has no size, no fingerprint, no root or a path that
            leaves its root (:meth:`TaskFile.from_record`).
        """
        outputs = {
            name: TaskFile.from_record(output, task)
            for name, output in record["outputs"].items()
        }
        return cls(outputs=outputs, metadata=record["metadata"])


class RunStatus(str, Enum):
    """How a run of a task ended, or that it is still running.

    A status is written to ``task.json`` as its value, such as ``"done"``.
    """

    RUNNING = "running"
    """The run has started, and its end is not recorded."""
    DONE = "done"
    """The run made the files of the task."""
    FAILED = "failed"
    """The program of the run, or omphjc, failed."""
    INTERRUPTED = "interrupted"
    """A signal ended the run, or a later run found it left running."""


@dataclass(frozen=True, kw_only=True)
class TaskRun:
    """One run of a task.

    The module docstring describes the fields.
    """

    run_id: str
    status: RunStatus
    started: str
    host: str
    finished: str | None = None
    usage: dict[str, float] = field(default_factory=dict)
    set_aside: str | None = None
    message: str | None = None

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "TaskRun":
        """Return the run that `record` describes, as ``task.json`` holds it.

        Raises
        ------
        ValueError
            If the status of the run is not a value of :class:`RunStatus`.
        """
        try:
            status = RunStatus(record["status"])
        except ValueError:
            values = [repr(status.value) for status in RunStatus]
            expected = f"{', '.join(values[:-1])} or {values[-1]}"
            raise ValueError(
                f"the status of a run must be {expected}, got {record['status']!r}"
            ) from None
        return cls(**{**record, "status": status})

    @classmethod
    def started_now(cls) -> "TaskRun":
        """Record a run that starts now on this host, with a new run ID."""
        start_time = datetime.now(timezone.utc)
        random_digits = secrets.token_hex(_RUN_ID_RANDOM_BYTES)
        return cls(
            run_id=f"{start_time.strftime(COMPACT_UTC_FORMAT)}-{random_digits}",
            status=RunStatus.RUNNING,
            started=start_time.isoformat(timespec="seconds"),
            host=socket.gethostname(),
        )

    def ended_now(
        self,
        status: RunStatus,
        *,
        usage: dict[str, float],
        message: str | None = None,
    ) -> "TaskRun":
        """Record that the run ended now with `status`.

        The run keeps what was recorded while it ran: its ID, its start time,
        its host and its set-aside folder. `usage` and `message` hold what the
        module docstring describes.
        """
        return replace(
            self, status=status, finished=timestamp(), usage=usage, message=message
        )


@dataclass(frozen=True)
class AcceptedInput:
    """A file of an input that a task was kept for although it read another.

    Parameters
    ----------
    fingerprint : str
        The fingerprint of the file that the task was kept for.
    accepted_at : str
        The time of the acceptance, in the format of :func:`timestamp`.
    """

    fingerprint: str
    accepted_at: str


class TaskRecordError(RecordFileError):
    """A ``task.json`` that cannot be read as the record of its task.

    Unless the error is given another remedy, the message ends with the likely
    cause and the ways to go on:

    - The cause: the file was changed after omphjc wrote it, or another version
      of omphjc wrote it.
    - The ways to go on: restore the file, or remove it and run the task again.
    """

    def __init__(self, path: Path, problem: str, remedy: str | None = None) -> None:
        if remedy is None:
            remedy = (
                "The file was changed after omphjc wrote it, or another version "
                "of omphjc wrote it. Restore the file, or remove it and run the "
                "task again."
            )
        super().__init__(path, problem, remedy)


@dataclass(frozen=True)
class TaskRecord(RecordFile):
    """The record of one task, which ``task.json`` holds.

    The module docstring describes the fields.

    Raises
    ------
    ValueError
        If the record has no run. If it holds a result while its latest run
        is not done, or no result while that run is done. If it holds an
        accepted input while its latest run is not done.
    """

    file_name: ClassVar[str] = "task.json"
    schema_version: ClassVar[int] = 9
    read_error: ClassVar[type[RecordFileError]] = TaskRecordError

    process: str
    job_id: int
    identity: TaskIdentity
    settings: dict[str, Any]
    parameters: dict[str, Any]
    runs: tuple[TaskRun, ...]
    result: RunResult | None = None
    inputs: dict[str, TaskFile] = field(default_factory=dict)
    accepted: dict[str, AcceptedInput] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.runs:
            raise ValueError(
                "the record lists no run, and a task record lists at least the run "
                "that made it"
            )
        status = self.latest_run.status.value
        if self.is_done and self.result is None:
            raise ValueError(
                f"the latest run is {status!r}, so the record should hold the "
                "result of that run, but it holds none"
            )
        if not self.is_done and self.result is not None:
            raise ValueError(
                f"the latest run is {status!r}, so the record should hold no "
                "result, but it holds one"
            )
        accepted_names = [repr(input_name) for input_name in self.accepted]
        if not self.is_done and accepted_names:
            raise ValueError(
                f"the latest run is {status!r}, so no input should hold an "
                f"acceptance, but {' and '.join(accepted_names)} "
                f"{'holds' if len(accepted_names) == 1 else 'hold'} one"
            )

    @property
    def latest_run(self) -> TaskRun:
        """The latest run of the task."""
        return self.runs[-1]

    @property
    def is_done(self) -> bool:
        """Whether the latest run of the task is done."""
        return self.latest_run.status is RunStatus.DONE

    @property
    def input_fingerprints(self) -> dict[str, str]:
        """The fingerprint of the file of each input that the task read, by name."""
        return {
            input_name: input_file.fingerprint
            for input_name, input_file in self.inputs.items()
            if input_file.fingerprint is not None
        }

    @property
    def outputs(self) -> dict[str, TaskFile]:
        """The outputs of the task, under the names its class gives them.

        Raises
        ------
        ValueError
            If the latest run is not done.
        """
        return self._done_result().outputs

    @property
    def metadata(self) -> dict[str, Any]:
        """What is known about the task and the sample it made.

        Raises
        ------
        ValueError
            If the latest run is not done.
        """
        return self._done_result().metadata

    def as_record(self) -> dict[str, Any]:
        """Return the content of the record as a mapping of JSON values."""
        return {
            "process": self.process,
            "job_id": self.job_id,
            "identity": asdict(self.identity),
            "settings": self.settings,
            "parameters": self.parameters,
            "inputs": {
                input_name: {"task": input_file.task, **input_file.as_record()}
                for input_name, input_file in self.inputs.items()
            },
            "accepted": {
                input_name: asdict(accepted_input)
                for input_name, accepted_input in self.accepted.items()
            },
            "result": None if self.result is None else self.result.as_record(),
            "runs": [asdict(run) for run in self.runs],
        }

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "TaskRecord":
        """Return the task record that `record` describes.

        The paths are kept as written, each with its root (:meth:`resolved`
        makes them full).

        Raises
        ------
        ValueError
            If the record has no run. If a file has no size, no fingerprint
            or no root, or a path that leaves its root.
        """
        values = dict(record)
        identity = TaskIdentity(**values.pop("identity"))
        runs = tuple(TaskRun.from_record(run) for run in values.pop("runs", ()))
        result = values.pop("result")
        inputs = {
            input_name: TaskFile.from_record(input_file, input_file["task"])
            for input_name, input_file in values.pop("inputs").items()
        }
        accepted = {
            input_name: AcceptedInput(**accepted_input)
            for input_name, accepted_input in values.pop("accepted").items()
        }
        return cls(
            identity=identity,
            **values,
            runs=runs,
            result=(
                None if result is None else RunResult.from_record(result, identity.name)
            ),
            inputs=inputs,
            accepted=accepted,
        )

    @classmethod
    def read(cls, path: Path) -> "TaskRecord":
        """Return the record in the file `path`, the ``task.json`` of a task.

        Raises
        ------
        TaskRecordError
            If :meth:`omphjc.projects.record_file.RecordFile.read` refuses the file, or
            if the directory of `path` is not named after the task that the
            record identifies.
        """
        record = super().read(path)
        if record.identity.name != path.parent.name:
            raise TaskRecordError(
                path,
                f"is the record of the task {record.identity.name}, but its "
                f"directory is named {path.parent.name}",
                f"Name the directory {record.identity.name} again, or remove it.",
            )
        return record

    @classmethod
    def running(
        cls,
        job_identity: JobIdentity,
        identity: TaskIdentity,
        settings: dict[str, Any],
        parameters: dict[str, Any],
        inputs: dict[str, TaskFile],
    ) -> "TaskRecord":
        """Start the record of the task `identity` of the job `job_identity`."""
        return cls(
            job_identity.process,
            job_identity.job_id,
            identity,
            settings,
            parameters,
            (TaskRun.started_now(),),
            inputs=inputs,
        )

    def rerun(self) -> "TaskRecord":
        """Record that the task runs again.

        A latest run that is still ``running`` was left by a killed process.
        It becomes ``interrupted``, and its message says that it was still
        recorded as running when this run started. The new run has no result
        yet, and no input holds an acceptance.
        """
        earlier_runs = self.runs
        if self.latest_run.status is RunStatus.RUNNING:
            abandoned_run = replace(
                self.latest_run,
                status=RunStatus.INTERRUPTED,
                message="still recorded as running when the next run started",
            )
            earlier_runs = (*self.runs[:-1], abandoned_run)
        runs = (*earlier_runs, TaskRun.started_now())
        return replace(self, runs=runs, result=None, accepted={})

    def with_accepted_inputs(
        self, input_fingerprints: Mapping[str, str]
    ) -> "TaskRecord":
        """Record that the task is kept for the changed inputs of `input_fingerprints`.

        `input_fingerprints` holds the current fingerprint of each input, by
        the name of the input. An input that is not kept for its fingerprint
        (:meth:`is_input_kept_for`) is accepted for it, with the time of the
        acceptance. The acceptance replaces an earlier one of that input. The
        other inputs are left as they are.
        """
        accepted_at = timestamp()
        accepted = dict(self.accepted)
        for input_name in self.inputs:
            fingerprint = input_fingerprints[input_name]
            if not self.is_input_kept_for(input_name, fingerprint):
                accepted[input_name] = AcceptedInput(fingerprint, accepted_at)
        return replace(self, accepted=accepted)

    def is_kept_for(self, input_fingerprints: Mapping[str, str]) -> bool:
        """Whether the task is kept for inputs with the given fingerprints.

        `input_fingerprints` holds the fingerprint of each input, by the name
        of the input. Each must be the one that the task read or the one that
        it was accepted for.
        """
        return input_fingerprints.keys() == self.inputs.keys() and all(
            self.is_input_kept_for(input_name, fingerprint)
            for input_name, fingerprint in input_fingerprints.items()
        )

    def is_input_kept_for(self, input_name: str, fingerprint: str) -> bool:
        """Whether the task is kept for the file with `fingerprint` as `input_name`.

        It must be the file that the task read or the one that it was
        accepted for.
        """
        accepted_input = self.accepted.get(input_name)
        return fingerprint == self.inputs[input_name].fingerprint or (
            accepted_input is not None and accepted_input.fingerprint == fingerprint
        )

    def with_set_aside(self, set_aside: str) -> "TaskRecord":
        """Record the set-aside folder of the latest run.

        The module docstring describes the folder, under ``set_aside``.

        Parameters
        ----------
        set_aside : str
            The folder, relative to the job directory.
        """
        run = replace(self.latest_run, set_aside=set_aside)
        return replace(self, runs=(*self.runs[:-1], run))

    def failed(self, message: str, *, usage: dict[str, float]) -> "TaskRecord":
        """Record that the latest run failed.

        Parameters
        ----------
        message : str
            The error that ended the run.
        usage : dict[str, float]
            What the run used before it failed
            (:meth:`omphjc.programs.ProgramUsage.as_record`).
        """
        run = self.latest_run.ended_now(RunStatus.FAILED, usage=usage, message=message)
        return replace(self, runs=(*self.runs[:-1], run))

    def interrupted(self, message: str, *, usage: dict[str, float]) -> "TaskRecord":
        """Record that a signal interrupted the latest run.

        Parameters
        ----------
        message : str
            What interrupted the run, such as ``"terminated by signal 15"``.
        usage : dict[str, float]
            What the run used before it was interrupted
            (:meth:`omphjc.programs.ProgramUsage.as_record`).
        """
        run = self.latest_run.ended_now(
            RunStatus.INTERRUPTED, usage=usage, message=message
        )
        return replace(self, runs=(*self.runs[:-1], run))

    def done(self, result: RunResult, *, usage: dict[str, float]) -> "TaskRecord":
        """Record that the latest run is done and made `result`.

        Parameters
        ----------
        result : RunResult
            What the run made. The record holds its outputs without their
            format, as ``task.json`` does. It therefore equals the record
            that is read back from the file.
        usage : dict[str, float]
            What the run used: its wall time, and the CPU time and peak memory
            of its programs (:meth:`omphjc.programs.ProgramUsage.as_record`).
        """
        outputs = {
            name: replace(output, format=None)
            for name, output in result.outputs.items()
        }
        run = self.latest_run.ended_now(RunStatus.DONE, usage=usage)
        return replace(
            self,
            runs=(*self.runs[:-1], run),
            result=replace(result, outputs=outputs),
        )

    def current_status(self) -> "tuple[TaskStatus, str]":
        """Return the status of the task now, with its output files validated.

        The record says how the latest run ended. The output files may have
        been deleted or changed since, so the status is:

        - not done, when the latest run is not done;
        - done, when every output file has the size in the record;
        - missing output, when an output file is not there;
        - changed, when an output file has another size. A changed file
          counts before a missing one.

        Returns
        -------
        tuple[TaskStatus, str]
            The status, and a clause that names the output that is missing,
            or the output of another size with the size found and the size
            recorded. The clause is empty for the other statuses.
        """
        if not self.is_done:
            return TaskStatus.NOT_DONE, ""
        status, detail = TaskStatus.DONE, ""
        for output in self.outputs.values():
            try:
                n_bytes = output.path.stat().st_size
            except FileNotFoundError:
                status, detail = TaskStatus.MISSING_OUTPUT, f"{output.path} is missing"
                continue
            if n_bytes != output.n_bytes:
                status = TaskStatus.CHANGED
                detail = (
                    f"{output.path} holds {n_bytes} bytes, not the "
                    f"{output.n_bytes} the {self.identity.name} task recorded"
                )
                break
        return status, detail

    def resolved(self, resolved_path: Callable[[str, Path], Path]) -> "TaskRecord":
        """Return the record with the full path of each file.

        ``task.json`` keeps each path relative to a root that it names, and
        `resolved_path` makes the full path from the two, as
        :meth:`Task.resolved_path` does.
        """
        return self._with_files(lambda task_file: task_file.resolved(resolved_path))

    def rooted(self, rooted_path: Callable[[Path], tuple[str, Path]]) -> "TaskRecord":
        """Return the record as ``task.json`` keeps it.

        Each path is relative to a root that the record names beside it.
        `rooted_path` gives the two for a full path, as
        :meth:`Task.rooted_path` does.

        Raises
        ------
        ValueError
            If `rooted_path` refuses a path.
        """
        return self._with_files(lambda task_file: task_file.rooted(rooted_path))

    def _with_files(self, convert: Callable[[TaskFile], TaskFile]) -> "TaskRecord":
        """Return the record with each of its files converted by `convert`."""
        inputs = {
            input_name: convert(input_file)
            for input_name, input_file in self.inputs.items()
        }
        result = self.result
        if result is not None:
            outputs = {name: convert(output) for name, output in result.outputs.items()}
            result = replace(result, outputs=outputs)
        return replace(self, inputs=inputs, result=result)

    def _done_result(self) -> RunResult:
        """Return the result of a record whose latest run is done."""
        if self.result is None:
            raise ValueError(
                "The task record has no result: its latest run has status "
                f"{self.latest_run.status.value!r}"
            )
        return self.result


LOGS_DIR = "logs"
"""The directory, in a task's directory, that holds the log of each run."""


class TaskStatus(Enum):
    """The state of a task, judged from its record and its output files."""

    NOT_DONE = "not done"
    """The task has no record, or its record does not say done."""
    MISSING_OUTPUT = "missing output"
    """The task is recorded as done and one of its outputs is not on disk."""
    CHANGED = "changed"
    """The task is recorded as done and one of its outputs has another size
    than recorded."""
    DONE = "done"
    """The task is recorded as done and each output has its recorded size."""


class TerminationError(RuntimeError):
    """The process received a termination signal."""


class ReplacedRunError(RuntimeError):
    """A newer run of the task started before this one ended.

    The end of this run is then not recorded.
    """


class ProgramNotFoundError(FileNotFoundError):
    """The program that a task runs cannot be found.

    The message names the task and the program, and says how to install the
    program or give its path.

    Parameters
    ----------
    task_name : str
        The name of the task, such as ``"simulate-delphes"``.
    program : Program
        The program, with the software that provides it.
    program_path : Path or None
        The path that the task was given for the program, or ``None`` when
        the program was looked for on PATH.
    """

    def __init__(
        self, task_name: str, program: Program, program_path: Path | None
    ) -> None:
        self.task_name = task_name
        self.program = program
        self.program_path = program_path
        super().__init__(self.message("program_path"))

    def message(self, path_option: str) -> str:
        """Return the message, with `path_option` as the way to give the path.

        `path_option` is the setting or the command-line option that holds
        the path of the program, such as ``"program_path"`` or
        ``"--delphes-root"``.
        """
        program = self.program
        needs = f"{self.task_name} needs {program.name}"
        if self.program_path is not None:
            return (
                f"{needs}, but {self.program_path} does not exist. Correct "
                f"{path_option}, or leave it out to use the {program.name} on PATH."
            )
        return (
            f"{needs}, which is not on PATH. Install {program.software} "
            f"({program.installation}), or give the path of {program.name} with "
            f"{path_option}."
        )


# What ends a run without its program or omphjc failing.
_INTERRUPTIONS = (TerminationError, KeyboardInterrupt)

# The names of the fields of a task that are not settings: its job; its tag,
# which is a part of its identity; the tasks it names for its inputs, which
# the record holds in its inputs; the files of its inputs, which prepare sets;
# and the files of its outputs, which the task works out when it is made.
_NON_SETTING_FIELD_NAMES = ("job", "tag", "upstream", "_inputs", "_outputs")


class TaskInput(Schema):
    """A file or a directory that a task reads.

    This is the base class. A class states each input as an object of a
    subclass, such as :class:`UpstreamInput`.
    """

    def validate(self) -> None:
        if type(self) is TaskInput:
            raise TypeError(
                "TaskInput is a base class. Use UpstreamInput or PathInput."
            )


class UpstreamInput(TaskInput):
    """An input that is an output of an upstream task.

    It names the class of the task that makes the file and the name that
    task gives the file, as in ``UpstreamInput(task=ShowerTask, name="events")``.
    When a task is made, its input is bound to the only task of that class in
    its job, unless the task names another (:attr:`Task.upstream`). The file
    is the one that the upstream task recorded under that name.

    Parameters
    ----------
    task : type[Task]
        The class of the task that makes the file. It can be a family, such
        as :class:`omphjc.tasks.ShowerTask` for a shower with any tool.
    name : str
        The name of the file in that task, a key of what it produces
        (:meth:`Task.produces`).
    """

    task: "type[Task]"
    name: str


class PathInput(TaskInput):
    """An input given by its path, such as a file that the configuration names.

    The task finds the file when it runs: at the path that
    :attr:`Task.input_paths` gives for the input, or else at the one that its
    class gives (:meth:`Task.default_input_paths`). The task reads the file in
    its format and compares its fingerprint on the next request, as it does
    for an output of an upstream task.

    Parameters
    ----------
    format : type[FileContent]
        The class that reads the file. It gives the file's fingerprint.
    required : bool, optional
        Whether the task needs a file for the input. An input that some
        processes lack, such as a MadSpin card, is not required. Defaults to
        ``True``.
    """

    format: type[FileContent]
    required: bool = True


EVENTS_INPUT = "events"
"""The name of the input that holds the events a task reads."""

EVENTS_OUTPUT = "events"
"""The name of the output that holds the events of a run, which the next stage reads."""


_TaskT = TypeVar("_TaskT", bound="Task")


@dataclass(frozen=True, kw_only=True)
class Task(ABC):
    """One task of a job.

    A task is one piece of the work of a stage, done with one tool, in a
    directory of its own. This is the base class. The tasks that do the same
    work are objects of one subclass, such as
    :class:`omphjc.tasks.PythiaShower` for the showers with Pythia. A
    subclass:

    - states its stage and its tool;
    - states what it reads (:attr:`requires`) and what each run makes
      (:meth:`produces`);
    - holds its settings as fields, each of a type that
      :func:`omphjc.schema.convert` reads;
    - gives its parameters (:meth:`parameters`);
    - names the files that a run writes (:attr:`artifacts`) and carries out
      the work of a run (:meth:`execute`).

    The base class gives every task, whatever its class:

    - its identity and its directory;
    - the files that it reads, which it finds before a run
      (:meth:`prepare`, :attr:`inputs`);
    - the files that it makes, worked out when it is made and fingerprinted
      after a run (:attr:`outputs`);
    - its record, its status and its logs, read from disk each time they
      are asked for;
    - the run of the task and the writing of its record (:meth:`run`).

    A task is made in one of two ways. A caller makes it from its class, its
    job and its settings, as in ``PythiaShower(job, timeout_seconds=600)``. A
    job makes the tasks it finds on disk from their records
    (:meth:`omphjc.jobs.Job.tasks`, :meth:`omphjc.jobs.Job.get_task`),
    each as an object of its own class with the settings it ran with and the
    tasks it read.

    Two tasks are equal when they are of the same class and the same job,
    with the same tag, the same upstream and the same settings.

    Parameters
    ----------
    job : Job
        The job that the task belongs to.
    tag : str or None, optional
        A label that tells the task apart from another task of the same stage
        and tool. Most tasks have none.
    upstream : Mapping[str, str], optional
        The name of the task to read an input from, by the name of the input.
        An input that it leaves out is bound, when the task is made, to the
        only task of the input's upstream class in the job. After that,
        `upstream` names the task of every input.
    input_paths : Mapping[str, Path], optional
        The file to read for an input given by its path (:class:`PathInput`),
        by the name of the input. An input that it leaves out reads the file
        that the class gives (:meth:`default_input_paths`).
    link_inputs : bool, optional
        Whether a run links each file that it reads from outside the project
        into the task directory, in place of copying it there
        (:meth:`run_protocol`). Defaults to ``False``.
    timeout_seconds : float or None, optional
        The time limit of the programs of a run. ``None`` sets no limit.
    program_path : Path or None, optional
        The file of the task's program. By default the program is looked up
        on PATH.

    Raises
    ------
    ValueError
        If `upstream` names a task for something that is not an input of the
        task. If an input that `upstream` leaves out has no task of its class
        in the job, or several. The message then says what to run or to name.
        If the path of an output leaves the directory of the task.
    """

    stage: ClassVar[Stage]
    """The stage that the task belongs to."""

    tool: ClassVar[str]
    """The name of the tool that the task uses and is named after, such as
    ``"pythia"``."""

    requires: ClassVar[Mapping[str, TaskInput]] = {}
    """What every task of the class reads, by the name of the input."""

    program: ClassVar[Program | None] = None
    """The program that a run starts, or ``None`` for a task that starts none."""

    placed_inputs_dir: ClassVar[str] = "inputs"
    """The folder of the task directory that holds the input files copied or
    linked from outside the project."""

    job: "Job" = field(kw_only=False)
    tag: str | None = None
    upstream: Mapping[str, str] = field(default_factory=dict)
    input_paths: Mapping[str, Path] = field(default_factory=dict)
    link_inputs: bool = False
    timeout_seconds: float | None = None
    program_path: Path | None = None

    _inputs: dict[str, TaskFile] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _outputs: dict[str, TaskFile] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        upstream_names = self._input_names(UpstreamInput)
        unknown_names = sorted(set(self.upstream) - set(upstream_names))
        if unknown_names:
            reads = f"the inputs {upstream_names}" if upstream_names else "no input"
            raise ValueError(
                f"The {self.name} task reads {reads}, but its upstream names a "
                f"task for {unknown_names}. Leave those out of upstream."
            )
        path_names = self._input_names(PathInput)
        unknown_paths = sorted(set(self.input_paths) - set(path_names))
        if unknown_paths:
            reads = (
                f"the inputs {path_names} by their paths"
                if path_names
                else "no input by its path"
            )
            raise ValueError(
                f"The {self.name} task reads {reads}, but its input_paths names "
                f"{unknown_paths}. Leave those out of input_paths."
            )
        input_paths = {name: Path(path) for name, path in self.input_paths.items()}
        object.__setattr__(self, "input_paths", input_paths)
        upstream = dict(self.upstream)
        for input_name, task_input in self.requires.items():
            if isinstance(task_input, UpstreamInput) and input_name not in upstream:
                upstream[input_name] = self._only_task_of(input_name, task_input).name
        object.__setattr__(self, "upstream", upstream)
        object.__setattr__(self, "_outputs", self.produces())

    @cached_property
    def identity(self) -> TaskIdentity:
        """The stage, the tool and the tag of the task."""
        return TaskIdentity(self.stage.name, self.tool, self.tag)

    @property
    def name(self) -> str:
        """The name of the task in its job (:attr:`TaskIdentity.name`)."""
        return self.identity.name

    @property
    def project_dir(self) -> Path:
        """The directory of the project of the task."""
        return self.job.project_dir

    @property
    def job_dir(self) -> Path:
        """The directory of the job of the task."""
        return self.job.job_dir

    @cached_property
    def task_dir(self) -> Path:
        """The directory of the task, which holds its record, its logs and its files.

        The job places its tasks (:meth:`omphjc.jobs.Job.task_dir`).
        """
        return self.job.task_dir(self.identity)

    @property
    def root_dirs(self) -> dict[str, Path]:
        """The directories that a path in the record of the task is relative to.

        Each has a name, which ``task.json`` writes beside the path: ``"project"``,
        ``"job"`` and ``"task"``. A class of task can add a directory.
        """
        return {"project": self.project_dir, "job": self.job_dir, "task": self.task_dir}

    def get_root_dir(self, name: str) -> Path:
        """Return the root directory named `name` (:attr:`root_dirs`).

        Raises
        ------
        ValueError
            If the task has no root directory of that name. The message
            lists the names that it has.
        """
        root_dirs = self.root_dirs
        if name not in root_dirs:
            names = [f'"{root_name}"' for root_name in root_dirs]
            raise ValueError(
                f'The {self.name} task has no root directory named "{name}". '
                f"Its roots are {', '.join(names[:-1])} and {names[-1]}."
            )
        return root_dirs[name]

    def resolved_path(self, root: str, path: Path) -> Path:
        """Return the full path of `path`, a path relative to the root `root`.

        Raises
        ------
        ValueError
            If the task has no root directory named `root`.
        """
        return self.get_root_dir(root) / path

    def rooted_path(self, path: Path) -> tuple[str, Path]:
        """Return the root nearest to `path` and `path` relative to it.

        `path` is made absolute and its ``..`` components are removed as
        text first. Symbolic links are kept. A path in the directory of the
        task is relative to ``"task"``, and one elsewhere in the job to
        ``"job"``.

        Raises
        ------
        ValueError
            If `path` is in none of the root directories.
        """
        absolute_path = Path(os.path.normpath(path.absolute()))
        containing = [
            (root, root_dir)
            for root, root_dir in self.root_dirs.items()
            if absolute_path.is_relative_to(root_dir)
        ]
        if not containing:
            raise ValueError(
                f"{path} is in none of the directories that the record of the "
                f"{self.name} task can name: {self.root_dirs}"
            )
        root, root_dir = max(containing, key=lambda pair: len(pair[1].parts))
        return root, absolute_path.relative_to(root_dir)

    @cached_property
    def record_path(self) -> Path:
        """The file of the record of the task, ``task.json`` in its directory."""
        return self.task_dir / TaskRecord.file_name

    @property
    def record(self) -> TaskRecord | None:
        """The record of the task as it is on disk, or ``None`` when it has none.

        Raises
        ------
        ValueError
            If the ``task.json`` of the task cannot be read as a record, or
            names another job (:meth:`omphjc.jobs.Job.get_task_record`). If it is
            the record of another task: one with another stage, tool or tag
            that has the same name, and so the same directory.
        """
        if not self.record_path.is_file():
            return None
        record = self.job.get_task_record(self.name)
        if record.identity != self.identity:
            raise ValueError(
                f"{self.record_path} is the record of another task named "
                f"{self.name}: expected {self.identity}, got {record.identity}. "
                "Give one of the two tasks another tag."
            )
        return record.resolved(self.resolved_path)

    @property
    def status(self) -> TaskStatus:
        """Whether the task is done now, with its output files validated.

        A task without a record is not done. Otherwise the status is the one
        its record gives (:meth:`TaskRecord.current_status`).
        """
        record = self.record
        return TaskStatus.NOT_DONE if record is None else record.current_status()[0]

    @property
    def latest_log(self) -> Path:
        """The log of the latest run of the task.

        Raises
        ------
        ValueError
            If the task has no record, and so no run.
        """
        record = self.record
        if record is None:
            raise ValueError(f"The {self.name} task in {self.task_dir} has no run")
        return self.log_path(record.latest_run.run_id)

    def log_path(self, run_id: str) -> Path:
        """Return the log of run `run_id`, ``logs/<run_id>.log`` in the directory.

        The file exists once a program of the run has written to it.

        Raises
        ------
        ValueError
            If `run_id` is not a plain name.
        """
        return inside(self.task_dir, LOGS_DIR, f"{run_id}.log")

    def remove_logs(self, log_paths: Iterable[Path]) -> None:
        """Remove the logs `log_paths` of the task.

        Only regular files are removed, and nothing else in the directory of
        the logs is touched.
        """
        logs = [path for path in log_paths if path.is_file() and not path.is_symlink()]
        remove_inside(self.task_dir / LOGS_DIR, logs)

    @abstractmethod
    def parameters(self) -> dict[str, Any]:
        """Return what fixes the files of the task, as JSON values.

        A later request compares its parameters with these to decide whether
        the result can be kept. They hold the seed of the job when the task
        uses it. They leave out the files that the task reads, which
        :meth:`run` records and compares by their fingerprints.
        """

    def validate(self) -> None:
        """Refuse a request that the task cannot run.

        :meth:`run` calls the method after :meth:`prepare`, so the method can
        read :attr:`inputs`. Nothing is recorded or removed before the call,
        so a refused request leaves the task as it was. The base class refuses
        a time limit that is not positive and a program that cannot be found
        (:meth:`find_program`). A class adds its own refusals, such as a card
        that cannot be read, and calls the method of its base class.

        Raises
        ------
        ValueError
            If `timeout_seconds` is not positive.
        ProgramNotFoundError
            If the program of the task cannot be found.
        """
        if self.timeout_seconds is not None and self.timeout_seconds <= 0:
            raise ValueError(
                f"timeout_seconds must be positive, got {self.timeout_seconds}"
            )
        if self.program is not None:
            self.find_program()

    def find_program(self) -> Path:
        """Return the file of the program that a run starts.

        It is `program_path` when that is given, and the program on PATH
        otherwise.

        Raises
        ------
        ValueError
            If the class starts no program.
        ProgramNotFoundError
            If `program_path` is not a file, or PATH has no program of that
            name.
        """
        if self.program is None:
            raise ValueError(f"{type(self).__name__} starts no program")
        try:
            return find_program(
                self.program.name, self.program_path, description=self.program.name
            )
        except FileNotFoundError:
            raise ProgramNotFoundError(
                self.name, self.program, self.program_path
            ) from None

    def produces(self) -> dict[str, TaskFile]:
        """Return what every run of the task makes, by the name of the output.

        A class writes the method, as it states :attr:`requires` for what it
        reads. It gives each output with the class that reads the file and
        the path of the file in the directory of the task (:meth:`_output`)::

            def produces(self) -> dict[str, TaskFile]:
                return {"events": self._output(DelphesROOTFile, "delphes.root")}

        The method is called once, when the task is made, and may use the
        job and the settings of the task. :attr:`outputs` gives what it
        returned. Every run makes every output: a run that leaves one out is
        refused. The base class gives none.
        """
        return {}

    @property
    def outputs(self) -> dict[str, TaskFile]:
        """The files that every run of the task makes, by the name of the output.

        Each one has its absolute path and its format (:meth:`produces`). It
        has no size and no fingerprint until :meth:`run` makes the outputs or
        keeps them. Each one is then as the record of the task holds it, with
        its format.
        """
        return dict(self._outputs)

    def _output(self, format: type[FileContent], path: str) -> TaskFile:
        """Return the output of the task at `path`, read by the class `format`.

        `path` is a POSIX path relative to the directory of the task, such as
        ``"delphes.root"``, as an artifact is (:attr:`artifacts`).

        Raises
        ------
        ValueError
            If `path` leaves the directory of the task.
        """
        return TaskFile(
            task=self.name, path=inside(self.task_dir, *path.split("/")), format=format
        )

    def _recorded_outputs(self, record: TaskRecord) -> dict[str, TaskFile]:
        """Return the outputs that `record`, a record of the task, holds.

        The record gives the path, the size and the fingerprint of each
        output, and the task gives its format (:meth:`produces`).
        """
        return {
            name: replace(record.outputs[name], format=output.format)
            for name, output in self._outputs.items()
            if name in record.outputs
        }

    @property
    def artifacts(self) -> tuple[str, ...]:
        """The files and folders that a run writes in the directory of the task.

        Each one is a POSIX path relative to the directory. A run clears what
        an earlier run left at these paths, and nothing else, and seals them
        when it ends (:meth:`run`). The record and the logs of the task are
        not artifacts. The base class lists none.
        """
        return ()

    @property
    def unconfirmed_artifacts(self) -> tuple[str, ...]:
        """The artifacts that a run moves aside instead of deleting.

        A class lists an artifact here when nothing in it shows that an
        earlier run finished making it. The base class lists none.
        """
        return ()

    def execute(self, programs: ProgramSession) -> None:
        """Carry out the work of one run in the directory of the task.

        A class writes the work of its run here: it writes the files that its
        programs read and starts the programs. It takes the files that the
        task reads from :attr:`inputs`. The method is called when the
        directory is cleared and stamped (:meth:`run`), so it writes only at
        the paths of :attr:`artifacts`.

        Parameters
        ----------
        programs : ProgramSession
            Starts the programs of the run in the directory of the task.
            Their output goes to the log of the run, and together they may
            take the time limit of the task.
        """
        raise NotImplementedError(
            f"{type(self).__name__} does not define execute, the work of its run"
        )

    def metadata(self) -> dict[str, Any]:
        """Return what is known about the run and its sample, as JSON values.

        It is called when the files of the run are made. The class chooses
        the keys, such as the cross section of a generation. The base class
        returns nothing.
        """
        return {}

    def run_protocol(self, programs: ProgramSession) -> RunResult:
        """Carry out one run of the task and return what it made.

        :meth:`run` calls the method when the task has to run, and records
        what it returns. The directory of the task is cleared and stamped by
        then, and :meth:`run` seals it when the method returns or raises. The
        run has these steps:

        1. Copy each input file from outside the project into
           ``inputs/<input name>/`` of the task directory, or link it there
           with :attr:`link_inputs`. :attr:`inputs` gives the file there from
           then on.
        2. Carry out the work of the run (:meth:`execute`).
        3. Check that every output is there (:attr:`outputs`). A run that
           left one out is refused.
        4. Fingerprint each output and give the metadata (:meth:`metadata`).

        A class that carries out its run in another way overrides the method.

        Parameters
        ----------
        programs : ProgramSession
            Starts the programs of the run. :meth:`run` records what they
            used, however the run ends.

        Returns
        -------
        RunResult
            The outputs of the run, each with its fingerprint and its size,
            and the metadata.

        Raises
        ------
        FileNotFoundError
            If the run left out an output. The message names each one.
        ValueError
            If the system cannot make a symbolic link for an input, with
            :attr:`link_inputs`.
        Exception
            Whatever :meth:`execute` raised.
        """
        self._place_inputs()
        self.execute(programs)
        self._validate_outputs()
        return RunResult(outputs=self._fingerprint_outputs(), metadata=self.metadata())

    @contextmanager
    def _opened_run(self, programs: ProgramSession) -> Iterator[Path | None]:
        """Open a run in the directory of the task, and seal the directory at its end.

        The run is carried out inside the block, as in
        ``with self._opened_run(programs) as set_aside_dir:``. When the block
        is entered:

        1. The time limit and the wall time of `programs` start.
        2. What an earlier run left at the paths of :attr:`artifacts` and in
           ``inputs/`` is cleared (:func:`omphjc.stamps.clear_artifacts`).
           What that run sealed and nobody changed is deleted. Anything else
           is moved into a new folder under ``omphjc-set-aside/``.
        3. The directory is stamped with the name of the task and its
           process, unless it has a stamp.

        When the block ends or raises, the artifacts and ``inputs/`` are
        sealed, so that the next run can tell what this run left.

        Yields
        ------
        Path or None
            The folder that the earlier files were moved into, or ``None``
            when nothing was moved.

        Raises
        ------
        StampError
            If the directory holds an artifact but no stamp, or a stamp for
            another task or process. Nothing is changed.
        """
        artifacts = (*self.artifacts, self.placed_inputs_dir)
        details = {"process": self.job.spec.name}
        with programs.opened(self.timeout_seconds):
            set_aside_dir = clear_artifacts(
                self.task_dir,
                artifacts,
                self.name,
                details=details,
                unconfirmed=self.unconfirmed_artifacts,
            )
            if read_stamp(self.task_dir) is None:
                write_stamp(self.task_dir, self.name, details)
            try:
                yield set_aside_dir
            finally:
                seal(self.task_dir, artifacts)

    def settings(self) -> dict[str, Any]:
        """Return the settings the task was made with, as JSON values.

        They are the fields of the task, without its job, its tag and its
        upstream. A path is recorded as a string and a tuple as a list
        (:func:`omphjc.schema.as_json_value`). The record of a task holds
        them, and :meth:`from_record` makes the task again from them.
        """
        return {
            name: as_json_value(getattr(self, name)) for name in self._setting_names()
        }

    @classmethod
    def from_record(cls: type[_TaskT], job: "Job", record: TaskRecord) -> _TaskT:
        """Return the task of this class in `job` that `record` describes.

        The record gives the tag of the task, the settings it was made with
        (:meth:`settings`) and the task it read each input from, which
        becomes its :attr:`upstream`. Each setting is read as a value of the
        type of its field (:func:`omphjc.schema.convert`): a path recorded as
        a string is a :class:`~pathlib.Path` again, and a list a tuple.

        Parameters
        ----------
        job : Job
            The job that the task belongs to.
        record : TaskRecord
            The record of the task.

        Raises
        ------
        ValueError
            If `record` is that of a task of another stage or tool. If its
            settings are not those of the class, or one is not a value of the
            type of its field.
        """
        identity = record.identity
        if (identity.stage, identity.tool) != (cls.stage.name, cls.tool):
            raise ValueError(
                f"{cls.__name__} expects the record of a task with stage "
                f"{cls.stage.name!r} and tool {cls.tool!r}, got the record of "
                f"the {identity.name} task. Use Job.get_task, which "
                "picks the class of a record."
            )
        settings = cls._read_settings(record)
        upstream = {
            input_name: input_file.task
            for input_name, input_file in record.inputs.items()
            if input_file.task is not None
        }
        try:
            return cls(job, tag=identity.tag, upstream=upstream, **settings)
        except TypeError as error:
            raise ValueError(
                f"The settings recorded for the {identity.name} task are not "
                f"those of {cls.__name__} ({error}). Run {identity.command} "
                "with --force to make the task again."
            ) from None

    @classmethod
    def _setting_names(cls) -> list[str]:
        """Return the names of the fields of the class that are settings."""
        return [
            task_field.name
            for task_field in fields(cls)
            if task_field.name not in _NON_SETTING_FIELD_NAMES
        ]

    @classmethod
    def _read_settings(cls, record: TaskRecord) -> dict[str, Any]:
        """Return the settings that `record` holds, each as a value of its type.

        A name that is not a setting of the class is kept as it is, and the
        class refuses it when the task is made.

        Raises
        ------
        ValueError
            If a setting is not a value of the type of its field.
        """
        from omphjc.jobs.job import Job  # omphjc.jobs.job imports this module.

        types = get_type_hints(cls, localns={"Job": Job})
        setting_names = cls._setting_names()
        identity = record.identity
        settings = {}
        for name, value in record.settings.items():
            if name in setting_names:
                place = f'The setting "{name}" recorded for the {identity.name} task'
                try:
                    value = convert(value, types[name], place)
                except ValueError as error:
                    raise ValueError(
                        f"{error}. Run {identity.command} with --force to make "
                        "the task again."
                    ) from None
            settings[name] = value
        return settings

    @classmethod
    def read(cls: type[_TaskT], record_path: Path) -> _TaskT:
        """Return the task whose record is the file `record_path`.

        The file is all that is needed:

        - The record names its job by process and job number.
        - The project is found in the directories above the file, as git
          finds a repository from a directory inside it
          (:meth:`omphjc.projects.Project.containing`). It makes the job
          from those two values (:meth:`omphjc.projects.MCProduction.job`).
        - The job makes the task from the record, as an object of the class
          registered for its stage and its tool
          (:meth:`omphjc.jobs.Job.get_task`).

        Called on a subclass, as in ``PythiaShower.read(record_path)``, it
        returns a task of that class only.

        Raises
        ------
        FileNotFoundError
            If `record_path` does not exist.
        KeyError
            If the catalogue of the project has no process of the name in
            the record.
        ValueError
            If the file cannot be read as a record. If no directory above it
            holds a ``project.json``. If the project keeps the record of
            that task elsewhere. If the task cannot be made from the record.
            If the record is that of a task of another class than the one
            this is called on.
        """
        record_path = require_file(normalize_path(record_path), what="Task record")
        record = TaskRecord.read(record_path)
        production = MCProduction.containing(record_path)
        job = production.job(record.process, record.job_id)
        kept_path = job.task_dir(record.identity) / TaskRecord.file_name
        if kept_path != record_path:
            raise TaskRecordError(
                record_path,
                f"is the record of the task {record.identity.name} of job "
                f"{job.job_id} of {job.spec.name}, which its project keeps in "
                f"{kept_path.parent}",
                "Move the directory back there, or read the record that is there.",
            )
        task = job.get_task(record)
        if not isinstance(task, cls):
            raise ValueError(
                f"{record_path} is the record of a {type(task).__name__}, not "
                f"of a {cls.__name__}.\nRead it with {type(task).__name__}.read "
                "or Task.read."
            )
        return task

    def upstream_tasks(self) -> dict[str, "Task"]:
        """Return the task that makes each input, by the name of the input.

        It is the task that :attr:`upstream` names for the input. A task
        without an input gives an empty mapping.

        Raises
        ------
        ValueError
            If a task that :attr:`upstream` names has no record, or is not of
            the input's upstream class (:attr:`UpstreamInput.task`).
        """
        return {
            input_name: self._upstream_task(input_name, task_input)
            for input_name, task_input in self.requires.items()
            if isinstance(task_input, UpstreamInput)
        }

    def default_input_paths(self) -> dict[str, Path]:
        """Return the file of each input given by its path, by the name of the input.

        It is the file that the task reads when :attr:`input_paths` names
        none, such as a card that the configuration names. It is called when
        the task runs, so a class may refuse a file that is missing. The base
        class gives none.
        """
        return {}

    def input_path(self, name: str) -> Path | None:
        """Return the file that the input `name` reads, or ``None`` when there is none.

        It is the path that :attr:`input_paths` gives, or else the one that
        :meth:`default_input_paths` gives.
        """
        if name in self.input_paths:
            return self.input_paths[name]
        return self.default_input_paths().get(name)

    def prepare(self) -> None:
        """Find the file of each input and its record, before a run.

        :meth:`run` calls the method first, at every call. Code that reads
        :attr:`inputs` without running the task calls the method itself::

            task.prepare()
            events = task.inputs["events"].load()

        The inputs are not set when the task is made. This method checks them
        and sets them:

        - For an output of an upstream task (:class:`UpstreamInput`), the
          file is the output as that task recorded it
          (:meth:`cached_outputs`). The task must be done, with its outputs of
          the recorded sizes, and current (:meth:`require_done`). The file
          itself is not read.
        - For an input given by its path (:class:`PathInput`), the file at
          that path (:meth:`input_path`) is read and recorded in the format
          of the input. An input that is not required and has no path is
          left out.

        A call that is refused leaves the task without inputs.

        Raises
        ------
        ValueError
            If an upstream task has no record, is not of the class of its
            input, is not done or is out of date (:meth:`require_done`), or
            has no output of the name that the input reads. If a required
            input given by its path has no path.
        FileNotFoundError
            If the file of an input given by its path does not exist.
        """
        object.__setattr__(self, "_inputs", None)
        inputs: dict[str, TaskFile] = {}
        for input_name, task_input in self.requires.items():
            if isinstance(task_input, UpstreamInput):
                inputs[input_name] = self._upstream_input_file(input_name, task_input)
            elif isinstance(task_input, PathInput):
                path_file = self._path_input_file(input_name, task_input)
                if path_file is not None:
                    inputs[input_name] = path_file
        object.__setattr__(self, "_inputs", inputs)

    @property
    def inputs(self) -> dict[str, TaskFile]:
        """The files that the task reads, by the name of the input.

        Each file is a :class:`~omphjc.jobs.task_file.TaskFile` with its
        format and its fingerprint. A program takes its path, and Python code
        reads it with ``load()``::

            inputs = self.inputs
            card_path = inputs["detector_card"].path
            events = inputs["events"].load()

        :meth:`prepare` sets the files, and :meth:`run` calls it first, so
        they are there in :meth:`validate` and :meth:`execute`. They are the
        files as that call found them: reading the property reads nothing
        from disk. In :meth:`execute`, a file from outside the project is
        its copy or link in ``inputs/`` (:meth:`run_protocol`). A task without
        an input gives an empty mapping.

        Raises
        ------
        RuntimeError
            If :meth:`prepare` has not been called, or its last call was
            refused.
        """
        if self._inputs is None:
            raise RuntimeError(
                f'The inputs of the task "{self.name}" are not set. Call '
                "prepare() before reading them."
            )
        return dict(self._inputs)

    def _upstream_input_file(
        self, input_name: str, task_input: UpstreamInput
    ) -> TaskFile:
        """Return the file of the input `input_name`, an output of its upstream task."""
        upstream_task = self._upstream_task(input_name, task_input)
        outputs = upstream_task.cached_outputs()
        if task_input.name not in outputs:
            raise self._missing_output_error(
                input_name, task_input, upstream_task, outputs
            )
        return outputs[task_input.name]

    def _path_input_file(
        self, input_name: str, task_input: PathInput
    ) -> TaskFile | None:
        """Return the file of the input `input_name`, fingerprinted at its path.

        The result is ``None`` for an input that is not required and has no
        path.
        """
        path = self.input_path(input_name)
        if path is None:
            if task_input.required:
                raise ValueError(
                    f"{self.name} reads its {input_name} input from a file, and "
                    "none is given. Name the file in input_paths."
                )
            return None
        path_file = TaskFile(task=None, path=path, format=task_input.format)
        if not path_file.exists():
            raise FileNotFoundError(
                f"{self.name} reads its {input_name} input from {path}, which "
                "does not exist"
            )
        return path_file.fingerprinted()

    def _place_inputs(self) -> None:
        """Copy or link into the task directory each input file from outside the project.

        A file in the project is read where it is. A file outside it is
        copied, or linked with :attr:`link_inputs`, to
        ``inputs/<input name>/<file name>``, and :attr:`inputs` gives that file
        from then on, with the fingerprint and the size of the original.

        Raises
        ------
        ValueError
            If the system cannot make a symbolic link.
        """
        inputs = self.inputs
        for input_name, input_file in inputs.items():
            if self._is_in_project(input_file.path):
                continue
            placed_path = self._placed_path(input_name, input_file)
            placed_path.parent.mkdir(parents=True, exist_ok=True)
            if self.link_inputs:
                self._link_input(input_name, input_file.path, placed_path)
            elif input_file.path.is_dir():
                shutil.copytree(input_file.path, placed_path)
            else:
                shutil.copyfile(input_file.path, placed_path)
            inputs[input_name] = replace(input_file, path=placed_path)
        object.__setattr__(self, "_inputs", inputs)

    def _placed_path(self, input_name: str, input_file: TaskFile) -> Path:
        """Return where a run reads the file of the input `input_name`.

        A file in the project is read where it is. A file from outside it is
        read from ``inputs/<input name>/<file name>`` in the task directory.
        """
        if self._is_in_project(input_file.path):
            return Path(os.path.normpath(input_file.path.absolute()))
        placed_dir = inside(self.task_dir, self.placed_inputs_dir, input_name)
        return inside(placed_dir, input_file.path.name, rule=NameRule.CONTAINED)

    def _is_in_project(self, path: Path) -> bool:
        """Whether the file at `path` is in the project of the task.

        The path is compared as written, so a file that the project's
        configuration links to from elsewhere (``project init --symlink``) is
        in it.
        """
        location = Path(os.path.normpath(path.absolute()))
        return location.is_relative_to(self.project_dir)

    def _link_input(self, input_name: str, source_path: Path, link_path: Path) -> None:
        """Link the file of the input `input_name` at `source_path` to `link_path`.

        Raises
        ------
        ValueError
            If the system cannot make a symbolic link.
        """
        target_path = source_path.absolute()
        try:
            link_path.symlink_to(target_path, target_is_directory=target_path.is_dir())
        except OSError as error:
            raise ValueError(
                f"{self.name} cannot link its {input_name} input {target_path} "
                f"into {link_path.parent}: {error.strerror}. Run it without "
                "--link-inputs (link_inputs=False) to copy the file instead."
            ) from error

    def _input_names(self, input_class: type[TaskInput]) -> list[str]:
        """Return the names of the inputs of the class `input_class`, sorted."""
        return sorted(
            name
            for name, task_input in self.requires.items()
            if isinstance(task_input, input_class)
        )

    def require_done(self) -> TaskRecord:
        """Return the record of the task, which must be done, intact and current.

        A task that reads this one needs it:

        - done, with each output of the size in the record;
        - current: no input has changed since it ran, unless the change was
          accepted (``--accept-input``). This is checked up the chain, from
          the record of each upstream task.

        Raises
        ------
        ValueError
            If the task is not done or an output is missing. The message
            names the command to run first.

            If an output has another size than recorded. The message names
            the file, both sizes and ``--force``.

            If the task, or a task before it, is out of date. The message
            names the command to run first, with ``--accept-input`` and
            ``--force``.
        """
        record = self.record
        status, detail = (
            (TaskStatus.NOT_DONE, "") if record is None else record.current_status()
        )
        command = self.identity.command
        if status is TaskStatus.CHANGED:
            raise ValueError(
                f"{detail}; run {command} with --force to regenerate the file"
            )
        if record is None or status is not TaskStatus.DONE:
            raise ValueError(
                f"The {self.name} task of {self.job_dir} has not run to "
                f"completion; run {command} first"
            )
        self._validate_current(record)
        return record

    def cached_outputs(self) -> dict[str, TaskFile]:
        """Return the outputs of the latest run of the task, as its record holds them.

        Each output has the path, the size and the fingerprint in the record,
        and the format that the task gives it (:meth:`produces`). No output
        file is read::

            events = shower.cached_outputs()["events"].load()

        Raises
        ------
        ValueError
            If the task is not done, or an output is missing or has another
            size than recorded (:meth:`require_done`).
        """
        return self._recorded_outputs(self.require_done())

    def _validate_current(self, record: TaskRecord) -> None:
        """Refuse the task when one of its inputs changed after it ran.

        `record` is the record of the task, done. For each input, the file
        that the task read is compared with the file of the input now:

        - for an output of an upstream task, the output in the record of that
          task, after that task is checked in the same way;
        - for an input given by its path, the file at its path.

        The task is current for a file that it read or was accepted for
        (:meth:`TaskRecord.is_input_kept_for`). An input whose file is missing
        now, such as the output of an upstream task that is not done, is not
        compared.

        Raises
        ------
        ValueError
            If an input of the task, or of a task before it, changed after
            that task ran and the change was not accepted. The message names
            the first task to run again, with ``--accept-input`` and
            ``--force``.
        """
        for input_name, input_file in record.inputs.items():
            task_input = self.requires.get(input_name)
            if isinstance(task_input, UpstreamInput):
                current = self._current_upstream_file(input_file, task_input)
            elif isinstance(task_input, PathInput):
                current = self._current_path_file(input_name, task_input)
            else:
                current = None
            if current is None:
                continue
            holder, current_file = current
            if current_file.fingerprint is None or record.is_input_kept_for(
                input_name, current_file.fingerprint
            ):
                continue
            raise ValueError(
                f"The {self.name} task of {self.job_dir} is out of date: it "
                f'read {input_name} with fingerprint "{input_file.fingerprint}", '
                f'but {holder} "{current_file.fingerprint}"; run '
                f"{self.identity.command} first, with --accept-input to keep its "
                "result or with --force to replace it"
            )

    def _current_upstream_file(
        self, input_file: TaskFile, task_input: UpstreamInput
    ) -> tuple[str, TaskFile] | None:
        """Return what the upstream task of an input holds now, after checking it.

        The upstream task is the one that made `input_file`, as the record of
        the task holds it. It is checked first (:meth:`_validate_current`), so
        that the first task to run again is named.

        Returns
        -------
        tuple[str, TaskFile] or None
            The phrase of a message that says what the upstream task holds,
            and the record of that output. ``None`` when the upstream task
            has no record, is not done, or has no such output.
        """
        stage_tasks = self.job.tasks(task_input.task.stage.name)
        upstream_task = next(
            (task for task in stage_tasks if task.name == input_file.task), None
        )
        if upstream_task is None:
            return None
        upstream_record = upstream_task.record
        if upstream_record is None or not upstream_record.is_done:
            return None
        upstream_task._validate_current(upstream_record)
        output_file = upstream_record.outputs.get(task_input.name)
        if output_file is None:
            return None
        holder = f"{upstream_task.name} now holds {task_input.name} with fingerprint"
        return holder, output_file

    def _current_path_file(
        self, input_name: str, task_input: PathInput
    ) -> tuple[str, TaskFile] | None:
        """Return the file that the input `input_name` reads now, by its path.

        Returns
        -------
        tuple[str, TaskFile] or None
            The phrase of a message that names the file, and the record of
            the file. ``None`` when the input has no file now.
        """
        try:
            path = self.input_path(input_name)
        except FileNotFoundError:
            return None
        if path is None:
            return None
        path_file = TaskFile(task=None, path=path, format=task_input.format)
        if not path_file.exists():
            return None
        return f"{path} now has fingerprint", path_file.fingerprinted()

    def run(self, *, accept_input: bool = False, force: bool = False) -> TaskRecord:
        """Run the task unless its result can be kept.

        A request is compared with the record of the task in two parts: the
        parameters of the task (:meth:`parameters`), and the fingerprint of
        the file of each input that it reads. A run is recorded with both,
        with the task that made each input and with the settings of the task.

        The task is prepared before anything else (:meth:`prepare`). A task
        whose upstream task is not done is refused there, and the record of
        the task holds the fingerprint that each file has then.

        **A task recorded as done.**

        - It is kept when its outputs are present and the parameters and the
          inputs are the same.
        - It is refused when the parameters or the inputs differ, or when an
          output has another size than recorded. `force` overrides the
          refusal.
        - With `accept_input`, it is also kept when its outputs are present
          and only the inputs differ. Each input whose file changed then
          records the fingerprint of the current file and the time as
          ``accepted``, which replaces an earlier acceptance of that input.
          The fingerprints that the task read stay, and the record gains no
          run. From then on the task is kept for the files it read and for
          the accepted ones, without `accept_input` too.

        **A task that is not kept.** Two requests are refused before
        anything is recorded or removed, and leave the task as it was:

        - a request that the task cannot run (:meth:`validate`);
        - a task without a record whose directory already holds one of its
          :attr:`artifacts`, unless `force` is set.

        Otherwise a task without a record runs. A task that failed, was
        interrupted or lost an output runs again. The new run is added to the
        record when the parameters and the inputs are the same. Otherwise, or
        under `force`, the task starts a new record, and the logs of the runs
        that the earlier record listed are removed.

        **What is written.** The first task of a job creates the job
        directory with its ``job.json``. Each run gets a run ID and a log,
        ``logs/<run_id>.log`` in the directory of the task
        (:meth:`log_path`).

        **How a run is carried out.**

        1. The directory of the task is cleared of what an earlier run left,
           and stamped (:func:`omphjc.stamps.clear_artifacts`).
        2. :meth:`run_protocol` carries out the run: it places the inputs,
           does the work of the run, and checks and fingerprints the outputs.
           Its programs start in a :class:`~omphjc.programs.ProgramSession`,
           under the time limit.
        3. The directory is sealed, also when a step failed.

        The record, ``task.json`` in the directory of the task, is written
        when the run starts and again when it ends, however it ends. A run
        that moves what an earlier run left records the folder as soon as it
        is made. A failed or interrupted run is therefore recorded as such,
        with what it used and that folder. A run whose result the record
        cannot hold is recorded as failed: an output in none of the root
        directories of the task (:attr:`root_dirs`), or metadata that JSON
        cannot write. The manifest of the job is written again after each of
        these writes.

        A run that ``SIGTERM`` or a keyboard interrupt ended is recorded as
        interrupted, and a run that raised anything else as failed. The end
        of a run is written only while that run is still the latest one in
        the record on disk.

        Parameters
        ----------
        accept_input : bool, optional
            Keep a done task whose input alone has changed, and record the
            acceptance. It changes nothing for a task that is not done or has
            lost an output.
        force : bool, optional
            Run the task even when its result could be kept.

        Returns
        -------
        TaskRecord
            The record of the task, kept or new.

        Raises
        ------
        ValueError
            If the task is recorded as done with other parameters or other
            inputs, or with an output of another size than recorded, and
            `force` is not set; the message names each parameter or each
            input that differs. If the ``job.json`` of
            the directory identifies another job. If the ``task.json`` of a
            task of the job cannot be read as a record. If `accept_input` and
            `force` are both set. If the record that a new one replaces lists
            a run whose ID is not a plain name; the record is then left as it
            was. If :meth:`prepare` refuses a file that the task reads. If
            the record cannot hold the result of the run, which is then
            recorded as failed.
        FileExistsError
            If the task has no record, its directory holds one of its
            artifacts and `force` is not set.
        FileNotFoundError
            If the ``job.json`` of the directory was removed while the task
            ran. The task is then not recorded.
        ReplacedRunError
            If a newer run of the task started before this one ended. The
            record of the newer run is left unchanged, and the end of this
            one is not recorded.
        Exception
            Whatever :meth:`parameters` or :meth:`validate` raised, before
            anything is recorded. Whatever the run raised, such as a
            :class:`~omphjc.stamps.StampError` or an error of
            :meth:`run_protocol`, after the failure is recorded.
        """
        if accept_input and force:
            raise ValueError("accept_input and force cannot both be set")
        self.prepare()
        recorded_inputs = self._recorded_inputs()
        parameters = self.parameters()
        input_fingerprints = {
            input_name: input_file.fingerprint
            for input_name, input_file in recorded_inputs.items()
            if input_file.fingerprint is not None
        }
        previous_record = self.record
        if not force:
            kept_record = self._kept_record(
                previous_record,
                parameters,
                input_fingerprints,
                accept_input=accept_input,
            )
            if kept_record is not None:
                object.__setattr__(
                    self, "_outputs", self._recorded_outputs(kept_record)
                )
                return kept_record
        self.validate()
        overwrite = force or previous_record is not None
        if not overwrite:
            self._validate_unoccupied()
        self.job.record_identity()
        dropped_runs: tuple[TaskRun, ...] = ()
        if (
            previous_record is None
            or force
            or previous_record.parameters != parameters
            or previous_record.input_fingerprints != input_fingerprints
        ):
            record = TaskRecord.running(
                self.job.identity,
                self.identity,
                self.settings(),
                parameters,
                recorded_inputs,
            )
            if previous_record is not None:
                dropped_runs = previous_record.runs
        else:
            record = replace(
                previous_record.rerun(),
                settings=self.settings(),
                inputs=recorded_inputs,
            )
        log_path = self.log_path(record.latest_run.run_id)
        # Named before the record is replaced, so that a run ID that is not a
        # plain name is refused while the earlier record is still in place.
        dropped_logs = [self.log_path(run.run_id) for run in dropped_runs]
        self._write_record(record)
        programs = ProgramSession(self.task_dir, log_path)
        try:
            self.remove_logs(dropped_logs)
            log_path.parent.mkdir(exist_ok=True)
            with self._opened_run(programs) as set_aside_dir:
                if set_aside_dir is not None:
                    record = record.with_set_aside(
                        set_aside_dir.relative_to(self.job_dir).as_posix()
                    )
                    self._write_record(record)
                result = self.run_protocol(programs)
            self._validate_result(result)
            ended_record = record.done(result, usage=programs.usage.as_record())
            self._validate_recordable(ended_record)
        except BaseException as error:
            end = (
                record.interrupted
                if isinstance(error, _INTERRUPTIONS)
                else record.failed
            )
            message = str(error) or type(error).__name__
            self._write_run_end(end(message, usage=programs.usage.as_record()))
            raise
        self._write_run_end(ended_record)
        object.__setattr__(self, "_outputs", self._recorded_outputs(ended_record))
        return ended_record

    def _upstream_task(self, input_name: str, task_input: UpstreamInput) -> "Task":
        """Return the task that :attr:`upstream` names for the input `input_name`."""
        upstream_class = task_input.task
        upstream_name = self.upstream[input_name]
        upstream_task = self.job.get_task(upstream_name)
        if not isinstance(upstream_task, upstream_class):
            raise ValueError(
                f"{self.name} reads its {input_name} input from a "
                f"{upstream_class.__name__} task, but its upstream names "
                f"{upstream_name}, a {type(upstream_task).__name__} task. Name a "
                f"{upstream_class.__name__} task instead."
            )
        return upstream_task

    def _missing_output_error(
        self,
        input_name: str,
        task_input: UpstreamInput,
        upstream_task: "Task",
        output_names: Iterable[str],
    ) -> ValueError:
        """Return the refusal of an input that names no output of its upstream task.

        `output_names` are the outputs that the upstream task has.
        """
        names = sorted(output_names)
        has = f"only the outputs {names}" if names else "no output"
        return ValueError(
            f"{self.name} reads the {task_input.name} output of the "
            f"{upstream_task.name} task of {self.job_dir}, but that task "
            f"has {has}. Name an output of that task in the {input_name} input "
            f"of {type(self).__name__}."
        )

    def _only_task_of(self, input_name: str, task_input: UpstreamInput) -> "Task":
        """Return the only task of the job of the upstream class of `task_input`."""
        upstream_class = task_input.task
        reads = (
            f"{self.name} reads its {input_name} input from a "
            f"{upstream_class.__name__} task"
        )
        stage_name = upstream_class.stage.name
        candidates = [
            stage_task
            for stage_task in self.job.tasks(stage_name)
            if isinstance(stage_task, upstream_class)
        ]
        if not candidates:
            raise ValueError(
                f"{reads}, and {self.job_dir} has none; run omphjc "
                f"{stage_name} first"
            )
        if len(candidates) > 1:
            names = ", ".join(candidate.name for candidate in candidates)
            raise ValueError(
                f"{reads}, and {self.job_dir} has several ({names}). Name "
                "the one to read in upstream, such as "
                f"upstream={{{input_name!r}: {candidates[0].name!r}}}."
            )
        return candidates[0]

    def _recorded_inputs(self) -> dict[str, TaskFile]:
        """Return the files that the record of a run holds as its inputs.

        Each is the file where the run reads it (:meth:`_placed_path`), with
        the task that made it, its size and its fingerprint, and without its
        format, which ``task.json`` does not keep.

        Raises
        ------
        ValueError
            If a file has no fingerprint.
        """
        recorded_inputs = {}
        for input_name, input_file in self.inputs.items():
            if input_file.fingerprint is None:
                raise ValueError(
                    f'The {input_name} input of the task "{self.name}" has no '
                    "fingerprint to record"
                )
            recorded_inputs[input_name] = replace(
                input_file,
                path=self._placed_path(input_name, input_file),
                format=None,
            )
        return recorded_inputs

    def _validate_unoccupied(self) -> None:
        """Refuse a directory that already holds an artifact of the task."""
        present = present_artifacts(self.task_dir, self.artifacts)
        if present:
            raise FileExistsError(
                f"{self.task_dir} already holds {', '.join(present)}, which a "
                f"run of {self.name} replaces, and the task has no record of a "
                f"run. Run {self.identity.command} with --force to replace what "
                "is there."
            )

    def _validate_outputs(self) -> None:
        """Refuse a run that left out an output of the task.

        It is called before any output is fingerprinted, so a run that left
        one out reads no file.
        """
        missing = [
            f"{name} ({output.path})"
            for name, output in self._outputs.items()
            if not output.exists()
        ]
        if missing:
            outputs = "output" if len(missing) == 1 else "outputs"
            raise FileNotFoundError(
                f'The run of the task "{self.name}" did not make its {outputs} '
                f"{', '.join(missing)}"
            )

    def _fingerprint_outputs(self) -> dict[str, TaskFile]:
        """Return the outputs, each fingerprinted as the run left it."""
        return {name: output.fingerprinted() for name, output in self._outputs.items()}

    def _validate_result(self, result: RunResult) -> None:
        """Refuse a result that lacks an output of the task.

        A class that overrides :meth:`run_protocol` makes its own result,
        which this checks.
        """
        for name in self.outputs:
            if name not in result.outputs:
                raise ValueError(
                    f"{self.name} declares the output {name}, but its run made none"
                )

    def _validate_recordable(self, record: TaskRecord) -> None:
        """Refuse the record of a finished run that ``task.json`` cannot hold.

        Raises
        ------
        ValueError
            If the record cannot be written, as when:

            - a file of the record is in none of the root directories of the
              task, or was not fingerprinted;
            - the record holds a value that JSON cannot write, such as a set
              in the metadata of the result.
        """
        try:
            record.rooted(self.rooted_path).json_text()
        except (TypeError, ValueError) as error:
            raise ValueError(
                f'The result of the task "{self.name}" cannot be recorded: {error}'
            ) from None

    def _kept_record(
        self,
        record: TaskRecord | None,
        parameters: dict[str, Any],
        input_fingerprints: dict[str, str],
        *,
        accept_input: bool,
    ) -> TaskRecord | None:
        """Return `record` when the result of the task is kept for a request.

        `record` is the record of the task as found on disk. The request has
        `parameters`, and its inputs have `input_fingerprints`. The
        parameters are compared first, then the inputs.

        Return ``None`` when the task has to run. That is the case for a
        task without a record, for a task that is not done, and for a task
        that lost an output and has the same parameters and inputs.

        Raises
        ------
        ValueError
            As :meth:`run` refuses a task recorded as done.
        """
        if record is None or not record.is_done:
            return None
        self._validate_parameters(record, parameters)
        status, detail = record.current_status()
        is_intact = status is TaskStatus.DONE
        if input_fingerprints != record.input_fingerprints:
            if is_intact and record.is_kept_for(input_fingerprints):
                return record
            same_inputs = input_fingerprints.keys() == record.inputs.keys()
            can_accept_input = is_intact and same_inputs
            if accept_input and can_accept_input:
                record = record.with_accepted_inputs(input_fingerprints)
                self._write_record(record)
                return record
            raise self._changed_inputs_error(
                record, input_fingerprints, can_accept_input=can_accept_input
            )
        if is_intact:
            return record
        if status is TaskStatus.CHANGED:
            raise ValueError(
                f"{detail}; run {self.identity.command} with --force to "
                "regenerate the file"
            )
        return None

    def _validate_parameters(
        self, record: TaskRecord, parameters: dict[str, Any]
    ) -> None:
        """Refuse `parameters` when the task ran with other ones.

        The message names each parameter that differs. A nested parameter
        is named by the dotted path of its keys. The value the task ran with
        is shown as the expected one.
        """
        if parameters == record.parameters:
            return
        raise self._inconsistency_error(
            "parameters",
            Difference.between_nested_mappings(parameters, record.parameters),
            "Rerun with the parameters the task ran with, or run "
            f"{self.identity.command} with --force to replace its result.",
        )

    def _changed_inputs_error(
        self,
        record: TaskRecord,
        input_fingerprints: dict[str, str],
        *,
        can_accept_input: bool,
    ) -> ValueError:
        """Return the error of a request whose inputs are not those the task read.

        The message names each input whose fingerprint differs. The
        fingerprint of the input that the task read is shown as the expected
        one.

        The message names ``--accept-input`` only when the option would keep
        the result (`can_accept_input`): the outputs of the task are present,
        and the task reads inputs of the same names as before.
        """
        command = self.identity.command
        if can_accept_input:
            fix = (
                f"Run {command} with --accept-input to keep its result for "
                "the current inputs, or with --force to replace it."
            )
        else:
            fix = f"Run {command} with --force to replace its result."
        differences = Difference.between_mappings(
            input_fingerprints,
            record.input_fingerprints,
            name=lambda input_name: f"fingerprint of {input_name}",
        )
        return self._inconsistency_error("inputs", differences, fix)

    def _inconsistency_error(
        self, subject: str, differences: list[Difference], fix: str
    ) -> ValueError:
        """Return the error of a request that differs from the record of the task.

        Parameters
        ----------
        subject : str
            What differs, in the plural: ``"parameters"`` or ``"inputs"``.
        differences : list[Difference]
            The differences, each of which is one line of the message.
        fix : str
            The sentence that says how to resolve the refusal.
        """
        record_path = self.job.relative_path(self.record_path)
        return ValueError(
            f"The current {subject} are inconsistent with those of the existing "
            f"{self.name} task in {self.job_dir} ({record_path}):"
            + "".join(f"\n  {difference}" for difference in differences)
            + f"\n{fix}"
        )

    def _write_run_end(self, record: TaskRecord) -> None:
        """Write `record`, which says how the latest run of the task ended.

        Raises
        ------
        ReplacedRunError
            If the record on disk already holds a newer run of the task.
            That record is left unchanged.
        """
        run = record.latest_run
        recorded = self.record
        if recorded is not None and recorded.latest_run.run_id != run.run_id:
            raise ReplacedRunError(
                f"Run {run.run_id!r} of the {self.name} task in "
                f"{self.job_dir} is not "
                f"recorded as {run.status.value}: run {recorded.latest_run.run_id!r} of "
                "the task started before it ended"
            )
        self._write_record(record)

    def _write_record(self, record: TaskRecord) -> None:
        """Write `record` as the record of the task, then the manifest of the job.

        The job directory must still hold its ``job.json``.
        """
        if not self.job.identity_path.exists():
            raise FileNotFoundError(
                f"{self.job.identity_path} was removed while the "
                f"{self.name} task ran; "
                "the outcome of the task is not recorded"
            )
        self.record_path.parent.mkdir(exist_ok=True)
        record.rooted(self.rooted_path).write(self.record_path)
        self.job.write_manifest(record)


class TaskRegistry:
    """The classes of the tasks, by the stage and the tool of each.

    A job finds the class of a task on disk here, from the identity in its
    record. A class is registered where it is defined::

        @TASK_REGISTRY.register
        @dataclass(frozen=True, kw_only=True)
        class PythiaShower(Task): ...

    A package names the module that defines its task classes as an entry
    point of the group ``omphjc.tasks``, as omphjc does for
    :mod:`omphjc.tasks` in its ``pyproject.toml``::

        [project.entry-points."omphjc.tasks"]
        omphjc = "omphjc.tasks"

    :meth:`get` imports these modules when it is asked for a class that is
    not registered, so a task can be read from its record before the module
    of its class is imported.
    """

    entry_point_group: ClassVar[str] = "omphjc.tasks"

    def __init__(self) -> None:
        self._classes: dict[tuple[str, str], type[Task]] = {}

    def register(self, task_class: type[_TaskT]) -> type[_TaskT]:
        """Register `task_class` under its stage and its tool, and return it.

        Raises
        ------
        ValueError
            If another class is registered for the same stage and tool.
        """
        key = (task_class.stage.name, task_class.tool)
        registered_class = self._classes.setdefault(key, task_class)
        if registered_class is not task_class:
            raise ValueError(
                f"The tasks of stage {key[0]!r} and tool {key[1]!r} already have "
                f"the class {registered_class.__name__}, so "
                f"{task_class.__name__} cannot be registered for them"
            )
        return task_class

    def get(self, identity: TaskIdentity) -> type[Task]:
        """Return the class registered for the stage and the tool of `identity`.

        If no class is registered for them, the modules that the entry points
        of the group ``omphjc.tasks`` name are imported first.

        Raises
        ------
        ImportError
            If one of those modules cannot be imported.
        ValueError
            If no class is registered for them after that.
        """
        key = (identity.stage, identity.tool)
        if key not in self._classes:
            self._import_entry_points()
        try:
            return self._classes[key]
        except KeyError:
            raise ValueError(
                f'No task class is registered for the stage "{identity.stage}" '
                f'and the tool "{identity.tool}". Install the package that '
                "defines it, or import the module of the class first."
            ) from None

    def _import_entry_points(self) -> None:
        """Import the module that each entry point of the group names.

        Each module registers its classes when it is imported. A module
        imported before is not imported again.
        """
        for entry_point in entry_points(group=self.entry_point_group):
            try:
                entry_point.load()
            except ImportError as error:
                raise ImportError(
                    f'Cannot import the module "{entry_point.value}" of the entry '
                    f'point "{entry_point.name}" in the group '
                    f'"{self.entry_point_group}": {error}. Repair or uninstall the '
                    "package that declares the entry point."
                ) from error


TASK_REGISTRY = TaskRegistry()
"""The registry of the task classes."""


def timestamp() -> str:
    """Return the current time as a record holds it, in ISO 8601 UTC to the second."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
