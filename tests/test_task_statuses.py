import json
import os
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import cached_property
from pathlib import Path
from typing import Any, ClassVar

import click
import pytest
from click.testing import CliRunner, Result

from omphjc.cli import cli
from omphjc.formats.text_file import TextFile
from omphjc.jobs import (
    TASK_REGISTRY,
    Job,
    Task,
    TaskFile,
    TaskInput,
    TaskStatus,
    UpstreamInput,
)
from omphjc.jobs.task_registry import TaskRegistry
from omphjc.projects import MCProduction
from omphjc.safe_paths import BaseDirectories
from omphjc.stages import Stage

DONE = (TaskStatus.DONE, "")


@TASK_REGISTRY.register
@dataclass(frozen=True, kw_only=True)
class Source(Task):
    """A task for the tests that writes two notes, a nominal one and an alternative."""

    stage: ClassVar[Stage] = Stage("source")
    tool: ClassVar[str] = "text"

    nominal: str = "first"
    alternative: str = "other"

    def produces(self) -> dict[str, TaskFile]:
        return {
            "nominal": self._output(TextFile, "nominal.txt"),
            "alternative": self._output(TextFile, "alternative.txt"),
        }

    def parameters(self) -> dict[str, Any]:
        return {"nominal": self.nominal, "alternative": self.alternative}

    def execute(self, programs: Any) -> None:
        self.outputs["nominal"].path.write_text(self.nominal)
        self.outputs["alternative"].path.write_text(self.alternative)


@TASK_REGISTRY.register
@dataclass(frozen=True, kw_only=True)
class Reader(Task):
    """A task for the tests that copies the nominal note of a Source as its payload."""

    stage: ClassVar[Stage] = Stage("reader")
    tool: ClassVar[str] = "text"
    requires: ClassVar[Mapping[str, TaskInput]] = {
        "payload": UpstreamInput(task=Source, name="nominal")
    }

    def produces(self) -> dict[str, TaskFile]:
        return {"copy": self._output(TextFile, "copy.txt")}

    def parameters(self) -> dict[str, Any]:
        return {}

    def execute(self, programs: Any) -> None:
        payload = self.inputs["payload"].load()
        assert isinstance(payload, TextFile)
        self.outputs["copy"].path.write_text(payload.text)


@TASK_REGISTRY.register
@dataclass(frozen=True, kw_only=True)
class Summary(Task):
    """A task for the tests that reads the copy of a Reader."""

    stage: ClassVar[Stage] = Stage("summary")
    tool: ClassVar[str] = "text"
    requires: ClassVar[Mapping[str, TaskInput]] = {
        "copy": UpstreamInput(task=Reader, name="copy")
    }

    def produces(self) -> dict[str, TaskFile]:
        return {"summary": self._output(TextFile, "summary.txt")}

    def parameters(self) -> dict[str, Any]:
        return {}

    def execute(self, programs: Any) -> None:
        self.outputs["summary"].path.write_text("read")


@TASK_REGISTRY.register
@dataclass(frozen=True, kw_only=True)
class Pair(Task):
    """A task for the tests that reads the nominal note of one Source and the alternative of another."""

    stage: ClassVar[Stage] = Stage("pair")
    tool: ClassVar[str] = "text"
    requires: ClassVar[Mapping[str, TaskInput]] = {
        "first": UpstreamInput(task=Source, name="nominal"),
        "second": UpstreamInput(task=Source, name="alternative"),
    }

    def produces(self) -> dict[str, TaskFile]:
        return {"pair": self._output(TextFile, "pair.txt")}

    def parameters(self) -> dict[str, Any]:
        return {}

    def execute(self, programs: Any) -> None:
        self.outputs["pair"].path.write_text("paired")


