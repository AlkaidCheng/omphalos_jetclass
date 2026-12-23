import json
import os
import re
import sys
import warnings
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field, replace
from io import BufferedReader
from pathlib import Path
from typing import IO, Any, ClassVar

import numpy as np
import pytest

from omphjc import __version__, file_access
from omphjc.exceptions import UnreadableFileError
from omphjc.file_access import open_regular_file
from omphjc.formats.text_file import TextFile
from omphjc.heartbeat import HEARTBEAT_INTERVAL_SECONDS
from omphjc.jobs import (
    Job,
    RunStatus,
    SoftwareVersionWarning,
    Task,
    TaskFile,
    TaskStatus,
    run_option,
    unrecorded,
)
from omphjc.programs import (
    Program,
    ProgramError,
    ProgramSession,
    TerminationError,
    VersionSource,
)
from omphjc.projects import MCProduction
from omphjc.software import (
    InstalledSoftware,
    PythonPackage,
    SoftwareDependency,
    SoftwareNotFoundError,
    SoftwareRecord,
    SoftwareStatus,
)
from omphjc.stages import Stage
from omphjc.stamps import (
    SET_ASIDE_DIR,
    STAMP_FILE,
    Stamp,
    StampError,
    read_stamp,
    write_stamp,
)
from omphjc.tasks import MadGraphGeneration

NOTE_FILE_NAME = "note.dat"
NOTES_OUTPUT = "notes"
NOTES_FILE_NAME = "notes.txt"
SCRATCH_DIR_NAME = "scratch"


def _as_given(value: Any, place: str) -> Any:
    """Return `value` as it is: the field holds a function, which no type reads."""
    return value


class NoteTask(Task):
    """A task for tests that states its steps: a note, a program and one output.

    The program is the Python interpreter, which writes `text` to the output.
    """

    stage: ClassVar[Stage] = Stage("note")
    tool: ClassVar[str] = "python"

    text: str = "hello"
    refusal: str | None = unrecorded(default=None)
    unconfirmed: tuple[str, ...] = run_option(default=())
    fail_after: Callable[[], None] | None = unrecorded(
        default=None, converter=_as_given
    )

    def produces(self) -> dict[str, TaskFile]:
        return {NOTES_OUTPUT: self._output(TextFile, NOTES_FILE_NAME)}

    @property
    def notes_path(self) -> Path:
        return self.task_dir / NOTES_FILE_NAME

    @property
    def artifacts(self) -> tuple[str, ...]:
        return (NOTE_FILE_NAME, NOTES_FILE_NAME, SCRATCH_DIR_NAME)

    @property
    def unconfirmed_artifacts(self) -> tuple[str, ...]:
        return self.unconfirmed

    def validate_run(self) -> None:
        if self.refusal is not None:
            raise ValueError(self.refusal)

    def execute(self, programs: ProgramSession) -> None:
        (self.task_dir / NOTE_FILE_NAME).write_text(f"{self.text}  # a note\n")
        code = (
            "from pathlib import Path; "
            f"Path({NOTES_FILE_NAME!r}).write_text({self.text!r}); "
            f"print('wrote', {self.text!r})"
        )
        programs.run([sys.executable, "-c", code], failure_message="The note failed")
        if self.fail_after is not None:
            self.fail_after()

    def metadata(self) -> dict[str, Any]:
        return {"n_characters": len(self.notes_path.read_text())}


class SummaryNote(NoteTask):
    """A note task that also states a summary, which its run does not write."""

    def produces(self) -> dict[str, TaskFile]:
        return {**super().produces(), "summary": self._output(TextFile, "summary.txt")}


NOTE_WRITER = Program(
    name="omphjc-note-writer",
    software="the note kit",
    installation="pip install note-kit",
)


class NamedProgramNote(NoteTask):
    """A note task whose program is found by its name, as the program of a tool is."""

    software: ClassVar[Mapping[str, SoftwareDependency]] = {"writer": NOTE_WRITER}


@dataclass(frozen=True)
class _VersionBesideProgram(VersionSource):
    """States the version of the note kit in a file ``VERSION`` beside its program."""

    def read_versions(self, program_path: Path) -> dict[str, str]:
        try:
            return {"note kit": (program_path.parent / "VERSION").read_text()}
        except OSError:
            return {}


VERSIONED_NOTE_WRITER = Program(
    name="omphjc-note-writer",
    software="the note kit",
    installation="pip install note-kit",
    version_sources=(_VersionBesideProgram(),),
)


class VersionedNote(NoteTask):
    """A note task whose program writes the notes and states its version."""

    software: ClassVar[Mapping[str, SoftwareDependency]] = {
        "writer": VERSIONED_NOTE_WRITER
    }

    def execute(self, programs: ProgramSession) -> None:
        (self.task_dir / NOTE_FILE_NAME).write_text(f"{self.text}  # a note\n")
        programs.run(
            [programs.program_paths["writer"], self.text],
            failure_message="The note failed",
        )


def _note_writer(program_dir: Path, version: str | None) -> Path:
    """Write the program of :class:`VersionedNote` into `program_dir`.

    The program writes its argument and the name of `program_dir` to the
    notes. `version` is written beside it, unless it is ``None``.
    """
    program_dir.mkdir(parents=True)
    program_path = program_dir / "omphjc-note-writer"
    program_path.write_text(
        f'#!/bin/sh\nprintf "%s from {program_dir.name}" "$1" > {NOTES_FILE_NAME}\n'
    )
    program_path.chmod(0o755)
    if version is not None:
        (program_dir / "VERSION").write_text(version)
    return program_path


