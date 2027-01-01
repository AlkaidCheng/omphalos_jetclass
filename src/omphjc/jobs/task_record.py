"""The record that a task keeps of its runs, ``task.json``.

A task (:class:`~omphjc.jobs.task.Task`) has a directory of its own in the job
directory. Its record is the file ``task.json`` in that directory, written as::

    {
      "schema": 18,
      "process": "HToBB",
      "job_id": 1,
      "seed": 10000001,
      "identity": {"stage": "generate", "tool": "madgraph", "tag": null},
      "run_options": {
        "input_defaults": {"models_dir": "config/models"},
        "timeout_seconds": null,
        "n_cores": null
      },
      "parameters": {
        "given": {
          "n_events": 1000,
          "process": {
            "model": "heft",
            "define": ["p = g u c d s u~ c~ d~ s~ b b~"],
            "generate": ["p p > ve ve~ h, h > b b~"]
          },
          "run_card": {"ptj": 10.0},
          "uses_madspin": false
        },
        "derived": {}
      },
      "inputs": {},
      "accepted": {},
      "result": {
        "outputs": {
          "events": {
            "base": "task",
            "path": "process/Events/run_01/unweighted_events.lhe.gz",
            "n_bytes": 12345678,
            "fingerprint": "lhe-v1:<sha256>"
          },
          "run_card": {
            "base": "task",
            "path": "process/Cards/run_card.dat",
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
          "heartbeat_seconds": 1800,
          "omphjc_version": "0.1.0",
          "software": {
            "madgraph": {
              "kind": "program", "name": "mg5_aMC", "status": "found",
              "path": "/opt/mg5amc/bin/mg5_aMC",
              "versions": {"MadGraph5_aMC@NLO": "3.8.1"}
            }
          },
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
          "heartbeat_seconds": 1800,
          "omphjc_version": "0.1.0",
          "software": {
            "madgraph": {
              "kind": "program", "name": "mg5_aMC", "status": "found",
              "path": "/opt/mg5amc/bin/mg5_aMC",
              "versions": {"MadGraph5_aMC@NLO": "3.8.1"}
            }
          },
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
beside it, its base: ``"project"``, ``"job"`` or ``"task"``
(:attr:`Task.base_dirs <omphjc.jobs.task.Task.base_dirs>`). The task makes
each path full when it reads its record
(:attr:`Task.record <omphjc.jobs.task.Task.record>`). The top-level keys are:

``schema``
    The layout version of the file (:mod:`omphjc.projects.record_file`).
``process``, ``job_id``, ``seed``
    The job of the task: the name of its process, its job number and the seed
    that the task ran with, as the ``job.json`` of the job had them. A project
    finds the job from the first two (:meth:`omphjc.projects.MCProduction.job`).
    A job refuses the record of a task that ran with another seed than its own
    (:meth:`omphjc.jobs.Job.get_task_record`).
``identity``
    The stage, the tool and the tag of the task
    (:class:`~omphjc.jobs.identity.TaskIdentity`). The directory of the task
    is named after them.
``run_options``
    How the task was run, such as its time limit and its default input
    locations (:attr:`Task.run_options <omphjc.jobs.task.Task.run_options>`).
    They do not change what the task makes.
``parameters``
    What fixes the files of the task apart from its inputs and the seed of
    its job: the parameter fields of its class, such as the event count of a
    generation (:attr:`Task.parameters <omphjc.jobs.task.Task.parameters>`).
    A later request compares its own parameters with these to decide whether
    the result can be kept. A job makes the task again from its run options
    and its parameters (:meth:`omphjc.jobs.Job.get_task`). ``given`` holds the
    values that the task was made with, and ``derived`` the ones that it
    worked out from its inputs.
``inputs``
    The files that the task read, by the name of the input
    (:attr:`Task.requires <omphjc.jobs.task.Task.requires>`). The mapping is
    empty for a task without an input.
``accepted``
    The inputs whose changed files the task was kept for, by name. The
    mapping is empty when no change was accepted.
``result``
    What the task made (:class:`RunResult`). It is ``null`` unless the latest
    run is done.
``runs``
    The runs of the task, oldest first.

**The derived parameters.** A task may add entries to a parameter that is a
mapping, from what its inputs are (:meth:`Task.derive_parameters
<omphjc.jobs.task.Task.derive_parameters>`). A shower takes the scale of the
jet matching from the generation that made its events::

    "parameters": {
      "given": {"settings": {"Tune:pp": 14}},
      "derived": {"settings": {"JetMatching:qCut": 45.0}}
    }

Each entry is in one of the two parts. The next run keeps the given entries
and works out the derived ones again.

**The result.** ``outputs`` holds the files the task made, under the names
its class gives them. The next task reads the output named ``events``. Each
output has:

- its ``base``, the name of a directory, and its ``path`` relative to that
  directory;
- ``n_bytes``, its size in bytes;
- the ``fingerprint`` of its content, which names the format of the file
  (:class:`~omphjc.jobs.task_file.TaskFile`).

The fingerprint of a card, such as a run card, is that of its settings as
its program reads them (:class:`~omphjc.formats.card.Card`), so two cards that
differ only in comments and layout have one fingerprint.

``metadata`` is what is known about the task and the sample it made. The
class of the task chooses its keys. A task that makes events gives their
number, ``n_events``.

**The runs.** After a failure, an interruption or the loss of an output,
a retry with equivalent parameters appends a run to the record. The record
holds the values used by the latest run. A request that keeps a completed
result leaves the recorded parameters as they were. Different parameters
or a forced run start a new record with one run. The logs and heartbeat
files of earlier runs are removed.

The programs of a run write their output to a log of its own,
``logs/<run_id>.log`` in the directory of the task
(:meth:`Task.log_path <omphjc.jobs.task.Task.log_path>`). The file is missing
when nothing was written to it, as when no program of the run started.

While a run carries out its work, it touches its heartbeat file,
``logs/<run_id>.heartbeat``, at each interval of its heartbeat
(:class:`~omphjc.heartbeat.Heartbeat`). The file is removed once the end
of the run is recorded: by the run, or by the next run of the task when its
process was killed.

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
    The times at which the run started and ended, in ISO 8601 with their UTC
    offset. ``finished`` is ``null`` for a run whose end was not recorded.
``host``
    The name of the machine the run was on.
``heartbeat_seconds``
    The interval at which the run touches its heartbeat file. A running run
    whose file has not been touched for much longer is reported as lost
    (:attr:`TaskStatus.LOST`).
``omphjc_version``
    The version of omphjc that carried out the run.
``software``
    What the run found of each software when it started, by the name of the
    software in the task (:attr:`Task.software
    <omphjc.jobs.task.Task.software>`), as a
    :class:`~omphjc.software.SoftwareRecord`:

    - ``kind``: ``"program"`` or ``"python-package"``;
    - ``name``: the name that the task looks for;
    - ``status``: ``"found"``, ``"missing"`` for optional software that is
      not installed, or ``"unreadable"`` for optional software whose search
      the operating system refused;
    - ``path``: the file of a program that the run starts, ``null`` for
      other software and for software not found;
    - ``versions``: the version of each software that the installation
      states, ``null`` when the task does not track them or the software was
      not found.

    The mapping is empty for a task that uses no software.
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
file and the name of the file among the outputs of that task, ``output``.
It holds where the task read the file, its size and its fingerprint, as an
output does. The ``task`` and the ``output`` of an input given by its path,
such as a detector card, are ``null``.

A file in the project is read where it is. A file from outside the project
is read from its copy or its link in the directory of the task
(:attr:`Task.link_inputs <omphjc.jobs.task.Task.link_inputs>`). Every file
that a task reads is therefore in the project, and its path is written
relative to the nearest base directory
(:meth:`BaseDirectories.relative_path
<omphjc.safe_paths.BaseDirectories.relative_path>`). The record of
a shower holds::

    "inputs": {
      "events": {
        "task": "generate-madgraph",
        "output": "events",
        "base": "job",
        "path": "generate-madgraph/process/Events/run_01/unweighted_events.lhe.gz",
        "n_bytes": 12345678,
        "fingerprint": "lhe-v1:<sha256>"
      }
    }

A later request compares the fingerprint of the file of each input with
the recorded one, as it compares the parameters. The task, the output, the
path and the size are not compared.

An entry of ``accepted`` is added when the task was kept for another file of
an input than the one it read (:meth:`Task.run <omphjc.jobs.task.Task.run>`).
It holds the ``fingerprint`` of that file and the time of the acceptance,
``accepted_at``. A further run of the task clears the mapping.

**Making a record.** These methods of :class:`TaskRecord` return a new
record:

- :meth:`TaskRecord.running` starts the record of a task.
- :meth:`TaskRecord.rerun` adds a run to it, with the parameters, the run
  options and the inputs of that run.
- :meth:`TaskRecord.with_accepted_inputs` records an acceptance.
- :meth:`TaskRecord.with_set_aside` records the set-aside folder of the
  latest run.
- :meth:`TaskRecord.done` records that the latest run made its result, and
  :meth:`TaskRecord.ended` that it failed or was interrupted, each with
  what the run used. ``done`` stores the result that
  :meth:`Task.run_protocol <omphjc.jobs.task.Task.run_protocol>` returned.
  The outputs of that result are stored without their format, as
  ``task.json`` keeps them.

**Record and status.** A record only says how each run of the task ended.
Whether the task is done at this moment also depends on its output files,
because they may have been deleted or changed since, and on the tasks that
it read from. :meth:`TaskRecord.current_status` judges what one record tells
with its files, and :meth:`Job.task_statuses
<omphjc.jobs.job.Job.task_statuses>` the tasks of a job, each with the tasks
before it (a :class:`TaskStatus` for each).
"""

