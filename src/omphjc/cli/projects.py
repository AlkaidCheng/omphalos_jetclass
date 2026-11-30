"""The ``omphjc project`` commands."""

from pathlib import Path

import click

from omphjc.cli.formatting import format_row
from omphjc.cli.options import CATALOGUE_OPTION
from omphjc.projects import MCProduction, ProjectRecord


@click.group("project")
def project_group() -> None:
    """Make and manage projects."""


@project_group.command("init")
@click.argument("name")
@click.option(
    "--dir",
    "root_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    metavar="DIR",
    help="Project directory (default: ./NAME).",
)
@CATALOGUE_OPTION
def init_project(name: str, root_dir: Path | None, catalogue_path: Path) -> None:
    """Make the project NAME from a catalogue.

    NAME may hold lowercase letters, digits, "_" and "-". The catalogue is
    copied into the project, where every job runs it.
    """
    directory = Path(name) if root_dir is None else root_dir
    existed = (directory / ProjectRecord.file_name).exists()
    try:
        production = MCProduction.init(name, catalogue_path, root_dir=directory)
    except (ValueError, FileExistsError) as error:
        raise click.ClickException(str(error)) from error
    if existed:
        click.echo(
            f"The project {production.name} already exists in "
            f"{production.root_dir}, with this catalogue."
        )
        return
    click.echo(f"{production.name}: a project of {catalogue_path}")
    click.echo(format_row("directory", production.root_dir))
    click.echo(format_row("copy", f"{production.configuration_path} (read-only)"))