@TASK_REGISTRY.register
@dataclass(frozen=True, kw_only=True)
class NearReader(Reader):
    """A Reader for the tests that keeps the path of its payload relative to the Source."""

    stage: ClassVar[Stage] = Stage("near")

    @cached_property
    def base_dirs(self) -> BaseDirectories:
        return super().base_dirs.with_dir("source", self.job_dir / "source-text")


@pytest.fixture
def job(production: MCProduction) -> Job:
    """Return job 1 of HToBB, with a Source, a Reader and a Summary that are done."""
    job = production.job("HToBB", 1)
    for task_class in (Source, Reader, Summary):
        task_class(job).run()
    return job


def _edit_record(task: Task, **fields: Any) -> None:
    """Write the record of `task` again with `fields` in place of its own."""
    written = json.loads(task.record_path.read_text())
    written.update(fields)
    task.record_path.write_text(json.dumps(written))


def _record_running(task: Task, started: datetime, **run_fields: Any) -> dict[str, Any]:
    """Record the latest run of `task` as running since `started`, and return the run."""
    run = {
        **json.loads(task.record_path.read_text())["runs"][-1],
        "status": "running",
        "started": started.isoformat(timespec="seconds"),
        "finished": None,
        "usage": {},
        "message": None,
        **run_fields,
    }
    _edit_record(task, runs=[run], result=None)
    return run


def _touch_ago(path: Path, seconds: float) -> datetime:
    """Give the file at `path` a modification time `seconds` ago, and return it."""
    modified = int(time.time() - seconds)
    path.touch()
    os.utime(path, (modified, modified))
    return datetime.fromtimestamp(modified, timezone.utc)


def test_the_tasks_of_a_job_are_done_once_each_has_run(job: Job) -> None:
    assert job.task_statuses() == {
        "reader-text": DONE,
        "source-text": DONE,
        "summary-text": DONE,
    }
    assert Summary(job).status is TaskStatus.DONE


def test_a_status_is_shown_by_its_name() -> None:
    statuses = {"shower-pythia": (TaskStatus.MISSING_OUTPUT, "")}
    assert repr(statuses) == "{'shower-pythia': (TaskStatus.MISSING_OUTPUT, '')}"


def test_a_task_is_compared_with_the_output_that_it_read_alone(job: Job) -> None:
    Source(job, alternative="changed").run(force=True)
    assert set(job.task_statuses().values()) == {DONE}


def test_a_task_that_read_another_output_is_stale_until_it_is_accepted(
    job: Job,
) -> None:
    Source(job, nominal="second").run(force=True)
    holds = "source-text holds nominal with another fingerprint"
    assert job.task_statuses() == {
        "reader-text": (TaskStatus.STALE, f"{holds} than the one read"),
        "source-text": DONE,
        "summary-text": (
            TaskStatus.UPSTREAM_STALE,
            'reader-text has status "stale"',
        ),
    }
    assert Reader(job).status is TaskStatus.STALE
    Reader(job).run(accept_input=True)
    fingerprint = job.get_task_record("source-text").outputs["nominal"].fingerprint
    accepted = (
        f'source-text holds nominal with fingerprint "{fingerprint}", accepted for '
        "the payload input"
    )
    assert job.task_statuses() == {
        "reader-text": (TaskStatus.ACCEPTED, accepted),
        "source-text": DONE,
        "summary-text": DONE,
    }


def test_a_changed_output_counts_before_a_missing_one_and_both_make_the_tasks_after_upstream_stale(
    job: Job,
) -> None:
    outputs = Source(job).outputs
    nominal_path = outputs["nominal"].path
    nominal_path.unlink()
    assert job.task_statuses() == {
        "reader-text": (
            TaskStatus.UPSTREAM_STALE,
            'source-text has status "missing output"',
        ),
        "source-text": (TaskStatus.MISSING_OUTPUT, f"{nominal_path} is missing"),
        "summary-text": (
            TaskStatus.UPSTREAM_STALE,
            'reader-text has status "upstream stale"',
        ),
    }
    nominal_path.write_text("longer than first")
    outputs["alternative"].path.unlink()
    status, reason = job.task_statuses()["source-text"]
    assert status is TaskStatus.CHANGED
    assert reason.startswith(f"{nominal_path} holds 17 bytes, not the 5")


