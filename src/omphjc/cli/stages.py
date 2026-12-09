"""The stage commands: each runs the task of a stage of a job and prints its report."""

from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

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
    SET_OPTION,
    find_project,
    parse_assignment,
    project_job,
    project_options,
)
from omphjc.formats.card import Card
from omphjc.jobs import (
    EVENTS_OUTPUT,
    Job,
    ProgramNotFoundError,
    ReplacedRunError,
    Task,
    TaskRecord,
)
from omphjc.programs import ProgramError, TerminationError, exception_on_termination
from omphjc.stamps import SetAsideFolder, StampError
from omphjc.tasks import DelphesSimulation, MadGraphGeneration, PythiaShower
from omphjc.tasks.delphes_simulation import DETECTOR_CARD_INPUT

# The errors of a stage command that are reported as a message, not a traceback.
_STAGE_ERRORS = (
    ValueError,
    FileExistsError,
    FileNotFoundError,
    StampError,
    ProgramError,
    TerminationError,
    ReplacedRunError,
)


@click.command("generate")
@click.argument("name")
@JOB_ID_OPTION
@click.option(
    "--events", "n_events", type=int, required=True, help="Events to generate."
)
@project_options
@click.option(
    "--cores",
    "n_cores",
    type=int,
    default=None,
    help="Cores MadGraph may use (default: every usable CPU).",
)
@click.option("--timeout", type=float, default=None, help="Seconds MadGraph may take.")
@FORCE_OPTION
@click.option(
    "--mg5",
    "mg5_path",
    type=EXISTING_FILE,
    default=None,
    help="MadGraph's bin/mg5_aMC (default: the one on PATH).",
)
@LINK_INPUTS_OPTION
@ACCEPT_INPUT_OPTION
def generate_job(
    name: str,
    job_id: int,
    n_events: int,
    project_name: str | None,
    project_dir: Path | None,
    n_cores: int | None,
    timeout: float | None,
    force: bool,
    mg5_path: Path | None,
    link_inputs: bool,
    accept_input: bool,
) -> None:
    """Generate the parton-level events of one job of a process with MadGraph."""
    _refuse_accept_input_with_force(accept_input, force)
    job = project_job(find_project(project_name, project_dir), name, job_id)

    def make_task(job: Job) -> Task:
        return MadGraphGeneration(
            job,
            n_events=n_events,
            n_cores=n_cores,
            link_inputs=link_inputs,
            timeout_seconds=timeout,
            program_path=mg5_path,
        )

    _run_stage_command(
        job,
        make_task=make_task,
        title="MadGraph generation",
        lines=_generation_lines,
        program_option="--mg5",
        accept_input=accept_input,
        force=force,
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


@click.command("shower")
@click.argument("name")
@JOB_ID_OPTION
@project_options
@SET_OPTION
@click.option(
    "--timeout", type=float, default=None, help="Seconds DelphesPythia8 may take."
)
@FORCE_OPTION
@click.option(
    "--delphes-pythia8",
    "delphes_pythia8_path",
    type=EXISTING_FILE,
    default=None,
    help="Delphes's DelphesPythia8 (default: the one on PATH).",
)
@ACCEPT_INPUT_OPTION
def shower_job(
    name: str,
    job_id: int,
    project_name: str | None,
    project_dir: Path | None,
    assignments: tuple[str, ...],
    timeout: float | None,
    force: bool,
    delphes_pythia8_path: Path | None,
    accept_input: bool,
) -> None:
    """Shower one job's generated events with Pythia 8; the detector comes later."""
    _refuse_accept_input_with_force(accept_input, force)
    job = project_job(find_project(project_name, project_dir), name, job_id)
    overrides = dict(parse_assignment(item) for item in assignments)

    def make_task(job: Job) -> Task:
        return PythiaShower(
            job,
            overrides=overrides,
            timeout_seconds=timeout,
            program_path=delphes_pythia8_path,
        )

    _run_stage_command(
        job,
        make_task=make_task,
        title="Pythia shower",
        lines=_shower_lines,
        program_option="--delphes-pythia8",
        accept_input=accept_input,
        force=force,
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


@click.command("simulate")
@click.argument("name")
@JOB_ID_OPTION
@project_options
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
@FORCE_OPTION
@click.option(
    "--delphes-root",
    "delphes_root_path",
    type=EXISTING_FILE,
    default=None,
    help="Delphes's DelphesROOT (default: the one on PATH).",
)
@ACCEPT_INPUT_OPTION
def simulate_job(
    name: str,
    job_id: int,
    project_name: str | None,
    project_dir: Path | None,
    detector_card_path: Path | None,
    link_inputs: bool,
    timeout: float | None,
    force: bool,
    delphes_root_path: Path | None,
    accept_input: bool,
) -> None:
    """Simulate the detector on one job's showered events with Delphes."""
    _refuse_accept_input_with_force(accept_input, force)
    job = project_job(find_project(project_name, project_dir), name, job_id)

    def make_task(job: Job) -> Task:
        input_paths = {}
        if detector_card_path is not None:
            input_paths[DETECTOR_CARD_INPUT] = detector_card_path
        return DelphesSimulation(
            job,
            input_paths=input_paths,
            link_inputs=link_inputs,
            timeout_seconds=timeout,
            program_path=delphes_root_path,
        )

    _run_stage_command(
        job,
        make_task=make_task,
        title="Delphes simulation",
        lines=_simulation_lines,
        program_option="--delphes-root",
        accept_input=accept_input,
        force=force,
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


def _run_stage_command(
    job: Job,
    *,
    make_task: Callable[[Job], Task],
    title: str,
    lines: Callable[[Task, TaskRecord], Iterable[str]],
    program_option: str,
    accept_input: bool = False,
    force: bool = False,
) -> None:
    """Run the task that `make_task` makes for `job`; print its report.

    The report holds, in order:

    - the job and its directory;
    - `title`, which names the task, and whether the result was kept;
    - the ID of the task's latest run;
    - the rows that `lines` gives;
    - an ``input <name>`` row for each input that the task was kept for
      although it read other events;
    - the number of runs and the status of each, when the task has more than
      one run;
    - what the latest run took;
    - the folders that earlier runs of the job set aside, when there are any.

    An error in :data:`_STAGE_ERRORS` becomes a :class:`click.ClickException`,
    and nothing of the report is printed.
    A program that cannot be found is reported with `program_option`, the
    option of the command that gives its path.
    """
    try:
        task = make_task(job)
        previous_record = task.record
        with exception_on_termination():
            record = task.run(accept_input=accept_input, force=force)
        set_aside = job.set_aside_folders()
    except ProgramNotFoundError as error:
        raise click.ClickException(error.message(program_option)) from error
    except _STAGE_ERRORS as error:
        raise click.ClickException(str(error)) from error
    kept = previous_record is not None and record.runs == previous_record.runs
    outcome = "done, kept from an earlier run" if kept else "done"
    click.echo(format_job_line(job.spec.name, job.job_id, job.job_dir))
    click.echo(f"{title}: {outcome}")
    click.echo(format_row("run ID", record.latest_run.run_id))
    for line in lines(task, record):
        click.echo(line)
    _report_accepted_input(task, record)
    if len(record.runs) > 1:
        statuses = ", ".join(run.status.value for run in record.runs)
        click.echo(format_row("runs", f"{len(record.runs)} ({statuses})"))
    click.echo(format_row("took", format_usage(record.latest_run.usage)))
    _report_set_aside(set_aside)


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


def _refuse_accept_input_with_force(accept_input: bool, force: bool) -> None:
    """Refuse ``--accept-input`` together with ``--force``."""
    if accept_input and force:
        raise click.UsageError("--accept-input and --force cannot be used together.")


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
