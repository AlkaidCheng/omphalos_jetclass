"""The task commands: one for each tool of a stage, which runs a task of a job.

A stage is a group of commands, such as ``omphjc shower``, and each tool that
has a task of the stage is a command of the group, such as ``omphjc shower
pythia``. A command runs its task and prints the report of the run.
"""

import functools
import warnings
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

import click

from omphjc.cli.formatting import (
    format_count,
    format_fingerprint,
    format_job_line,
    format_row,
    format_usage,
)
from omphjc.cli.options import (
    ACCEPT_INPUT_OPTION,
    EXISTING_FILE,
    FORCE_OPTION,
    JOB_ID_OPTION,
    LINK_INPUTS_OPTION,
    NO_LOCK_OPTION,
    SET_OPTION,
    TAG_OPTION,
    UPSTREAM_OPTION,
    find_project,
    parse_assignments,
    parse_upstream,
    project_job,
    project_options,
)
from omphjc.formats.card import Card
from omphjc.jobs import (
    EVENTS_OUTPUT,
    Job,
    ReplacedRunError,
    SoftwareVersionWarning,
    Task,
    TaskLockedError,
    TaskRecord,
)
from omphjc.programs import (
    ProgramError,
    TerminationError,
    command_line,
    exception_on_termination,
)
from omphjc.software import SoftwareNotFoundError
from omphjc.stamps import SetAsideFolder, StampError
from omphjc.tasks import DelphesSimulation, MadGraphGeneration, PythiaShower
from omphjc.tasks.delphes_simulation import DETECTOR_CARD_INPUT
from omphjc.tasks.families import GenerationTask, ShowerTask, SimulationTask
from omphjc.tools.pythia.cmnd import MatchingWarning

# The errors of a task command that are reported as a message, not a traceback.
# An OSError is also a refusal of the system, such as a tag too long for the
# name of a directory.
_TASK_ERRORS = (
    ValueError,
    OSError,
    StampError,
    ProgramError,
    TerminationError,
    ReplacedRunError,
    TaskLockedError,
)


class TaskFields(TypedDict):
    """The fields of every task class that the options of a command give."""

    tag: str | None
    upstream: Sequence[str]
    input_tasks: Mapping[str, str]


@dataclass(frozen=True)
class TaskOptions:
    """The options of every command that runs a task: its job and how it is run.

    Parameters
    ----------
    name : str
        The name of the process of the job.
    job_id : int
        The number of the job.
    project_name : str or None
        The registered project that ``--project`` names.
    project_dir : pathlib.Path or None
        The directory that ``--project-dir`` gives.
    force : bool
        Whether the task runs again and replaces its outputs.
    accept_input : bool
        Whether the finished result of the task is kept although the files
        that it reads have changed.
    locked : bool
        Whether the task holds its lock while it runs; ``--no-lock`` turns
        it off.
    tag : str or None
        The tag of the task, which tells it apart from another task of the
        same stage and tool.
    upstream : tuple[str, ...]
        The names of the upstream tasks that ``--upstream TASK`` gives.
    input_tasks : Mapping[str, str]
        The name of the task that ``--upstream INPUT=TASK`` gives for an
        input, by the name of the input.
    """

    name: str
    job_id: int
    project_name: str | None
    project_dir: Path | None
    force: bool
    accept_input: bool
    locked: bool
    tag: str | None
    upstream: tuple[str, ...]
    input_tasks: Mapping[str, str]

    def task_fields(self) -> TaskFields:
        """Return the fields that the options give to the task of any class.

        A command passes them to the class of its task beside the settings
        of that class: ``PythiaShower(job, **options.task_fields())``.
        """
        return {
            "tag": self.tag,
            "upstream": self.upstream,
            "input_tasks": self.input_tasks,
        }


