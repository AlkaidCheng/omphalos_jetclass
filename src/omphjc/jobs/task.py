"""The base class of a task.

A task is one piece of the work of a stage in a job, done with one tool.
The tasks that do the same work, such as showering events with Pythia, are
objects of one class, a subclass of :class:`Task`. The classes of omphjc's
tasks are in :mod:`omphjc.tasks`.

A task has a directory of its own in the job directory. Its record,
``task.json`` in that directory, is described in :mod:`omphjc.jobs.task_record`.
"""

import math
import warnings
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import MISSING, Field, dataclass, fields, replace
from enum import Enum
from functools import cache, cached_property
from pathlib import Path, PurePath, PurePosixPath
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar

from omphjc.comparison import Difference
from omphjc.exceptions import InvalidFileError
from omphjc.file_access import validate_path
from omphjc.filetree import validate_cleanup
from omphjc.formats.file_content import FileContent
from omphjc.formats.json_file import JSONFile
from omphjc.heartbeat import HEARTBEAT_INTERVAL_SECONDS, Heartbeat
from omphjc.jobs.identity import TaskIdentity
from omphjc.jobs.task_file import TaskFile, TaskIO
from omphjc.jobs.task_lock import LOCK_FILE, TaskLock
from omphjc.jobs.task_record import (
    RunResult,
    RunStatus,
    TaskRecord,
    TaskRun,
    TaskStatus,
)
from omphjc.numeric import require_number
from omphjc.programs import Program, ProgramSession, TerminationError
from omphjc.projects.mc_production import MCProduction
from omphjc.safe_paths import (
    BaseDirectories,
    NameRule,
    inside,
    normalize_path,
    relative_posix_path,
    remove_files,
)
from omphjc.schema import (
    MergedMapping,
    PathField,
    Schema,
    convert,
    field,
    key_path,
    place_subject,
)
from omphjc.software import InstalledSoftware, SoftwareDependency
from omphjc.stages import Stage
from omphjc.stamps import (
    SET_ASIDE_DIR,
    STAMP_FILE,
    clear_artifacts,
    present_artifacts,
    seal,
)

if TYPE_CHECKING:
    from typing_extensions import dataclass_transform

    from omphjc.jobs.job import Job, JobRecords

    # A private name, so that the annotations of a task class
    # (Task.annotation_namespace) keep a name TaskInput of the module of the class.
    from omphjc.jobs.task_input import TaskInput as _TaskInput
    from omphjc.jobs.task_input import UpstreamInput as _UpstreamInput
else:
    try:
        from typing import dataclass_transform
    except ImportError:  # Python 3.10 has no typing.dataclass_transform.

        def dataclass_transform(**_options: Any) -> Any:
            """Leave the class as it is: only a type checker reads the options."""
            return lambda cls: cls


LOGS_DIR = "logs"
"""The directory, in a task's directory, that holds the log and the heartbeat
file of each run."""


class SoftwareVersionWarning(UserWarning):
    """A result that is kept was made with another version of its software.

    :meth:`Task.run` gives the warning when it keeps a result whose run
    recorded a version of a software that differs from the one installed now
    (:attr:`Task.software`). The message names the software and both versions.
    """


class ReplacedRunError(RuntimeError):
    """A newer run of the task started before this one ended.

    The end of this run is then not recorded.
    """


# What ends a run without its program or omphjc failing.
_INTERRUPTIONS = (TerminationError, KeyboardInterrupt)


class _FieldKind(Enum):
    """Where the record of a task holds a field of the task (:class:`Task`)."""

    PARAMETER = "parameter"
    RUN_OPTION = "run option"
    UNRECORDED = "unrecorded"


_KIND_KEY = "omphjc_task_field"
"""The key of the metadata of a field of a task that holds the kind of the field."""

_UNRECORDED = {_KIND_KEY: _FieldKind.UNRECORDED}
"""The metadata of a field that the record of a task does not hold."""


def run_option(
    *,
    default: Any = MISSING,
    default_factory: Any = MISSING,
    converter: Callable[[Any, str], Any] | None = None,
    validators: Sequence[Callable[[Any], None]] = (),
    merge: bool = False,
    integer_string_keys: bool = False,
) -> Any:
    """Declare a run option of a task: a value that changes how a run goes, not what it makes.

    The record of the task holds the option under ``run_options``, and a task
    made from its record takes it back. A request with another value keeps
    the result of the task, as a request with a longer time limit does::

        class Simulation(Task):
            n_threads: int | None = run_option(default=None)

    A field declared without a kind is a parameter (:attr:`Task.parameters`).
    The arguments are those of :func:`omphjc.schema.field`.
    """
    return field(
        default=default,
        default_factory=default_factory,
        converter=converter,
        validators=validators,
        merge=merge,
        integer_string_keys=integer_string_keys,
        metadata={_KIND_KEY: _FieldKind.RUN_OPTION},
    )


def unrecorded(
    *,
    default: Any = MISSING,
    default_factory: Any = MISSING,
    converter: Callable[[Any, str], Any] | None = None,
    validators: Sequence[Callable[[Any], None]] = (),
    merge: bool = False,
    integer_string_keys: bool = False,
    compare: bool = True,
    repr: bool = True,
) -> Any:
    """Declare a field of a task that the record of the task does not hold.

    Such a field is held elsewhere, as the tag of a task is held by its
    identity, or not at all, as the file of the program, which each run
    records for itself. A task made from its record takes the default of
    such a field unless the record gives its value elsewhere
    (:meth:`Task.from_record`), so the field needs a default. The arguments
    are those of :func:`omphjc.schema.field`.

    Raises
    ------
    TypeError
        If neither `default` nor `default_factory` is given.
    """
    if default is MISSING and default_factory is MISSING:
        raise TypeError(
            "An unrecorded field needs a default, which a task made from its "
            "record takes"
        )
    return field(
        default=default,
        default_factory=default_factory,
        converter=converter,
        validators=validators,
        merge=merge,
        integer_string_keys=integer_string_keys,
        compare=compare,
        repr=repr,
        metadata=_UNRECORDED,
    )


def _field_kind(task_field: Field[Any]) -> _FieldKind:
    """Return the kind of `task_field`, a parameter unless its declaration says."""
    kind: _FieldKind = task_field.metadata.get(_KIND_KEY, _FieldKind.PARAMETER)
    return kind


def _has_default(task_field: Field[Any]) -> bool:
    """Return whether a task may be made without a value for `task_field`."""
    return (
        task_field.default is not MISSING or task_field.default_factory is not MISSING
    )


def _number_of_seconds(value: Any, place: str) -> float:
    """Return `value` as a finite number of seconds, a float, numpy numbers included.

    Raises
    ------
    ValueError
        If `value` is not a finite number.
    """
    try:
        return require_number(value, what=place_subject(place))
    except TypeError as error:
        raise ValueError(str(error)) from None


def _task_names(value: Any, place: str) -> tuple[str, ...]:
    """Return the names of tasks `value`, a list of them, sorted and each once."""
    return tuple(sorted(set(convert(value, tuple[str, ...], place))))


EVENTS_INPUT = "events"
"""The name of the input that holds the events a task reads."""

EVENTS_OUTPUT = "events"
"""The name of the output that holds the events of a run, which the next stage reads."""


@dataclass(frozen=True)
class InputSource:
    """The upstream task that an input is read from, with its record.

    A task gives one for each such input, by the name of the input
    (:attr:`Task.input_sources`).

    Parameters
    ----------
    task : Task
        The upstream task, an object of its class. Its fields hold the values
        that `record` holds, with the entries that the task derived from its
        own inputs. Its :attr:`~Task.parameters` can be refused, since the
        object is not prepared; `record` gives them.
    record : TaskRecord
        The record of the upstream task as :meth:`Task.prepare` read it, with
        full paths. It holds what the run recorded, such as its outputs and
        its metadata.
    """

    task: "Task"
    record: TaskRecord


_TaskT = TypeVar("_TaskT", bound="Task")


