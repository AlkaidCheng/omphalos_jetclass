"""The ``omphjc job`` commands."""

from pathlib import Path

import click

from omphjc.cli.options import find_project, project_options
from omphjc.integer_ranges import IntegerRanges


@click.group("job")
def job_group() -> None:
    """Specify the jobs of a project."""


@job_group.command("specify")
@click.argument("name")
@click.option(
    "--jobs",
    "jobs_text",
    required=True,
    metavar="JOBS",
    help="Job numbers: N, FIRST-LAST, or several of either separated by commas.",
)
@project_options
def specify_jobs(
    name: str, jobs_text: str, project_name: str | None, project_dir: Path | None
) -> None:
    """Specify jobs of the process NAME, so that their tasks can run.

    A stage command runs only a job that is specified, so a mistyped job
    number is refused. Jobs that are specified already are passed over.
    Specify the jobs of a batch array once, before it is submitted.

    Example: omphjc job specify HToBB --jobs 1-500,640
    """
    try:
        job_ids = IntegerRanges(jobs_text)
    except ValueError as error:
        raise click.BadParameter(str(error), param_hint="--jobs") from None
    if not job_ids:
        raise click.BadParameter(
            "no job is named. Give a number such as 7, a range such as 1-500, or "
            "several of either separated by commas.",
            param_hint="--jobs",
        )
    production = find_project(project_name, project_dir)
    try:
        new_job_ids = production.specify_jobs(name, job_ids)
        specified_job_ids = production.specified_job_ids(name)
    except KeyError as error:
        raise click.BadParameter(error.args[0], param_hint="NAME") from None
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    if new_job_ids:
        click.echo(f'Specified {_job_numbers(new_job_ids)} of the process "{name}".')
    else:
        verb = "is" if len(job_ids) == 1 else "are"
        click.echo(
            f'{_job_numbers(job_ids).capitalize()} of the process "{name}" {verb} '
            "specified already."
        )
    noun = "job" if len(specified_job_ids) == 1 else "jobs"
    click.echo(
        f"The process has {len(specified_job_ids)} specified {noun}: "
        f"{specified_job_ids}."
    )


def _job_numbers(job_ids: IntegerRanges) -> str:
    """Return `job_ids` as words, such as ``"job 7"`` or ``"jobs 1-500,640"``."""
    return f"{'job' if len(job_ids) == 1 else 'jobs'} {job_ids}"