def task_options(command: Callable[..., None]) -> Callable[..., None]:
    """Add the options of every command that runs a task to `command`.

    They are the process, ``--job-id``, ``--project``, ``--project-dir``,
    ``--force``, ``--accept-input``, ``--tag``, ``--upstream`` and
    ``--no-lock``. ``--help`` lists them in this order, before the options
    that `command` adds itself. `command` receives them as one
    :class:`TaskOptions`, its first argument, and gives it to
    :func:`run_task_command`.
    """

    @click.argument("name")
    @JOB_ID_OPTION
    @project_options
    @FORCE_OPTION
    @ACCEPT_INPUT_OPTION
    @TAG_OPTION
    @UPSTREAM_OPTION
    @NO_LOCK_OPTION
    @functools.wraps(command)
    def command_with_task_options(
        name: str,
        job_id: int,
        project_name: str | None,
        project_dir: Path | None,
        force: bool,
        accept_input: bool,
        tag: str | None,
        upstream_values: tuple[str, ...],
        no_lock: bool,
        **own_options: Any,
    ) -> None:
        upstream, input_tasks = parse_upstream(upstream_values)
        options = TaskOptions(
            name=name,
            job_id=job_id,
            project_name=project_name,
            project_dir=project_dir,
            force=force,
            accept_input=accept_input,
            locked=not no_lock,
            tag=tag,
            upstream=upstream,
            input_tasks=input_tasks,
        )
        command(options, **own_options)

    return command_with_task_options


class StageGroup(click.Group):
    """The commands of a stage, one for each tool that has a task of the stage.

    The group has the name of its stage, and each of its commands the name of
    a tool. A first argument that is not a tool is refused with the tools of
    the stage. A command written without its tool, a process followed by its
    options, is refused with the command to type when the stage has one tool:
    that command names the tool before the arguments given.
    """

    def resolve_command(
        self, ctx: click.Context, args: list[str]
    ) -> tuple[str | None, click.Command | None, list[str]]:
        """Return the command of the tool that `args` names first.

        Raises
        ------
        click.UsageError
            If the first argument is not a tool of the stage.
        """
        tools = self.list_commands(ctx)
        if ctx.resilient_parsing or not tools or args[0] in tools:
            return super().resolve_command(ctx, args)
        problem = f'"{args[0]}" is not a tool of the stage "{self.name}".'
        is_tool_left_out = len(args) > 1 and args[1].startswith("-")
        if is_tool_left_out and len(tools) == 1:
            command = command_line(["omphjc", str(self.name), tools[0], *args])
            remedy = f"Name the tool before the process:\n    {command}"
        else:
            remedy = (
                f'A command of the stage is "omphjc {self.name} TOOL [OPTIONS] NAME".'
            )
        raise click.UsageError(
            f"{problem} {remedy}\nThe tools of this stage: {', '.join(tools)}.",
            ctx=ctx,
        )


@click.group(GenerationTask.stage.name, cls=StageGroup)
def generate_group() -> None:
    """Generate the parton-level events of one job of a process."""


@click.group(ShowerTask.stage.name, cls=StageGroup)
def shower_group() -> None:
    """Shower the generated events of one job of a process."""


@click.group(SimulationTask.stage.name, cls=StageGroup)
def simulate_group() -> None:
    """Simulate the detector on the showered events of one job of a process."""


