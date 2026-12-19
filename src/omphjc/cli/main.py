"""The ``omphjc`` command line and its general commands.

The task commands are in :mod:`omphjc.cli.stages`, the project commands in
:mod:`omphjc.cli.projects` and ``omphjc status`` in :mod:`omphjc.cli.status`.
"""

import io
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import click

from omphjc import __version__
from omphjc.cli.formatting import (
    format_coloured,
    format_count,
    format_flag,
    format_job_line,
    format_printable,
    format_size,
    format_table,
    format_wrapped,
)
from omphjc.cli.jobs import job_group
from omphjc.cli.options import (
    CATALOGUE_OPTION,
    EXISTING_FILE,
    NO_LOCK_OPTION,
    SET_OPTION,
    find_project,
    lookup_process,
    parse_assignments,
    project_job,
    project_options,
)
from omphjc.cli.projects import project_group
from omphjc.cli.stages import generate_group, shower_group, simulate_group
from omphjc.cli.status import status_command
from omphjc.comparison import Difference
from omphjc.config_paths import config_dir, export_config
from omphjc.exceptions import FileReadError
from omphjc.jobs import TaskLockedError
from omphjc.processes import read_catalogue
from omphjc.project_checks import CheckResult, check_project
from omphjc.stamps import StampError
from omphjc.tools.delphes.card import DelphesCard, reference_card
from omphjc.tools.madgraph.cards import (
    PROCESS_DIR_NAME,
    launch_commands,
    process_commands_from_config,
)
from omphjc.tools.madgraph.run_card import RunCard, format_value
from omphjc.tools.pythia.cmnd import PythiaCmnd, is_mlm_matched
from omphjc.validation.cards import compare_all

_PASSED_MARK = "[ ok ]"
_FAILED_MARK = "[fail]"
_SKIPPED_MARK = "[skip]"
"""The marks of a check in the report of ``omphjc doctor``, as wide as each other."""

_DETAILS_INDENT = len(_PASSED_MARK) + 1
"""Indent of the lines under a check in the report, which puts them under its title."""


class _ReportingGroup(click.Group):
    """A command group that reports a file that cannot be read as an error.

    A :class:`~omphjc.exceptions.FileReadError` that a command lets through is
    printed as the command's error, with its message and no traceback, and the
    command exits with status 1. A command handles the error itself only to
    say more, such as the option that gives the file.
    """

    def invoke(self, ctx: click.Context) -> Any:
        try:
            return super().invoke(ctx)
        except FileReadError as error:
            raise click.ClickException(str(error)) from error


@click.group(cls=_ReportingGroup)
@click.version_option(__version__, prog_name="omphjc")
def cli() -> None:
    """Generate JetClass samples for Delphes and Parnassus."""
    # Standard output writes a character that its encoding lacks as its escape,
    # as standard error does, rather than stop the command. An output that is
    # redirected to a file on Windows is encoded as cp1252, for instance.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")


cli.add_command(project_group)
cli.add_command(job_group)
cli.add_command(generate_group)
cli.add_command(shower_group)
cli.add_command(simulate_group)
cli.add_command(status_command)


@cli.group(invoke_without_command=True)
@CATALOGUE_OPTION
@click.pass_context
def processes(context: click.Context, catalogue_path: Path) -> None:
    """List the processes of the catalogue, or inspect one with ``show``."""
    context.obj = catalogue_path
    if context.invoked_subcommand is not None:
        return
    specs = read_catalogue(catalogue_path)
    click.echo(f"{'process':<12} {'class':<6} {'model':<22} {'matched':<8} madspin")
    for spec in specs.values():
        model = matched = madspin = "-"
        if spec.madgraph is not None:
            model = spec.madgraph.process.model
            madspin = format_flag(spec.madgraph.uses_madspin)
            try:
                matched = format_flag(is_mlm_matched(spec))
            except ValueError:
                matched = "invalid"
        click.echo(
            f"{spec.name:<12} {spec.label:<6} {model:<22} {matched:<8} {madspin}"
        )


@processes.command("show")
@click.argument("name")
@click.pass_obj
def processes_show(catalogue_path: Path, name: str) -> None:
    """Show the process and, when configured, its MadGraph scripts."""
    spec = lookup_process(read_catalogue(catalogue_path), name)
    summary = (
        f"{spec.name}: {spec.description}\n"
        f"class label: {spec.label}\n"
        f"seed offset: {spec.seed_offset}"
    )
    config = spec.madgraph
    if config is None:
        click.echo(summary)
        return
    place = f"{spec.catalogue_key}.madgraph"
    try:
        process_script = process_commands_from_config(
            config, base_dir=spec.base_dir, place=place
        )
        config.validate_madspin(place=place)
        settings = RunCard.from_config(config, place=place).settings
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    launch_script = launch_commands(
        process_dir=Path(PROCESS_DIR_NAME),
        n_events=1000,
        seed=None,
        run_card=settings,
        madspin=config.uses_madspin,
    )
    click.echo(summary)
    click.echo("\nprocess script:")
    for line in process_script:
        click.echo(f"  {line}")
    click.echo("\nlaunch script (1000 events, random seed):")
    for line in launch_script:
        click.echo(f"  {line}")
    click.echo("\nrun-card settings:")
    for key, value in settings.items():
        click.echo(f"  {key} = {format_value(value)}")


