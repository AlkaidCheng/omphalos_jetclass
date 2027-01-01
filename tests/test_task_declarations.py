import errno
import json
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, ClassVar

import pytest

from omphjc.exceptions import (
    FileReadError,
    InvalidFileError,
    MissingFileError,
    UnreadableFileError,
)
from omphjc.file_access import PathKind, validate_path
from omphjc.formats.file_content import FileContent
from omphjc.formats.text_file import TextFile
from omphjc.jobs import (
    TASK_REGISTRY,
    InputSource,
    Job,
    JobRecords,
    PathInput,
    RunStatus,
    Task,
    TaskFile,
    TaskInput,
    UpstreamInput,
    run_option,
    unrecorded,
)
from omphjc.jobs.task_input import InputContext, SourceFingerprint
from omphjc.projects import MCProduction
from omphjc.schema import CaseInsensitiveKeys, MergedMapping, Schema, field
from omphjc.stages import Stage
from omphjc.tools.madgraph.ufo_model import UFOModel

NOTE_STAGE = Stage("note")


class FolderNote(Task):
    """A task for the tests whose folder depends on a parameter."""

    stage: ClassVar[Stage] = NOTE_STAGE
    tool: ClassVar[str] = "folder"

    folder: str = "notes"

    def produces(self) -> dict[str, TaskFile]:
        return {
            "note": self._output(TextFile, f"{self.folder}/note.txt"),
            "summary": self._output(TextFile, "summary.txt"),
        }


def test_a_task_works_its_outputs_out_from_its_parameters_when_it_is_made(
    production: MCProduction,
) -> None:
    note = FolderNote(production.job("HToBB", 1), folder="first")
    assert note.outputs == {
        "note": TaskFile(
            task="note-folder",
            path=note.task_dir / "first" / "note.txt",
            format=TextFile,
            output="note",
        ),
        "summary": TaskFile(
            task="note-folder",
            path=note.task_dir / "summary.txt",
            format=TextFile,
            output="summary",
        ),
    }


@pytest.mark.parametrize("folder", ["..", "/tmp", "notes/../.."])
def test_an_output_stays_in_the_directory_of_its_task(
    production: MCProduction, folder: str
) -> None:
    with pytest.raises(ValueError):
        FolderNote(production.job("HToBB", 1), folder=folder)


def _fingerprinted_note(path: Path) -> TaskFile:
    """Return the note at `path` as a task reads it by its path."""
    return TaskFile(task=None, path=path, format=TextFile).fingerprinted()


@TASK_REGISTRY.register
class NoteReader(Task):
    """A task for the tests that reads a note by its path, and maybe a second one."""

    stage: ClassVar[Stage] = NOTE_STAGE
    tool: ClassVar[str] = "reader"
    requires: ClassVar[Mapping[str, TaskInput]] = {
        "note": PathInput(format=TextFile),
        "extra": PathInput(format=TextFile, required=False),
    }

    default_note_path: ClassVar[Path | None] = None

    def resolve_default_input_path(self, name: str) -> Path | None:
        return self.default_note_path if name == "note" else None

    def execute(self, programs: Any) -> None:
        pass