@generate_group.command(MadGraphGeneration.tool)
@task_options
@click.option(
    "--events", "n_events", type=int, required=True, help="Events to generate."
)
@click.option(
    "--cores",
    "n_cores",
    type=int,
    default=None,
    help="Cores MadGraph may use (default: every usable CPU).",
)
@click.option("--timeout", type=float, default=None, help="Seconds MadGraph may take.")
@click.option(
    "--mg5",
    "mg5_path",
    type=Path,
    metavar="FILE",
    default=None,
    help="MadGraph's bin/mg5_aMC (default: the one on PATH).",
)
@LINK_INPUTS_OPTION
def generate_madgraph(
    options: TaskOptions,
    n_events: int,
    n_cores: int | None,
    timeout: float | None,
    mg5_path: Path | None,
    link_inputs: bool,
) -> None:
    """Generate the parton-level events of one job of a process with MadGraph."""

    def make_task(job: Job) -> Task:
        return MadGraphGeneration(
            job,
            n_events=n_events,
            n_cores=n_cores,
            link_inputs=link_inputs,
            timeout_seconds=timeout,
            program_paths=_program_paths(madgraph=mg5_path),
            **options.task_fields(),
        )

    run_task_command(
        options,
        make_task,
        title="MadGraph generation",
        lines=_generation_lines,
        program_options={"madgraph": "--mg5"},
    )


def _generation_lines(task: Task, record: TaskRecord) -> Iterator[str]:
    """Yield what the generation `task` ran with and what it made."""
    job = task.job
    metadata = record.metadata
    yield f"  MadGraph {metadata['madgraph_version']}, seed {record.parameters['seed']}"
    yield format_row("events requested", record.parameters["n_events"])
    yield format_row("events generated", metadata["n_events"])
    cross_section = (
        f"{metadata['cross_section_pb']:g}"
        f" +- {metadata['cross_section_error_pb']:.3g} pb"
    )
    yield format_row("cross section", cross_section)
    yield format_row("event file", job.relative_path(_events_path(record)))
    log_path = task.log_path(record.latest_run.run_id)
    yield format_row("log", job.relative_path(log_path))
    yield format_row("cards", _format_card_paths(task, record))


@shower_group.command(PythiaShower.tool)
@task_options
@SET_OPTION
@click.option(
    "--timeout", type=float, default=None, help="Seconds DelphesPythia8 may take."
)
@click.option(
    "--delphes-pythia8",
    "delphes_pythia8_path",
    type=Path,
    metavar="FILE",
    default=None,
    help=(
        "DelphesPythia8, the program of Delphes that runs Pythia 8 "
        "(default: the one on PATH)."
    ),
)
def shower_pythia(
    options: TaskOptions,
    assignments: tuple[str, ...],
    timeout: float | None,
    delphes_pythia8_path: Path | None,
) -> None:
    """Shower one job's generated events with Pythia 8; the detector comes later."""
    settings = parse_assignments(assignments)

    def make_task(job: Job) -> Task:
        return PythiaShower(
            job,
            pythia_settings=settings,
            timeout_seconds=timeout,
            program_paths=_program_paths(pythia=delphes_pythia8_path),
            **options.task_fields(),
        )

    run_task_command(
        options,
        make_task,
        title="Pythia shower",
        lines=_shower_lines,
        program_options={"pythia": "--delphes-pythia8"},
    )


def _shower_lines(task: Task, record: TaskRecord) -> Iterator[str]:
    """Yield what the shower `task` ran with and what it made."""
    job = task.job
    metadata = record.metadata
    yield f"  Pythia {metadata['pythia_version']}, seed {record.parameters['seed']}"
    yield format_row("events read", metadata["events_read"])
    yield format_row("events kept", metadata["n_events"])
    if "matching_efficiency" in metadata:
        yield format_row("kept by matching", f"{metadata['matching_efficiency']:.1%}")
    yield format_row("output", job.relative_path(_events_path(record)))
    log_path = task.log_path(record.latest_run.run_id)
    yield format_row("log", job.relative_path(log_path))
    yield format_row("settings", _format_card_paths(task, record))


