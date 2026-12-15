"""The click options and argument helpers that several commands share.

A command applies an option in its own decorator stack, which sets the option's
place in the command's ``--help``.
"""

import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, TypeVar

import click
from click.core import ParameterSource

from omphjc.config_paths import DEFAULT_CATALOGUE_NAME, resolve_catalogue
from omphjc.exceptions import FileReadError
from omphjc.jobs import Job
from omphjc.processes import ProcessSpec, find_process
from omphjc.projects import MCProduction, NotAProjectError
from omphjc.tools.pythia.cmnd import validate_settings

Catalogue = Mapping[str, ProcessSpec]
_CommandT = TypeVar("_CommandT", bound=Callable[..., Any])

EXISTING_FILE = click.Path(exists=True, dir_okay=False, path_type=Path)

JOB_ID_OPTION = click.option(
    "--job-id",
    "job_id",
    type=int,
    required=True,
    help="Job number; the seed of every program follows from it.",
)
_PROJECT_OPTION = click.option(
    "--project",
    "project_name",
    default=None,
    envvar="OMPHJC_PROJECT",
    show_envvar=True,
    metavar="NAME",
    help="Registered project to work on.",
)
_PROJECT_DIR_OPTION = click.option(
    "--project-dir",
    "project_dir",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    metavar="DIR",
    help=(
        "Directory of the project to work on, or a directory inside it (default: "
        "the current directory)."
    ),
)
FORCE_OPTION = click.option(
    "--force", is_flag=True, help="Run the task again, replacing its outputs."
)
ACCEPT_INPUT_OPTION = click.option(
    "--accept-input",
    is_flag=True,
    help="Keep the task's finished result although the files it reads have changed.",
)
TAG_OPTION = click.option(
    "--tag",
    default=None,
    metavar="TAG",
    help="Tag of the task, in lowercase letters, digits, '_' and '-'; a tagged "
    "task is run and kept beside the one without a tag.",
)
NO_LOCK_OPTION = click.option(
    "--no-lock",
    "no_lock",
    is_flag=True,
    help="Go without the lock that keeps two processes from changing a task at "
    "once; only for a file system without locks.",
)
UPSTREAM_OPTION = click.option(
    "--upstream",
    "upstream_values",
    multiple=True,
    metavar="[INPUT=]TASK",
    help="Name of the task of the job to read from, with INPUT= for that "
    "input only; may be repeated.",
)
LINK_INPUTS_OPTION = click.option(
    "--link-inputs",
    is_flag=True,
    help="Link the files that the task reads from outside the project, in "
    "place of copying them into its directory.",
)
SET_OPTION = click.option(
    "--set",
    "assignments",
    multiple=True,
    metavar="KEY=VALUE",
    help="Set a Pythia setting by name. Repeat for different settings. "
    "The run supplies the input file, event count and seed.",
)


def _resolved_catalogue_path(
    context: click.Context, parameter: click.Parameter, value: str
) -> Path:
    """Return the path of the catalogue that the value of ``--catalogue`` names."""
    try:
        return resolve_catalogue(value)
    except (FileReadError, ValueError) as error:
        raise click.BadParameter(str(error), context, parameter) from None


CATALOGUE_OPTION = click.option(
    "--catalogue",
    "catalogue_path",
    default=DEFAULT_CATALOGUE_NAME,
    callback=_resolved_catalogue_path,
    envvar="OMPHJC_CATALOGUE",
    metavar="NAME|PATH",
    help=(
        "Process catalogue: the name of one that omphjc includes, or the path of a "
        f"file (default: {DEFAULT_CATALOGUE_NAME})."
    ),
)


def project_options(command: _CommandT) -> _CommandT:
    """Add ``--project`` and ``--project-dir``, which choose a command's project."""
    return _PROJECT_OPTION(_PROJECT_DIR_OPTION(command))


def find_project(project_name: str | None, project_dir: Path | None) -> MCProduction:
    """Return the project that a command works on, and print it.

    The project is the first of these that is given:

    - the project that ``--project`` names, or the one that holds the directory
      that ``--project-dir`` names;
    - the project that ``OMPHJC_PROJECT`` names;
    - the project that holds the current directory;
    - the active project, if standard input is a terminal. A batch job thus
      never runs in a project that was switched to after it was submitted.

    The printed line names the project and its directory.

    Raises
    ------
    click.UsageError
        If both ``--project`` and ``--project-dir`` are given.
    click.ClickException
        If no project is found, which the message says how to name or start,
        or the project that is found cannot be opened.
    """
    context = click.get_current_context()
    name_source = context.get_parameter_source("project_name")
    named_by_option = name_source is ParameterSource.COMMANDLINE
    if named_by_option and project_dir is not None:
        raise click.UsageError("Give --project or --project-dir, not both.")
    try:
        if project_dir is not None:
            production = _containing_project(project_dir)
        elif project_name is not None:
            production = MCProduction.from_name(project_name)
        else:
            production = _project_of_current_directory()
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    click.echo(f'Project "{production.name}": {production.project_dir}')
    return production


