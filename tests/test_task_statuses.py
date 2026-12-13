import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any, ClassVar

import pytest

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
