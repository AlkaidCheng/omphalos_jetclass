"""The ``omphjc project`` commands."""

from pathlib import Path

import click

from omphjc.cli.formatting import format_table, format_wrapped
from omphjc.cli.options import CATALOGUE_OPTION, find_project, project_options
from omphjc.exceptions import UnreadableFileError
from omphjc.file_access import validate_path
from omphjc.project_checks import ProcessSettingsCheck, ProjectObservation
from omphjc.projects import MCProduction, ProjectRecord
from omphjc.safe_paths import is_occupied


@click.group("project")
def project_group() -> None:
    """Make and manage projects."""


@project_group.command("init")
@click.argument("name")
@click.option(
    "--dir",
    "project_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    metavar="DIR",
    help="Project directory (default: ./NAME).",
)
@CATALOGUE_OPTION
@click.option("--no-switch", is_flag=True, help="Leave the active project as it is.")
@click.option(
    "--symlink",
    is_flag=True,
    help="Link the files that the catalogue names in place of copying them.",
)
def init_project(
    name: str,
    project_dir: Path | None,
    catalogue_path: Path,
    no_switch: bool,
    symlink: bool,
) -> None:
    """Make the project NAME from a catalogue, and make it the active project.

    NAME may hold lowercase letters, digits, "_" and "-". The catalogue and
    the files that it names by a relative path are copied into the project,
    where every job reads them. With --symlink, the files that it names are
    linked there instead; "omphjc project realize" copies them later.
    """
    directory = Path(name) if project_dir is None else project_dir
    existed = is_occupied(directory / ProjectRecord.file_name)
    try:
        production = MCProduction.init(
            name,
            catalogue_path,
            project_dir=directory,
            make_active=not no_switch,
            symlink=symlink,
        )
    except (ValueError, FileExistsError) as error:
        raise click.ClickException(str(error)) from error
    if existed:
        click.echo(
            f'The project "{production.name}" already exists in '
            f"{production.project_dir}, with this catalogue."
        )
    else:
        linked = " and the files that it names linked there" if symlink else ""
        click.echo(
            f'Set up the project "{production.name}" in {production.project_dir}, with '
            f"its catalogue copied from {catalogue_path}{linked}."
        )
    if not no_switch:
        click.echo(f'The project "{production.name}" is now the active project.')
    uncopied_rows = [
        (path.key, path.path_field.raw_path, path.uncopied_reason)
        for path in production.catalogue_paths()
        if not path.is_copied
    ]
    if uncopied_rows:
        click.echo(
            "Warning: the project holds no copy of these paths of the catalogue:",
            err=True,
        )
        for line in format_table(("key", "path", "reason"), uncopied_rows):
            click.echo(f"  {line}", err=True)
    settings_result = ProcessSettingsCheck().examine(ProjectObservation(production))
    if settings_result.findings:
        click.echo(
            "Warning: the catalogue gives settings that some tasks refuse:", err=True
        )
        for remedy_line in settings_result.remedy_lines:
            for line in format_wrapped(remedy_line, indent=2):
                click.echo(line, err=True)


@project_group.command("realize")
@project_options
def realize_project(project_name: str | None, project_dir: Path | None) -> None:
    """Replace the links of a project made with --symlink by read-only copies.

    The files are checked against the fingerprints that the project recorded
    when it was made, and nothing is replaced if one of them has changed.
    """
    production = find_project(project_name, project_dir)
    try:
        realized_paths = production.realize_links()
    except (ValueError, FileExistsError) as error:
        raise click.ClickException(str(error)) from error
    if realized_paths:
        click.echo(
            f'Replaced the links of the project "{production.name}" by copies: '
            f"{', '.join(realized_paths)}."
        )
    else:
        click.echo(f'The project "{production.name}" holds no links to replace.')


@project_group.command("switch")
@click.argument("name")
def switch_project(name: str) -> None:
    """Make the registered project NAME the active project."""
    registry = MCProduction.registry()
    try:
        registry.make_active(name)
        project_dir = registry.directory(name)
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    click.echo(f'Switched to the project "{name}" in {project_dir}.')


@project_group.command("current")
@click.option("--path", "show_path", is_flag=True, help="Print its directory.")
def current_project(show_path: bool) -> None:
    """Print the name of the active project."""
    registry = MCProduction.registry()
    try:
        name = registry.active_name()
        if name is None:
            raise click.ClickException(
                "No project is active. Switch to one with: omphjc project switch NAME"
            )
        click.echo(registry.directory(name) if show_path else name)
    except ValueError as error:
        raise click.ClickException(str(error)) from error


@project_group.command("list")
def list_projects() -> None:
    """List the registered projects, each with its directory.

    The active project is marked with "*".
    """
    registry = MCProduction.registry()
    try:
        entries = registry.entries()
        active_name = registry.active_name()
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    if not entries:
        click.echo("No project is registered. Make one with: omphjc project init NAME")
        return
    width = max(len(name) for name in entries)
    for name, project_dir in entries.items():
        record_path = project_dir / ProjectRecord.file_name
        try:
            found = validate_path(record_path, "file", required=False) is not None
            note = "" if found else "  (no project found there)"
        except UnreadableFileError as error:
            note = f"  ({record_path.name} {error.problem})"
        marker = "*" if name == active_name else " "
        click.echo(f"{marker} {name:<{width}}  {project_dir}{note}")


@project_group.command("register")
@click.argument(
    "project_dir", metavar="DIR", type=click.Path(file_okay=False, path_type=Path)
)
def register_project(project_dir: Path) -> None:
    """Register the project in DIR, such as one that was copied or moved."""
    try:
        production = MCProduction(project_dir)
        production.register()
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    click.echo(
        f'Registered the project "{production.name}" in {production.project_dir}.'
    )


@project_group.command("unregister")
@click.argument("name")
def unregister_project(name: str) -> None:
    """Remove the project NAME from the registry. Its directory is kept."""
    try:
        project_dir = MCProduction.registry().unregister(name)
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    click.echo(
        f'Unregistered the project "{name}". Its directory {project_dir} is kept.'
    )
