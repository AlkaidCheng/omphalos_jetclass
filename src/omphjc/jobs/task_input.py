"""The inputs of a task: what a class of task reads, and how each file is found."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypeVar

from omphjc.exceptions import FileReadError, MissingFileError
from omphjc.file_access import validate_path
from omphjc.formats.file_content import FileContent
from omphjc.jobs.task import Task
from omphjc.jobs.task_file import TaskFile
from omphjc.schema import Schema

if TYPE_CHECKING:
    from omphjc.jobs.job import Job, JobRecords


_InputT = TypeVar("_InputT", bound="TaskInput")


class InputContext(Protocol):
    """What an input reads of the task that reads it, to find its file.

    A :class:`~omphjc.jobs.task.Task` is one.
    """

    @property
    def name(self) -> str:
        """The name of the task in its job, which a message names."""

    @property
    def task_class_name(self) -> str:
        """The name of the class of the task, which states the input."""

    @property
    def job(self) -> "Job":
        """The job of the task, which holds the upstream tasks."""

    @property
    def job_dir(self) -> Path:
        """The directory of the job, which a message names."""

    @property
    def upstream(self) -> Sequence[str]:
        """The names of the upstream tasks that the task is told to read."""

    @property
    def input_tasks(self) -> Mapping[str, str]:
        """The task to read an upstream input from, by the name of the input."""

    def input_path(self, name: str) -> Path | None:
        """Return the file of the input `name` given by its path, or ``None``."""


@dataclass(frozen=True)
class SourceFingerprint:
    """The fingerprint of what the source of an input holds now, and who holds it.

    The check of a kept result compares it with the file that the run read
    (:meth:`Task.validate_current_inputs
    <omphjc.jobs.task.Task.validate_current_inputs>`).

    Parameters
    ----------
    holder : str
        The phrase of a message that names what holds the file, such as
        ``"shower-pythia now holds events with fingerprint"``.
    fingerprint : str
        The fingerprint of the file that it holds.
    """

    holder: str
    fingerprint: str


class TaskInput(Schema):
    """A file or a directory that a task reads.

    This is the base class. A class of task states each input as an object of
    a subclass, such as :class:`UpstreamInput`. The subclass finds the file
    that a run reads (:meth:`find_file`) and tells what its source holds when
    a kept result is checked (:meth:`current_fingerprint`).
    """

    def validate(self) -> None:
        if type(self) is TaskInput:
            raise TypeError(
                "TaskInput is a base class. Use UpstreamInput or PathInput."
            )

    @classmethod
    def declared_in(
        cls: type[_InputT], requires: Mapping[str, "TaskInput"]
    ) -> dict[str, _InputT]:
        """Return the inputs of this kind in `requires`, by the name of the input.

        `requires` is what a class of task reads (:attr:`Task.requires
        <omphjc.jobs.task.Task.requires>`).
        """
        return {
            name: declaration
            for name, declaration in requires.items()
            if isinstance(declaration, cls)
        }

    def find_file(
        self,
        name: str,
        context: InputContext,
        recorded: TaskFile | None,
        records: "JobRecords",
    ) -> TaskFile | None:
        """Return the file that a run of the task `context` reads for the input `name`.

        `recorded` is the file that the record of the task holds for the
        input, or ``None`` when it holds none. The task reads its record once
        for all its inputs, and only when an input from an upstream task has
        no task named for it, in :attr:`Task.input_tasks
        <omphjc.jobs.task.Task.input_tasks>` or in :attr:`Task.upstream
        <omphjc.jobs.task.Task.upstream>`; otherwise `recorded` is ``None``.

        `records` are the records of the job as the task reads them for all
        its inputs (:class:`~omphjc.jobs.job.JobRecords`). A declaration
        reads the record of another task from them, so that two inputs see
        one version of it.

        The file has its format and its fingerprint. The result is ``None``
        for an input that the task can do without and has no file.
        """
        raise NotImplementedError(f"{type(self).__name__} does not define find_file")

    def current_fingerprint(
        self,
        name: str,
        context: InputContext,
        recorded: TaskFile,
        records: "JobRecords",
    ) -> SourceFingerprint | None:
        """Return what the source of the input `name` holds now.

        `recorded` is the file that the last run of the task `context` read,
        as the record of the task holds it, and `records` are the records of
        the job as in :meth:`find_file`. The result is ``None`` when the
        source holds no file now, and the input is then not compared.
        """
        raise NotImplementedError(
            f"{type(self).__name__} does not define current_fingerprint"
        )


class UpstreamInput(TaskInput):
    """An input that is an output of an upstream task.

    It names the class of the task that makes the file and the name that
    task gives the file, as in ``UpstreamInput(task=ShowerTask, name="events")``.
    The file is the one that the upstream task recorded under that name. The
    upstream task is chosen each time the file is looked for
    (:meth:`upstream_task_name`).

    Parameters
    ----------
    task : type[Task]
        The class of the task that makes the file. It can be a family, such
        as :class:`omphjc.tasks.ShowerTask` for a shower with any tool.
    name : str
        The name of the file in that task, a key of what it produces
        (:meth:`Task.produces <omphjc.jobs.task.Task.produces>`).
    """

    task: type[Task]
    name: str

    def upstream_task_name(
        self,
        name: str,
        context: InputContext,
        recorded: TaskFile | None,
        records: "JobRecords",
    ) -> str:
        """Return the name of the task that the input `name` is read from.

        `recorded` is the file that the record of the task `context` holds for
        the input, and `records` are the records of the job
        (:meth:`TaskInput.find_file`). The task is the first of:

        1. the task that the task `context` names for the input in
           :attr:`Task.input_tasks <omphjc.jobs.task.Task.input_tasks>`;
        2. the task of the input's upstream class that it names in
           :attr:`Task.upstream <omphjc.jobs.task.Task.upstream>`
           (:meth:`named_task_names`);
        3. the task that `recorded` names, if the job still has it, so that a
           task made again reads what its run read;
        4. the only task of the input's upstream class in the job
           (:meth:`only_task_name`).

        Raises
        ------
        ValueError
            If :attr:`Task.upstream <omphjc.jobs.task.Task.upstream>` names
            several tasks of the input's upstream class, or a task that the
            job does not have (:meth:`named_task_names`). If `recorded` names
            a task by a name that is not a plain name. Also as
            :meth:`only_task_name`.
        FileReadError
            If the record of the task that `recorded` names cannot be read.
        """
        if name in context.input_tasks:
            return context.input_tasks[name]
        named = self.named_task_names(context, records)
        if len(named) > 1:
            raise ValueError(
                f"{context.name} reads its {name} input from one "
                f"{self.task.__name__} task, and its upstream names several "
                f"({', '.join(named)}). Name the one for this input, as in "
                f"--upstream {name}={named[0]}."
            )
        if named:
            return named[0]
        if (
            recorded is not None
            and recorded.task is not None
            and records.get(recorded.task) is not None
        ):
            return recorded.task
        return self.only_task_name(name, context, records)

    def named_task_names(
        self, context: InputContext, records: "JobRecords"
    ) -> list[str]:
        """Return the tasks of the input's upstream class that `context` names.

        They are the names in :attr:`Task.upstream
        <omphjc.jobs.task.Task.upstream>` of tasks of that class, in the
        order of `upstream`. Only the records of the tasks named are read,
        and no task is made (:meth:`JobRecords.task_class
        <omphjc.jobs.job.JobRecords.task_class>`).

        Raises
        ------
        ValueError
            If the job has no task of a name in `upstream`.
        FileReadError, ImportError
            As :meth:`JobRecords.task_class
            <omphjc.jobs.job.JobRecords.task_class>`.
        """
        return [
            task_name
            for task_name in context.upstream
            if issubclass(records.task_class(task_name), self.task)
        ]

    def only_task_name(
        self, name: str, context: InputContext, records: "JobRecords"
    ) -> str:
        """Return the name of the only task of the input's upstream class in the job.

        The tasks are found from their records, without being made
        (:meth:`JobRecords.task_names <omphjc.jobs.job.JobRecords.task_names>`).

        Raises
        ------
        ValueError
            If the job has no task of that class, or several. The message
            says what to run or to name. Also as :meth:`JobRecords.task_names
            <omphjc.jobs.job.JobRecords.task_names>`.
        """
        names = records.task_names(of=self.task)
        stage = self.task.stage.name
        reads = (
            f"{context.name} reads its {name} input from a "
            f"{self.task.__name__} task"
        )
        if not names:
            raise ValueError(
                f"{reads}, and {context.job_dir} has none. Run a {stage} task "
                f"first; omphjc {stage} lists its tools."
            )
        if len(names) > 1:
            raise ValueError(
                f"{reads}, and {context.job_dir} has several ({', '.join(names)}). "
                "Name the one to read with --upstream, as in "
                f"--upstream {names[0]}."
            )
        return names[0]

    def upstream_task(
        self,
        name: str,
        context: InputContext,
        recorded: TaskFile | None,
        records: "JobRecords",
    ) -> Task:
        """Return the task that the input `name` is read from.

        It is the task that :meth:`upstream_task_name` chooses, given
        `recorded`, made from its record in `records`.

        Raises
        ------
        ValueError
            If that task has no record, or is not of the input's upstream
            class. If the settings in its record are not those of its class
            (:meth:`Job.get_task <omphjc.jobs.job.Job.get_task>`). Also as
            :meth:`upstream_task_name`.
        """
        upstream_name = self.upstream_task_name(name, context, recorded, records)
        upstream_class = records.task_class(upstream_name)
        if not issubclass(upstream_class, self.task):
            raise ValueError(
                f"{context.name} reads its {name} input from a "
                f"{self.task.__name__} task, but {upstream_name} is a "
                f"{upstream_class.__name__} task. Name a "
                f"{self.task.__name__} task with --upstream."
            )
        return context.job.get_task(records[upstream_name])

    def find_file(
        self,
        name: str,
        context: InputContext,
        recorded: TaskFile | None,
        records: "JobRecords",
    ) -> TaskFile:
        """Return the output of the upstream task, as that task recorded it.

        The upstream task is the one that :meth:`upstream_task_name` chooses
        (:meth:`upstream_task`). It must be done and current, judged from
        its record in `records`
        (:meth:`Task.require_done <omphjc.jobs.task.Task.require_done>`).

        Raises
        ------
        ValueError
            If the upstream task is not done or is out of date, or has no
            output of the name that the input reads. Also as
            :meth:`upstream_task`.
        """
        upstream_task = self.upstream_task(name, context, recorded, records)
        outputs = upstream_task.cached_outputs(records)
        if self.name not in outputs:
            has = f"only the outputs {sorted(outputs)}" if outputs else "no output"
            raise ValueError(
                f"{context.name} reads the {self.name} output of the "
                f"{upstream_task.name} task of {context.job_dir}, but that task "
                f"has {has}. Name an output of that task in the {name} input "
                f"of {context.task_class_name}."
            )
        return outputs[self.name]

    def current_fingerprint(
        self,
        name: str,
        context: InputContext,
        recorded: TaskFile,
        records: "JobRecords",
    ) -> SourceFingerprint | None:
        """Return what the task that the last run read from holds now.

        That task and its output are those that `recorded` names, whatever
        the input reads now, and the record of that task is the only one
        that is read from `records`. It is checked first
        (:meth:`Task.validate_current_inputs
        <omphjc.jobs.task.Task.validate_current_inputs>`), so that the first
        task to run again is named.

        The result is ``None``, and the input is not compared, when:

        - `recorded` names no task, or the task `context` itself;
        - that task is not in the job, or is not of the stage of the input's
          class;
        - that task is not done, or no longer holds a fingerprinted output of
          the name that `recorded` gives.

        Raises
        ------
        ValueError
            If that task, or a task before it, is out of date. If the name of
            that task is not a plain name.
        FileReadError
            If the record of that task cannot be read.
        """
        upstream_name, output_name = recorded.task, recorded.output
        if (
            upstream_name is None
            or output_name is None
            or upstream_name == context.name
        ):
            return None
        written_record = records.get(upstream_name)
        if (
            written_record is None
            or written_record.identity.stage != self.task.stage.name
        ):
            return None
        upstream_task = context.job.get_task(written_record)
        upstream_record = upstream_task.resolved_record(written_record)
        if not upstream_record.is_done:
            return None
        upstream_task.validate_current_inputs(upstream_record, records)
        output_file = upstream_record.outputs.get(output_name)
        if output_file is None or output_file.fingerprint is None:
            return None
        return SourceFingerprint(
            f"{upstream_task.name} now holds {output_name} with fingerprint",
            output_file.fingerprint,
        )


class PathInput(TaskInput):
    """An input given by its path, such as a file that the configuration names.

    The task uses the explicit path in :attr:`~omphjc.jobs.task.Task.input_paths`
    when supplied. Otherwise it calls
    :meth:`~omphjc.jobs.task.Task.resolve_default_input_path`. The task reads
    the file in its format and compares its fingerprint on the next request,
    as it does for an output of an upstream task.

    Parameters
    ----------
    format : type[FileContent]
        The class that reads the file. It gives the file's fingerprint.
    required : bool, optional
        Whether the task needs a file for the input. An input that some
        processes lack, such as a MadSpin card, is not required. Defaults to
        ``True``.
    default_key : str, optional
        Key in the mapping returned by ``configured_input_locations()``.
        Defaults to the input name. For example, the ``model`` input uses
        ``models_dir`` as its search directory. An explicit path names
        the model folder itself.
    """

    format: type[FileContent]
    required: bool = True
    default_key: str | None = None

    def find_file(
        self,
        name: str,
        context: InputContext,
        recorded: TaskFile | None,
        records: "JobRecords",
    ) -> TaskFile | None:
        """Return the file at the path of the input, fingerprinted.

        The path is the one that the task gives now (:meth:`Task.input_path
        <omphjc.jobs.task.Task.input_path>`). It must name what the format
        reads, a file or a directory (:attr:`FileContent.path_kind
        <omphjc.formats.file_content.FileContent.path_kind>`). The result is
        ``None`` for an input that is not required and has no path.

        Raises
        ------
        ValueError
            If the input is required and has no path.
        MissingFileError
            If nothing is at the path.
        UnreadableFileError
            If the path cannot be read as the input, such as a directory
            where the format reads a file.
        InvalidFileError
            If the content is not of the format.

        The message of each of the three names the input and the task.
        """
        path = context.input_path(name)
        if path is None:
            if self.required:
                raise ValueError(
                    f"{context.name} reads its {name} input from a file, and "
                    "none is given. Name the file in input_paths."
                )
            return None
        try:
            validate_path(path, self.format.path_kind)
            return TaskFile(task=None, path=path, format=self.format).fingerprinted()
        except FileReadError as error:
            subject = f"The {name} input of {context.name}"
            raise error.with_context(subject=subject) from None

    def current_fingerprint(
        self,
        name: str,
        context: InputContext,
        recorded: TaskFile,
        records: "JobRecords",
    ) -> SourceFingerprint | None:
        """Return the fingerprint of the file at the path of the input now.

        The path is the one that the task gives now, which a new run would
        read. The result is ``None`` when the input has no path or nothing is
        at its path, as when the file does not exist.

        Raises
        ------
        FileReadError
            If what is at the path cannot be read in the format of the input,
            such as a directory where a file is expected, or a file that the
            format reads inside the path is missing.
        """
        try:
            path = context.input_path(name)
        except MissingFileError:
            return None
        if path is None:
            return None
        try:
            content = self.format.read(path)
        except MissingFileError as error:
            # Only the input itself may be absent.
            if error.path != path:
                raise
            return None
        return SourceFingerprint(f"{path} now has fingerprint", content.fingerprint())