def _containing_project(project_dir: Path) -> MCProduction:
    """Return the project that holds `project_dir`.

    Raises
    ------
    click.ClickException
        If no project holds `project_dir`; the message says how to start one.
    """
    try:
        return MCProduction.containing(project_dir)
    except NotAProjectError as error:
        raise click.ClickException(
            f"{error}. Start one with: omphjc project init NAME --dir {project_dir}"
        ) from error


def _project_of_current_directory() -> MCProduction:
    """Return the project of the current directory, or else the active project.

    The active project is used only if standard input is a terminal.

    Raises
    ------
    click.ClickException
        If neither is found; the message gives every way to name a project.
    """
    try:
        return MCProduction.containing(Path.cwd())
    except NotAProjectError as error:
        active = MCProduction.active() if _stdin_is_terminal() else None
        if active is None:
            raise click.ClickException(_no_project_message(error)) from error
    return active


def _no_project_message(not_in_project: NotAProjectError) -> str:
    """Return the refusal of a command that found no project to work on."""
    active_name = MCProduction.registry().active_name()
    if active_name is None:
        return (
            f"{not_in_project}, and no project is active. Name a project with "
            "--project NAME, --project-dir DIR or OMPHJC_PROJECT, or start one with: "
            "omphjc project init NAME"
        )
    return (
        f'{not_in_project}. The active project "{active_name}" is used only from a '
        'terminal, so that a batch job does not follow a later "omphjc project '
        f'switch". Name it with --project {active_name} or '
        f"OMPHJC_PROJECT={active_name}."
    )


def _stdin_is_terminal() -> bool:
    """Return whether standard input is a terminal, as for a command typed by hand."""
    return sys.stdin is not None and sys.stdin.isatty()


def project_job(production: MCProduction, name: str, job_id: int) -> Job:
    """Return job `job_id` of the process `name` of `production`.

    The project makes the job, which runs the project's copy of the catalogue.

    Raises
    ------
    click.ClickException
        If the copy has changed, or the job is refused.
    click.BadParameter
        If the catalogue has no process `name`.
    """
    try:
        return production.job(name, job_id)
    except KeyError as error:
        raise click.BadParameter(error.args[0]) from None
    except ValueError as error:
        raise click.ClickException(str(error)) from error


def lookup_process(specs: Catalogue, name: str) -> ProcessSpec:
    """Return the process `name` of the catalogue `specs`.

    Raises
    ------
    click.BadParameter
        If the catalogue has no process `name`; the message lists the ones it has.
    """
    try:
        return find_process(specs, name)
    except KeyError as error:
        raise click.BadParameter(error.args[0]) from None


def parse_upstream(
    values: Iterable[str],
) -> tuple[tuple[str, ...], dict[str, str]]:
    """Return the tasks that ``--upstream`` names, and the task of each input.

    A value has one of two forms:

    - ``TASK`` names a task, which every input that reads a task of its
      class reads (:attr:`Task.upstream <omphjc.jobs.task.Task.upstream>`);
    - ``INPUT=TASK`` names the task of one input (:attr:`Task.input_tasks
      <omphjc.jobs.task.Task.input_tasks>`).

    A value is split at its last ``=``: the name of a task holds none, and
    the name of an input may.

    Parameters
    ----------
    values : Iterable[str]
        The values of the option, one for each time it is given.

    Returns
    -------
    tuple[tuple[str, ...], dict[str, str]]
        The task names, in the order given, and the name of the task of
        each input named, by the name of the input.

    Raises
    ------
    click.UsageError
        If a value has no task or an empty input, or two values name the
        same input.
    """
    task_names: list[str] = []
    input_tasks: dict[str, str] = {}
    for value in values:
        input_name, separator, task_name = value.rpartition("=")
        if not task_name or (separator and not input_name):
            raise click.UsageError(
                f'--upstream takes TASK or INPUT=TASK, got "{value}".'
            )
        if not separator:
            task_names.append(task_name)
        elif input_name in input_tasks:
            raise click.UsageError(
                f'--upstream names the input "{input_name}" twice. Give it '
                f"once, as in\n    --upstream {input_name}={input_tasks[input_name]}"
            )
        else:
            input_tasks[input_name] = task_name
    return tuple(task_names), input_tasks


def parse_assignments(assignments: Iterable[str]) -> dict[str, str]:
    """Read the Pythia settings given by repeated ``--set KEY=VALUE`` options.

    Raises
    ------
    click.UsageError
        If an assignment is malformed, repeated or reserved for the run.
    """
    settings = {}
    seen = set()
    for text in assignments:
        key, separator, value = text.partition("=")
        key, value = key.strip(), value.strip()
        if not separator or not key or not value:
            raise click.BadParameter(
                f"expected KEY=VALUE, got {text!r}", param_hint="--set"
            )
        if key.lower() in seen:
            raise click.BadParameter(f"repeated setting {key!r}", param_hint="--set")
        seen.add(key.lower())
        settings[key] = value
    try:
        validate_settings(settings, "--set")
    except ValueError as error:
        raise click.UsageError(str(error)) from None
    return settings