def test_a_path_input_reads_the_file_that_input_paths_names_or_else_the_default(
    production: MCProduction, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    note_path = tmp_path / "note.txt"
    note_path.write_text("given")
    default_path = tmp_path / "default.txt"
    default_path.write_text("default")
    monkeypatch.setattr(NoteReader, "default_note_path", default_path)
    by_default = NoteReader(job)
    assert by_default.input_path("note") == default_path
    by_default.prepare()
    assert by_default.inputs == {"note": _fingerprinted_note(default_path)}
    given = NoteReader(job, input_paths={"note": str(note_path)})
    assert given.input_paths == {"note": note_path}
    given.prepare()
    assert given.inputs == {"note": _fingerprinted_note(note_path)}
    assert given.input_sources == {}
    assert given.input_path("extra") is None


@pytest.mark.parametrize(
    ("format_class", "entry", "problem"),
    [
        (TextFile, "file", None),
        (TextFile, "directory", "is a directory"),
        (TextFile, "missing", "does not exist"),
        (UFOModel, "directory", None),
        (UFOModel, "file", "is not a directory"),
    ],
)
def test_a_path_input_checks_a_path_against_what_its_format_reads(
    tmp_path: Path, format_class: type[FileContent], entry: str, problem: str | None
) -> None:
    path = tmp_path / entry
    if entry == "file":
        path.write_text("note")
    elif entry == "directory":
        path.mkdir()
    kind = PathInput(format=format_class).format.path_kind
    if problem is None:
        assert validate_path(path, kind) == path
        return
    with pytest.raises(FileReadError) as refusal:
        validate_path(path, kind)
    assert refusal.value.problem == problem


def test_a_path_input_given_a_directory_for_a_file_is_refused_when_prepared(
    production: MCProduction, tmp_path: Path
) -> None:
    reader = NoteReader(production.job("HToBB", 1), input_paths={"note": tmp_path})
    message = f"The note input of note-reader: {tmp_path} is a directory"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        reader.prepare()


@pytest.mark.parametrize(
    "annotation",
    [Path, Path | None, list[Path], Mapping[str, tuple[Path, ...]]],
    ids=["path", "optional", "list", "mapping"],
)
def test_a_task_of_a_class_with_a_setting_that_holds_a_path_is_refused(
    production: MCProduction, annotation: object
) -> None:
    card_reader = type(
        "CardReader",
        (NoteReader,),
        {"__annotations__": {"card": annotation}, "card": run_option(default=None)},
    )
    with pytest.raises(
        TypeError, match='^The run option "card" of CardReader holds a path'
    ):
        card_reader(production.job("HToBB", 1))


def test_an_unrecorded_field_needs_a_default() -> None:
    with pytest.raises(TypeError, match="^An unrecorded field needs a default"):
        unrecorded()


def test_a_class_may_hold_a_path_as_a_class_variable_or_restate_a_path_of_every_task(
    production: MCProduction,
) -> None:
    annotations = {
        "default_card_path": ClassVar[Path],
        "program_paths": Mapping[str, Path],
        "input_paths": Mapping[str, Path],
    }
    card_reader = type(
        "CardReader",
        (NoteReader,),
        {
            "__annotations__": annotations,
            "default_card_path": None,
            "program_paths": unrecorded(default_factory=dict),
            "input_paths": run_option(default_factory=dict),
        },
    )
    card_reader(production.job("HToBB", 1))


def test_a_path_input_is_recorded_from_its_file_when_the_task_is_prepared(
    production: MCProduction, tmp_path: Path
) -> None:
    note_path = tmp_path / "note.txt"
    note_path.write_text("given")
    reader = NoteReader(production.job("HToBB", 1), input_paths={"note": note_path})
    reader.prepare()
    assert reader.inputs == {"note": _fingerprinted_note(note_path)}
    assert reader.inputs["note"].format is TextFile


def test_a_path_input_that_cannot_be_read_leaves_the_task_without_inputs(
    production: MCProduction, tmp_path: Path
) -> None:
    note_path = tmp_path / "note.txt"
    note_path.write_bytes(b"\xff")
    reader = NoteReader(production.job("HToBB", 1), input_paths={"note": note_path})
    message = (
        f"The note input of note-reader: {note_path} is not UTF-8 text "
        "(byte 0xff at position 0: invalid start byte)"
    )
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"):
        reader.prepare()
    with pytest.raises(RuntimeError, match="are not set"):
        _ = reader.inputs


def test_a_path_input_is_recorded_where_the_task_read_it_and_found_again_from_the_settings(
    production: MCProduction, tmp_path: Path
) -> None:
    job = production.job("HToBB", 1)
    note_path = tmp_path / "note.txt"
    note_path.write_text("given")
    task = NoteReader(job, input_paths={"note": note_path})
    record = task.run()
    fingerprint = TextFile.read(note_path).fingerprint()
    assert record.inputs == {
        "note": TaskFile(task=None, path=note_path, fingerprint=fingerprint, n_bytes=5)
    }
    written = json.loads(task.record_path.read_text())
    assert written["inputs"]["note"] == {
        "task": None,
        "output": None,
        "base": "project",
        "path": "note.txt",
        "n_bytes": 5,
        "fingerprint": fingerprint,
    }
    assert record.run_options["input_paths"] == {"note": str(note_path)}
    assert job.get_task(record) == task
    assert task.run() == record
    note_path.write_text("changed")
    with pytest.raises(ValueError, match="fingerprint of note: expected text-v1:"):
        task.run()


def test_a_path_input_with_dot_dot_is_recorded_by_its_normal_path(
    production: MCProduction, tmp_path: Path
) -> None:
    note_path = tmp_path / "note.txt"
    note_path.write_text("given")
    (tmp_path / "notes").mkdir()
    task = NoteReader(
        production.job("HToBB", 1),
        input_paths={"note": tmp_path / "notes" / ".." / "note.txt"},
    )
    record = task.run()
    assert record.inputs["note"].path == note_path
    written = json.loads(task.record_path.read_text())["inputs"]["note"]
    assert (written["base"], written["path"]) == ("project", "note.txt")
    assert task.record == record


def test_a_path_input_without_a_file_is_refused_before_anything_is_recorded(
    production: MCProduction,
    tmp_path: Path,
    assert_task_left_out: Callable[[Job, str, Path], None],
) -> None:
    job = production.job("HToBB", 1)
    unbound = (
        "note-reader reads its note input from a file, and none is given. Name the "
        "file in input_paths."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(unbound)}$"):
        NoteReader(job).run()
    missing_path = tmp_path / "missing.txt"
    missing = f"The note input of note-reader: {missing_path} does not exist"
    with pytest.raises(MissingFileError, match=f"^{re.escape(missing)}$"):
        NoteReader(job, input_paths={"note": missing_path}).run()
    assert_task_left_out(job, NoteReader(job).name, job.job_dir)


def test_a_path_input_is_compared_only_while_something_is_at_its_path(
    production: MCProduction, tmp_path: Path
) -> None:
    note_path = tmp_path / "note.txt"
    note_path.write_text("given")
    job = production.job("HToBB", 1)
    reader = NoteReader(job, input_paths={"note": note_path})
    recorded = reader.run().inputs["note"]
    declaration = reader.requires["note"]
    under_a_file = NoteReader(job, input_paths={"note": note_path / "note.txt"})
    assert (
        declaration.current_fingerprint(
            "note", under_a_file, recorded, under_a_file.job.records()
        )
        is None
    )
    note_path.unlink()
    assert (
        declaration.current_fingerprint("note", reader, recorded, reader.job.records())
        is None
    )
    note_path.mkdir()
    message = f"{note_path} is a directory"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        declaration.current_fingerprint("note", reader, recorded, reader.job.records())


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_path_input_in_a_directory_that_cannot_be_searched_is_refused(
    production: MCProduction, tmp_path: Path
) -> None:
    note_path = tmp_path / "locked" / "note.txt"
    note_path.parent.mkdir()
    note_path.write_text("given")
    note_path.parent.chmod(0)
    try:
        with pytest.raises(UnreadableFileError) as refusal:
            NoteReader(
                production.job("HToBB", 1), input_paths={"note": note_path}
            ).run()
    finally:
        note_path.parent.chmod(0o755)
    assert str(refusal.value) == (
        f"The note input of note-reader: {note_path} cannot be read "
        "(Permission denied)"
    )


@dataclass(frozen=True)
class NoteFolder(FileContent):
    """A folder of notes for the tests, with the text of each file by its name."""

    format_name: ClassVar[str] = "note_folder"
    record_version: ClassVar[int] = 1
    path_kind: ClassVar[PathKind] = "directory"

    texts: dict[str, str]

    @classmethod
    def read(cls, path: Path) -> "NoteFolder":
        return cls({file.name: file.read_text() for file in sorted(path.iterdir())})

    def content_record(self) -> dict[str, str]:
        return self.texts


@TASK_REGISTRY.register
class FolderReader(Task):
    """A task for the tests that reads a folder of notes by its path."""

    stage: ClassVar[Stage] = NOTE_STAGE
    tool: ClassVar[str] = "folders"
    requires: ClassVar[Mapping[str, TaskInput]] = {
        "notes": PathInput(format=NoteFolder)
    }

    def execute(self, programs: Any) -> None:
        pass


def _note_outside_the_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Write a note in a directory of its own, outside the project of the tests."""
    note_path = tmp_path_factory.mktemp("elsewhere") / "note.txt"
    note_path.write_text("given")
    return note_path


def test_a_file_from_outside_the_project_is_copied_into_the_task_at_each_run(
    production: MCProduction, tmp_path_factory: pytest.TempPathFactory
) -> None:
    job = production.job("HToBB", 1)
    note_path = _note_outside_the_project(tmp_path_factory)
    task = NoteReader(job, input_paths={"note": note_path})
    record = task.run()
    copy_path = task.task_dir / "inputs" / "note" / "note.txt"
    assert task.inputs == {
        "note": replace(_fingerprinted_note(note_path), path=copy_path)
    }
    assert record.inputs["note"].path == copy_path
    written = json.loads(task.record_path.read_text())["inputs"]["note"]
    assert (written["base"], written["path"]) == ("task", "inputs/note/note.txt")
    assert copy_path.read_text() == "given"
    assert not copy_path.is_symlink()
    note_path.write_text("changed")
    task.run(force=True)
    assert copy_path.read_text() == "changed"


def test_a_file_from_outside_the_project_keeps_its_name_when_copied(
    production: MCProduction, tmp_path_factory: pytest.TempPathFactory
) -> None:
    note_path = tmp_path_factory.mktemp("elsewhere") / "my note (v2).txt"
    note_path.write_text("given")
    task = NoteReader(production.job("HToBB", 1), input_paths={"note": note_path})
    task.run()
    copy_path = task.task_dir / "inputs" / "note" / "my note (v2).txt"
    assert task.inputs["note"].path == copy_path
    assert copy_path.read_text() == "given"


def test_a_folder_from_outside_the_project_is_copied_with_its_files(
    production: MCProduction, tmp_path_factory: pytest.TempPathFactory
) -> None:
    notes_dir = tmp_path_factory.mktemp("elsewhere") / "notes"
    notes_dir.mkdir()
    (notes_dir / "first.txt").write_text("first")
    (notes_dir / "second.txt").write_text("second")
    task = FolderReader(production.job("HToBB", 1), input_paths={"notes": notes_dir})
    task.run()
    copy_dir = task.task_dir / "inputs" / "notes" / "notes"
    assert task.inputs["notes"].path == copy_dir
    assert NoteFolder.read(copy_dir) == NoteFolder.read(notes_dir)


def test_link_inputs_links_a_file_from_outside_the_project_and_is_not_compared(
    production: MCProduction, tmp_path_factory: pytest.TempPathFactory
) -> None:
    job = production.job("HToBB", 1)
    note_path = _note_outside_the_project(tmp_path_factory)
    task = NoteReader(job, input_paths={"note": note_path}, link_inputs=True)
    record = task.run()
    link_path = task.task_dir / "inputs" / "note" / "note.txt"
    assert link_path.readlink() == note_path
    assert task.inputs["note"].path == link_path
    assert record.run_options["link_inputs"] is True
    assert NoteReader(job, input_paths={"note": note_path}).run() == record
    assert link_path.is_symlink()


def test_a_file_in_the_project_is_read_where_it_is(
    production: MCProduction, tmp_path: Path
) -> None:
    job = production.job("HToBB", 1)
    note_path = tmp_path / "notes" / "note.txt"
    note_path.parent.mkdir()
    note_path.write_text("in the project")
    input_paths = {"note": note_path, "extra": production.configuration_path}
    task = NoteReader(job, input_paths=input_paths)
    task.run()
    assert {name: file.path for name, file in task.inputs.items()} == input_paths
    assert not (task.task_dir / "inputs").exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows refuses these file names")
@pytest.mark.parametrize("name", ["aux.tcl", "nul/note.txt", "a\\b.txt"])
def test_a_run_that_could_not_read_its_record_back_leaves_the_record_as_it_was(
    production: MCProduction, tmp_path: Path, name: str
) -> None:
    job = production.job("HToBB", 1)
    note_path = tmp_path / "note.txt"
    note_path.write_text("first")
    NoteReader(job, input_paths={"note": note_path}).run()
    refused_path = tmp_path / name
    refused_path.parent.mkdir(exist_ok=True)
    refused_path.write_text("second")
    task = NoteReader(job, input_paths={"note": refused_path})
    written = task.record_path.read_bytes()
    with pytest.raises(ValueError, match="^Invalid path component"):
        task.run(force=True)
    assert task.record_path.read_bytes() == written
    assert task.record.latest_run.status is RunStatus.DONE


def test_a_link_that_the_system_cannot_make_is_refused_with_the_way_out(
    production: MCProduction,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(
        link_path: Path, target_path: Path, target_is_directory: bool = False
    ) -> None:
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(Path, "symlink_to", refuse)
    note_path = _note_outside_the_project(tmp_path_factory)
    job = production.job("HToBB", 1)
    task = NoteReader(job, input_paths={"note": note_path}, link_inputs=True)
    refusal = (
        f"{task.task_dir / 'inputs' / 'note' / note_path.name} cannot be made a "
        f"symbolic link to {note_path}: Operation not permitted. Run the task "
        '"note-reader" without --link-inputs (link_inputs=False) to copy its input '
        '"note" instead.'
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        task.run()


def test_input_paths_and_input_tasks_name_only_inputs_of_their_kind(
    production: MCProduction, tmp_path: Path
) -> None:
    job = production.job("HToBB", 1)
    by_path = (
        "The note-reader task accepts ['extra', 'note'] in input_paths, "
        "but its input_paths names ['events']. Leave those out of input_paths."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(by_path)}$"):
        NoteReader(job, input_paths={"events": tmp_path / "events.lhe"})
    by_task = (
        "The note-reader task reads no input from an upstream task, but a task is "
        "named for ['note']. Leave those out of --upstream."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(by_task)}$"):
        NoteReader(job, input_tasks={"note": "x-fake"})


def test_each_path_of_input_paths_is_read_as_a_path(production: MCProduction) -> None:
    job = production.job("HToBB", 1)
    message = "`input_paths.note` must be a path, got 42"
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        NoteReader(job, input_paths={"note": 42})
    reader = NoteReader(job, input_paths={"note": "notes/a.txt"})
    assert reader.input_paths == {"note": Path("notes/a.txt")}


def test_a_class_that_gives_its_own_input_path_reads_that_file_and_compares_it(
    production: MCProduction, tmp_path: Path
) -> None:
    selected = tmp_path / "selected.txt"
    selected.write_text("selected")
    default = tmp_path / "default.txt"
    default.write_text("default")

    class Reader(NoteReader):
        default_note_path = default

        def input_path(self, name: str) -> Path | None:
            return selected if name == "note" else super().input_path(name)

    task = Reader(production.job("HToBB", 1))
    record = task.run()
    assert record.inputs["note"].path == selected
    assert task.require_done() == record
    selected.write_text("changed")
    with pytest.raises(ValueError, match="is out of date"):
        task.require_done()


def test_a_kept_path_input_is_compared_without_measuring_its_size(
    production: MCProduction, tmp_path: Path
) -> None:
    measured = []

    class CountingText(TextFile):
        @classmethod
        def n_bytes(cls, path: Path) -> int:
            measured.append(path)
            return super().n_bytes(path)

    note_path = tmp_path / "note.txt"
    note_path.write_text("note")

    class Reader(NoteReader):
        requires: ClassVar[Mapping[str, TaskInput]] = {
            "note": PathInput(format=CountingText)
        }
        default_note_path = note_path

    task = Reader(production.job("HToBB", 1))
    record = task.run()
    assert note_path in measured
    measured.clear()
    assert task.require_done() == record
    assert measured == []


class FixedInput(TaskInput):
    """An input whose file its declaration names, a kind of input of the tests."""

    path: Path

    def find_file(
        self,
        name: str,
        context: InputContext,
        recorded: TaskFile | None,
        records: JobRecords,
    ) -> TaskFile:
        return TaskFile(task=None, path=self.path, format=TextFile).fingerprinted()

    def current_fingerprint(
        self,
        name: str,
        context: InputContext,
        recorded: TaskFile,
        records: JobRecords,
    ) -> SourceFingerprint:
        return SourceFingerprint(
            f"{self.path} now has fingerprint", TextFile.read(self.path).fingerprint()
        )


def test_a_task_may_read_a_kind_of_input_of_its_own(
    production: MCProduction, tmp_path: Path
) -> None:
    note_path = tmp_path / "note.txt"
    note_path.write_text("first")

    class FixedReader(Task):
        stage: ClassVar[Stage] = NOTE_STAGE
        tool: ClassVar[str] = "fixed"
        requires: ClassVar[Mapping[str, TaskInput]] = {
            "note": FixedInput(path=note_path)
        }

        def produces(self) -> dict[str, TaskFile]:
            return {"copy": self._output(TextFile, "copy.txt")}

        def execute(self, programs: Any) -> None:
            note = self.inputs["note"].load()
            assert isinstance(note, TextFile)
            self.outputs["copy"].path.write_text(note.text)

    reader = FixedReader(production.job("HToBB", 1))
    reader.prepare()
    assert reader.input_sources == {}
    record = reader.run()
    assert record.inputs["note"].path == note_path
    assert reader.outputs["copy"].path.read_text() == "first"
    assert reader.require_done() == record
    note_path.write_text("second")
    with pytest.raises(ValueError, match="is out of date"):
        reader.require_done()


@TASK_REGISTRY.register
class NotePair(Task):
    """A task for the tests that writes two notes, a nominal one and an alternative."""

    stage: ClassVar[Stage] = Stage("note-pair")
    tool: ClassVar[str] = "text"

    nominal: str = "first"
    alternative: str = "other"

    def produces(self) -> dict[str, TaskFile]:
        return {
            "nominal": self._output(TextFile, "nominal.txt"),
            "alternative": self._output(TextFile, "alternative.txt"),
        }

    def execute(self, programs: Any) -> None:
        self.outputs["nominal"].path.write_text(self.nominal)
        self.outputs["alternative"].path.write_text(self.alternative)


@TASK_REGISTRY.register
class PayloadReader(Task):
    """A task for the tests that reads the nominal note of a NotePair."""

    stage: ClassVar[Stage] = Stage("payload")
    tool: ClassVar[str] = "reader"
    requires: ClassVar[Mapping[str, TaskInput]] = {
        "payload": UpstreamInput(task=NotePair, name="nominal")
    }

    def execute(self, programs: Any) -> None:
        self.inputs["payload"].load()
        (self.task_dir / "read").touch()


def test_a_done_task_is_compared_with_the_output_that_it_read(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    NotePair(job).run()
    record = PayloadReader(job).run()
    assert record.inputs["payload"].output == "nominal"
    alternative = UpstreamInput(task=NotePair, name="alternative")
    monkeypatch.setattr(PayloadReader, "requires", {"payload": alternative})
    assert PayloadReader(job).require_done() == record
    NotePair(job, nominal="second", alternative="first").run(force=True)
    with pytest.raises(ValueError, match="but note-pair-text now holds nominal"):
        PayloadReader(job).require_done()


def test_a_run_whose_input_names_its_task_alone_is_refused_before_it_executes(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    NotePair(job).run()
    reader = PayloadReader(job)
    reader.run()
    written = reader.record_path.read_bytes()
    (reader.task_dir / "read").unlink()

    class TaskOnlyInput(UpstreamInput):
        def find_file(self, *args: Any, **kwargs: Any) -> TaskFile:
            return replace(super().find_file(*args, **kwargs), output=None)

    task_only = TaskOnlyInput(task=NotePair, name="nominal")
    monkeypatch.setattr(PayloadReader, "requires", {"payload": task_only})
    refusal = (
        "must name both the task that made the file and its output, or neither, "
        "got 'note-pair-text' and None"
    )
    with pytest.raises(ValueError, match=re.escape(refusal)):
        PayloadReader(job).run(force=True)
    assert not (reader.task_dir / "read").exists()
    assert reader.record_path.read_bytes() == written


def test_a_recorded_parameter_cannot_hide_a_path_in_a_schema(
    production: MCProduction,
) -> None:
    class Config(Schema):
        source: Path

    class Reader(NoteReader):
        config: Config

    with pytest.raises(TypeError, match='parameter "config" of Reader holds a path'):
        Reader(production.job("HToBB", 1), config=Config(source=Path("card")))


def test_a_field_comparator_decides_whether_to_keep_a_result(
    production: MCProduction,
) -> None:
    compared = []

    def same_channels(requested: list[str], recorded: list[str]) -> bool:
        compared.append((requested, recorded))
        return sorted(requested) == sorted(recorded)

    class Report(Task):
        stage: ClassVar[Stage] = NOTE_STAGE
        tool: ClassVar[str] = "report"
        channels: tuple[str, ...] = field(comparator=same_channels)
        title: str

        def execute(self, programs: Any) -> None:
            pass

    task = Report(production.job("HToBB", 1), channels=("b", "a"), title="A")
    first = task.run()
    reordered = replace(task, channels=("a", "b"))
    assert reordered != task
    assert reordered.run() == first
    assert compared == [(["a", "b"], ["b", "a"])]
    assert first.parameters["channels"] == ["b", "a"]

    with pytest.raises(ValueError, match="title: expected A, got B") as error:
        replace(reordered, title="B").run()
    assert "channels" not in str(error.value)
    with pytest.raises(ValueError, match="channels: expected"):
        replace(task, channels=("a",)).run()
    compared.clear()
    forced = reordered.run(force=True)
    assert forced.parameters["channels"] == ["a", "b"]
    assert not compared


def test_a_retry_keeps_history_and_records_the_values_it_used(
    production: MCProduction,
) -> None:
    class Report(Task):
        stage: ClassVar[Stage] = NOTE_STAGE
        tool: ClassVar[str] = "report"
        label: str = field(comparator=lambda a, b: a.casefold() == b.casefold())
        fail: bool = run_option(default=False)

        def execute(self, programs: Any) -> None:
            if self.fail:
                raise RuntimeError("failed")

    task = Report(production.job("HToBB", 1), label="Signal", fail=True)
    with pytest.raises(RuntimeError, match="failed"):
        task.run()
    retry = replace(task, label="signal", fail=False).run()
    assert [run.status for run in retry.runs] == ["failed", "done"]
    assert Report.from_record(task.job, retry).label == "signal"

    with pytest.raises(RuntimeError, match="failed"):
        task.run(force=True)
    other = replace(task, label="control", fail=False).run()
    assert len(other.runs) == 1
    assert other.parameters["label"] == "control"


def test_a_task_compares_mapping_keys_by_the_same_rules_as_a_merge(
    production: MCProduction,
) -> None:
    class Report(Task):
        stage: ClassVar[Stage] = NOTE_STAGE
        tool: ClassVar[str] = "report"
        cuts: dict[str, dict[str, int]] = field(
            default_factory=lambda: {"pt": {"25": 20}},
            merge=True,
            integer_string_keys=True,
        )

        def execute(self, programs: Any) -> None:
            pass

    job = production.job("HToBB", 1)
    first = Report(job, cuts={"Extra": {"6": 3}}).run()
    same = Report(job, cuts={"pt": {"025": 20}, "Extra": {"6": 3}})
    assert same.run() == first
    assert same.record.parameters["cuts"] == {"pt": {"25": 20}, "Extra": {"6": 3}}
    with pytest.raises(ValueError, match=r"cuts\.pt\.025: expected 20, got 10"):
        Report(job, cuts={"pt": {"025": 10}, "Extra": {"6": 3}}).run()


class Count(Task):
    """Makes the number that `CountReport` and `Selection` read."""

    stage: ClassVar[Stage] = NOTE_STAGE
    tool: ClassVar[str] = "count"
    number: int = 3

    def produces(self) -> dict[str, TaskFile]:
        return {"number": self._output(TextFile, "number.txt")}

    def execute(self, programs: Any) -> None:
        self.outputs["number"].path.write_text(str(self.number))

    def metadata(self) -> dict[str, Any]:
        return {"doubled": 2 * self.number}


class CountReport(Task):
    """Reads a number from a `Count` task and a title from a file."""

    stage: ClassVar[Stage] = NOTE_STAGE
    tool: ClassVar[str] = "count-report"
    requires: ClassVar[Mapping[str, TaskInput]] = {
        "number": UpstreamInput(task=Count, name="number"),
        "title": PathInput(format=TextFile),
    }

    def produces(self) -> dict[str, TaskFile]:
        return {"report": self._output(TextFile, "report.txt")}

    def execute(self, programs: Any) -> None:
        source = self.input_sources["number"]
        assert isinstance(source.task, Count)
        text = f"{source.task.number} {source.record.metadata['doubled']}"
        self.outputs["report"].path.write_text(text)


@pytest.fixture
def report(
    production: MCProduction, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> CountReport:
    """A report that is not prepared, in a job whose `Count` task has run."""
    monkeypatch.setattr(TASK_REGISTRY, "_classes", dict(TASK_REGISTRY._classes))
    for task_class in (Count, CountReport):
        TASK_REGISTRY.register(task_class)
    title_path = tmp_path / "title.txt"
    title_path.write_text("counts")
    job = production.job("HToBB", 1)
    Count(job).run()
    return CountReport(job, input_paths={"title": title_path})


def test_a_task_gives_the_upstream_task_of_an_input_with_its_record(
    report: CountReport,
) -> None:
    not_set = (
        'The input sources of the task "note-count-report" are not set. Call '
        "prepare() before reading them."
    )
    with pytest.raises(RuntimeError, match=f"^{re.escape(not_set)}$"):
        _ = report.input_sources
    report.prepare()
    count = report.job.get_task("note-count")
    assert report.input_sources == {
        "number": InputSource(task=count, record=count.record)
    }
    assert report.inputs.keys() == {"number", "title"}
    report.input_sources.clear()
    assert report.input_sources.keys() == {"number"}
    report.run()
    assert report.outputs["report"].path.read_text() == "3 6"


def test_an_input_source_stays_as_it_was_until_the_next_preparation(
    report: CountReport,
) -> None:
    report.prepare()
    earlier = report.input_sources
    Count(report.job, number=4).run(force=True)
    assert report.input_sources == earlier
    assert earlier["number"].record.metadata == {"doubled": 6}
    report.prepare()
    source = report.input_sources["number"]
    assert isinstance(source.task, Count)
    assert source.task.number == 4
    assert source.record.metadata == {"doubled": 8}


def test_a_refused_preparation_leaves_neither_inputs_nor_sources(
    report: CountReport,
) -> None:
    class StrictReport(CountReport):
        def derive_parameters(self) -> Mapping[str, Mapping[Any, Any]]:
            if self.input_sources["number"].record.metadata["doubled"] > 6:
                raise ValueError("The number is too large.")
            return {}

    strict = StrictReport(report.job, input_paths=report.input_paths)
    strict.prepare()
    Count(report.job, number=4).run(force=True)
    with pytest.raises(ValueError, match="too large"):
        strict.prepare()
    for name in ("inputs", "input_sources"):
        with pytest.raises(RuntimeError, match="are not set"):
            getattr(strict, name)


class Selection(Task):
    """Takes its cut in eta from the number that it reads."""

    stage: ClassVar[Stage] = NOTE_STAGE
    tool: ClassVar[str] = "selection"
    requires: ClassVar[Mapping[str, TaskInput]] = {
        "number": UpstreamInput(task=Count, name="number")
    }
    cuts: Mapping[str, float] = field(
        default_factory=lambda: {"pt": 20},
        merge=True,
        validators=[CaseInsensitiveKeys()],
    )
    label: str = "signal"

    def derive_parameters(self) -> Mapping[str, Mapping[Any, Any]]:
        count = self.input_sources["number"].task
        assert isinstance(count, Count)
        return {"cuts": {"eta": count.number, "pt": 99}}

    def validate(self) -> None:
        super().validate()
        if self.cuts.get("eta", 0) > 5:
            raise ValueError("`cuts.eta` is above 5.")

    def produces(self) -> dict[str, TaskFile]:
        return {"numbers": self._output(TextFile, "numbers.txt")}

    def execute(self, programs: Any) -> None:
        self.outputs["numbers"].path.write_text("3 4 5")


@pytest.fixture
def selection(production: MCProduction, monkeypatch: pytest.MonkeyPatch) -> Selection:
    monkeypatch.setattr(TASK_REGISTRY, "_classes", dict(TASK_REGISTRY._classes))
    for task_class in (Count, Selection):
        TASK_REGISTRY.register(task_class)
    job = production.job("HToBB", 1)
    Count(job).run()
    return Selection(job)


def test_a_task_completes_its_parameters_from_its_inputs(selection: Selection) -> None:
    assert selection.cuts == {"pt": 20.0}
    with pytest.raises(
        RuntimeError, match=r"parameters can be read only after prepare"
    ):
        _ = selection.parameters
    record = selection.run()
    assert isinstance(selection.cuts, MergedMapping)
    assert selection.cuts == {"eta": 3.0, "pt": 20.0}
    assert selection.cuts.derived == {"eta": 3.0}
    written = json.loads(selection.record_path.read_text())["parameters"]
    assert written == {
        "given": {"cuts": {"pt": 20.0}, "label": "signal"},
        "derived": {"cuts": {"eta": 3.0}},
    }
    assert record.parameters == selection.parameters

    reopened = selection.job.get_task(selection.name)
    assert isinstance(reopened, Selection)
    assert isinstance(reopened.cuts, MergedMapping)
    assert reopened.cuts == selection.cuts
    assert reopened.cuts.derived == {"eta": 3.0}
    assert reopened.run() == record

    given = replace(selection, cuts={"eta": 3})
    assert given.run() == record
    assert given.run(force=True).derived_parameters == {}

    Count(selection.job, number=4).run(force=True)
    with pytest.raises(ValueError, match=r"cuts\.eta: expected 3\.0, got 4\.0"):
        selection.run()


@pytest.mark.parametrize("name", ["label", "colour", "timeout_seconds"])
def test_only_a_merged_parameter_can_be_completed(
    selection: Selection, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert Selection.can_derive("cuts")
    assert not Selection.can_derive(name)
    selection.prepare()
    monkeypatch.setattr(Selection, "derive_parameters", lambda self: {name: {"a": 1}})
    refusal = f"Selection.derive_parameters returns '{name}', which is not a parameter"
    with pytest.raises(TypeError, match=refusal):
        selection.prepare()
    assert selection.cuts == {"pt": 20.0}


def test_a_run_option_takes_no_derived_entries() -> None:
    class Limited(Selection):
        tool: ClassVar[str] = "limited"
        limits: Mapping[str, float] = run_option(default_factory=dict, merge=True)

    assert Limited.can_derive("cuts")
    assert not Limited.can_derive("limits")


def test_a_refused_derived_value_leaves_the_task_as_it_was_given(
    selection: Selection,
) -> None:
    selection.prepare()
    assert selection.cuts == {"eta": 3.0, "pt": 20.0}
    Count(selection.job, number=6).run(force=True)
    with pytest.raises(ValueError, match="`cuts.eta` is above 5"):
        selection.prepare()
    assert selection.cuts == {"pt": 20.0}
    for name in ("inputs", "input_sources", "parameters"):
        with pytest.raises(RuntimeError, match="prepare"):
            getattr(selection, name)


def test_a_class_derives_from_its_files_and_the_records_of_their_tasks(
    selection: Selection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def derive(self: Selection) -> Mapping[str, Mapping[Any, Any]]:
        text = self.inputs["number"].load()
        assert isinstance(text, TextFile)
        doubled = self.input_sources["number"].record.metadata["doubled"]
        with pytest.raises(RuntimeError, match=r"only after prepare\(\)"):
            _ = self.parameters
        return {"cuts": {"read": float(text.text), "doubled": doubled}}

    monkeypatch.setattr(Selection, "derive_parameters", derive)
    selection.prepare()
    assert selection.cuts == {"read": 3.0, "doubled": 6.0, "pt": 20.0}


def test_a_task_reads_what_its_upstream_task_derived(selection: Selection) -> None:
    class Table(Task):
        stage: ClassVar[Stage] = Stage("tabulate")
        tool: ClassVar[str] = "table"
        requires: ClassVar[Mapping[str, TaskInput]] = {
            "numbers": UpstreamInput(task=Selection, name="numbers")
        }

        def execute(self, programs: Any) -> None:
            pass

    selection.run()
    table = Table(selection.job)
    table.prepare()
    source = table.input_sources["numbers"]
    assert isinstance(source.task, Selection)
    assert source.task.cuts == {"eta": 3.0, "pt": 20.0}
    assert source.record.parameters["cuts"] == {"eta": 3.0, "pt": 20.0}


@pytest.mark.parametrize(
    ("derived", "refusal"),
    [
        ({"label": {"a": 1}}, "`parameters.derived.label` completes no mapping"),
        ({"colour": {"a": 1}}, "`parameters.derived.colour` completes no mapping"),
        ({"cuts": {"pt": 5}}, "repeats entries of `parameters.given`: 'pt'"),
        ({"cuts": {"PT": 5}}, "`parameters.derived.cuts` must use one spelling"),
        ({"cuts": {"eta": "wide"}}, "`parameters.derived.cuts.eta`"),
        ({"cuts": 5}, "`parameters.derived.cuts` must be a mapping"),
    ],
)
def test_a_record_with_invalid_derived_parameters_is_refused(
    selection: Selection, derived: dict[str, Any], refusal: str
) -> None:
    record = selection.run()
    with pytest.raises(ValueError, match=re.escape(refusal)):
        selection.job.get_task(replace(record, derived_parameters=derived))


def test_only_a_parameter_of_the_class_can_be_restored_with_derived_entries(
    selection: Selection,
) -> None:
    record = selection.run()
    given = {**record.given_parameters, "bins": {"pt": 5}}
    changed = replace(
        record, given_parameters=given, derived_parameters={"bins": {"eta": 4}}
    )
    refusal = "`parameters.derived.bins` is not a parameter that Selection can derive"
    with pytest.raises(ValueError, match=refusal):
        selection.job.get_task(changed)


@pytest.mark.parametrize(
    ("derived", "refusal"),
    [(None, "a mapping, got None"), ({"cuts": 5}, "a mapping for 'cuts', got 5")],
)
def test_a_class_must_derive_mappings(
    selection: Selection, monkeypatch: pytest.MonkeyPatch, derived: Any, refusal: str
) -> None:
    monkeypatch.setattr(Selection, "derive_parameters", lambda self: derived)
    with pytest.raises(TypeError, match=f"must return {refusal}"):
        selection.prepare()


def test_a_refused_derived_value_is_named_as_derived(
    selection: Selection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        Selection,
        "derive_parameters",
        lambda self: {"cuts": {"eta": "wide"}},
    )
    with pytest.raises(ValueError, match="^`parameters.derived.cuts.eta` must be"):
        selection.prepare()


@pytest.mark.parametrize("part", ["given", "derived"])
def test_a_record_needs_both_parts_of_its_parameters(
    selection: Selection, part: str
) -> None:
    selection.run()
    content = json.loads(selection.record_path.read_text())
    del content["parameters"][part]
    selection.record_path.write_text(json.dumps(content))
    with pytest.raises(InvalidFileError, match=f"parameters.*{part}"):
        selection.job.get_task(selection.name)


def test_a_rule_of_the_whole_mapping_sees_the_given_and_the_derived_entries(
    selection: Selection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def require_pt(cuts: Mapping[str, float]) -> None:
        if "pt" not in cuts:
            raise ValueError("needs a cut in pt")

    class Ranged(Selection):
        tool: ClassVar[str] = "ranged"
        cuts: Mapping[str, float] = field(
            default_factory=lambda: {"pt": 20}, merge=True, validators=[require_pt]
        )

        def derive_parameters(self) -> Mapping[str, Mapping[Any, Any]]:
            return {"cuts": {"eta": 3}}

    TASK_REGISTRY.register(Ranged)
    task = Ranged(selection.job)
    task.run()
    reopened = task.job.get_task(task.name)
    assert isinstance(reopened, Ranged)
    assert isinstance(reopened.cuts, MergedMapping)
    assert reopened.cuts == {"eta": 3.0, "pt": 20.0}
    assert reopened.cuts.derived == {"eta": 3.0}
