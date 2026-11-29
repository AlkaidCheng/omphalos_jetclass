"""The click options and argument helpers that several commands share.

A command applies an option in its own decorator stack, which sets the option's
place in the command's ``--help``.
"""

from collections.abc import Mapping
from pathlib import Path

import click

from omphjc.config_paths import DEFAULT_CATALOGUE_NAME, resolve_catalogue
from omphjc.jobs.project import NotAProjectError, Project
from omphjc.processes import CatalogueError, CatalogueFile, ProcessSpec, read_catalogue

Catalogue = Mapping[str, ProcessSpec]

EXISTING_FILE = click.Path(exists=True, dir_okay=False, path_type=Path)

JOB_ID_OPTION = click.option(
    "--job-id",
    "job_id",
    type=int,
    required=True,
    help="Job number; the seed of every program follows from it.",
)
PROJECT_DIR_OPTION = click.option(
    "--project-dir",
    "project_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("."),
    help=(
        "Project that omphjc init made, which holds the jobs (default: the "
        "current directory)."
    ),
)
FORCE_OPTION = click.option(
    "--force", is_flag=True, help="Run the stage again, replacing its outputs."
)
ACCEPT_INPUT_OPTION = click.option(
    "--accept-input",
    is_flag=True,
    help="Keep the stage's finished result although the events it reads have changed.",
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


def project_process(project_dir: Path, name: str) -> ProcessSpec:
    """Return the process `name` of the catalogue of the project in `project_dir`.

    A job runs the project's copy of the catalogue.

    Raises
    ------
    click.ClickException
        If `project_dir` is not a project, which the message says how to
        start, or the copy has changed.
    click.BadParameter
        If the catalogue has no process `name`.
    """
    try:
        project = Project.read(project_dir, CatalogueFile)
        specs = project.configuration().processes(project.source_dir)
    except NotAProjectError as error:
        raise click.ClickException(
            f"{error}. Start one with: omphjc init {project_dir}"
        ) from error
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    return lookup_process(specs, name)


def lookup_process(specs: Catalogue, name: str) -> ProcessSpec:
    """Return the process `name` of the catalogue `specs`.

    Raises
    ------
    click.BadParameter
        If the catalogue has no process `name`; the message lists the ones it has.
    """
    try:
        return specs[name]
    except KeyError:
        known = ", ".join(specs)
        raise click.BadParameter(
            f"unknown process {name!r}; choose from {known}"
        ) from None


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