@pytest.fixture
def job(production: MCProduction) -> Job:
    return production.job("HToBB", 1)


def _fail() -> None:
    raise RuntimeError("the step after the program failed")


def _latest_run_status(task: Task) -> RunStatus:
    record = task.record
    assert record is not None
    return record.latest_run.status


def test_a_task_lists_its_outputs_as_artifacts(job: Job) -> None:
    class FiledNotes(NoteTask):
        def produces(self) -> dict[str, TaskFile]:
            return {
                **super().produces(),
                "summary": self._output(TextFile, "summaries/all.txt"),
            }

        @property
        def artifacts(self) -> tuple[str, ...]:
            return self._output_artifacts()

    assert FiledNotes(job).artifacts == (NOTES_FILE_NAME, "summaries/all.txt")


def test_a_run_makes_its_files_in_a_stamped_and_sealed_directory(job: Job) -> None:
    task = NoteTask(job)
    record = task.run()
    assert task.status is TaskStatus.DONE
    assert task.notes_path.read_text() == "hello"
    stamp = read_stamp(task.task_dir)
    assert stamp is not None
    assert (stamp.owner, stamp.details) == ("note-python", {"process": "HToBB"})
    assert sorted(stamp.artifacts) == [NOTE_FILE_NAME, NOTES_FILE_NAME]
    run = record.latest_run
    assert run.status is RunStatus.DONE
    assert run.set_aside is None
    assert {"wall_seconds", "cpu_seconds"} <= run.usage.keys()
    assert task.latest_log.read_text().splitlines()[-1] == "wrote hello"