@simulate_group.command(DelphesSimulation.tool)
@task_options
@click.option(
    "--card",
    "detector_card_path",
    type=EXISTING_FILE,
    default=None,
    help="Detector card to run instead of the process's.",
)
@LINK_INPUTS_OPTION
@click.option(
    "--timeout", type=float, default=None, help="Seconds DelphesROOT may take."
)
@click.option(
    "--delphes-root",
    "delphes_root_path",
    type=Path,
    metavar="FILE",
    default=None,
    help="Delphes's DelphesROOT (default: the one on PATH).",
)
def simulate_delphes(
    options: TaskOptions,
    detector_card_path: Path | None,
    link_inputs: bool,
    timeout: float | None,
    delphes_root_path: Path | None,
) -> None:
    """Simulate the detector on one job's showered events with Delphes."""

    def make_task(job: Job) -> Task:
        input_paths = {}
        if detector_card_path is not None:
            input_paths[DETECTOR_CARD_INPUT] = detector_card_path
        return DelphesSimulation(
            job,
            input_paths=input_paths,
            link_inputs=link_inputs,
            timeout_seconds=timeout,
            program_paths=_program_paths(delphes=delphes_root_path),
            **options.task_fields(),
        )

    run_task_command(
        options,
        make_task,
        title="Delphes simulation",
        lines=_simulation_lines,
        program_options={"delphes": "--delphes-root"},
    )


def _simulation_lines(task: Task, record: TaskRecord) -> Iterator[str]:
    """Yield what the simulation `task` ran with and what it made."""
    job = task.job
    yield format_row("card", _format_card_paths(task, record))
    yield format_row("seed", record.parameters["seed"])
    yield format_row("events", record.metadata["n_events"])
    yield format_row("output", job.relative_path(_events_path(record)))
    log_path = task.log_path(record.latest_run.run_id)
    yield format_row("log", job.relative_path(log_path))


def _events_path(record: TaskRecord) -> Path:
    """Return the event file in `record`, the record of a task that made one."""
    return record.outputs[EVENTS_OUTPUT].path


def _format_card_paths(task: Task, record: TaskRecord) -> str:
    """Return the paths of the cards that `task` wrote, as one line of a report.

    The cards are the outputs whose format is a card. The paths are relative
    to the job directory.
    """
    return ", ".join(
        task.job.relative_path(record.outputs[name].path)
        for name, output in task.outputs.items()
        if output.format is not None and issubclass(output.format, Card)
    )


def _program_paths(**paths: Path | None) -> dict[str, Path]:
    """Return the path given for each program, by its name in the task.

    A program whose option was not given is left out, so that the task looks
    it up on PATH.
    """
    return {name: path for name, path in paths.items() if path is not None}