@dataclass_transform(
    frozen_default=True,
    kw_only_default=True,
    field_specifiers=(field, run_option, unrecorded),
)
class Task(Schema):
    """One task of a job.

    A task is one piece of the work of a stage, done with one tool, in a
    directory of its own. This is the base class. The tasks that do the same
    work are objects of one subclass, such as
    :class:`omphjc.tasks.PythiaShower` for the showers with Pythia. A
    subclass:

    - states its stage and its tool;
    - states what it reads (:attr:`requires`) and what each run makes
      (:meth:`produces`);
    - holds its parameters and its run options as fields, each of a type that
      :func:`omphjc.schema.convert` reads. A file that the task is given by
      its path is an input (:class:`~omphjc.jobs.task_input.PathInput`), and
      a task of a class with a recorded field of a type that holds a path is
      refused when it is made;
    - works out the parameters that depend on what it reads
      (:meth:`derive_parameters`), if it has any;
    - names the files that a run writes (:attr:`artifacts`) and carries out
      the work of a run (:meth:`execute`);
    - refuses a run whose programs ended without an error but did not do what
      it asked (:meth:`validate_execution`).

    A task is a :class:`~omphjc.schema.Schema`: its fields are read as their
    types when it is made. Each field has one of three kinds, which its
    record holds apart:

    - a *parameter* fixes what the task makes, as the event count of a
      generation does. A field declared without a kind is a parameter. The
      record holds it under ``parameters`` (:attr:`parameters`), and a
      request with another value runs the task again;
    - a *run option*, declared with :func:`run_option`, changes how a run
      goes, as the time limit does. The record holds it under ``run_options``
      (:attr:`run_options`), and a request with another value keeps the
      result;
    - an *unrecorded* field, declared with :func:`unrecorded`, is held
      elsewhere or not at all, as the tag, which the identity of the task
      holds.

    A subclass that declares an inherited field again replaces it, as a
    dataclass does, so it states the kind and the options of the field anew,
    as in ``tag: str | None = unrecorded(default="study")``. A declaration of
    another kind is refused, since the record of the task holds the field by
    its kind. A field declared with ``init=False`` holds what the task sets itself,
    such as its files. A class refuses values of its own in
    :meth:`~omphjc.schema.Schema.validate`, as any schema does, and the
    checks of the base class run whatever it does there.

    The base class gives every task, whatever its class:

    - its identity and its directory;
    - the files that it reads and the upstream tasks that made them, which
      it finds before a run (:meth:`prepare`, :attr:`inputs`,
      :attr:`input_sources`);
    - the files that it makes, worked out when it is made and fingerprinted
      after a run (:attr:`outputs`);
    - its record, its status and its logs, read from disk each time they
      are asked for;
    - the run of the task and the writing of its record (:meth:`run`).

    A task is made in one of two ways. A caller makes it from its class, its
    job and its fields, as in ``PythiaShower(job, timeout_seconds=600)``. A
    job makes the tasks it finds on disk from their records
    (:meth:`omphjc.jobs.Job.tasks`, :meth:`omphjc.jobs.Job.get_task`),
    each as an object of its own class with the parameters and the run options
    it ran with and the tasks it read.

    Two tasks are equal when they are of the same class and the same job,
    with the same tag, the same upstream tasks named, the same parameters
    and the same run options. A task made from its record names in
    `input_tasks` the task that its run read for each input, so it equals
    the task made with those given.

    Parameters
    ----------
    job : Job
        The job that the task belongs to.
    tag : str or None, optional
        A label that tells the task apart from another task of the same stage
        and tool. Most tasks have none.
    upstream : Sequence[str], optional
        The names of the upstream tasks to read, as in
        ``upstream=["shower-pythia-tune-a"]``. A task named here is read by
        every input that reads a task of its class, so a task that several
        inputs read is named once. The names are kept sorted, each once.
    input_tasks : Mapping[str, str], optional
        The name of the task to read one input from, by the name of the
        input, as in ``input_tasks={"pileup": "shower-pythia-minbias"}``. It
        is for a class with two inputs that read different tasks of one
        class, and it comes before `upstream` for its input.

        An input that neither names is read from the task that the record of
        the task names for it, if the job still has that task, or else from
        the only task of the input's upstream class in the job. The tasks are
        chosen at each call of :meth:`prepare`, with each record of the job
        read once, and :attr:`input_sources` gives them. The two fields keep
        only the names given.
    input_paths : Mapping[str, Path], optional
        The file to read for an input given by its path
        (:class:`~omphjc.jobs.task_input.PathInput`), by the name of the input.
        An input that it leaves out reads the file that the class gives
        (:meth:`resolve_default_input_path`).
    input_defaults : Mapping[str, Path], optional
        Locations selected when the task is made, by the default key of
        each path input. Relative paths start inside the project. A saved
        task keeps its locations, including an empty selection. Use
        `input_paths` to supply the actual file or directory to read.
    link_inputs : bool, optional
        Whether a run links each file that it reads from outside the project
        into the task directory, in place of copying it there
        (:meth:`run_protocol`). Defaults to ``False``.
    timeout_seconds : float or None, optional
        The time limit of the programs of a run. ``None`` sets no limit.
    heartbeat_seconds : float, optional
        The interval at which a run touches its heartbeat file, by which
        ``omphjc status`` tells a run that is alive from a lost one
        (:class:`~omphjc.heartbeat.Heartbeat`), a number of seconds that a
        thread can wait (:meth:`~omphjc.heartbeat.Heartbeat.validate_interval`).
        Defaults to :data:`~omphjc.heartbeat.HEARTBEAT_INTERVAL_SECONDS`, 30
        minutes.
    program_paths : Mapping[str, Path], optional
        The file of a program that the task starts, by its name in
        :attr:`software`, as in ``program_paths={"madgraph": mg5_path}``. A
        program that it leaves out is looked up on PATH. The paths are not
        recorded: each run records the file of each program that it started
        (:meth:`find_software`), and a task made from its record looks up its
        programs on PATH.

    Attributes
    ----------
    files : TaskIO
        The files that the task reads and makes, which :attr:`inputs`,
        :attr:`input_sources` and :attr:`outputs` give.

    Raises
    ------
    ValueError
        If a field is not a value of its type, `timeout_seconds` is not a
        positive number of seconds or `heartbeat_seconds` is not an interval
        that a thread can wait. If `upstream` or `input_tasks` holds a name that no task can have
        (:meth:`TaskIdentity.validate_name`). If `input_tasks` names a task
        for something that is not an input read from an upstream task, or
        `input_paths` names a path for something that is not an input given
        by its path, or `program_paths` for something that is not a program
        of the task. If the path of an output leaves the directory of the
        task.
    TypeError
        If `upstream` is one string or a mapping in place of a list of names.
        If a parameter or a run option of the class, declared on it or
        inherited, is of a type that holds a path.
    """

    stage: ClassVar[Stage]
    """The stage that the task belongs to."""

    tool: ClassVar[str]
    """The name of the tool that the task uses and is named after, such as
    ``"pythia"``."""

    requires: ClassVar[Mapping[str, "_TaskInput"]] = {}
    """What every task of the class reads, by the name of the input."""

    software: ClassVar[Mapping[str, SoftwareDependency]] = {}
    """The software that a run uses, by a name of the class's choosing, as in
    ``{"madgraph": MG5_AMC}``: a :class:`~omphjc.programs.Program` that it
    starts, or a :class:`~omphjc.software.PythonPackage` whose API it calls.
    A run finds each one when it starts and records it (:meth:`find_software`).
    A task that uses no software states none."""

    placed_inputs_dir: ClassVar[str] = "inputs"
    """The folder of the task directory that holds the input files copied or
    linked from outside the project."""

    job: "Job" = field(kw_only=False, metadata=_UNRECORDED)
    tag: str | None = unrecorded(default=None)
    upstream: Sequence[str] = unrecorded(default=(), converter=_task_names)
    input_tasks: Mapping[str, str] = unrecorded(default_factory=dict)
    input_paths: Mapping[str, Path] = run_option(default_factory=dict)
    input_defaults: Mapping[str, Path] = run_option(
        default_factory=lambda task: task.configured_input_locations()
    )
    link_inputs: bool = run_option(default=False)
    timeout_seconds: float | None = run_option(default=None)
    heartbeat_seconds: float = run_option(
        default=HEARTBEAT_INTERVAL_SECONDS, converter=_number_of_seconds
    )
    program_paths: Mapping[str, Path] = unrecorded(default_factory=dict, compare=False)

    files: TaskIO = field(init=False, repr=False, compare=False)
    _is_prepared: bool = field(init=False, default=False, repr=False, compare=False)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls._validate_field_kinds()

    @classmethod
    def _validate_field_kinds(cls) -> None:
        """Refuse a field that the class declares again with another kind.

        Raises
        ------
        TypeError
            If the kind of a field that the class declares again differs from
            the kind of the field in its base class.
        """
        for task_field in fields(cls):
            bases = [
                base
                for base in cls.__mro__[1:]
                if task_field.name in vars(base).get("__dataclass_fields__", {})
            ]
            if not bases:
                continue
            base_class = bases[0]
            inherited = _field_kind(
                vars(base_class)["__dataclass_fields__"][task_field.name]
            )
            kind = _field_kind(task_field)
            if kind is inherited:
                continue
            raise TypeError(
                f'{cls.__name__} declares the field "{task_field.name}" as '
                f'"{kind.value}", but it is "{inherited.value}" in '
                f"{base_class.__name__}. Declare it as {base_class.__name__} "
                "does, with its kind and its options."
            )

    def __post_init__(self) -> None:
        self._validate_recorded_types()
        if isinstance(self.upstream, str):
            raise TypeError(
                f"The upstream of the {self.name} task is a list of task names, "
                f"such as upstream=[{self.upstream!r}], not one string."
            )
        if isinstance(self.upstream, Mapping):
            raise TypeError(
                f"The upstream of the {self.name} task is a list of task names, "
                "not a mapping by input. Name the task of each input in "
                f"input_tasks instead, as in input_tasks={dict(self.upstream)!r}."
            )
        super().__post_init__()
        self._validate_task_fields()
        files = TaskIO(
            self.identity, self.base_dirs, placed_inputs_dir=self.placed_inputs_dir
        )
        object.__setattr__(self, "files", files)
        files.declare_outputs(self.produces())

    @classmethod
    def annotation_namespace(cls) -> Mapping[str, Any]:
        """Return the classes that the annotations of a task name, by name.

        They are :class:`~omphjc.jobs.job.Job` and
        :class:`~omphjc.jobs.task_input.TaskInput`, which this module imports
        only for type checking, since both modules import it.
        """
        from omphjc.jobs.job import Job
        from omphjc.jobs.task_input import TaskInput

        return {"Job": Job, "_TaskInput": TaskInput}

    def _validate_task_fields(self) -> None:
        """Refuse the fields of a task that no request can run.

        It runs whenever a task is made, after the class's own
        :meth:`~omphjc.schema.Schema.validate`, and checks the fields that
        every task has however a class declares them. A request that the task cannot
        run now, such as one whose program cannot be found, is refused before
        a run (:meth:`validate_run`).
        """
        from omphjc.jobs.task_input import UpstreamInput

        if self.timeout_seconds is not None and not (
            math.isfinite(self.timeout_seconds) and self.timeout_seconds > 0
        ):
            raise ValueError(
                "`timeout_seconds` must be a positive number of seconds, got "
                f"{self.timeout_seconds!r}"
            )
        Heartbeat.validate_interval(self.heartbeat_seconds, what="`heartbeat_seconds`")
        for task_name in [*self.upstream, *self.input_tasks.values()]:
            TaskIdentity.validate_name(task_name)
        upstream_names = sorted(UpstreamInput.declared_in(self.requires))
        unknown_names = sorted(set(self.input_tasks) - set(upstream_names))
        if unknown_names:
            reads = (
                f"the inputs {upstream_names} from upstream tasks"
                if upstream_names
                else "no input from an upstream task"
            )
            raise ValueError(
                f"The {self.name} task reads {reads}, but a task is named for "
                f"{unknown_names}. Leave those out of --upstream."
            )
        self._validate_input_paths()
        program_names = sorted(Program.declared_in(self.software))
        unknown_programs = sorted(set(self.program_paths) - set(program_names))
        if unknown_programs:
            starts = f"the programs {program_names}" if program_names else "no program"
            raise ValueError(
                f"The {self.name} task starts {starts}, but its program_paths "
                f"names {unknown_programs}. Leave those out of program_paths."
            )

    def _validate_input_paths(self) -> None:
        """Check the names of explicit files and their saved default locations."""
        from omphjc.jobs.task_input import PathInput

        paths = PathInput.declared_in(self.requires)
        defaults = {item.default_key or name for name, item in paths.items()}
        for field_name, locations, known in (
            ("input_paths", self.input_paths, set(paths)),
            ("input_defaults", self.input_defaults, defaults),
        ):
            unknown = sorted(locations.keys() - known)
            if unknown:
                accepted = str(sorted(known)) if known else "no keys"
                raise ValueError(
                    f"The {self.name} task accepts {accepted} in {field_name}, "
                    f"but its {field_name} names {unknown}. Leave those out of {field_name}."
                )
        for name, location in self.input_defaults.items():
            if not location.is_absolute():
                try:
                    relative_posix_path(location.as_posix(), rule=NameRule.CONTAINED)
                except ValueError as error:
                    raise ValueError(
                        f"Invalid `input_defaults.{name}`. {error}"
                    ) from None

    @cached_property
    def identity(self) -> TaskIdentity:
        """The stage, the tool and the tag of the task."""
        return TaskIdentity(self.stage.name, self.tool, self.tag)

    @property
    def name(self) -> str:
        """The name of the task in its job (:attr:`TaskIdentity.name`)."""
        return self.identity.name

    @property
    def task_class_name(self) -> str:
        """The name of the class of the task, such as ``"PythiaShower"``."""
        return type(self).__name__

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

    @cached_property
    def base_dirs(self) -> BaseDirectories:
        """The directories that a path in the record of the task is relative to.

        Each has a name, which ``task.json`` writes beside the path as its base:
        ``"project"``, ``"job"`` and ``"task"``. A class of task adds a
        directory to those of its parent class::

            @cached_property
            def base_dirs(self) -> BaseDirectories:
                return super().base_dirs.with_dir("cache", self.cache_dir)

        The status of a task is judged without its class, with the base
        directories of its job alone (:meth:`omphjc.jobs.Job.base_dirs`), so a
        task that keeps an output in a directory that its class adds has no
        status.
        """
        return self.job.base_dirs(self.identity)

    @cached_property
    def record_path(self) -> Path:
        """The file of the record of the task, ``task.json`` in its directory."""
        return self.task_dir / TaskRecord.file_name

    @property
    def record(self) -> TaskRecord | None:
        """The record of the task as it is on disk, or ``None`` when it has none.

        Raises
        ------
        FileReadError
            If the ``task.json`` of the task cannot be read as a record, such
            as a directory in its place, or names another job
            (:meth:`omphjc.jobs.Job.get_task_record`).
        ValueError
            As :meth:`resolved_record`.
        """
        return self._record_in(self.job.records())

    def _record_in(self, records: "JobRecords") -> TaskRecord | None:
        """Return the record of the task that `records` holds, with full paths.

        The result is ``None`` when the task has no record. The errors are
        those of :attr:`record`.
        """
        record = records.get(self.name)
        return None if record is None else self.resolved_record(record)

    def _records_of_job(self, records: "JobRecords | None") -> "JobRecords":
        """Return `records`, or the records of the job, read now, when none are given.

        Raises
        ------
        ValueError
            If `records` are those of another job.
        """
        if records is None:
            return self.job.records()
        if records.job != self.job:
            raise ValueError(
                f"The {self.name} task of {self.job_dir} was given the task "
                f"records of another job, {records.job.job_dir}. Give the "
                "records of its own job, or none."
            )
        return records

    def resolved_record(self, record: TaskRecord) -> TaskRecord:
        """Return `record`, the record of the task as the job read it, with full paths.

        Raises
        ------
        ValueError
            If it is the record of another task: one with another stage, tool
            or tag that has the same name, and so the same directory.
        InvalidFileError
            If it names a base directory that the task does not have
            (:attr:`base_dirs`).
        """
        if record.identity != self.identity:
            raise ValueError(
                f"{self.record_path} is the record of another task named "
                f"{self.name}: expected {self.identity}, got {record.identity}. "
                "Give one of the two tasks another tag."
            )
        try:
            return record.resolved(self.base_dirs)
        except ValueError as error:
            problem = f'cannot be read by the task "{self.name}": {error}'
            raise TaskRecord.invalid_file_error(self.record_path, problem) from None

    @property
    def status(self) -> TaskStatus:
        """The status of the task now, judged from the records of its job.

        It is the status that :meth:`JobRecords.status
        <omphjc.jobs.job.JobRecords.status>` gives the task, which judges the
        tasks before it too.
        """
        return self.job.records().status(self.name)[0]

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

    def heartbeat_path(self, run_id: str) -> Path:
        """Return the heartbeat file of run `run_id`, ``logs/<run_id>.heartbeat``.

        The job places it (:meth:`omphjc.jobs.Job.heartbeat_path`). The file
        exists from the start of the work of the run until its end is
        recorded.

        Raises
        ------
        ValueError
            If `run_id` is not a plain name.
        """
        return self.job.heartbeat_path(self.identity, run_id)

    @property
    def parameters(self) -> dict[str, Any]:
        """What fixes the files of the task, as JSON values, by name.

        They are the parameter fields of the task, a path written as a string
        and a tuple as a list (:meth:`JSONFile.as_json_value`). The record of
        the task holds them, and a later request compares its parameters with
        these to decide whether the result can be kept. A field can supply a
        ``comparator`` to :func:`omphjc.schema.field`. The other fields use
        JSON equality. The parameters leave out the seed, which the job holds
        (:class:`~omphjc.jobs.Job`), and the files that the task reads, which
        :meth:`run` records and compares by their fingerprints.

        Raises
        ------
        RuntimeError
            If the class derives parameters from its inputs
            (:meth:`derive_parameters`) and :meth:`prepare` has not been
            called, or its last call was refused.
        """
        derives = type(self).derive_parameters is not Task.derive_parameters
        if derives and not self._is_prepared:
            raise RuntimeError(
                f'The task "{self.name}" derives parameters from its inputs, so its '
                "parameters can be read only after prepare()."
            )
        return self._field_values(_FieldKind.PARAMETER)

    @property
    def run_options(self) -> dict[str, Any]:
        """The run options of the task, as JSON values, by name.

        They are the fields declared with :func:`run_option`, written as
        :attr:`parameters` are. The record of the task holds them, and
        :meth:`from_record` makes the task again from them and its parameters.
        """
        return self._field_values(_FieldKind.RUN_OPTION)

    def _parameter_parts(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return :attr:`parameters` in two parts, the given and the derived ones."""
        given = self.parameters
        derived = {}
        for name, parameter in self._parameters_with_derived_entries().items():
            given[name] = self._as_json_value(name, parameter.given)
            derived[name] = self._as_json_value(name, parameter.derived)
        return given, derived

    def _parameters_with_derived_entries(self) -> dict[str, MergedMapping[Any, Any]]:
        """Return the parameters that hold derived entries, by name."""
        values = {
            name: getattr(self, name)
            for name in self._field_names(_FieldKind.PARAMETER)
            if self.can_derive(name)
        }
        return {name: value for name, value in values.items() if value.derived}

    def _field_values(self, kind: _FieldKind) -> dict[str, Any]:
        """Return the fields of the task of the kind `kind`, as JSON values."""
        return {
            name: self._as_json_value(name, getattr(self, name))
            for name in self._field_names(kind)
        }

    def _as_json_value(self, name: str, value: Any) -> Any:
        """Return `value`, a value of the field `name`, as a JSON value."""
        return JSONFile.as_json_value(value, value_type=self.field_type(name))

    def validate_run(self) -> None:
        """Refuse a request that the task cannot run.

        :meth:`run` calls the method after :meth:`prepare`, so the method can
        read :attr:`inputs` and :attr:`input_sources`. Nothing is recorded or
        removed before the call, so a refused request leaves the task as it
        was. A class refuses here what it cannot run, such as a card that
        cannot be read. Before the call, :meth:`run` refuses an artifact or an
        output at a name that every task uses, such as ``logs``, and any input
        overlapping a path the run will clear. The base class refuses nothing
        further.
        """

    def warn_before_run(self) -> None:
        """Issue any warnings for a run that has passed its checks.

        The task calls this once before replacing the record or clearing
        files. A warning promoted to an exception leaves the previous run
        intact. Preparing a task or keeping a result skips this method.
        """

    def _validate_own_names(self) -> None:
        """Refuse an artifact or an output whose first name every task uses.

        The record, the logs, the placed inputs, the stamp, the set-aside
        folders and the lock of a task have fixed names at the top of its
        directory, which a run must not clear or replace. The names are
        compared in any letter case, since a file system that ignores case
        takes ``OMPHJC-LOCK`` for ``omphjc-lock``.
        """
        task_names = {
            name.casefold(): name
            for name in (
                TaskRecord.file_name,
                LOGS_DIR,
                self.placed_inputs_dir,
                STAMP_FILE,
                SET_ASIDE_DIR,
                LOCK_FILE,
            )
        }
        output_paths = [
            output.path.relative_to(self.task_dir).as_posix()
            for output in self.outputs.values()
            if output.path.is_relative_to(self.task_dir)
        ]
        for path in (*self.artifacts, *output_paths):
            top_name = next(iter(PurePosixPath(path).parts), "")
            task_name = task_names.get(top_name.casefold())
            if task_name is not None:
                raise ValueError(
                    f'{type(self).__name__} writes "{path}" in the directory of '
                    f'its task, where every task uses the name "{task_name}"'
                )

    def find_software(self) -> InstalledSoftware:
        """Find each software of the task (:attr:`software`) as installed now.

        A program is the file in `program_paths`, or else the one on PATH.
        :meth:`run` records what it finds and starts each program from the
        file recorded (:attr:`ProgramSession.program_paths
        <omphjc.programs.ProgramSession.program_paths>`).
        """
        return InstalledSoftware.find(self.name, self.software, self.program_paths)

    def produces(self) -> dict[str, TaskFile]:
        """Return what every run of the task makes, by the name of the output.

        A class writes the method, as it states :attr:`requires` for what it
        reads. It gives each output with the class that reads the file and
        the path of the file in the directory of the task (:meth:`_output`)::

            def produces(self) -> dict[str, TaskFile]:
                return {"events": self._output(DelphesROOTFile, "delphes.root")}

        The method is called once, when the task is made, and may use the
        job and the fields of the task. :attr:`outputs` gives what it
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
        return self.files.outputs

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
            task=self.name,
            path=self.task_dir / relative_posix_path(path),
            format=format,
        )

    def _output_artifacts(self) -> tuple[str, ...]:
        """Return the path of each output as :attr:`artifacts` writes it."""
        return tuple(
            output.path.relative_to(self.task_dir).as_posix()
            for output in self.outputs.values()
        )

    @property
    def artifacts(self) -> tuple[str, ...]:
        """The files and folders that a run writes in the directory of the task.

        Each one is a POSIX path relative to the directory. A run clears what
        an earlier run left at these paths, and nothing else, and seals them
        when it ends (:meth:`run`). The record and the logs of the task are
        not artifacts. The base class lists none; a class whose run makes its
        outputs in the directory of the task lists them with
        :meth:`_output_artifacts`.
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

    def validate_execution(self, programs: ProgramSession) -> None:
        """Refuse a run whose programs did not do what the task asked.

        A program can end without an error and still have done something else,
        as when it ignores a setting. Here a class compares what the programs
        wrote with what it asked for, and raises an error if the two differ.
        The run is then recorded as failed. The base class refuses nothing.

        :meth:`run_protocol` calls the method after :meth:`execute`, once every
        output is there and before any is fingerprinted. The method only reads
        the files of the run, which :meth:`execute` makes.

        Parameters
        ----------
        programs : ProgramSession
            The programs of the run. A message can name their log
            (``programs.log_path``).
        """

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
           left one out is refused, with the last lines of its log.
        4. Check what the programs did (:meth:`validate_execution`).
        5. Fingerprint each output and give the metadata (:meth:`metadata`).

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
            If the run left out an output. The message names each one and
            ends with the last lines of the log, when a program ran.
        ValueError
            If the system cannot make a symbolic link for an input, with
            :attr:`link_inputs`.
        Exception
            Whatever :meth:`execute` or :meth:`validate_execution` raised.
        """
        self.files.place(self.inputs, link=self.link_inputs)
        self.execute(programs)
        try:
            self.files.validate_outputs()
        except FileNotFoundError as error:
            raise FileNotFoundError(programs.add_log_tail(str(error))) from None
        self.validate_execution(programs)
        return RunResult(
            outputs=self.files.fingerprinted_outputs(), metadata=self.metadata()
        )

    @contextmanager
    def _opened_run(
        self, programs: ProgramSession, artifacts: tuple[str, ...]
    ) -> Iterator[Path | None]:
        """Open a run in the directory of the task, and seal the directory at its end.

        The run is carried out inside the block, as in
        ``with self._opened_run(programs, artifacts) as set_aside_dir:``. When the block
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
        FileExistsError
            If something takes the place of the stamp before the first stamp
            is created. The program does not run.
        """
        details = {"process": self.job.identity.process}
        with programs.opened(self.timeout_seconds):
            set_aside_dir = clear_artifacts(
                self.task_dir,
                artifacts,
                self.name,
                details=details,
                unconfirmed=self.unconfirmed_artifacts,
                stamp_if_missing=True,
            )
            try:
                yield set_aside_dir
            finally:
                seal(self.task_dir, artifacts)

    @classmethod
    def from_record(cls: type[_TaskT], job: "Job", record: TaskRecord) -> _TaskT:
        """Return the task of this class in `job` that `record` describes.

        The record gives the tag of the task, the parameters and the run
        options it ran with (:attr:`parameters`, :attr:`run_options`) and the
        task it read each input from, which goes in its :attr:`input_tasks`
        when the record names it by a string. Each value is read as a value of the
        type of its field, as when a task is made: a path recorded as a
        string is a :class:`~pathlib.Path` again, and a list a tuple. An
        entry that the task derived from its inputs is marked as derived
        again.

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
            parameters or its run options are not those of the class, or one of
            its values is not a value of the type of its field, or the class
            refuses them, such as an entry of :attr:`input_paths` that names
            no input of the class.
        TypeError
            If a parameter or a run option of the class holds a path.
        """
        identity = record.identity
        if (identity.stage, identity.tool) != (cls.stage.name, cls.tool):
            raise ValueError(
                f"{cls.__name__} expects the record of a task with stage "
                f"{cls.stage.name!r} and tool {cls.tool!r}, got the record of "
                f"the {identity.name} task. Use Job.get_task, which "
                "picks the class of a record."
            )
        input_tasks = {
            input_name: input_file.task
            for input_name, input_file in record.inputs.items()
            if input_file.task is not None
        }
        try:
            return cls(
                job,
                tag=identity.tag,
                input_tasks=input_tasks,
                **cls._recorded_fields(record),
            )
        except ValueError as error:
            problem = str(error).removesuffix(".")
            raise ValueError(
                f"The record of the {identity.name} task of job {record.job_id} "
                f"of {record.process} is invalid: {problem}. Run "
                f"{identity.command} with --force to make the task again."
            ) from None

    @staticmethod
    def _validate_recorded_keys(
        section: str, names: list[str], recorded: Mapping[str, Any]
    ) -> None:
        """Refuse a section of a record, such as ``parameters``, that lacks one of `names`.

        Raises
        ------
        ValueError
            If a name of `names` is not a key of `recorded`. The message names
            the section and each missing key.
        """
        missing = [f"`{name}`" for name in names if name not in recorded]
        if missing:
            keys = "the required key" if len(missing) == 1 else "the required keys"
            raise ValueError(f"`{section}` lacks {keys} {', '.join(missing)}")

    @classmethod
    def _recorded_fields(cls, record: TaskRecord) -> dict[str, Any]:
        """Return the parameters and the run options that `record` holds, read as fields.

        A record must hold all parameters, the input locations (even when
        empty) and any run options without defaults. Other missing run options
        take their defaults. Keep recorded values, including ``null``.

        Raises
        ------
        ValueError
            If a required key is missing, the class has no parameter, no run
            option or no derived parameter by a recorded name, or a value is
            invalid for its field. The message names the key in the record.
        """
        parameter_names = cls._field_names(_FieldKind.PARAMETER)
        cls._validate_recorded_keys(
            "parameters.given", parameter_names, record.given_parameters
        )
        for name in record.given_parameters:
            if name not in parameter_names:
                place = key_path("parameters.given", name)
                raise ValueError(f"`{place}` is not a parameter of {cls.__name__}")
        option_names = cls._field_names(_FieldKind.RUN_OPTION)
        # The class may have gained a run option since the record was written. It
        # takes its default, so only an option without one must be recorded.
        # The default of `input_defaults` is what the project says now, so the
        # record must hold it too.
        required_options = cls._field_names(_FieldKind.RUN_OPTION, required=True)
        cls._validate_recorded_keys(
            "run_options", ["input_defaults", *required_options], record.run_options
        )
        values = {
            name: cls.read_value(
                name, record.given_parameters[name], key_path("parameters.given", name)
            )
            for name in parameter_names
        }
        for name, entries in record.derived_parameters.items():
            place = key_path("parameters.derived", name)
            if not cls.can_derive(name):
                raise ValueError(
                    f"`{place}` is not a parameter that {cls.__name__} can derive"
                )
            values[name] = cls.with_derived(
                name, values[name], entries, place, record=True
            )
        for name, value in record.run_options.items():
            place = key_path("run_options", name)
            if name not in option_names:
                raise ValueError(f"`{place}` is not a run option of {cls.__name__}")
            values[name] = cls.read_value(name, value, place)
        return values

    @classmethod
    def _field_names(cls, kind: _FieldKind, *, required: bool = False) -> list[str]:
        """Return the names of the fields of the class of the kind `kind`.

        With `required`, only the fields that have no default are named.
        """
        return [
            task_field.name
            for task_field in fields(cls)
            if task_field.init
            and _field_kind(task_field) is kind
            and not (required and _has_default(task_field))
        ]

    @classmethod
    @cache
    def _validate_recorded_types(cls) -> None:
        """Refuse a class with a parameter or a run option of a type that holds a path.

        A task is given a file by its path as an input, which it fingerprints
        and compares before a run, and a program by `program_paths`. A
        path held by a parameter or a run option, declared on the class or
        inherited, would be neither.

        Raises
        ------
        TypeError
            If a parameter or a run option of the class holds a path.
        """
        task_field_names = {task_field.name for task_field in fields(Task)}
        field_types = cls.__schema_types__()
        for task_field in fields(cls):
            kind = _field_kind(task_field)
            name = task_field.name
            if (
                task_field.init
                and kind is not _FieldKind.UNRECORDED
                and name not in task_field_names
                and field_types[name].contains(PurePath, PathField)
            ):
                raise TypeError(
                    f'The {kind.value} "{name}" of {cls.__name__} holds a path. A '
                    "task reads a file given by its path as an input: declare it "
                    "in requires as a PathInput, and give its path in input_paths."
                )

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
        FileReadError
            If the file cannot be read as a record
            (:meth:`TaskRecord.read`), or the project keeps the record of
            that task elsewhere.
        KeyError
            If the catalogue of the project has no process of the name in
            the record.
        ValueError
            If no directory above the file holds a ``project.json``. If the
            job of the record is not specified in the project. If the task
            cannot be made from the record. If the record is that of a task
            of another class than the one this is called on.
        """
        record_path = normalize_path(record_path)
        record = TaskRecord.read(record_path)
        production = MCProduction.containing(record_path)
        job = production.job(record.process, record.job_id)
        kept_path = job.task_dir(record.identity) / TaskRecord.file_name
        if kept_path != record_path:
            raise InvalidFileError(
                record_path,
                f"is the record of the task {record.identity.name} of job "
                f"{job.job_id} of {job.identity.process}, which its project keeps in "
                f"{kept_path.parent}",
                remedy=(
                    "Move the directory back there, or read the record that is "
                    "there."
                ),
            )
        task = job.get_task(record)
        if not isinstance(task, cls):
            raise ValueError(
                f"{record_path} is the record of a {type(task).__name__}, not "
                f"of a {cls.__name__}.\nRead it with {type(task).__name__}.read "
                "or Task.read."
            )
        return task

    def _inputs_in_record(self, records: "JobRecords") -> Mapping[str, TaskFile]:
        """Return the files that the record of this task holds for its inputs, by name.

        The record tells each input from an upstream task that has no named
        task which task to read. It is read from `records`, the records of
        the job that the inputs are looked for with, so that all the inputs
        take their tasks from one version of it. It is not read when every
        such input has a task named for it, in :attr:`input_tasks` or in
        :attr:`upstream`; the mapping is then empty, as it is for a task
        without a record.

        Raises
        ------
        FileReadError
            If the record of this task cannot be read (:attr:`record`).
        """
        if all(
            declaration.named_task_names(self, records)
            for declaration in self._inputs_without_input_task()
        ):
            return {}
        record = self._record_in(records)
        return {} if record is None else record.inputs

    def _inputs_without_input_task(self) -> "list[_UpstreamInput]":
        """Return the inputs from an upstream task that :attr:`input_tasks` leaves out."""
        from omphjc.jobs.task_input import UpstreamInput

        return [
            declaration
            for name, declaration in UpstreamInput.declared_in(self.requires).items()
            if name not in self.input_tasks
        ]

    def _validate_upstream(self, records: "JobRecords") -> None:
        """Refuse a task of :attr:`upstream` that no input reads.

        An input reads the task of :attr:`upstream` that is of its upstream
        class (:meth:`UpstreamInput.named_task_names
        <omphjc.jobs.task_input.UpstreamInput.named_task_names>`), unless
        :attr:`input_tasks` names a task for the input. Only the records of
        the tasks named are read, from `records`, and no output is looked at.

        Raises
        ------
        ValueError
            If no input is left to read a task of :attr:`upstream`, or the
            task is not of a class that such an input reads. If the job has
            no task of a name in :attr:`upstream`.
        """
        if not self.upstream:
            return
        unnamed_inputs = self._inputs_without_input_task()
        read_names = {
            task_name
            for declaration in unnamed_inputs
            for task_name in declaration.named_task_names(self, records)
        }
        unread_name = next(
            (name for name in self.upstream if name not in read_names), None
        )
        if unread_name is None:
            return
        names = f"The {self.name} task names {unread_name} in upstream"
        if not unnamed_inputs:
            raise ValueError(
                f"{names}, but has no input left to read it. Leave it out of "
                "upstream."
            )
        class_names = " or ".join(
            sorted({declaration.task.__name__ for declaration in unnamed_inputs})
        )
        raise ValueError(
            f"{names}, but {unread_name} is not a {class_names} task. Name a "
            f"{class_names} task, or leave it out of upstream."
        )

    def project_paths(self, paths: Mapping[str, Path]) -> dict[str, Path]:
        """Make paths below the project relative. Keep the root itself absolute."""
        root = self.job.project_dir
        return {
            name: path.relative_to(root) if root in path.parents else path
            for name, path in paths.items()
        }

    def configured_input_locations(self) -> dict[str, Path]:
        """Return configured paths by default key without accessing the filesystem.

        A location can name a file or a search directory. For example,
        ``models_dir`` tells a task where to look for the ``model`` input.
        Keep paths below the project root relative so the project can move.

        A new task uses this mapping for :attr:`input_defaults`. Reopening
        a task restores the saved mapping.
        """
        return {}

    def resolve_default_input_path(self, name: str) -> Path | None:
        """Resolve the path for one input when the caller supplies no override.

        The base class anchors a relative location at the project root
        and returns ``None`` if no location is configured. A subclass can
        search a directory, check a file or supply a built-in default.
        """
        from omphjc.jobs.task_input import PathInput

        declaration = self.requires.get(name)
        if not isinstance(declaration, PathInput):
            return None
        location = self.input_defaults.get(declaration.default_key or name)
        return self.project_dir / location if location is not None else None

    def input_path(self, name: str) -> Path | None:
        """Return the explicit path for `name` or resolve its default.

        An entry in :attr:`input_paths` bypasses :meth:`resolve_default_input_path`.
        Return ``None`` if neither source provides a path.
        """
        if name in self.input_paths:
            return self.input_paths[name]
        return self.resolve_default_input_path(name)

    def prepare(self) -> None:
        """Find the inputs of the task and complete its parameters, before a run.

        :meth:`run` calls the method first, at every call. Code that reads
        :attr:`inputs` without running the task calls the method itself::

            task.prepare()
            events = task.inputs["events"].load()

        The inputs are not set when the task is made. This method checks them
        and sets them, with the upstream tasks that they are read from
        (:attr:`input_sources`). The declaration of each input finds its file
        (:meth:`TaskInput.find_file
        <omphjc.jobs.task_input.TaskInput.find_file>`):

        - For an output of an upstream task
          (:class:`~omphjc.jobs.task_input.UpstreamInput`), the task is the
          first of: the one that :attr:`input_tasks` names for the input; the
          one of the input's class that :attr:`upstream` names; the one that
          the record of this task names; the only one of the input's class in
          the job. The file is the output as that task recorded it
          (:meth:`cached_outputs`). The task must be done, with its outputs of
          the recorded sizes, and current (:meth:`require_done`). The file
          itself is not read.
        - For an input given by its path
          (:class:`~omphjc.jobs.task_input.PathInput`), the file at that path
          (:meth:`input_path`) is read and recorded in the format of the
          input. An input that is not required and has no path is
          left out.

        A task of :attr:`upstream` that no input reads is refused before any
        input is looked for. Each record of the job that the call needs, of
        this task or of a task before it, is read once
        (:class:`~omphjc.jobs.job.JobRecords`), so two inputs that read one
        task see one version of its record.

        The class then derives parameters from the inputs
        (:meth:`derive_parameters`). Their entries are added to the fields of
        the task, under the given ones, so a given value wins. Each call
        works them out again.

        A call that is refused leaves the task as it was given, without
        inputs, sources and derived parameters.

        Raises
        ------
        ValueError
            If :attr:`upstream` names a task that no input reads, or several
            for one input. If an input without a named task has no task of its
            class in the job, or several; the message then says what to run
            or to name. If an upstream task has no record, is not of the
            class of its input, is not done or is out of date
            (:meth:`require_done`), or has no output of the name that the
            input reads. If a required input given by its path has no path.
            If a derived parameter is not valid.
        TypeError
            If the class derives entries of something that cannot take them
            (:meth:`can_derive`).
        FileReadError
            If the record of this task cannot be read. If nothing is at the
            path of an input given by its path
            (:class:`~omphjc.exceptions.MissingFileError`), or the path
            cannot be read as the input, such as a directory where its format
            reads a file (:class:`~omphjc.exceptions.UnreadableFileError`).
        """
        self._clear_preparation()
        try:
            self._prepare_inputs()
            completed = self._with_derived_parameters(self.derive_parameters())
        except BaseException:
            self._clear_preparation()
            raise
        for name, value in completed.items():
            object.__setattr__(self, name, value)
        object.__setattr__(self, "_is_prepared", True)

    def _clear_preparation(self) -> None:
        """Hold only what was given, as before the first :meth:`prepare`."""
        self.files.clear_inputs()
        object.__setattr__(self, "_is_prepared", False)
        for name, parameter in self._parameters_with_derived_entries().items():
            object.__setattr__(self, name, MergedMapping(parameter.given))

    def derive_parameters(self) -> Mapping[str, Mapping[Any, Any]]:
        """Return the entries that the inputs add to the parameters, by field name.

        A class writes the method for a parameter that depends on what the
        task reads, such as a cut that follows a setting of the generation::

            def derive_parameters(self):
                generation = self.input_sources["events"].task
                return {"cuts": {"pt": generation.run_card["ptj"]}}

        :meth:`prepare` calls the method once it has found the inputs, so
        :attr:`inputs` and :attr:`input_sources` are set. The fields of the
        task hold what was given. :attr:`parameters` is refused, since the
        derived entries are missing.

        Each name is that of a parameter that can take derived entries
        (:meth:`can_derive`), and each entry a whole value of that mapping.
        :meth:`prepare` adds the entries that were not given. They are the
        :attr:`~omphjc.schema.MergedMapping.derived` entries of the field, and the
        record holds them apart from the given ones. The base class adds none.
        """
        return {}

    @classmethod
    def can_derive(cls, name: str) -> bool:
        """Return whether :meth:`derive_parameters` can add entries to `name`.

        It can if `name` is a parameter of the class, declared with
        ``merge=True``, that may not be ``None``. It cannot add entries to a
        run option, or to a parameter of a single value, such as a number.
        """
        return (
            super().can_derive(name)
            and _field_kind(cls.__dataclass_fields__[name]) is _FieldKind.PARAMETER
        )

    def _with_derived_parameters(
        self, entries: Mapping[str, Mapping[Any, Any]]
    ) -> dict[str, Any]:
        """Return the parameters that `entries` complete, checked as in a new task."""
        method = f"{type(self).__name__}.derive_parameters"
        if not isinstance(entries, Mapping):
            raise TypeError(f"{method} must return a mapping, got {entries!r}")
        completed: dict[str, Any] = {}
        for name, derived in entries.items():
            if not self.can_derive(name):
                raise TypeError(
                    f"{method} returns {name!r}, which is not a parameter declared "
                    "with merge=True and a type without None"
                )
            if not isinstance(derived, Mapping):
                raise TypeError(
                    f"{method} must return a mapping for {name!r}, got {derived!r}"
                )
            place = key_path("parameters.derived", name)
            completed[name] = self.with_derived(
                name, getattr(self, name), derived, place
            )
        if not completed:
            return {}
        task = replace(self, **completed)
        return {name: getattr(task, name) for name in completed}

    def _prepare_inputs(self) -> None:
        """Set the inputs and their sources, from one reading of the job's records."""
        records = self.job.records()
        self._validate_upstream(records)
        recorded_files = self._inputs_in_record(records)
        inputs: dict[str, TaskFile] = {}
        sources: dict[str, InputSource] = {}
        for name, declaration in self.requires.items():
            input_file = declaration.find_file(
                name, self, recorded_files.get(name), records
            )
            if input_file is None:
                continue
            inputs[name] = input_file
            if input_file.task is not None:
                task = records.task(input_file.task)
                record = task.resolved_record(records[input_file.task])
                sources[name] = InputSource(task=task, record=record)
        self.files.set_inputs(inputs, sources)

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
        they are there in :meth:`derive_parameters`, :meth:`validate_run` and
        :meth:`execute`. They are the files as that call found them: reading
        the property reads nothing from disk. In :meth:`execute`, a file from
        outside the project is its copy or link in ``inputs/``
        (:meth:`run_protocol`). A task without an input gives an empty mapping.

        Raises
        ------
        RuntimeError
            If :meth:`prepare` has not been called, or its last call was
            refused.
        """
        return self.files.inputs

    @property
    def input_sources(self) -> dict[str, InputSource]:
        """The upstream task that each input is read from, by the name of the input.

        :attr:`inputs` gives the file. Its source gives the settings of the
        task that made it and what the run recorded::

            source = self.input_sources["events"]
            source.task.run_card["ptj"]
            source.record.metadata["n_events"]

        An input given by its path has no entry.

        :meth:`prepare` sets the sources together with :attr:`inputs`.
        Reading them reads nothing from disk, and a later run of the upstream
        task changes nothing until the next call. ``source.task.record``
        reads the disk again and may give that later run, so use
        ``source.record``.

        Raises
        ------
        RuntimeError
            If :meth:`prepare` has not been called, or its last call was
            refused.
        """
        return self.files.input_sources

    def require_done(self, records: "JobRecords | None" = None) -> TaskRecord:
        """Return the record of the task, which must be done, intact and current.

        A task that reads this one needs it:

        - done, with each output of the size in the record;
        - current: no input has changed since it ran, unless the change was
          accepted (``--accept-input``). This is checked up the chain, from
          the record of each upstream task.

        Parameters
        ----------
        records : JobRecords or None, optional
            The records of the job as the caller has read them
            (:meth:`Job.records <omphjc.jobs.job.Job.records>`), which the
            record of this task and of each task before it is taken from.
            Without them, the records are read now.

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

            If `records` are those of another job.
        """
        records = self._records_of_job(records)
        record = self._record_in(records)
        status, detail = (
            (TaskStatus.NOT_RUN, "") if record is None else record.current_status()
        )
        if status is TaskStatus.CHANGED:
            raise self._changed_output_error(detail)
        if record is None or status is not TaskStatus.DONE:
            raise ValueError(
                f"The {self.name} task of {self.job_dir} has not run to "
                f"completion; run {self.identity.command} first"
            )
        self.validate_current_inputs(record, records)
        return record

    def cached_outputs(
        self, records: "JobRecords | None" = None
    ) -> dict[str, TaskFile]:
        """Return the outputs of the latest run of the task, as its record holds them.

        Each output has the path, the size and the fingerprint in the record,
        and the format that the task gives it (:meth:`produces`). No output
        file is read::

            events = shower.cached_outputs()["events"].load()

        `records` are the records of the job as the caller has read them, as
        in :meth:`require_done`.

        Raises
        ------
        ValueError
            If the task is not done, or an output is missing or has another
            size than recorded (:meth:`require_done`).
        """
        return self.files.recorded_outputs(self.require_done(records).outputs)

    def validate_current_inputs(
        self, record: TaskRecord, records: "JobRecords | None" = None
    ) -> None:
        """Refuse the task when one of its inputs changed after it ran.

        `record` is the record of the task, done. The declaration of each
        input that the run read tells what its source holds now
        (:meth:`TaskInput.current_fingerprint
        <omphjc.jobs.task_input.TaskInput.current_fingerprint>`), which is
        compared with the file in the record:

        - For an output of an upstream task, the source is the task that the
          run read, as the record names it, whatever the task names now.
          That task is checked first in the same way, so the message
          names the first task to run again.
        - For an input given by its path, the source is the file that a new
          run would read (:meth:`input_path`).

        The task is current for a file that it read or was accepted for
        (:meth:`TaskRecord.is_input_kept_for`). An input is not compared when
        its source holds no file now: the upstream task is gone, is not done
        or has no such output, or the path is not given or does not exist. An
        input that the class no longer states is not compared either. An error
        while reading a path input or resolving its default propagates
        unless the file is missing.

        The record of each task before this one is taken from `records`, the
        records of the job as the caller has read them, as in
        :meth:`require_done`.

        Raises
        ------
        ValueError
            If an input of the task, or of a task before it, changed after
            that task ran and the change was not accepted. The message names
            the first task to run again, with ``--accept-input`` and
            ``--force``.

            If `records` are those of another job.
        """
        records = self._records_of_job(records)
        for name, recorded in record.inputs.items():
            declaration = self.requires.get(name)
            if declaration is None:
                continue
            current = declaration.current_fingerprint(name, self, recorded, records)
            if current is None or record.is_input_kept_for(name, current.fingerprint):
                continue
            raise ValueError(
                f"The {self.name} task of {self.job_dir} is out of date: it "
                f'read {name} with fingerprint "{recorded.fingerprint}", '
                f'but {current.holder} "{current.fingerprint}"; run '
                f"{self.identity.command} first, with --accept-input to keep its "
                "result or with --force to replace it"
            )

    def run(
        self, *, accept_input: bool = False, force: bool = False, locked: bool = True
    ) -> TaskRecord:
        """Run the task unless its result can be kept.

        A request is compared with the record of the task in two parts: the
        parameters of the task (:attr:`parameters`), and the fingerprint of
        the file of each input that it reads. A run is recorded with both,
        with the task that made each input and with the fields of the task.

        The task takes its lock before anything else
        (:class:`~omphjc.jobs.task_lock.TaskLock`) and holds it until the end
        of the run is written, so that one process at a time runs the task.
        Then the task is prepared (:meth:`prepare`). A task whose upstream
        task is not done is refused there, and the record of the task holds
        the fingerprint that each file has then.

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
        - A kept task whose software installed now states another version
          than the run that made the result recorded gives a
          :class:`SoftwareVersionWarning`, which names both versions.

        **A task that is not kept.** These requests are refused before
        anything is recorded or removed, and leave the task as it was:

        - a request while another process holds the lock of the task;
        - a request that the task cannot run (:meth:`validate_run`), and one
          whose required software cannot be found (:meth:`find_software`);
        - a task without a record whose directory already holds one of its
          :attr:`artifacts`, unless `force` is set.

        Otherwise a task without a record runs. A task that failed, was
        interrupted or lost an output runs again. The new run is added to the
        record when the parameters and the inputs are the same. Otherwise, or
        under `force`, the task starts a new record, and the logs and the
        heartbeat files of the runs that the earlier record listed are
        removed.

        **What is written.** The lock is the file ``omphjc-lock`` in the
        directory of the task; both are made when they are missing. The file
        stays once the task has a record. A refused request of a task without
        a record removes the lock file that it created, and the directories
        that it made (:class:`~omphjc.jobs.task_lock.TaskLock`); on Windows,
        which cannot remove an open file, the lock file stays. A kept task
        writes nothing else, except its record when it accepts an input. The
        first task of a job creates its ``job.json``. Each run gets a run ID
        and a log, ``logs/<run_id>.log`` in the directory of the task
        (:meth:`log_path`). It records the version of omphjc and what it found
        of each software (:meth:`find_software`): the file of each program that
        it starts, the versions that each installation states, and the
        optional software that is missing. It also
        gets a heartbeat file,
        ``logs/<run_id>.heartbeat`` (:meth:`heartbeat_path`), which is removed
        once the end of the run is recorded: by the run, or by the next run
        when its process was killed.

        **How a run is carried out.**

        1. The directory of the task is cleared of what an earlier run left,
           and stamped (:func:`omphjc.stamps.clear_artifacts`).
        2. :meth:`run_protocol` carries out the run: it places the inputs,
           does the work of the run, and checks and fingerprints the outputs.
           Its programs start in a :class:`~omphjc.programs.ProgramSession`,
           under the time limit. Meanwhile a thread touches the heartbeat
           file every :attr:`heartbeat_seconds`
           (:class:`~omphjc.heartbeat.Heartbeat`).
        3. The directory is sealed, also when a step failed.

        The record, ``task.json`` in the directory of the task, is written
        when the run starts and again when it ends, however it ends. A run
        that moves what an earlier run left records the folder as soon as it
        is made. A failed or interrupted run is therefore recorded as such,
        with what it used and that folder. A run whose result the record
        cannot hold is recorded as failed: an output in none of the base
        directories of the task (:attr:`base_dirs`), or metadata that JSON
        cannot write.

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
        locked : bool, optional
            Hold the lock of the task. Without it nothing stops another
            process from running the task at the same time, so it is set to
            ``False`` only where the file system has no locks. The directory
            of the task is made and checked in the same way with it and
            without it.

        Returns
        -------
        TaskRecord
            The record of the task, kept or new.

        Raises
        ------
        TaskLockedError
            If another process holds the lock of the task.
        ValueError
            If the task is recorded as done with other parameters or other
            inputs, or with an output of another size than recorded, and
            `force` is not set; the message names each parameter or each
            input that differs. If a ``job.json`` with another seed was
            written after the job was made. If `accept_input` and `force` are
            both set. If the record that a new one replaces lists
            a run whose ID is not a plain name; the record is then left as it
            was. If the record cannot hold the result of the run, which is
            then recorded as failed.
        FileReadError
            If :meth:`prepare` refuses a file that the task reads. If the
            ``task.json`` of the task or of a task before it cannot be read
            as a record, or is that of a task that ran with another seed than
            the job has.
        FileExistsError
            If the task has no record, its directory holds one of its
            artifacts and `force` is not set.
        SoftwareNotFoundError
            If a run would start without software that it requires, or with
            a file in `program_paths` that cannot be run
            (:meth:`~omphjc.software.InstalledSoftware.validate`).
        MissingFileError
            If the ``job.json`` of the directory was removed while the task
            ran. The task is then not recorded.
        OSError
            If the lock of the task cannot be taken, as on a file system
            without locks.
        ReplacedRunError
            If a newer run of the task started before this one ended. The
            record of the newer run is left unchanged, and the end of this
            one is not recorded.
        Exception
            Whatever :meth:`validate_run` or :meth:`warn_before_run` raised, before
            anything is recorded. Whatever the run raised, such as a
            :class:`~omphjc.stamps.StampError` or an error of
            :meth:`run_protocol`, after the failure is recorded.
        """
        if accept_input and force:
            raise ValueError("accept_input and force cannot both be set")
        with TaskLock(self.job, self.name, locked=locked):
            return self._run(accept_input=accept_input, force=force)

    def _run(self, *, accept_input: bool, force: bool) -> TaskRecord:
        """Carry out :meth:`run` once the lock of the task is taken, or without it."""
        self.prepare()
        inputs = self.inputs
        recorded_inputs = self.files.recorded_inputs(inputs)
        parameters = self.parameters
        input_fingerprints = {
            input_name: input_file.fingerprint
            for input_name, input_file in recorded_inputs.items()
            if input_file.fingerprint is not None
        }
        previous_record = self.record
        differences: list[Difference] = []
        if previous_record is not None and not force:
            differences = Difference.between_nested_mappings(
                parameters, previous_record.parameters, schema=type(self)
            )
            kept_record = self._kept_record(
                previous_record,
                differences,
                input_fingerprints,
                accept_input=accept_input,
            )
            if kept_record is not None:
                # Warn before the record changes, so that a warning made an
                # error by a filter leaves the record as it was.
                self._warn_of_other_versions(kept_record.latest_run)
                if kept_record != previous_record:
                    self._write_record(kept_record)
                self.files.keep_outputs(kept_record.outputs)
                return kept_record
        self._validate_own_names()
        artifacts = (*self.artifacts, self.placed_inputs_dir)
        # A retry keeps the earlier logs. A new request starts a fresh record.
        retry = previous_record
        removed_files: list[Path] = []
        if previous_record is not None:
            runs = previous_record.runs
            removed_files = [self.heartbeat_path(run.run_id) for run in runs]
            if (
                force
                or differences
                or previous_record.input_fingerprints != input_fingerprints
            ):
                retry = None
                removed_files.extend(self.log_path(run.run_id) for run in runs)
        validate_cleanup(
            inputs={
                f"{name} input of {self.name}": file.path
                for name, file in inputs.items()
            },
            targets=(
                *(self.task_dir / relative_posix_path(name) for name in artifacts),
                self.record_path,
                self.task_dir / STAMP_FILE,
                *removed_files,
            ),
        )
        self.validate_run()
        software = self.find_software()
        software.validate()
        heartbeat_seconds = self.heartbeat_seconds
        run_options = self.run_options
        given_parameters, derived_parameters = self._parameter_parts()
        overwrite = force or previous_record is not None
        if not overwrite:
            self._validate_unoccupied()
        # Refuse a redirected log directory before replacing the record.
        logs_dir = self.task_dir / LOGS_DIR
        validate_path(logs_dir, "directory", required=False, follow_symlinks=False)
        self.warn_before_run()
        self.job.record_identity()
        if retry is None:
            record = TaskRecord.running(
                self.job.identity,
                self.identity,
                run_options,
                given_parameters,
                recorded_inputs,
                derived_parameters=derived_parameters,
                heartbeat_seconds=heartbeat_seconds,
                software=software.records,
            )
        else:
            record = retry.rerun(
                given_parameters=given_parameters,
                derived_parameters=derived_parameters,
                run_options=run_options,
                inputs=recorded_inputs,
                heartbeat_seconds=heartbeat_seconds,
                software=software.records,
            )
        run_id = record.latest_run.run_id
        log_path = self.log_path(run_id)
        heartbeat_path = self.heartbeat_path(run_id)
        self._write_record(record)
        programs = ProgramSession(
            self.task_dir, log_path, program_paths=software.program_paths
        )
        try:
            remove_files(logs_dir, removed_files)
            logs_dir.mkdir(exist_ok=True)
            with (
                Heartbeat(heartbeat_path, heartbeat_seconds, log_path),
                self._opened_run(programs, artifacts) as set_aside_dir,
            ):
                if set_aside_dir is not None:
                    record = record.with_set_aside(
                        set_aside_dir.relative_to(self.job_dir).as_posix()
                    )
                    self._write_record(record)
                result = self.run_protocol(programs)
            self.files.validate_result(result.outputs, self.outputs)
            ended_record = record.done(result, usage=programs.usage.as_record())
            self._validate_recordable(ended_record)
        except BaseException as error:
            status = (
                RunStatus.INTERRUPTED
                if isinstance(error, _INTERRUPTIONS)
                else RunStatus.FAILED
            )
            message = str(error) or type(error).__name__
            usage = programs.usage.as_record()
            self._write_run_end(record.ended(status, message, usage=usage))
            raise
        self._write_run_end(ended_record)
        self.files.keep_outputs(ended_record.outputs)
        return ended_record

    def _warn_of_other_versions(self, run: TaskRun) -> None:
        """Warn once when `run` used other versions than a run would use now.

        `run` is the run that made the result that is kept. Each software is
        compared by its name in the task
        (:meth:`~omphjc.software.InstalledSoftware.version_changes`), and
        software that cannot be found now is not compared, since the result
        is kept without it.
        """
        changes = InstalledSoftware.version_changes(
            self.name, self.software, self.program_paths, run.software
        )
        if changes:
            warnings.warn(
                SoftwareVersionWarning(
                    f'The result of the task "{self.name}" of job '
                    f"{self.job.job_id} of {self.job.identity.process} was made with "
                    f"{'; '.join(map(str, changes))}. The result is kept: run "
                    f"{self.identity.command} with --force to make it again."
                ),
                stacklevel=4,
            )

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

    def _validate_recordable(self, record: TaskRecord) -> None:
        """Refuse the record of a finished run that ``task.json`` cannot hold.

        Raises
        ------
        ValueError
            If the record cannot be written, as when:

            - a file of the record is in none of the base directories of the
              task, or was not fingerprinted;
            - the record holds a value that JSON cannot write, such as a set
              in the metadata of the result.
        """
        try:
            record.relative_to(self.base_dirs).json_text()
        except (TypeError, ValueError) as error:
            raise ValueError(
                f'The result of the task "{self.name}" cannot be recorded: {error}'
            ) from None

    def _kept_record(
        self,
        record: TaskRecord,
        differences: list[Difference],
        input_fingerprints: dict[str, str],
        *,
        accept_input: bool,
    ) -> TaskRecord | None:
        """Decide whether the result of a previous request can be kept.

        Return the record to keep, including any accepted input changes.
        A failed or interrupted run can be retried. A completed run requires
        equivalent parameters, even if an output is missing.
        """
        if not record.is_done:
            return None
        if differences:
            raise self._inconsistency_error(
                "parameters",
                differences,
                "Rerun with the parameters the task ran with, or run this command "
                "again with --force to replace its result.",
            )
        status, detail = record.current_status()
        is_intact = status is TaskStatus.DONE
        if input_fingerprints != record.input_fingerprints:
            if is_intact and record.is_kept_for(input_fingerprints):
                return record
            same_inputs = input_fingerprints.keys() == record.inputs.keys()
            can_accept_input = is_intact and same_inputs
            if accept_input and can_accept_input:
                return record.with_accepted_inputs(input_fingerprints)
            raise self._changed_inputs_error(
                record, input_fingerprints, can_accept_input=can_accept_input
            )
        if is_intact:
            return record
        if status is TaskStatus.CHANGED:
            raise self._changed_output_error(detail)
        return None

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
        if can_accept_input:
            fix = (
                "Run this command again with --accept-input to keep its result "
                "for the current inputs, or with --force to replace it."
            )
        else:
            fix = "Run this command again with --force to replace its result."
        differences = Difference.between_mappings(
            input_fingerprints,
            record.input_fingerprints,
            name=lambda input_name: f"fingerprint of {input_name}",
        )
        return self._inconsistency_error("inputs", differences, fix)

    def _changed_output_error(self, detail: str) -> ValueError:
        """Return the refusal of a task whose output has another size than recorded.

        `detail` names the output and both sizes
        (:meth:`TaskRecord.current_status`).
        """
        return ValueError(
            f"{detail}; run {self.identity.command} with --force to regenerate "
            "the file"
        )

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
            f"{self.name} task in {self.job_dir} ({record_path}):\n"
            + Difference.format_lines(differences, indent=2)
            + f"\n{fix}"
        )

    def _write_run_end(self, record: TaskRecord) -> None:
        """Write `record`, which says how the latest run of the task ended.

        The heartbeat file of the run is then removed, also when the record
        cannot be written.

        Raises
        ------
        ReplacedRunError
            If the record on disk already holds a newer run of the task.
            That record is left unchanged.
        """
        run = record.latest_run
        try:
            recorded = self.record
            if recorded is not None and recorded.latest_run.run_id != run.run_id:
                raise ReplacedRunError(
                    f"Run {run.run_id!r} of the {self.name} task in "
                    f"{self.job_dir} is not "
                    f"recorded as {run.status.value}: run "
                    f"{recorded.latest_run.run_id!r} of the task started before it "
                    "ended"
                )
            self._write_record(record)
        finally:
            # A file left behind does no harm, since the heartbeat of a run is
            # read only while the run is recorded as running.
            with suppress(OSError):
                remove_files(
                    self.task_dir / LOGS_DIR, [self.heartbeat_path(run.run_id)]
                )

    def _write_record(self, record: TaskRecord) -> None:
        """Write `record` to the ``task.json`` of the task.

        The job directory must still hold its ``job.json``.
        """
        validate_path(
            self.job.identity_path,
            "file",
            subject=f"The outcome of the {self.name} task is not recorded",
        )
        self.record_path.parent.mkdir(exist_ok=True)
        record.relative_to(self.base_dirs).write(self.record_path)