import secrets
import socket
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, ClassVar, Literal, overload

from omphjc import __version__
from omphjc.exceptions import InvalidFileError, MissingFileError
from omphjc.file_access import reading
from omphjc.heartbeat import Heartbeat
from omphjc.jobs.identity import JobIdentity, TaskIdentity
from omphjc.jobs.task_file import TaskFile
from omphjc.projects.record_file import RecordFile
from omphjc.safe_paths import BaseDirectories
from omphjc.schema import Schema, convert, key_path
from omphjc.software import SoftwareRecord
from omphjc.stamps import COMPACT_UTC_FORMAT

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
        :data:`EVENTS_OUTPUT <omphjc.jobs.task.EVENTS_OUTPUT>`. A run that
        makes no events has no such output.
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

        The paths of the outputs are kept as written, each with its base
        (:meth:`TaskRecord.resolved` makes them full). The outputs have no
        format: the task that reads one gives it.

        Raises
        ------
        ValueError
            If the outputs or the metadata are not a JSON object. If an output
            has no size, no fingerprint, no base or a path that leaves its base
            directory (:meth:`TaskFile.from_record`).
        """
        outputs = {
            name: TaskFile.from_record(output, task, name)
            for name, output in _json_object(
                record["outputs"], "result.outputs"
            ).items()
        }
        return cls(
            outputs=outputs,
            metadata=_json_object(record["metadata"], "result.metadata"),
        )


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
    heartbeat_seconds: float
    omphjc_version: str
    software: dict[str, SoftwareRecord] = field(default_factory=dict)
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
            If the status of the run is not a value of :class:`RunStatus`, or
            its start is not a time in ISO 8601 with its UTC offset, or its
            heartbeat interval is not one that a thread can wait. If the
            version of omphjc is not a string, or the software not a mapping
            of the records of software.
        TypeError
            If the heartbeat interval of the run is not a number.
        """
        try:
            status = RunStatus(record["status"])
        except ValueError:
            values = [repr(status.value) for status in RunStatus]
            expected = f"{', '.join(values[:-1])} or {values[-1]}"
            raise ValueError(
                f"the status of a run must be {expected}, got {record['status']!r}"
            ) from None
        _utc_time(record["started"], "the start of a run")
        heartbeat_seconds = Heartbeat.validate_interval(
            record["heartbeat_seconds"], what="`heartbeat_seconds`"
        )
        return cls(
            **{
                **record,
                "status": status,
                "heartbeat_seconds": heartbeat_seconds,
                "omphjc_version": convert(
                    record["omphjc_version"], str, "omphjc_version"
                ),
                "software": dict(
                    convert(
                        record["software"],
                        Mapping[str, SoftwareRecord],
                        "software",
                    )
                ),
            }
        )

    @property
    def start_time(self) -> datetime:
        """The time at which the run started, in UTC."""
        return _utc_time(self.started, "the start of a run")

    @classmethod
    def started_now(
        cls,
        heartbeat_seconds: float,
        *,
        software: Mapping[str, SoftwareRecord] | None = None,
    ) -> "TaskRun":
        """Record a run that starts now on this host, with a new run ID.

        The run is recorded with the version of omphjc that carries it out.

        Parameters
        ----------
        heartbeat_seconds : float
            The interval at which the run touches its heartbeat file.
        software : Mapping[str, SoftwareRecord] or None, optional
            The software that the run found, by its name in the task. None by
            default.
        """
        start_time = datetime.now(timezone.utc)
        random_digits = secrets.token_hex(_RUN_ID_RANDOM_BYTES)
        return cls(
            run_id=f"{start_time.strftime(COMPACT_UTC_FORMAT)}-{random_digits}",
            status=RunStatus.RUNNING,
            started=start_time.isoformat(timespec="seconds"),
            host=socket.gethostname(),
            heartbeat_seconds=heartbeat_seconds,
            omphjc_version=__version__,
            software=dict(software or {}),
        )

    def ended_now(
        self,
        status: RunStatus,
        *,
        usage: dict[str, float],
        message: str | None = None,
    ) -> "TaskRun":
        """Record that the run ended now with `status`.

        The run keeps what was recorded when it started: its ID, its start
        time, its host, its heartbeat interval, the version of omphjc, its
        software and its set-aside folder.
        `usage` and `message` hold what the module docstring describes.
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


class _RecordedParameters(Schema):
    """The two parts of ``parameters`` in ``task.json``, both required."""

    given: dict[str, Any]
    derived: dict[str, Any]


@dataclass(frozen=True)
class TaskRecord(RecordFile):
    """The record of one task, which ``task.json`` holds.

    The module docstring describes the fields. A file with invalid content is
    refused with the advice to restore it, or to remove it and run the task
    again.

    Raises
    ------
    ValueError
        If the record has no run. If it holds a result while its latest run
        is not done, or no result while that run is done. If it holds an
        accepted input while its latest run is not done. If a derived
        parameter completes no mapping of the given ones, or repeats an entry
        of it.
    """

    file_name: ClassVar[str] = "task.json"
    schema_version: ClassVar[int] = 18
    remedy: ClassVar[str | None] = (
        "The file was changed after omphjc wrote it, or another version of "
        "omphjc wrote it. Restore the file, or remove it and run the task again."
    )

    process: str
    job_id: int
    # job.json has the seed of the job, but a task directory can be copied
    # without it and the file can be edited. Only the record itself can tell
    # which seed the task ran with.
    seed: int
    identity: TaskIdentity
    run_options: dict[str, Any]
    given_parameters: dict[str, Any]
    runs: tuple[TaskRun, ...]
    result: RunResult | None = None
    derived_parameters: dict[str, Any] = field(default_factory=dict)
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
        _validate_derived_parameters(self.given_parameters, self.derived_parameters)

    @property
    def parameters(self) -> dict[str, Any]:
        """The parameters of the latest run, given and derived, by name.

        The derived entries of a mapping come before the given ones.
        """
        parameters = dict(self.given_parameters)
        for name, derived in self.derived_parameters.items():
            parameters[name] = {**derived, **parameters[name]}
        return parameters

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
            "seed": self.seed,
            "identity": asdict(self.identity),
            "run_options": self.run_options,
            "parameters": {
                "given": self.given_parameters,
                "derived": self.derived_parameters,
            },
            "inputs": {
                input_name: {
                    "task": input_file.task,
                    "output": input_file.output,
                    **input_file.as_record(),
                }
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

        The paths are kept as written, each with its base (:meth:`resolved`
        makes them full).

        Raises
        ------
        ValueError
            If the record has no run. If the run options, a part of the
            parameters, the inputs or the accepted inputs are not a JSON
            object. If ``parameters`` lacks ``given`` or ``derived``, or has
            another key. If a file has no size, no fingerprint or no base, or
            a path that leaves its base directory.
        """
        values = dict(record)
        identity = TaskIdentity(**values.pop("identity"))
        runs = tuple(TaskRun.from_record(run) for run in values.pop("runs", ()))
        result = values.pop("result")
        run_options = _json_object(values.pop("run_options"), "run_options")
        parameters: _RecordedParameters = convert(
            values.pop("parameters"), _RecordedParameters, "parameters"
        )
        inputs = {
            input_name: TaskFile.from_record(
                input_file, input_file["task"], input_file["output"]
            )
            for input_name, input_file in _json_object(
                values.pop("inputs"), "inputs"
            ).items()
        }
        accepted = {
            input_name: AcceptedInput(**accepted_input)
            for input_name, accepted_input in _json_object(
                values.pop("accepted"), "accepted"
            ).items()
        }
        return cls(
            identity=identity,
            **values,
            run_options=run_options,
            given_parameters=parameters.given,
            derived_parameters=parameters.derived,
            runs=runs,
            result=(
                None if result is None else RunResult.from_record(result, identity.name)
            ),
            inputs=inputs,
            accepted=accepted,
        )

    @overload
    @classmethod
    def read(cls, path: Path, *, required: Literal[True] = True) -> "TaskRecord": ...

    @overload
    @classmethod
    def read(cls, path: Path, *, required: bool) -> "TaskRecord | None": ...

    @classmethod
    def read(cls, path: Path, *, required: bool = True) -> "TaskRecord | None":
        """Return the record in the file `path`, the ``task.json`` of a task.

        Raises
        ------
        FileReadError
            If :meth:`omphjc.projects.record_file.RecordFile.read` refuses the
            file.
        InvalidFileError
            If the directory of `path` is not named after the task that the
            record identifies.
        """
        record = super().read(path, required=required)
        if record is not None and record.identity.name != path.parent.name:
            raise InvalidFileError(
                path,
                f"is the record of the task {record.identity.name}, but its "
                f"directory is named {path.parent.name}",
                remedy=f"Name the directory {record.identity.name} again, or remove it.",
            )
        return record

    @classmethod
    def running(
        cls,
        job_identity: JobIdentity,
        identity: TaskIdentity,
        run_options: dict[str, Any],
        given_parameters: dict[str, Any],
        inputs: dict[str, TaskFile],
        *,
        derived_parameters: dict[str, Any] | None = None,
        heartbeat_seconds: float,
        software: Mapping[str, SoftwareRecord] | None = None,
    ) -> "TaskRecord":
        """Start the record of the task `identity` of the job `job_identity`.

        Its run touches its heartbeat file every `heartbeat_seconds`, and
        found `software` (:meth:`TaskRun.started_now`).
        """
        return cls(
            job_identity.process,
            job_identity.job_id,
            job_identity.seed,
            identity,
            run_options,
            given_parameters,
            (TaskRun.started_now(heartbeat_seconds, software=software),),
            inputs=inputs,
            derived_parameters=derived_parameters or {},
        )

    def rerun(
        self,
        *,
        given_parameters: dict[str, Any],
        derived_parameters: dict[str, Any],
        run_options: dict[str, Any],
        inputs: dict[str, TaskFile],
        heartbeat_seconds: float,
        software: Mapping[str, SoftwareRecord] | None = None,
    ) -> "TaskRecord":
        """Record another run with equivalent parameters and the same inputs.

        A latest run that is still ``running`` was left by a killed process.
        It becomes ``interrupted``, and its message says that it was still
        recorded as running when this run started. The new run has no result
        yet, and no input holds an acceptance.

        Parameters
        ----------
        given_parameters, derived_parameters : dict[str, Any]
            The parameters used for the new run. Equivalent values can have
            different spellings, and a derived value can now be given.
        run_options : dict[str, Any]
            The run options of the new run.
        inputs : dict[str, TaskFile]
            The file of each input that the new run reads, by the name of the
            input.
        heartbeat_seconds : float
            The interval at which the new run touches its heartbeat file.
        software : Mapping[str, SoftwareRecord] or None, optional
            The software that the new run found, by its name in the task.
        """
        earlier_runs = self.runs
        if self.latest_run.status is RunStatus.RUNNING:
            abandoned_run = replace(
                self.latest_run,
                status=RunStatus.INTERRUPTED,
                message="still recorded as running when the next run started",
            )
            earlier_runs = self._runs_with_latest(abandoned_run)
        return replace(
            self,
            given_parameters=given_parameters,
            derived_parameters=derived_parameters,
            run_options=run_options,
            inputs=inputs,
            runs=(
                *earlier_runs,
                TaskRun.started_now(heartbeat_seconds, software=software),
            ),
            result=None,
            accepted={},
        )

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
        return replace(self, runs=self._runs_with_latest(run))

    def ended(
        self, status: RunStatus, message: str, *, usage: dict[str, float]
    ) -> "TaskRecord":
        """Record that the latest run failed or was interrupted.

        Parameters
        ----------
        status : RunStatus
            How the run ended: :attr:`RunStatus.FAILED`, or
            :attr:`RunStatus.INTERRUPTED` when a signal ended it.
        message : str
            What ended the run: the error, or the signal, such as
            ``"terminated by signal 15"``.
        usage : dict[str, float]
            What the run used before it ended
            (:meth:`omphjc.programs.ProgramUsage.as_record`).

        Raises
        ------
        ValueError
            If `status` is neither of these. A run that is done records its
            result with :meth:`done`.
        """
        if status not in (RunStatus.FAILED, RunStatus.INTERRUPTED):
            raise ValueError(
                "a run that ended without a result is 'failed' or 'interrupted', "
                f"got {status.value!r}"
            )
        run = self.latest_run.ended_now(status, usage=usage, message=message)
        return replace(self, runs=self._runs_with_latest(run))

    def done(self, result: RunResult, *, usage: dict[str, float]) -> "TaskRecord":
        """Record that the latest run is done and made `result`.

        Parameters
        ----------
        result : RunResult
            What the run made. The record holds its outputs without their
            format and each with its name (:attr:`TaskFile.output
            <omphjc.jobs.task_file.TaskFile.output>`), as ``task.json`` does.
            It therefore equals the record that is read back from the file.
        usage : dict[str, float]
            What the run used: its wall time, and the CPU time and peak memory
            of its programs (:meth:`omphjc.programs.ProgramUsage.as_record`).
        """
        outputs = {
            name: replace(output, format=None, output=name)
            for name, output in result.outputs.items()
        }
        run = self.latest_run.ended_now(RunStatus.DONE, usage=usage)
        return replace(
            self,
            runs=self._runs_with_latest(run),
            result=replace(result, outputs=outputs),
        )

    def current_status(self) -> "tuple[TaskStatus, str]":
        """Return the status of the task now, as its record and its output files tell.

        The record says how the latest run ended. The output files may have
        been deleted or changed since, so the status is:

        - failed, interrupted or running, as the latest run is;
        - done, when every output file has the size in the record;
        - missing output, when an output file is not there;
        - changed, when an output file has another size. A changed file
          counts before a missing one.

        The tasks that this one read from are not looked at, nor the heartbeat
        of a running run (:meth:`Job.task_statuses
        <omphjc.jobs.job.Job.task_statuses>`).

        Returns
        -------
        tuple[TaskStatus, str]
            The status, and its reason: the message of a run that failed or
            was interrupted, the start and the host of a run that is running,
            the output that is missing, or the output of another size with the
            size found and the size recorded. The reason of a done task is
            empty.

        Raises
        ------
        UnreadableFileError
            If the size of an output file cannot be read.
        """
        run = self.latest_run
        if run.status is RunStatus.RUNNING:
            started = f"run {run.run_id} started {run.started} on {run.host}"
            return TaskStatus.RUNNING, started
        if run.status is RunStatus.FAILED:
            return TaskStatus.FAILED, run.message or ""
        if run.status is RunStatus.INTERRUPTED:
            return TaskStatus.INTERRUPTED, run.message or ""
        status, detail = TaskStatus.DONE, ""
        for output in self.outputs.values():
            try:
                with reading(output.path):
                    n_bytes = output.path.stat().st_size
            except MissingFileError:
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

    def resolved(self, base_dirs: BaseDirectories) -> "TaskRecord":
        """Return the record with the full path of each file.

        ``task.json`` keeps each path relative to a base directory that it
        names, one of `base_dirs`.

        Raises
        ------
        ValueError
            If a file names a base that is not one of `base_dirs`.
        """
        return self._with_files(lambda task_file: task_file.resolved(base_dirs))

    def with_resolved_outputs(self, base_dirs: BaseDirectories) -> "TaskRecord":
        """Return the record with the full path of each output, its inputs as written.

        ``task.json`` keeps each path relative to a base directory that it
        names, one of `base_dirs`.

        Raises
        ------
        ValueError
            If the latest run is not done, or an output names a base that is not
            one of `base_dirs`.
        """
        result = self._done_result()
        outputs = {
            name: output.resolved(base_dirs) for name, output in result.outputs.items()
        }
        return replace(self, result=replace(result, outputs=outputs))

    def relative_to(self, base_dirs: BaseDirectories) -> "TaskRecord":
        """Return the record as ``task.json`` keeps it.

        Each path is relative to the nearest of `base_dirs`, which the record
        names beside it as its base.

        Raises
        ------
        ValueError
            If a file is in none of `base_dirs`.
        """
        return self._with_files(lambda task_file: task_file.relative_to(base_dirs))

    def _runs_with_latest(self, run: TaskRun) -> tuple[TaskRun, ...]:
        """Return the runs of the record with `run` in place of the latest one."""
        return (*self.runs[:-1], run)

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


