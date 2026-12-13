"""The ``omphjc status`` command, which lists the tasks of a project that need attention."""

from collections import Counter
from collections.abc import Mapping
from pathlib import Path

import click

from omphjc.cli.formatting import format_count, format_printable, format_table_row
from omphjc.cli.options import find_project, lookup_process, project_options
from omphjc.exceptions import FileReadError
from omphjc.heartbeat import LOST_AFTER_SECONDS
from omphjc.integer_ranges import IntegerRanges
from omphjc.jobs import TaskStatus
from omphjc.numeric import require_number
from omphjc.projects import MCProduction

_IN_ORDER = (TaskStatus.DONE, TaskStatus.ACCEPTED)

_NOT_STARTED = "not started"
_ERROR = "error"
"""The status column of a range of jobs that have not started, and of a job that cannot be judged."""

_STATUS_COLOURS = {
    TaskStatus.DONE.value: "green",
    TaskStatus.ACCEPTED.value: "green",
    TaskStatus.NOT_RUN.value: "yellow",
    TaskStatus.RUNNING.value: "yellow",
    TaskStatus.UPSTREAM_STALE.value: "yellow",
    TaskStatus.STALE.value: "yellow",
    _NOT_STARTED: "yellow",
    TaskStatus.FAILED.value: "red",
    TaskStatus.INTERRUPTED.value: "red",
    TaskStatus.LOST.value: "red",
    TaskStatus.CHANGED.value: "red",
    TaskStatus.MISSING_OUTPUT.value: "red",
    _ERROR: "red",
}
"""The colour of each status on a terminal: green for a task in order, yellow
for work still to do, red for a run that went wrong or was lost, or an output
that was lost or changed."""

_HEADER = ("job", "task", "status", "reason")
_TASK_COLUMN_WIDTH = len("generate-madgraph")
"""The width of the task column: that of the longest name of a task of omphjc
without a tag. A longer name moves the rest of its row to the right."""
_STATUS_COLUMN_WIDTH = max(
    len(text) for text in (*(status.value for status in TaskStatus), _NOT_STARTED)
)


def _validated_seconds(value: float) -> float:
    """Return `value`, a number of seconds, if it is finite and positive.

    Raises
    ------
    click.BadParameter
        If it is not.
    """
    try:
        return require_number(value, what="the number of seconds", positive=True)
    except ValueError as error:
        raise click.BadParameter(str(error)) from None


@click.command("status")
@click.argument("name", required=False)
@click.option(
    "--job-id",
    "job_id",
    type=int,
    default=None,
    help="Job number: list only that job of the process NAME.",
)
@click.option(
    "--all", "show_all", is_flag=True, help="List every task, done ones included."
)
@click.option(
    "--lost-after",
    "lost_after_seconds",
    type=float,
    callback=lambda context, parameter, value: _validated_seconds(value),
    default=LOST_AFTER_SECONDS,
    show_default=True,
    metavar="SECONDS",
    help=(
        "Report a running task as lost when its heartbeat is older than "
        "SECONDS, or than four of its intervals where that is longer."
    ),
)
@project_options
def status_command(
    name: str | None,
    job_id: int | None,
    show_all: bool,
    lost_after_seconds: float,
    project_name: str | None,
    project_dir: Path | None,
) -> None:
    """List the tasks of the specified jobs that need attention.

    Each task is judged from the records of its job: a task that has not
    run, failed, was interrupted or is running, one that lost an output or
    whose output has another size, and one whose input changed since it ran
    or that reads such a task. A running task whose run has not touched its
    heartbeat file for --lost-after seconds is lost, as after its process
    was killed. NAME lists one process, and --job-id one job of it. Done and
    accepted tasks are listed only with --all.

    Exits with status 1 unless every task is done or accepted and every
    specified job has started.
    """
    if job_id is not None and name is None:
        raise click.UsageError("--job-id needs the process NAME.")
    production = find_project(project_name, project_dir)
    in_order = True
    for process in _process_names(production, name, job_id):
        try:
            if job_id is None:
                job_ids = production.specified_job_ids(process)
            else:
                job_ids = IntegerRanges([job_id])
        except FileReadError as error:
            click.echo("")
            click.echo(f"{process}: the specified jobs cannot be read")
            for line in str(error).splitlines():
                click.echo(f"  {format_printable(line)}")
            in_order = False
            continue
        if job_ids or name is not None:
            in_order &= _report_process(
                production, process, job_ids, show_all, lost_after_seconds
            )
    if not in_order:
        raise SystemExit(1)


def _process_names(
    production: MCProduction, name: str | None, job_id: int | None
) -> list[str]:
    """Return the processes to report: the process `name`, or every process.

    Raises
    ------
    click.BadParameter
        If the catalogue has no process `name`.
    click.ClickException
        If job `job_id` of the process `name` is not specified, or the
        project's copy of the catalogue has changed.
    """
    try:
        if name is None:
            return sorted(production.processes)
        process = lookup_process(production.processes, name).name
        if job_id is not None:
            production.require_specified_job(process, job_id)
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    return [process]