def test_a_run_reads_its_stamp_before_and_after_the_program(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    stamp_path = NoteTask(job).task_dir / STAMP_FILE

    def recorded_open(path: Path, **kwargs: Any) -> BufferedReader:
        if path == stamp_path:
            events.append("read")
        return open_regular_file(path, **kwargs)

    def execute() -> None:
        events.append("execute")

    monkeypatch.setattr(file_access, "open_regular_file", recorded_open)
    NoteTask(job, fail_after=execute).run()
    assert events == ["execute", "read"]
    events.clear()
    NoteTask(job, fail_after=execute).run(force=True)
    assert events == ["read", "execute", "read"]


def test_a_rerun_keeps_the_stamp_of_the_first_run(job: Job) -> None:
    task = NoteTask(job)
    task.run()
    stamp = read_stamp(task.task_dir)
    assert stamp is not None
    earlier = replace(stamp, created="2020-01-01T00:00:00+00:00")
    (task.task_dir / STAMP_FILE).write_text(json.dumps(earlier.as_record()))
    task.run(force=True)
    kept = read_stamp(task.task_dir)
    assert kept is not None and kept.created == earlier.created


@pytest.mark.parametrize(
    "content",
    [
        json.dumps(
            Stamp(
                owner="note-other",
                details={"process": "HToBB"},
                version="1",
                created="now",
                artifacts={},
            ).as_record()
        ),
        "another writer",
    ],
    ids=["stamp of another task", "not a stamp"],
)
def test_a_run_refuses_a_stamp_place_taken_before_the_first_stamp(
    job: Job, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    task = NoteTask(job)
    stamp_path = task.task_dir / STAMP_FILE
    open_path = Path.open

    def take_place_first(
        path: Path, mode: str = "r", *args: Any, **kwargs: Any
    ) -> IO[Any]:
        if path == stamp_path and mode == "x":
            stamp_path.write_text(content)
        return open_path(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", take_place_first)
    with pytest.raises(FileExistsError):
        task.run()
    assert stamp_path.read_text() == content
    assert not (task.task_dir / NOTE_FILE_NAME).exists()
    assert _latest_run_status(task) is RunStatus.FAILED


def test_a_run_whose_stamp_goes_away_is_not_sealed(job: Job) -> None:
    stamp_path = NoteTask(job).task_dir / STAMP_FILE
    task = NoteTask(job, fail_after=stamp_path.unlink)
    with pytest.raises(StampError, match="has no omphjc stamp$"):
        task.run()
    assert _latest_run_status(task) is RunStatus.FAILED


def test_a_run_records_its_outputs_and_its_metadata(job: Job) -> None:
    task = NoteTask(job)
    assert task.outputs[NOTES_OUTPUT].fingerprint is None
    record = task.run()
    notes = TaskFile(
        task="note-python", path=task.notes_path, format=TextFile, output=NOTES_OUTPUT
    ).fingerprinted()
    assert record.outputs == {NOTES_OUTPUT: replace(notes, format=None)}
    assert record.metadata == {"n_characters": 5}
    assert task.outputs == {NOTES_OUTPUT: notes}


def test_a_kept_run_gives_the_task_its_recorded_outputs(job: Job) -> None:
    record = NoteTask(job).run()
    task = NoteTask(job)
    assert task.run().runs == record.runs
    notes = task.outputs[NOTES_OUTPUT]
    assert notes == replace(record.outputs[NOTES_OUTPUT], format=TextFile)
    assert notes.load().fingerprint() == notes.fingerprint


def test_each_field_of_a_task_is_recorded_once_by_its_kind(job: Job) -> None:
    task = NoteTask(job, text="hi", unconfirmed=(SCRATCH_DIR_NAME,), refusal=None)
    assert task.parameters == {"text": "hi"}
    assert task.run_options == {
        "input_paths": {},
        "input_defaults": {},
        "link_inputs": False,
        "timeout_seconds": None,
        "heartbeat_seconds": HEARTBEAT_INTERVAL_SECONDS,
        "unconfirmed": [SCRATCH_DIR_NAME],
    }
    record = task.run()
    assert (record.parameters, record.run_options) == (
        task.parameters,
        task.run_options,
    )
    assert NoteTask.from_record(job, record) == task


def test_a_changed_setting_keeps_the_result_and_a_changed_parameter_does_not(
    job: Job,
) -> None:
    first_run = NoteTask(job).run().latest_run
    kept = NoteTask(job, timeout_seconds=60.0).run()
    assert kept.latest_run == first_run
    with pytest.raises(ValueError, match="\n  text: expected hello, got bye\n"):
        NoteTask(job, text="bye").run()


def test_a_task_made_from_its_record_has_the_types_of_its_settings(
    job: Job,
) -> None:
    task = NoteTask(job, unconfirmed=(SCRATCH_DIR_NAME,))
    record = task.run()
    assert record.run_options["unconfirmed"] == [SCRATCH_DIR_NAME]
    assert task.record == record
    assert NoteTask.from_record(job, record).unconfirmed == (SCRATCH_DIR_NAME,)


def test_a_record_without_a_setting_that_has_no_default_is_refused(
    job: Job,
) -> None:
    class CountedNote(NoteTask):
        workers: int = run_option()

    record = CountedNote(job, workers=2).run()
    del record.run_options["workers"]
    with pytest.raises(
        ValueError, match="`run_options` lacks the required key `workers`"
    ):
        CountedNote.from_record(job, record)


def test_a_run_that_leaves_out_an_output_fails_before_any_output_is_read(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    fingerprinted: list[Path] = []

    def record_fingerprint(task_file: TaskFile) -> TaskFile:
        fingerprinted.append(task_file.path)
        return task_file

    monkeypatch.setattr(TaskFile, "fingerprinted", record_fingerprint)
    task = SummaryNote(job)
    missing = (
        'The run of the task "note-python" did not make its output summary '
        f"({task.task_dir / 'summary.txt'})"
    )
    with pytest.raises(FileNotFoundError, match=f"^{re.escape(missing)}\n") as refusal:
        task.run()
    assert str(refusal.value).endswith("\nwrote hello")
    assert fingerprinted == []
    assert _latest_run_status(task) is RunStatus.FAILED


def test_a_run_without_a_program_is_refused_with_no_log(job: Job) -> None:
    class WrittenNote(SummaryNote):
        """A task that writes its notes itself, with no program."""

        def execute(self, programs: ProgramSession) -> None:
            self.notes_path.write_text(self.text)

    task = WrittenNote(job)
    missing = (
        'The run of the task "note-python" did not make its output summary '
        f"({task.task_dir / 'summary.txt'})"
    )
    with pytest.raises(FileNotFoundError, match=f"^{re.escape(missing)}$"):
        task.run()


def test_the_default_protocol_checks_every_declared_output(job: Job) -> None:
    class FilteredOutputsNote(SummaryNote):
        """A task whose public outputs omit a declared output."""

        @property
        def outputs(self) -> dict[str, TaskFile]:
            return {NOTES_OUTPUT: super().outputs[NOTES_OUTPUT]}

    task = FilteredOutputsNote(job)
    missing = (
        'The run of the task "note-python" did not make its output summary '
        f"({task.task_dir / 'summary.txt'})"
    )
    with pytest.raises(FileNotFoundError, match=f"^{re.escape(missing)}\n"):
        task.run()
    assert _latest_run_status(task) is RunStatus.FAILED


def test_a_refused_request_records_nothing(
    job: Job, assert_task_left_out: Callable[[Job, str, Path], None]
) -> None:
    task = NoteTask(job, refusal="the note cannot be written")
    with pytest.raises(ValueError, match="^the note cannot be written$"):
        task.run()
    assert_task_left_out(job, task.name, job.job_dir)


def test_a_refused_request_leaves_an_earlier_result_as_it_was(job: Job) -> None:
    task = NoteTask(job)
    task.run()
    first_record = task.record
    refused = NoteTask(job, text="other", refusal="the note cannot be written")
    with pytest.raises(ValueError, match="^the note cannot be written$"):
        refused.run(force=True)
    assert task.record == first_record
    assert task.notes_path.read_text() == "hello"
    assert task.status is TaskStatus.DONE


@pytest.mark.parametrize("timeout_seconds", [0, -1.5, float("nan"), float("inf")])
def test_a_time_limit_that_is_not_positive_is_refused_when_the_task_is_made(
    job: Job,
    timeout_seconds: float,
    assert_task_left_out: Callable[[Job, str, Path], None],
) -> None:
    message = (
        "`timeout_seconds` must be a positive number of seconds, "
        f"got {float(timeout_seconds)!r}"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        NoteTask(job, timeout_seconds=timeout_seconds)
    assert_task_left_out(job, NoteTask(job).name, job.job_dir)


class StudyNote(NoteTask):
    """A note task whose class gives fields of every task other defaults."""

    tag: str | None = unrecorded(default="study")
    input_tasks: Mapping[str, str] = unrecorded(default_factory=dict)
    timeout_seconds: float | None = run_option(default=60.0)


def test_a_field_that_a_class_declares_again_with_its_kind_is_recorded_by_it(
    job: Job,
) -> None:
    task = StudyNote(job)
    record = task.run()
    assert (task.name, record.parameters) == ("note-python-study", {"text": "hello"})
    assert record.run_options["timeout_seconds"] == 60.0
    assert StudyNote.from_record(job, record) == task
    assert StudyNote(job, timeout_seconds=120.0).run().runs == record.runs
    with pytest.raises(ValueError, match="must be a positive number of seconds"):
        StudyNote(job, timeout_seconds=-1)


def test_a_class_cannot_declare_an_inherited_field_again_with_another_kind() -> None:
    message = (
        'TaggedNote declares the field "tag" as "parameter", but it is '
        '"unrecorded" in NoteTask. Declare it as NoteTask does, with its kind and '
        "its options."
    )
    with pytest.raises(TypeError, match=re.escape(message)):

        class TaggedNote(NoteTask):
            tag: str | None = "study"

    message = (
        'HiddenNote declares the field "text" as "unrecorded", but it is '
        '"parameter" in NoteTask.'
    )
    with pytest.raises(TypeError, match=re.escape(message)):

        class HiddenNote(NoteTask):
            text: str = unrecorded(default="hello")


class CheckedNote(NoteTask):
    """A note task that refuses an empty text and leaves out the base class."""

    def validate(self) -> None:
        if not self.text:
            raise ValueError("text must not be empty")


def test_the_checks_of_every_task_run_beside_those_of_its_class(job: Job) -> None:
    with pytest.raises(ValueError, match="^text must not be empty$"):
        CheckedNote(job, text="")
    with pytest.raises(ValueError, match=r"input_paths names \['typo'\]"):
        CheckedNote(job, input_paths={"typo": Path("unused")})
    with pytest.raises(ValueError, match=r"program_paths names \['typo'\]"):
        CheckedNote(job, program_paths={"typo": Path("unused")})
    with pytest.raises(ValueError, match="must be a positive number of seconds"):
        CheckedNote(job, timeout_seconds=-1)


@pytest.mark.parametrize(
    ("heartbeat_seconds", "problem"),
    [
        (0, "must be positive, got 0.0"),
        (-1.5, "must be positive, got -1.5"),
        (float("nan"), "must be finite, got nan"),
        (1e20, "must be at most"),
        (True, "must be a number, got True"),
    ],
)
def test_a_heartbeat_interval_that_a_thread_cannot_wait_is_refused_when_the_task_is_made(
    job: Job,
    heartbeat_seconds: float,
    problem: str,
    assert_task_left_out: Callable[[Job, str, Path], None],
) -> None:
    with pytest.raises(ValueError, match=f"^`heartbeat_seconds` {re.escape(problem)}"):
        NoteTask(job, heartbeat_seconds=heartbeat_seconds)
    assert_task_left_out(job, NoteTask(job).name, job.job_dir)


@pytest.mark.parametrize("fails", [False, True], ids=["done", "failed"])
def test_a_run_has_a_heartbeat_file_while_it_works_and_removes_it_at_its_end(
    job: Job, fails: bool
) -> None:
    logs_dir = NoteTask(job).task_dir / "logs"
    seen: list[list[str]] = []

    def look() -> None:
        seen.append(sorted(path.name for path in logs_dir.iterdir()))
        if fails:
            _fail()

    task = NoteTask(job, heartbeat_seconds=60.0, fail_after=look)
    expected: AbstractContextManager[Any] = (
        pytest.raises(RuntimeError) if fails else nullcontext()
    )
    with expected:
        task.run()
    record = task.record
    assert record is not None
    run_id = record.latest_run.run_id
    assert record.latest_run.heartbeat_seconds == 60.0
    assert seen == [[f"{run_id}.heartbeat", f"{run_id}.log"]]
    assert task.heartbeat_path(run_id) == logs_dir / f"{run_id}.heartbeat"
    assert [path.name for path in logs_dir.iterdir()] == [f"{run_id}.log"]


def test_a_new_record_removes_the_heartbeat_files_of_the_runs_it_drops(
    job: Job,
) -> None:
    first = NoteTask(job).run()
    left_path = NoteTask(job).heartbeat_path(first.latest_run.run_id)
    left_path.touch()
    second = NoteTask(job).run(force=True)
    assert len(second.runs) == 1
    logs_dir = left_path.parent
    assert [path.name for path in logs_dir.iterdir()] == [
        f"{second.latest_run.run_id}.log"
    ]


def test_a_logs_directory_that_is_a_link_is_refused_before_the_record_is_replaced(
    job: Job, tmp_path: Path
) -> None:
    task = NoteTask(job)
    first_run_id = task.run().latest_run.run_id
    record = task.record_path.read_bytes()
    logs_dir = task.task_dir / "logs"
    archive_dir = tmp_path / "archive"
    logs_dir.rename(archive_dir)
    logs_dir.symlink_to(archive_dir, target_is_directory=True)
    (archive_dir / f"{first_run_id}.heartbeat").write_text("archived")
    archived = sorted(path.name for path in archive_dir.iterdir())
    with pytest.raises(UnreadableFileError, match="logs is a symbolic link$"):
        NoteTask(job).run(force=True)
    assert task.record_path.read_bytes() == record
    assert sorted(path.name for path in archive_dir.iterdir()) == archived


def test_a_logs_entry_that_is_not_a_directory_is_refused_before_the_job_is_recorded(
    job: Job,
) -> None:
    task = NoteTask(job)
    task.task_dir.mkdir(parents=True)
    (task.task_dir / "logs").write_text("not a directory")
    with pytest.raises(UnreadableFileError, match="logs is not a directory$"):
        task.run()
    assert not job.identity_path.exists()
    assert not task.record_path.exists()


@pytest.mark.parametrize(
    "heartbeat_seconds", [np.float32(5), np.int64(5)], ids=["float32", "int64"]
)
def test_a_heartbeat_interval_of_a_numpy_type_is_recorded_as_a_float(
    job: Job, heartbeat_seconds: float
) -> None:
    with pytest.raises(RuntimeError):
        NoteTask(job, heartbeat_seconds=heartbeat_seconds, fail_after=_fail).run()
    task = NoteTask(job, heartbeat_seconds=heartbeat_seconds)
    record = task.run()
    written = json.loads(task.record_path.read_text())
    assert written["run_options"]["heartbeat_seconds"] == 5.0
    assert [run["heartbeat_seconds"] for run in written["runs"]] == [5.0, 5.0]
    assert record.latest_run.heartbeat_seconds == 5.0


def test_a_run_removes_the_heartbeat_file_of_an_earlier_run_that_was_killed(
    job: Job,
) -> None:
    task = NoteTask(job)
    killed_run_id = task.run().latest_run.run_id
    written = json.loads(task.record_path.read_text())
    written["runs"][-1].update(status="running", finished=None, usage={})
    task.record_path.write_text(json.dumps({**written, "result": None}))
    task.heartbeat_path(killed_run_id).touch()
    record = NoteTask(job).run()
    assert [run.status for run in record.runs] == [
        RunStatus.INTERRUPTED,
        RunStatus.DONE,
    ]
    logs_dir = task.task_dir / "logs"
    assert sorted(path.name for path in logs_dir.iterdir()) == sorted(
        f"{run.run_id}.log" for run in record.runs
    )


def test_a_run_removes_the_heartbeat_files_that_any_earlier_run_left(
    job: Job,
) -> None:
    for _ in range(2):
        with pytest.raises(RuntimeError):
            NoteTask(job, fail_after=_fail).run()
    task = NoteTask(job)
    failed = task.record
    assert failed is not None
    for run in failed.runs:
        task.heartbeat_path(run.run_id).touch()
    record = task.run()
    assert len(record.runs) == 3
    logs_dir = task.task_dir / "logs"
    assert sorted(path.name for path in logs_dir.iterdir()) == sorted(
        f"{run.run_id}.log" for run in record.runs
    )


def test_a_task_finds_its_program_on_path_or_at_the_path_it_is_given(
    job: Job, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program_path = tmp_path / "bin" / "omphjc-note-writer"
    program_path.parent.mkdir()
    program_path.write_text("#!/bin/sh\n")
    program_path.chmod(0o755)
    monkeypatch.setenv("PATH", str(program_path.parent))
    assert NamedProgramNote(job).find_software().program_paths == {
        "writer": program_path
    }
    given = Path(sys.executable)
    task = NamedProgramNote(job, program_paths={"writer": str(given)})
    assert task.program_paths == {"writer": given}
    assert task.find_software().program_paths == {"writer": given}
    assert NoteTask(job).find_software() == InstalledSoftware({}, {})


def test_a_program_path_for_something_that_is_not_a_program_is_refused(
    job: Job,
) -> None:
    class PackageNote(NamedProgramNote):
        software: ClassVar[Mapping[str, SoftwareDependency]] = {
            "writer": NOTE_WRITER,
            "numpy": PythonPackage("numpy"),
        }

    refusal = (
        "The note-python task starts the programs ['writer'], but its program_paths "
        "names ['numpy', 'reader']. Leave those out of program_paths."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        PackageNote(job, program_paths={"numpy": Path("np"), "reader": Path("r")})
    refusal = (
        "The note-python task starts no program, but its program_paths names "
        "['writer']. Leave those out of program_paths."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        NoteTask(job, program_paths={"writer": Path(sys.executable)})


def test_program_paths_must_be_a_mapping_of_paths(job: Job) -> None:
    refusal = "`program_paths` must be a mapping, got ['python']"
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        VersionedNote(job, program_paths=["python"])  # type: ignore[arg-type]
    refusal = "`program_paths.writer` must be a path, got 3"
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        VersionedNote(job, program_paths={"writer": 3})  # type: ignore[dict-item]


def test_a_run_records_omphjc_and_the_software_that_it_found(
    job: Job, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_path = _note_writer(tmp_path / "first", "1.0")
    second_path = _note_writer(tmp_path / "second", "2.0")
    monkeypatch.setenv("PATH", str(first_path.parent))

    class PathChangingNote(VersionedNote):
        def execute(self, programs: ProgramSession) -> None:
            os.environ["PATH"] = str(second_path.parent)
            super().execute(programs)

    task = PathChangingNote(job)
    run = task.run().latest_run
    assert run.omphjc_version == __version__
    assert run.software == {
        "writer": SoftwareRecord(
            kind="program",
            name="omphjc-note-writer",
            status=SoftwareStatus.FOUND,
            path=str(first_path),
            versions={"note kit": "1.0"},
        )
    }
    assert task.notes_path.read_text() == "hello from first"
    assert "program_paths" not in task.run_options
    assert NoteTask(job, tag="plain").run().latest_run.software == {}


def test_a_run_records_each_program_and_package_that_it_uses(
    job: Job, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer_path = _note_writer(tmp_path / "writer", "1.0")
    reader_path = Path(sys.executable)
    monkeypatch.setenv("PATH", str(writer_path.parent))

    class TwoProgramNote(VersionedNote):
        software: ClassVar[Mapping[str, SoftwareDependency]] = {
            "writer": VERSIONED_NOTE_WRITER,
            "reader": Program(
                name="omphjc-note-reader",
                software="the note kit",
                installation="pip install note-kit",
            ),
            "numpy": PythonPackage("numpy"),
            "extras": PythonPackage("omphjc-no-such-distribution", required=False),
        }

        def execute(self, programs: ProgramSession) -> None:
            super().execute(programs)
            programs.run(
                [programs.program_paths["reader"], "-c", "print('read')"],
                failure_message="The reader failed",
            )

    task = TwoProgramNote(job, program_paths={"reader": reader_path})
    run = task.run().latest_run
    found = SoftwareStatus.FOUND
    assert run.software == {
        "writer": SoftwareRecord(
            kind="program",
            name="omphjc-note-writer",
            status=found,
            path=str(writer_path),
            versions={"note kit": "1.0"},
        ),
        "reader": SoftwareRecord(
            kind="program",
            name="omphjc-note-reader",
            status=found,
            path=str(reader_path),
            versions={},
        ),
        "numpy": SoftwareRecord(
            kind="python-package",
            name="numpy",
            status=found,
            versions={"numpy": np.__version__},
        ),
        "extras": SoftwareRecord(
            kind="python-package",
            name="omphjc-no-such-distribution",
            status=SoftwareStatus.MISSING,
        ),
    }
    assert set(TwoProgramNote(job).find_software().program_paths) == {"writer"}
    assert task.notes_path.read_text() == "hello from writer"
    assert task.log_path(run.run_id).read_text().endswith("read\n")


def test_a_required_python_package_that_is_not_installed_is_refused(
    job: Job,
    assert_task_left_out: Callable[[Job, str, Path], None],
) -> None:
    class PackageNote(NoteTask):
        software: ClassVar[Mapping[str, SoftwareDependency]] = {
            "extras": PythonPackage(
                "omphjc-no-such-distribution",
                installation="pip install omphjc-no-such-distribution",
            )
        }

    refusal = (
        "note-python needs omphjc-no-such-distribution, which is not installed. "
        'Install the Python package "omphjc-no-such-distribution" '
        "(pip install omphjc-no-such-distribution)."
    )
    with pytest.raises(SoftwareNotFoundError, match=f"^{re.escape(refusal)}$"):
        PackageNote(job).run()
    assert_task_left_out(job, PackageNote(job).name, job.job_dir)


@pytest.mark.parametrize(
    "metadata",
    [b"Name: plot-kit\n", b"Name: plot-kit\nVersion: \xff\n"],
    ids=["no-version", "invalid-text"],
)
def test_a_kept_result_stays_when_the_version_of_a_package_cannot_be_read(
    job: Job, distribution: Path, metadata: bytes
) -> None:
    class PackageNote(NoteTask):
        software: ClassVar[Mapping[str, SoftwareDependency]] = {
            "api": PythonPackage("plot-kit")
        }

    record = PackageNote(job).run()
    distribution.write_bytes(metadata)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert PackageNote(job).run() == record
    rerun = PackageNote(job).run(force=True).latest_run
    assert rerun.software["api"].versions == {}


def test_a_kept_result_gives_one_warning_for_every_version_that_changed(
    job: Job, distribution: Path
) -> None:
    class PackageNote(NoteTask):
        software: ClassVar[Mapping[str, SoftwareDependency]] = {
            "first": PythonPackage("Plot_Kit"),
            "second": PythonPackage("plot-kit"),
        }

    record = PackageNote(job).run()
    distribution.write_text("Name: plot-kit\nVersion: 2.0\n")
    with pytest.warns(SoftwareVersionWarning) as caught:
        assert PackageNote(job).run() == record
    assert [str(warning.message) for warning in caught] == [
        'The result of the task "note-python" of job 1 of HToBB was made with '
        "Plot_Kit 1.0 (first), where a run would now use 2.0; "
        "plot-kit 1.0 (second), where a run would now use 2.0. The result "
        "is kept: run omphjc note python with --force to make it again."
    ]


def test_a_task_made_from_its_record_leaves_out_a_field_that_it_sets(
    job: Job,
) -> None:
    class CountingNote(NoteTask):
        count: int = field(init=False, default=0)

    record = CountingNote(job).run()
    assert CountingNote.from_record(job, record).count == 0


@pytest.mark.parametrize(
    ("recorded", "current", "warned"),
    [
        ("1.0", "1.1", True),
        ("1.0", "1.0.0", False),
        (None, "1.1", False),
        ("1.0", None, False),
    ],
    ids=["changed", "equal", "unknown-before", "unknown-now"],
)
def test_a_kept_result_warns_when_its_program_now_runs_another_version(
    job: Job,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    recorded: str | None,
    current: str | None,
    warned: bool,
) -> None:
    program_path = _note_writer(tmp_path / "bin", recorded)
    monkeypatch.setenv("PATH", str(program_path.parent))
    first = VersionedNote(job).run()
    version_path = program_path.parent / "VERSION"
    version_path.unlink(missing_ok=True)
    if current is not None:
        version_path.write_text(current)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        kept = VersionedNote(job).run()
    assert kept.runs == first.runs
    messages = [str(warning.message) for warning in caught]
    assert messages == (
        [
            'The result of the task "note-python" of job 1 of HToBB was made with '
            "note kit 1.0 (writer), where a run would now use 1.1. The result is "
            "kept: run omphjc note python with --force to make it again."
        ]
        if warned
        else []
    )
    if warned:
        assert caught[0].category is SoftwareVersionWarning


def test_a_kept_result_is_given_without_its_program(
    job: Job, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program_path = _note_writer(tmp_path / "bin", "1.0")
    monkeypatch.setenv("PATH", str(program_path.parent))
    first = VersionedNote(job).run()
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert VersionedNote(job).run() == first


def test_a_program_that_cannot_be_found_is_refused_before_the_run(
    job: Job,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    assert_task_left_out: Callable[[Job, str, Path], None],
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    not_on_path = (
        "note-python needs omphjc-note-writer, which is not on PATH. Install the "
        "note kit (pip install note-kit), or give the path of omphjc-note-writer "
        'with program_paths["writer"].'
    )
    with pytest.raises(SoftwareNotFoundError, match=f"^{re.escape(not_on_path)}$"):
        NamedProgramNote(job).run()
    missing = tmp_path / "missing"
    not_found = (
        f"note-python needs omphjc-note-writer, but {missing} does not exist. "
        'Correct program_paths["writer"], or leave it out to use the '
        "omphjc-note-writer on PATH."
    )
    with pytest.raises(SoftwareNotFoundError, match=f"^{re.escape(not_found)}$"):
        NamedProgramNote(job, program_paths={"writer": missing}).run()
    not_executable = tmp_path / "notes.txt"
    not_executable.write_text("not a program\n")
    refused = (
        f"note-python needs omphjc-note-writer, but {not_executable} is not an "
        'executable file. Correct program_paths["writer"], or leave it out to use '
        "the omphjc-note-writer on PATH."
    )
    with pytest.raises(SoftwareNotFoundError, match=f"^{re.escape(refused)}$"):
        NamedProgramNote(job, program_paths={"writer": not_executable}).run()
    assert_task_left_out(job, NamedProgramNote(job).name, job.job_dir)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_program_path_that_the_system_refuses_gets_no_advice(
    job: Job, tmp_path: Path
) -> None:
    locked_dir = tmp_path / "locked"
    locked_dir.mkdir()
    locked_dir.chmod(0)
    program_path = locked_dir / "omphjc-note-writer"
    refused = (
        f"note-python needs omphjc-note-writer, but {program_path} cannot be read "
        "(Permission denied)."
    )
    try:
        with pytest.raises(SoftwareNotFoundError, match=f"^{re.escape(refused)}$"):
            NamedProgramNote(job, program_paths={"writer": program_path}).run()
    finally:
        locked_dir.chmod(0o755)


def test_a_forced_run_whose_program_is_gone_leaves_the_task_as_it_was(
    production: MCProduction, mg5_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(mg5_path.parent))
    task = MadGraphGeneration(production.job("HToBB", 1), n_events=1)
    task.run()
    record_bytes = task.record_path.read_bytes()
    events_path = task.outputs["events"].path
    events_bytes = events_path.read_bytes()
    mg5_path.unlink()
    with pytest.raises(SoftwareNotFoundError):
        task.run(force=True)
    assert task.record_path.read_bytes() == record_bytes
    assert events_path.read_bytes() == events_bytes


def test_the_time_limit_of_the_task_stops_its_program(job: Job) -> None:
    class SlowTask(NoteTask):
        tool: ClassVar[str] = "slow"

        def execute(self, programs: ProgramSession) -> None:
            programs.run(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                failure_message="The slow program failed",
            )

    task = SlowTask(job, timeout_seconds=0.2)
    with pytest.raises(ProgramError, match="^The slow program failed: "):
        task.run()
    assert _latest_run_status(task) is RunStatus.FAILED


def test_a_run_without_a_record_refuses_a_file_it_would_replace(job: Job) -> None:
    task = NoteTask(job)
    task.task_dir.mkdir(parents=True)
    task.notes_path.write_text("kept")
    message = (
        f"{task.task_dir} already holds {NOTES_FILE_NAME}, which a run of "
        "note-python replaces, and the task has no record of a run. Run omphjc "
        "note python with --force to replace what is there."
    )
    for _ in range(2):
        with pytest.raises(FileExistsError, match=f"^{re.escape(message)}$"):
            task.run()
    assert task.notes_path.read_text() == "kept"
    assert task.record is None
    assert read_stamp(task.task_dir) is None


def test_a_forced_run_refuses_a_file_in_a_directory_without_a_stamp(job: Job) -> None:
    task = NoteTask(job)
    task.task_dir.mkdir(parents=True)
    task.notes_path.write_text("kept")
    with pytest.raises(StampError, match="has no omphjc stamp; nothing is changed"):
        task.run(force=True)
    assert task.notes_path.read_text() == "kept"
    assert _latest_run_status(task) is RunStatus.FAILED


def test_a_failed_step_is_recorded_and_its_files_are_sealed(job: Job) -> None:
    task = NoteTask(job, fail_after=_fail)
    with pytest.raises(RuntimeError, match="^the step after the program failed$"):
        task.run()
    record = task.record
    assert record is not None
    assert record.latest_run.status is RunStatus.FAILED
    assert record.latest_run.message == "the step after the program failed"
    stamp = read_stamp(task.task_dir)
    assert stamp is not None
    assert sorted(stamp.artifacts) == [NOTE_FILE_NAME, NOTES_FILE_NAME]


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (RuntimeError("the step after the program failed"), RunStatus.FAILED),
        (TerminationError("terminated by signal 15"), RunStatus.INTERRUPTED),
    ],
)
def test_a_run_that_does_not_finish_records_what_it_used_and_set_aside(
    job: Job, error: BaseException, status: RunStatus
) -> None:
    NoteTask(job).run()
    scratch_dir = NoteTask(job).task_dir / SCRATCH_DIR_NAME
    scratch_dir.mkdir()
    (scratch_dir / "mine.txt").write_text("kept")

    def stop() -> None:
        raise error

    task = NoteTask(job, fail_after=stop)
    with pytest.raises(type(error)):
        task.run(force=True)
    assert task.record is not None
    run = task.record.latest_run
    assert run.status is status
    assert run.usage["wall_seconds"] > 0
    assert "cpu_seconds" in run.usage
    assert run.set_aside is not None
    assert run.set_aside.startswith(f"note-python/{SET_ASIDE_DIR}/")
    kept_path = job.job_dir / run.set_aside / SCRATCH_DIR_NAME / "mine.txt"
    assert kept_path.read_text() == "kept"


def test_a_run_records_its_set_aside_folder_while_it_runs(job: Job) -> None:
    NoteTask(job).run()
    scratch_dir = NoteTask(job).task_dir / SCRATCH_DIR_NAME
    scratch_dir.mkdir()
    (scratch_dir / "mine.txt").write_text("kept")
    recorded: list[tuple[RunStatus, str | None]] = []

    def read_record() -> None:
        record = NoteTask(job).record
        assert record is not None
        recorded.append((record.latest_run.status, record.latest_run.set_aside))

    record = NoteTask(job, fail_after=read_record).run(force=True)
    assert record.latest_run.set_aside is not None
    assert recorded == [(RunStatus.RUNNING, record.latest_run.set_aside)]


def test_the_next_run_deletes_what_a_failed_run_sealed(job: Job) -> None:
    with pytest.raises(RuntimeError):
        NoteTask(job, fail_after=_fail).run()
    task = NoteTask(job)
    record = task.run()
    assert [run.status for run in record.runs] == [RunStatus.FAILED, RunStatus.DONE]
    assert record.latest_run.set_aside is None
    assert not (task.task_dir / SET_ASIDE_DIR).exists()


def test_a_file_that_changed_since_its_run_is_set_aside(job: Job) -> None:
    task = NoteTask(job)
    task.run()
    (task.task_dir / SCRATCH_DIR_NAME).mkdir()
    (task.task_dir / SCRATCH_DIR_NAME / "mine.txt").write_text("kept")
    record = task.run(force=True)
    set_aside = record.latest_run.set_aside
    assert set_aside is not None
    assert set_aside.startswith(f"note-python/{SET_ASIDE_DIR}/")
    kept_path = job.job_dir / set_aside / SCRATCH_DIR_NAME / "mine.txt"
    assert kept_path.read_text() == "kept"
    assert not (task.task_dir / SCRATCH_DIR_NAME).exists()
    assert task.notes_path.read_text() == "hello"


def test_an_unconfirmed_artifact_is_set_aside_although_it_was_sealed(job: Job) -> None:
    NoteTask(job).run()
    task = NoteTask(job, unconfirmed=(NOTES_FILE_NAME,))
    record = task.run(force=True)
    set_aside = record.latest_run.set_aside
    assert set_aside is not None
    assert (job.job_dir / set_aside / NOTES_FILE_NAME).read_text() == "hello"
    assert not (job.job_dir / set_aside / NOTE_FILE_NAME).exists()


@pytest.mark.parametrize(
    ("owner", "process", "refusal"),
    [
        ("note-other", "HToBB", "is owned by note-other, not note-python"),
        ("note-python", "HToCC", "is used by omphjc for process 'HToCC', not 'HToBB'"),
    ],
)
def test_a_directory_stamped_for_another_task_or_process_is_refused_untouched(
    job: Job, owner: str, process: str, refusal: str
) -> None:
    task = NoteTask(job)
    task.task_dir.mkdir(parents=True)
    write_stamp(task.task_dir, owner, {"process": process})
    task.notes_path.write_text("kept")
    message = f"{task.task_dir} {refusal}"
    with pytest.raises(StampError, match=f"^{re.escape(message)}$"):
        task.run(force=True)
    assert task.notes_path.read_text() == "kept"


def test_a_class_without_steps_cannot_run(job: Job) -> None:
    class StepLessTask(Task):
        stage: ClassVar[Stage] = Stage("note")
        tool: ClassVar[str] = "stepless"

    task = StepLessTask(job)
    message = "StepLessTask does not define execute, the work of its run"
    with pytest.raises(NotImplementedError, match=f"^{re.escape(message)}$"):
        task.run()
    assert _latest_run_status(task) is RunStatus.FAILED