def test_every_task_recorded_or_named_by_an_input_is_reported_once(job: Job) -> None:
    for tag in ("a", "b"):
        Source(job, tag=tag).run()
    pair = Pair(job, input_tasks={"first": "source-text-a", "second": "source-text-b"})
    pair.run()
    for tag in ("a", "b"):
        Source(job, tag=tag).record_path.unlink()
    records = job.records()
    assert records.status("ghost") == (TaskStatus.NOT_RUN, "")
    expected = {
        "pair-text": (
            TaskStatus.UPSTREAM_STALE,
            'source-text-a has status "not run"',
        ),
        "reader-text": DONE,
        "source-text": DONE,
        "source-text-a": (TaskStatus.NOT_RUN, ""),
        "source-text-b": (TaskStatus.NOT_RUN, ""),
        "summary-text": DONE,
    }
    assert records.statuses() == expected
    pair_path = pair.outputs["pair"].path
    pair_path.unlink()
    expected["pair-text"] = (TaskStatus.MISSING_OUTPUT, f"{pair_path} is missing")
    assert job.task_statuses() == expected


def test_a_task_without_a_record_is_not_run_and_the_tasks_after_it_upstream_stale(
    job: Job,
) -> None:
    Source(job).record_path.unlink()
    assert job.task_statuses() == {
        "reader-text": (TaskStatus.UPSTREAM_STALE, 'source-text has status "not run"'),
        "source-text": (TaskStatus.NOT_RUN, ""),
        "summary-text": (
            TaskStatus.UPSTREAM_STALE,
            'reader-text has status "upstream stale"',
        ),
    }


def test_the_latest_run_gives_the_status_of_a_task_that_is_not_done(job: Job) -> None:
    Source(job, nominal="second").run(force=True)
    reader = Reader(job)
    run = json.loads(reader.record_path.read_text())["runs"][-1]
    for status, message, reason in [
        ("failed", "the copy failed", "the copy failed"),
        ("interrupted", "terminated by signal 15", "terminated by signal 15"),
        (
            "running",
            None,
            f"run {run['run_id']} started {run['started']} on {run['host']}",
        ),
    ]:
        _edit_record(
            reader,
            runs=[{**run, "status": status, "message": message}],
            result=None,
        )
        assert job.task_statuses()["reader-text"] == (TaskStatus(status), reason)


def test_a_running_task_whose_heartbeat_is_overdue_is_lost(job: Job) -> None:
    reader = Reader(job)
    started = datetime.now(timezone.utc) - timedelta(hours=3)
    run = _record_running(reader, started)
    heartbeat_path = reader.heartbeat_path(run["run_id"])
    assert not heartbeat_path.exists()
    since_start = f"no heartbeat since {started:%Y-%m-%d %H:%M} UTC, on {run['host']}"
    assert job.task_statuses()["reader-text"] == (TaskStatus.LOST, since_start)
    assert job.task_statuses()["summary-text"] == (
        TaskStatus.UPSTREAM_STALE,
        'reader-text has status "lost"',
    )
    _touch_ago(heartbeat_path, 60)
    running = f"run {run['run_id']} started {run['started']} on {run['host']}"
    assert job.task_statuses()["reader-text"] == (TaskStatus.RUNNING, running)
    last_beat = _touch_ago(heartbeat_path, 2.5 * 3600)
    since_beat = f"no heartbeat since {last_beat:%Y-%m-%d %H:%M} UTC, on {run['host']}"
    assert job.task_statuses()["reader-text"] == (TaskStatus.LOST, since_beat)