def _report_process(
    production: MCProduction,
    process: str,
    job_ids: IntegerRanges,
    show_all: bool,
    lost_after_seconds: float,
) -> bool:
    """Print the status of the jobs `job_ids` of `process`, and return whether all are in order.

    A job is in order when it has started and each of its tasks is done or
    accepted. A job that cannot be judged is reported with its problem, and
    the jobs after it are judged. A running run whose heartbeat is older than
    `lost_after_seconds` is lost.
    """
    click.echo("")
    click.echo(f"{process}: {format_count(len(job_ids), 'job')} specified")
    report = _ProcessReport(job_ids, show_all)
    for job_id in job_ids:
        try:
            statuses = production.job(process, job_id).task_statuses(
                lost_after_seconds=lost_after_seconds
            )
        except (FileReadError, ValueError) as error:
            report.add_error(job_id, error)
        else:
            report.add_job(job_id, statuses)
    return report.finish()


class _ProcessReport:
    """The rows of the jobs of one process, each printed once its job is judged.

    A run of consecutive jobs that have not started is one row, printed when
    the run ends. The report keeps counts and no rows, so its memory does not
    grow with the number of jobs.

    Parameters
    ----------
    job_ids : IntegerRanges
        The jobs of the report, which set the width of the job column.
    show_all : bool
        Whether to print the tasks that are done or accepted too.
    """

    def __init__(self, job_ids: IntegerRanges, show_all: bool) -> None:
        self.show_all = show_all
        self.n_started = 0
        self.n_not_started = 0
        self.n_errors = 0
        self.task_counts: Counter[TaskStatus] = Counter()
        range_widths = (len(str(IntegerRanges(ids))) for ids in job_ids.ranges)
        job_width = max([len(_HEADER[0]), *range_widths])
        self._widths = (job_width, _TASK_COLUMN_WIDTH, _STATUS_COLUMN_WIDTH, 0)
        self._has_header = False
        self._not_started: range | None = None

    def add_job(
        self, job_id: int, statuses: Mapping[str, tuple[TaskStatus, str]]
    ) -> None:
        """Print the tasks of job `job_id` that the report lists, and count them.

        A job without a task has not started.
        """
        if not statuses:
            self.n_not_started += 1
            waiting = self._not_started
            if waiting is not None and waiting.stop == job_id:
                self._not_started = range(waiting.start, job_id + 1)
            else:
                self._print_not_started()
                self._not_started = range(job_id, job_id + 1)
            return
        self._print_not_started()
        self.n_started += 1
        for task_name, (status, reason) in statuses.items():
            self.task_counts[status] += 1
            if self.show_all or status not in _IN_ORDER:
                self._print_row(job_id, task_name, status.value, reason)

    def add_error(self, job_id: int, error: Exception) -> None:
        """Print the problem that keeps job `job_id` from being judged.

        Each line of the message after the first goes under the reason
        column.
        """
        self._print_not_started()
        self.n_errors += 1
        first_line, *other_lines = str(error).splitlines() or [""]
        self._print_row(job_id, "", _ERROR, first_line)
        margin = " " * (sum(self._widths[:3]) + 2 * 3)
        for line in other_lines:
            click.echo(margin + format_printable(line))

    def finish(self) -> bool:
        """Print the counts of jobs and tasks, and return whether all are in order."""
        self._print_not_started()
        jobs = [f"{format_count(self.n_started, 'job')} started"]
        if self.n_not_started:
            jobs.append(f"{self.n_not_started} {_NOT_STARTED}")
        if self.n_errors:
            jobs.append(f"{self.n_errors} with an {_ERROR}")
        click.echo("")
        click.echo(", ".join(jobs))
        click.echo(self._task_count_line())
        is_every_task_in_order = all(status in _IN_ORDER for status in self.task_counts)
        return is_every_task_in_order and not (self.n_not_started or self.n_errors)

    def _print_row(self, job: object, task_name: str, status: str, reason: str) -> None:
        """Print one row, after the header when it is the first."""
        if not self._has_header:
            rule = [
                "-" * max(width, len(cell))
                for cell, width in zip(_HEADER, self._widths, strict=True)
            ]
            click.echo("")
            click.echo(format_table_row(_HEADER, self._widths))
            click.echo(format_table_row(rule, self._widths))
            self._has_header = True
        colours = (None, None, _STATUS_COLOURS[status], None)
        cells = (job, task_name, status, reason)
        click.echo(format_table_row(cells, self._widths, colours=colours))

    def _print_not_started(self) -> None:
        """Print the run of jobs that have not started, if there is one."""
        if self._not_started is not None:
            self._print_row(IntegerRanges(self._not_started), "", _NOT_STARTED, "")
            self._not_started = None

    def _task_count_line(self) -> str:
        """Return the number of tasks and the number with each status, in the order of the statuses."""
        total = format_count(sum(self.task_counts.values()), "task")
        numbers = [
            f"{self.task_counts[status]} {status.value}"
            for status in TaskStatus
            if self.task_counts[status]
        ]
        return f"{total}: {', '.join(numbers)}" if numbers else total