class TaskStatus(Enum):
    """The status of a task, judged from the records of its job and its output files.

    A task has the first status of this list that applies.
    """

    NOT_RUN = "not run"
    """The task has no record."""
    FAILED = "failed"
    """The latest run of the task failed."""
    INTERRUPTED = "interrupted"
    """A signal ended the latest run of the task, or a later run found it left
    running."""
    RUNNING = "running"
    """The latest run of the task has started, and its end is not recorded."""
    LOST = "lost"
    """The latest run of the task is recorded as running, but its heartbeat is
    overdue, as after its process was killed or its node failed."""
    CHANGED = "changed"
    """The task is recorded as done and one of its outputs has another size
    than recorded."""
    MISSING_OUTPUT = "missing output"
    """The task is recorded as done and one of its outputs is not on disk."""
    UPSTREAM_STALE = "upstream stale"
    """A task that the task read from has no record, or a status other than
    done or accepted, or reads back from the task."""
    STALE = "stale"
    """A task that the task read from now holds another output than the one
    that the task read or was accepted for."""
    ACCEPTED = "accepted"
    """The task was accepted for an output that a task it read from holds now
    (``--accept-input``)."""
    DONE = "done"
    """The task is recorded as done, each output has its recorded size, and
    each task that it read from holds what it read."""

    def __repr__(self) -> str:
        """Return the status as Python names it, such as ``TaskStatus.DONE``."""
        return f"{type(self).__name__}.{self.name}"