def test_a_run_that_ended_after_its_record_was_read_is_not_lost(job: Job) -> None:
    reader = Reader(job)
    done = reader.record_path.read_text()
    started = datetime.now(timezone.utc) - timedelta(hours=3)
    run = _record_running(reader, started)
    records = job.records()
    records.read_all()
    reader.record_path.write_text(done)
    running = f"run {run['run_id']} started {run['started']} on {run['host']}"
    assert records.status("reader-text") == (TaskStatus.RUNNING, running)
    assert job.task_statuses()["reader-text"] == DONE


@pytest.mark.parametrize(
    ("lost_after_seconds", "error", "problem"),
    [
        (0, ValueError, "must be positive, got 0"),
        (float("inf"), ValueError, "must be finite, got inf"),
        (True, TypeError, "must be a number, got True"),
    ],
)
def test_the_time_after_which_a_run_is_lost_is_a_finite_positive_number(
    job: Job, lost_after_seconds: float, error: type[Exception], problem: str
) -> None:
    with pytest.raises(error, match=f"^lost_after_seconds {re.escape(problem)}$"):
        job.task_statuses(lost_after_seconds=lost_after_seconds)


def test_a_run_with_a_long_heartbeat_interval_is_not_lost_within_four_of_them(
    job: Job,
) -> None:
    reader = Reader(job)
    started = datetime.now(timezone.utc) - timedelta(hours=10)
    run = _record_running(reader, started, heartbeat_seconds=3600)
    heartbeat_path = reader.heartbeat_path(run["run_id"])
    _touch_ago(heartbeat_path, 3.5 * 3600)
    assert reader.status is TaskStatus.RUNNING
    _touch_ago(heartbeat_path, 4.5 * 3600)
    assert reader.status is TaskStatus.LOST


def test_a_loop_of_inputs_is_reported_and_not_followed(job: Job) -> None:
    reader = Reader(job)
    written = json.loads(reader.record_path.read_text())
    written["inputs"]["payload"].update(task="summary-text", output="summary")
    reader.record_path.write_text(json.dumps(written))
    loop = "reader-text, summary-text, reader-text"
    assert job.task_statuses() == {
        "reader-text": (
            TaskStatus.UPSTREAM_STALE,
            'summary-text has status "upstream stale"',
        ),
        "source-text": DONE,
        "summary-text": (
            TaskStatus.UPSTREAM_STALE,
            f"reader-text reads back from it ({loop})",
        ),
    }