def run_task_command(
    options: TaskOptions,
    make_task: Callable[[Job], Task],
    *,
    title: str,
    lines: Callable[[Task, TaskRecord], Iterable[str]],
    program_options: Mapping[str, str],
) -> None:
    """Run the task that `make_task` makes for the job of `options`; print its report.

    ``--accept-input`` together with ``--force`` is refused before anything
    is read. The project of `options` is then found and printed
    (:func:`omphjc.cli.options.find_project`), and its job is made.

    The report holds, in order:

    - the job and its directory;
    - `title`, which names the task, and whether the result was kept;
    - the ID of the task's latest run;
    - an ``<input> from`` row for each input that the task read from an
      upstream task, and an ``<input> requested from`` row when the command
      asked for another task than the one read;
    - the rows that `lines` gives;
    - an ``input <name>`` row for each input that the task was kept for
      although it read other events;
    - the number of runs and the status of each, when the task has more than
      one run;
    - what the latest run took;
    - the folders that earlier runs of the job set aside, when there are any.

    A warning of the run, such as a :class:`~omphjc.jobs.SoftwareVersionWarning`
    of a kept result, is printed after the report, to the standard error. An
    error in :data:`_TASK_ERRORS` becomes a :class:`click.ClickException`: the
    warnings are printed, and nothing of the report.
    Software that cannot be found is reported with its option in
    `program_options`, the option of the command that gives the path of a
    program, by the name of the program in the software of the task; for
    software without an option, the message says how to install it.
    """
    if options.accept_input and options.force:
        raise click.UsageError("--accept-input and --force cannot be used together.")
    production = find_project(options.project_name, options.project_dir)
    job = project_job(production, options.name, options.job_id)
    caught_warnings: list[warnings.WarningMessage] = []
    try:
        task = make_task(job)
        previous_record = task.record
        with (
            exception_on_termination(),
            warnings.catch_warnings(record=True) as caught_warnings,
        ):
            record = task.run(
                accept_input=options.accept_input,
                force=options.force,
                locked=options.locked,
            )
        set_aside = job.set_aside_folders()
    except SoftwareNotFoundError as error:
        _print_warnings(caught_warnings)
        message = error.message(program_options.get(error.name))
        raise click.ClickException(message) from error
    except _TASK_ERRORS as error:
        _print_warnings(caught_warnings)
        raise click.ClickException(str(error)) from error
    kept = previous_record is not None and record.runs == previous_record.runs
    outcome = "done, kept from an earlier run" if kept else "done"
    click.echo(format_job_line(job.spec.name, job.job_id, job.job_dir))
    click.echo(f"{title}: {outcome}")
    click.echo(format_row("run ID", record.latest_run.run_id))
    _report_upstream_tasks(task, record)
    for line in lines(task, record):
        click.echo(line)
    _report_accepted_input(task, record)
    if len(record.runs) > 1:
        statuses = ", ".join(run.status.value for run in record.runs)
        click.echo(format_row("runs", f"{len(record.runs)} ({statuses})"))
    click.echo(format_row("took", format_usage(record.latest_run.usage)))
    _report_set_aside(set_aside)
    _print_warnings(caught_warnings)


def _print_warnings(caught_warnings: Iterable[warnings.WarningMessage]) -> None:
    """Print the warnings that a run gave, to the standard error.

    Print the message alone for software and matching warnings. Other
    warnings keep the format that Python gives them.
    """
    for caught in caught_warnings:
        if issubclass(caught.category, (SoftwareVersionWarning, MatchingWarning)):
            click.echo(f"Warning: {caught.message}", err=True)
        else:
            warnings.showwarning(
                caught.message,
                caught.category,
                caught.filename,
                caught.lineno,
                caught.file,
                caught.line,
            )


def _report_upstream_tasks(task: Task, record: TaskRecord) -> None:
    """Print the upstream task that each input of `record` was read from.

    An input that reads a task has an ``<input> from`` row with the name of
    the task in the record. A result can be kept for a command that asked
    for another task, one that holds the same file or one whose file was
    accepted; an ``<input> requested from`` row then names the task asked for.
    """
    for input_name, read_file in record.inputs.items():
        if read_file.task is None:
            continue
        click.echo(format_row(f"{input_name} from", read_file.task))
        requested_task = task.inputs[input_name].task
        if requested_task != read_file.task:
            click.echo(format_row(f"{input_name} requested from", requested_task))


def _report_accepted_input(task: Task, record: TaskRecord) -> None:
    """Print the ``input`` rows of a task that was kept for other inputs.

    One row is printed for each input that holds an acceptance and whose
    file differs from the one `task` read.
    """
    for input_name, accepted_input in record.accepted.items():
        read_fingerprint = record.input_fingerprints[input_name]
        if task.inputs[input_name].fingerprint == read_fingerprint:
            continue
        acceptance = (
            f"accepted (ran on {format_fingerprint(read_fingerprint)}, "
            f"accepted for {format_fingerprint(accepted_input.fingerprint)})"
        )
        click.echo(format_row(f"input {input_name}", acceptance))


def _report_set_aside(folders: list[SetAsideFolder]) -> None:
    """Print how many folders earlier runs set aside, when there are any."""
    if not folders:
        return
    count = format_count(len(folders), "folder")
    click.echo(
        format_row(
            "set aside",
            f"{count} left by earlier runs; omphjc clean --set-aside deletes them",
        )
    )