def timestamp() -> str:
    """Return the current time as a record holds it, in ISO 8601 UTC to the second."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _utc_time(text: object, what: str) -> datetime:
    """Return the time that `text` gives in ISO 8601 with its UTC offset, in UTC.

    Raises
    ------
    ValueError
        If `text` is not such a time, or the time cannot be given in UTC.
        `what` names the time in the message.
    """
    if isinstance(text, str):
        with suppress(ValueError, OverflowError):
            time = datetime.fromisoformat(text)
            if time.tzinfo is not None:
                return time.astimezone(timezone.utc)
    raise ValueError(
        f"{what} must be a time in ISO 8601 with its UTC offset, such as "
        f'"2026-10-23T01:00:00+00:00", got {text!r}'
    )


def _validate_derived_parameters(
    given: Mapping[str, Any], derived: Mapping[str, Any]
) -> None:
    """Refuse a derived parameter that does not complete a mapping of `given`."""
    for name, entries in derived.items():
        place = key_path("parameters.derived", name)
        if not isinstance(entries, Mapping):
            raise ValueError(f"`{place}` must be a mapping, got {entries!r}")
        given_entries = given.get(name)
        if not isinstance(given_entries, Mapping):
            raise ValueError(f"`{place}` completes no mapping of `parameters.given`")
        repeated = [repr(key) for key in entries if key in given_entries]
        if repeated:
            raise ValueError(
                f"`{place}` repeats entries of `parameters.given`: {', '.join(repeated)}"
            )


def _json_object(value: Any, place: str) -> dict[str, Any]:
    """Return `value`, the JSON object at the key path `place` of a task record.

    Raises
    ------
    ValueError
        If `value` is not a JSON object.
    """
    object_value: dict[str, Any] = convert(value, dict[str, Any], place)
    return object_value