def test_the_statuses_open_no_input_or_output_and_make_no_task(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    Source(job, nominal="second").run(force=True)

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("not to be called for a status")

    monkeypatch.setattr(TextFile, "read", refuse)
    monkeypatch.setattr(TaskRegistry, "get", refuse)
    monkeypatch.setattr(Task, "__post_init__", refuse)
    statuses = job.task_statuses()
    assert statuses["reader-text"][0] is TaskStatus.STALE


def test_an_input_in_a_base_of_its_class_is_judged(job: Job) -> None:
    reader = NearReader(job)
    reader.run()
    payload = json.loads(reader.record_path.read_text())["inputs"]["payload"]
    assert (payload["base"], payload["path"]) == ("source", "nominal.txt")
    assert job.task_statuses()["near-text"] == DONE
    Source(job, nominal="second").run(force=True)
    assert reader.status is TaskStatus.STALE


def test_an_output_in_a_base_of_its_class_has_no_status(job: Job) -> None:
    source = Source(job)
    written = json.loads(source.record_path.read_text())
    written["result"]["outputs"]["nominal"]["base"] = "cache"
    source.record_path.write_text(json.dumps(written))
    refusal = (
        f"The status of the source-text task of {job.job_dir} cannot be judged "
        'without its class: there is no base directory named "cache", only '
        '"project", "job" and "task"'
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        job.task_statuses()


def test_a_job_gives_the_base_directories_of_its_tasks(job: Job) -> None:
    source = Source(job)
    assert job.base_dirs(source.identity) == source.base_dirs
    assert source.base_dirs.names == ("project", "job", "task")
    assert source.base_dirs.relative_path(Path(source.task_dir / "a")) == (
        "task",
        Path("a"),
    )


def _status(production: MCProduction, *arguments: str) -> Result:
    """Run ``omphjc status`` with `arguments` on `production`."""
    project_dir = str(production.project_dir)
    return CliRunner().invoke(cli, ["status", *arguments, "--project-dir", project_dir])


def _report(result: Result) -> list[str]:
    """Return the lines that ``omphjc status`` printed after the line of its project."""
    return result.output.splitlines()[1:]


HEADER = [
    "job  task               status          reason",
    "---  -----------------  --------------  ------",
]


def test_status_lists_the_tasks_that_need_attention_and_the_jobs_not_started(
    job: Job, production: MCProduction
) -> None:
    Source(job, nominal="second").run(force=True)
    result = _status(production, "HToBB")
    stale = "source-text holds nominal with another fingerprint than the one read"
    assert result.exit_code == 1
    assert _report(result) == [
        "",
        "HToBB: 9 jobs specified",
        "",
        *HEADER,
        f"1    reader-text        stale           {stale}",
        '1    summary-text       upstream stale  reader-text has status "stale"',
        "2-9                     not started",
        "",
        "1 job started, 8 not started",
        "3 tasks: 1 upstream stale, 1 stale, 1 done",
    ]


def test_status_exits_with_zero_when_every_task_is_done_and_every_job_started(
    job: Job, production: MCProduction
) -> None:
    result = _status(production, "HToBB", "--job-id", "1")
    assert result.exit_code == 0
    assert _report(result) == [
        "",
        "HToBB: 1 job specified",
        "",
        "1 job started",
        "3 tasks: 3 done",
    ]
    listed = _status(production, "HToBB", "--job-id", "1", "--all")
    assert listed.exit_code == 0
    assert _report(listed)[2:] == [
        "",
        *HEADER,
        "1    reader-text        done",
        "1    source-text        done",
        "1    summary-text       done",
        "",
        "1 job started",
        "3 tasks: 3 done",
    ]


def test_status_without_a_name_reports_each_process_that_has_a_specified_job(
    job: Job, production: MCProduction
) -> None:
    result = _status(production)
    assert result.exit_code == 1
    report = _report(result)
    assert report[1] == "HToBB: 9 jobs specified"
    assert report[report.index("HToCC: 9 jobs specified") :][2:7] == [
        *HEADER,
        "1-9                     not started",
        "",
        "0 jobs started, 9 not started",
    ]


def test_jobs_that_cannot_be_judged_are_reported_and_the_others_are_judged(
    job: Job, production: MCProduction
) -> None:
    invalid_dir, other_seed_dir = (production.job_dir("HToBB", n) for n in (3, 5))
    invalid_dir.mkdir()
    invalid_dir.joinpath("job.json").write_text("{")
    written = json.loads(job.job_dir.joinpath("job.json").read_text())
    other_seed_dir.mkdir()
    other_seed_dir.joinpath("job.json").write_text(json.dumps({**written, "job_id": 5}))
    result = _status(production, "HToBB")
    assert result.exit_code == 1
    report = _report(result)
    error_row = f"{'error':<14}  "
    assert report[5] == "2                       not started"
    assert report[6].startswith(f"3                       {error_row}{invalid_dir}")
    assert report[7] == "4                       not started"
    assert report[8].startswith(f"5                       {error_row}The current")
    seed = written["seed"]
    assert report[9] == f"{' ' * 40}  seed: expected {seed}, got {seed + 4}"
    assert report[-4:] == [
        "6-9                     not started",
        "",
        "1 job started, 6 not started, 2 with an error",
        "3 tasks: 3 done",
    ]


def test_a_process_whose_specifications_cannot_be_read_is_reported_and_the_others_are(
    job: Job, production: MCProduction
) -> None:
    specification_path = (
        production.project_dir / "specifications" / "HToBB" / "1-9.json"
    )
    specification_path.write_text("{")
    result = _status(production)
    assert result.exit_code == 1
    report = _report(result)
    assert report[1] == "HToBB: the specified jobs cannot be read"
    assert report[2].startswith(f"  {specification_path} is not a valid JSON file")
    assert "HToCC: 9 jobs specified" in report


def test_status_colours_the_status_of_each_row_on_a_terminal(
    job: Job, production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    Source(job, nominal="second").run(force=True)
    arguments = ["status", "HToBB", "--project-dir", str(production.project_dir)]
    report = CliRunner().invoke(cli, arguments, color=True).output.splitlines()
    stale = click.style("stale", fg="yellow")
    assert report[6].startswith(f"1    reader-text        {stale}           source")
    not_started = click.style("not started", fg="yellow")
    assert report[8] == f"2-9                     {not_started}"
    monkeypatch.setenv("NO_COLOR", "1")
    plain = CliRunner().invoke(cli, arguments, color=True).output
    assert plain == _status(production, "HToBB").output


def test_status_reports_a_run_lost_after_the_time_that_lost_after_gives(
    job: Job, production: MCProduction
) -> None:
    reader = Reader(job)
    run = _record_running(reader, datetime.now(timezone.utc), heartbeat_seconds=10)
    last_beat = _touch_ago(reader.heartbeat_path(run["run_id"]), 120)
    arguments = ("HToBB", "--job-id", "1")
    running = _status(production, *arguments)
    assert running.exit_code == 1
    assert _report(running)[5].startswith("1    reader-text        running  ")
    lost = _status(production, *arguments, "--lost-after", "60")
    assert lost.exit_code == 1
    since = f"no heartbeat since {last_beat:%Y-%m-%d %H:%M} UTC, on {run['host']}"
    assert _report(lost)[2:] == [
        "",
        *HEADER,
        f"1    reader-text        lost            {since}",
        '1    summary-text       upstream stale  reader-text has status "lost"',
        "",
        "1 job started",
        "3 tasks: 1 lost, 1 upstream stale, 1 done",
    ]
    for seconds, problem in [
        ("0", "must be positive, got 0.0"),
        ("nan", "must be finite, got nan"),
        ("inf", "must be finite, got inf"),
    ]:
        refused = _status(production, *arguments, "--lost-after", seconds)
        assert refused.exit_code == 2
        assert f"'--lost-after': the number of seconds {problem}" in refused.output


def test_status_reports_a_job_whose_run_has_an_invalid_start_and_judges_the_others(
    job: Job, production: MCProduction
) -> None:
    reader = Reader(job)
    run = _record_running(reader, datetime.now(timezone.utc))
    _edit_record(reader, runs=[{**run, "started": "yesterday"}])
    Source(production.job("HToBB", 2)).run()
    result = _status(production, "HToBB", "--job-id", "1")
    assert result.exit_code == 1
    report = _report(result)
    error_row = f"1                       {'error':<14}  {reader.record_path}"
    assert report[5].startswith(error_row)
    assert "the start of a run must be a time in ISO 8601" in result.output
    every_job = _report(_status(production, "HToBB", "--all"))
    assert every_job[-2:] == [
        "1 job started, 7 not started, 1 with an error",
        "1 task: 1 done",
    ]


def test_status_refuses_a_job_without_its_process_or_one_not_specified(
    production: MCProduction,
) -> None:
    without_process = _status(production, "--job-id", "1")
    assert without_process.exit_code == 2
    assert "--job-id needs the process NAME." in without_process.output
    not_specified = _status(production, "HToBB", "--job-id", "12")
    assert not_specified.exit_code == 1
    assert 'Job 12 of the process "HToBB" is not specified' in not_specified.output
    assert "omphjc job specify HToBB --jobs 12" in not_specified.output