@cli.command("check-cards")
@CATALOGUE_OPTION
def check_cards(catalogue_path: Path) -> None:
    """Compare every process that names reference cards with those cards."""
    specs = read_catalogue(catalogue_path)
    checked = [spec for spec in specs.values() if spec.reference_cards is not None]
    unchecked = [spec.name for spec in specs.values() if spec.reference_cards is None]
    if unchecked:
        click.echo(f"Without reference cards, not checked: {', '.join(unchecked)}")
    try:
        differences = compare_all(checked)
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    if not differences:
        click.echo(f"{len(checked)} processes match their reference cards.")
        return
    for name, process_differences in differences.items():
        lines = Difference.format_lines(process_differences, prefix=f"{name}: ")
        click.echo(lines, err=True)
    raise SystemExit(1)


@cli.command("clean")
@click.argument("name")
@click.option("--job-id", "job_id", type=int, required=True, help="Job number.")
@project_options
@click.option(
    "--set-aside",
    "set_aside",
    is_flag=True,
    help="Delete what earlier runs set aside in <task>/omphjc-set-aside/.",
)
@click.option(
    "--dry-run", is_flag=True, help="List what would be deleted; delete nothing."
)
@NO_LOCK_OPTION
def clean_job(
    name: str,
    job_id: int,
    project_name: str | None,
    project_dir: Path | None,
    set_aside: bool,
    dry_run: bool,
    no_lock: bool,
) -> None:
    """Delete what one job of a process no longer needs.

    An option names what to delete. The command holds the lock of each task
    that it cleans, so nothing of a task is deleted while another process
    runs it.
    """
    if not set_aside:
        raise click.UsageError("Name what to delete: --set-aside.")
    job = project_job(find_project(project_name, project_dir), name, job_id)
    try:
        folders = job.clear_set_aside_folders(locked=not no_lock, dry_run=dry_run)
    except (ValueError, OSError, StampError, TaskLockedError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(format_job_line(job.spec.name, job.job_id, job.job_dir))
    if not folders:
        click.echo("set aside: nothing")
        return
    verb = "would delete" if dry_run else "deleted"
    click.echo(
        f"set aside: {verb} {format_count(len(folders), 'folder')}, "
        f"{format_size(sum(folders.values()))}"
    )
    for folder, folder_size in folders.items():
        click.echo(
            f"  {job.relative_path(folder.path):<56} "
            f"{folder.created:%Y-%m-%d %H:%M} UTC  {format_size(folder_size):>9}"
        )


@cli.command("doctor")
@project_options
def doctor(project_name: str | None, project_dir: Path | None) -> None:
    """Report what is wrong with a project, without repairing anything.

    Exits with status 1 when a check finds a problem.
    """
    results = check_project(find_project(project_name, project_dir))
    for line in _report_lines(results):
        click.echo(line)
    if any(result.findings for result in results):
        raise SystemExit(1)


def _report_lines(results: Sequence[CheckResult]) -> list[str]:
    """Return the lines of the report of ``omphjc doctor`` on `results`.

    Each check has a line with its mark, its title and its status, in columns.
    The details of a check follow its line, and a blank line follows them. The
    report ends with the number of problems found.
    """
    title_width = max(len(result.title) for result in results)
    lines = [""]
    for result in results:
        lines.append(_status_line(result, title_width))
        details = _check_details(result)
        if details:
            lines += [*details, ""]
    if lines[-1]:
        lines.append("")
    n_findings = sum(len(result.findings) for result in results)
    if n_findings == 0:
        lines.append("No problem found.")
    else:
        lines.append(f"{format_count(n_findings, 'problem')} found.")
    return lines


def _status_line(result: CheckResult, title_width: int) -> str:
    """Return the line of a check: its mark, its title and its status.

    The mark is coloured on a terminal, and the title takes `title_width`
    characters, so that the statuses of the report are in a column.
    """
    if result.skip_reason is not None:
        mark = format_coloured(_SKIPPED_MARK, "yellow")
        status = result.skip_reason
    elif result.findings:
        mark = format_coloured(_FAILED_MARK, "red")
        status = format_count(len(result.findings), "problem")
    else:
        mark, status = format_coloured(_PASSED_MARK, "green"), ""
    return f"{mark} {result.title:<{title_width}}  {status}".rstrip()


def _remedy_lines(text: str) -> list[str]:
    """Return one line of the remedy of a check as lines of the report.

    The line is wrapped to the terminal. A line that begins with spaces is a
    command to copy, and is kept on one line.
    """
    if text.startswith(" "):
        return [" " * _DETAILS_INDENT + format_printable(text)]
    return format_wrapped(text, indent=_DETAILS_INDENT)


def _check_details(result: CheckResult) -> list[str]:
    """Return the lines under the line of a check, indented under its title.

    They are the table of what the check looked at, the table of its findings,
    the ways to put them right and a note, with a blank line between two of
    them.
    """
    sections = []
    if result.rows:
        sections.append(
            format_table(result.header, result.rows, indent=_DETAILS_INDENT)
        )
    if result.findings:
        header = (result.subject_name, "problem")
        sections.append(format_table(header, result.findings, indent=_DETAILS_INDENT))
        sections.append(
            [line for text in result.remedy_lines for line in _remedy_lines(text)]
        )
    if result.note:
        sections.append(format_wrapped(result.note, indent=_DETAILS_INDENT))
    lines: list[str] = []
    for section in filter(None, sections):
        lines += ["", *section] if lines else section
    return lines


@cli.group()
def config() -> None:
    """Locate or copy the configuration included with the package."""


@config.command("path")
def config_path() -> None:
    """Print the directory of the package's configuration."""
    click.echo(str(config_dir()))


@config.command("export")
@click.argument(
    "destination_dir", metavar="DESTINATION", type=click.Path(path_type=Path)
)
def config_export(destination_dir: Path) -> None:
    """Copy the package's configuration to DESTINATION for editing."""
    try:
        export_config(destination_dir)
    except FileExistsError as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Configuration copied to {destination_dir}")


@cli.group()
def pythia() -> None:
    """Pythia 8 settings for DelphesPythia8."""


@pythia.command("show")
@click.argument("name")
@click.option(
    "--events",
    "n_events",
    type=int,
    default=1000,
    show_default=True,
    help="Upper bound on the showered events (Main:numberOfEvents).",
)
@click.option(
    "--seed", type=int, default=None, help="Random:seed (default: from the clock)."
)
@click.option(
    "--lhe",
    "lhe_path",
    type=click.Path(path_type=Path),
    default=Path("events.lhe"),
    show_default=True,
    help="Uncompressed LHE file Pythia reads.",
)
@SET_OPTION
@CATALOGUE_OPTION
def pythia_show(
    name: str,
    n_events: int,
    seed: int | None,
    lhe_path: Path,
    assignments: tuple[str, ...],
    catalogue_path: Path,
) -> None:
    """Print the Pythia command file written for one process."""
    spec = lookup_process(read_catalogue(catalogue_path), name)
    settings = parse_assignments(assignments)
    try:
        cmnd = PythiaCmnd.from_spec(
            spec,
            settings=settings,
            lhe_path=lhe_path,
            n_events=n_events,
            seed=seed,
        )
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    click.echo(cmnd.to_text(title=spec.name), nl=False)


@cli.group()
def delphes() -> None:
    """Inspect Delphes cards as configuration keys and values."""


@delphes.command("show")
@click.argument(
    "card_path",
    metavar="CARD",
    type=EXISTING_FILE,
    required=False,
)
def delphes_show(card_path: Path | None) -> None:
    """Print the evaluated configuration of a card (default: the official one)."""
    configuration = (
        reference_card() if card_path is None else DelphesCard.read(card_path)
    )
    click.echo("ExecutionPath:")
    for name in configuration.execution_path:
        click.echo(f"  {name}")
    for key, value in configuration.settings.items():
        click.echo(f"{key} = {' '.join(value)}")
    for name, module in configuration.modules.items():
        click.echo(f"\nmodule {module.type} {name}")
        for key, value in module.parameters.items():
            click.echo(f"  {key} = {_abbreviate(value)}")


@delphes.command("compare")
@click.argument(
    "card_path",
    metavar="CARD",
    type=EXISTING_FILE,
)
@click.option(
    "--reference",
    "reference_path",
    type=EXISTING_FILE,
    help="Card to compare against (default: the official JetClass card).",
)
def delphes_compare(card_path: Path, reference_path: Path | None) -> None:
    """Report configuration differences between a card and a reference."""
    reference_configuration = (
        reference_card() if reference_path is None else DelphesCard.read(reference_path)
    )
    differences = DelphesCard.read(card_path).differences(reference_configuration)
    if not differences:
        click.echo("The cards configure Delphes identically.")
        return
    click.echo(Difference.format_lines(differences), err=True)
    raise SystemExit(1)


def _abbreviate(value: tuple[str, ...], limit: int = 8) -> str:
    if len(value) <= limit:
        return " ".join(value)
    head = " ".join(value[: limit // 2])
    tail = " ".join(value[-(limit // 2) :])
    return f"{head} … {tail}  ({len(value)} elements)"
