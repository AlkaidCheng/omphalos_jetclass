"""The click options and argument helpers that several commands share.

A command applies an option in its own decorator stack, which sets the option's
place in the command's ``--help``.
"""

import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypeVar

import click
from click.core import ParameterSource

from omphjc.config_paths import DEFAULT_CATALOGUE_NAME, resolve_catalogue
from omphjc.jobs import Job
from omphjc.processes import (
    CatalogueError,
    ProcessSpec,
    find_process,
    read_catalogue,
)
from omphjc.projects import MCProduction, NotAProjectError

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
    "--force", is_flag=True, help="Run the stage again, replacing its outputs."
)
ACCEPT_INPUT_OPTION = click.option(
    "--accept-input",
    is_flag=True,
    help="Keep the stage's finished result although the files it reads have changed.",
)
SET_OPTION = click.option(
    "--set",
    "assignments",
    multiple=True,
    metavar="KEY=VALUE",
    help="Override one Pythia setting; may be repeated.",
)


def _resolved_catalogue_path(
    context: click.Context, parameter: click.Parameter, value: str
) -> Path:
    """Return the path of the catalogue that the value of ``--catalogue`` names."""
    try:
        return resolve_catalogue(value)
    except (FileNotFoundError, ValueError) as error:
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


def read_processes(path: Path) -> Catalogue:
    """Return the processes of the catalogue at `path`, by name.

    Raises
    ------
    click.ClickException
        If the file is not a catalogue; the message names the file.
    """
    try:
        return read_catalogue(path)
    except CatalogueError as error:
        raise click.ClickException(str(error)) from error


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

    The printed line names the project, its directory and how it was found.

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
            origin = "found from --project-dir"
        elif project_name is not None:
            production = MCProduction.from_name(project_name)
            origin = f"named by {'--project' if named_by_option else 'OMPHJC_PROJECT'}"
        else:
            production, origin = _project_of_current_directory()
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    click.echo(f'Project "{production.name}": {production.root_dir} ({origin})')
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


def _project_of_current_directory() -> tuple[MCProduction, str]:
    """Return the project of the current directory, or else the active project.

    The active project is used only if standard input is a terminal.

    Returns
    -------
    tuple of (MCProduction, str)
        The project, and how it was found.

    Raises
    ------
    click.ClickException
        If neither is found; the message gives every way to name a project.
    """
    try:
        return MCProduction.containing(Path.cwd()), "found from the current directory"
    except NotAProjectError as error:
        active = MCProduction.active() if _stdin_is_terminal() else None
        if active is None:
            raise click.ClickException(_no_project_message(error)) from error
    return active, "the active project"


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


def parse_assignment(text: str) -> tuple[str, str]:
    """Return the key and the value of a ``--set KEY=VALUE`` argument, stripped.

    Raises
    ------
    click.BadParameter
        If `text` has no ``=``, or its key or value is empty.
    """
    key, separator, value = text.partition("=")
    if not separator or not key.strip() or not value.strip():
        raise click.BadParameter(
            f"expected KEY=VALUE, got {text!r}", param_hint="--set"
        )
    return key.strip(), value.strip()
