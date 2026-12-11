import doctest
import errno
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, ClassVar

import pytest

from omphjc.exceptions import InvalidFileError, MissingFileError, UnreadableFileError
from omphjc.file_access import PathKind
from omphjc.formats.file_content import FileContent
from omphjc.formats.text_file import TextFile
from omphjc.jobs import (
    TASK_REGISTRY,
    PathInput,
    RunStatus,
    Task,
    TaskFile,
    TaskInput,
)
from omphjc.jobs.task_input import InputContext, SourceFingerprint
from omphjc.projects import MCProduction
from omphjc.stages import Stage
from omphjc.tasks import MadGraphGeneration
from omphjc.tools.madgraph.ufo_model import UFOModel

NOTE_STAGE = Stage("note")


@dataclass(frozen=True, kw_only=True)
class FolderNote(Task):
    """A task for the tests whose note is under a folder that a setting names."""

    stage: ClassVar[Stage] = NOTE_STAGE
    tool: ClassVar[str] = "folder"

    folder: str = "notes"

    def produces(self) -> dict[str, TaskFile]:
        return {
            "note": self._output(TextFile, f"{self.folder}/note.txt"),
            "summary": self._output(TextFile, "summary.txt"),
        }

    def parameters(self) -> dict[str, Any]:
        return {}


def test_a_task_works_its_outputs_out_from_its_settings_when_it_is_made(
    production: MCProduction,
) -> None:
    note = FolderNote(production.job("HToBB", 1), folder="first")
    assert note.outputs == {
        "note": TaskFile(
            task="note-folder",
            path=note.task_dir / "first" / "note.txt",
            format=TextFile,
        ),
        "summary": TaskFile(
            task="note-folder", path=note.task_dir / "summary.txt", format=TextFile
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
@dataclass(frozen=True, kw_only=True)
class NoteReader(Task):
    """A task for the tests that reads a note by its path, and maybe a second one."""

    stage: ClassVar[Stage] = NOTE_STAGE
    tool: ClassVar[str] = "reader"
    requires: ClassVar[Mapping[str, TaskInput]] = {
        "note": PathInput(format=TextFile),
        "extra": PathInput(format=TextFile, required=False),
    }

    default_note_path: Path | None = None

    def default_input_paths(self) -> dict[str, Path]:
        if self.default_note_path is None:
            return {}
        return {"note": self.default_note_path}

    def parameters(self) -> dict[str, Any]:
        return {}

    def execute(self, programs: Any) -> None:
        pass


def test_a_path_input_reads_the_file_that_input_paths_names_or_else_the_default(
    production: MCProduction, tmp_path: Path
) -> None:
    job = production.job("HToBB", 1)
    note_path = tmp_path / "note.txt"
    note_path.write_text("given")
    default_path = tmp_path / "default.txt"
    default_path.write_text("default")
    by_default = NoteReader(job, default_note_path=default_path)
    assert by_default.input_path("note") == default_path
    by_default.prepare()
    assert by_default.inputs == {"note": _fingerprinted_note(default_path)}
    given = NoteReader(
        job, default_note_path=default_path, input_paths={"note": str(note_path)}
    )
    assert given.input_paths == {"note": note_path}
    given.prepare()
    assert given.inputs == {"note": _fingerprinted_note(note_path)}
    assert given.input_path("extra") is None


def test_a_task_lists_the_paths_among_its_settings(
    production: MCProduction, tmp_path: Path
) -> None:
    job = production.job("HToBB", 1)
    note_path = tmp_path / "note.txt"
    default_path = tmp_path / "default.txt"
    reader = NoteReader(
        job,
        input_paths={"note": str(note_path)},
        default_note_path=default_path,
        program_path=tmp_path / "bin" / "reader",
    )
    assert reader.path_settings() == [
        ("input_paths.note", note_path),
        ("program_path", tmp_path / "bin" / "reader"),
        ("default_note_path", default_path),
    ]
    assert NoteReader(job).path_settings() == []


def test_the_example_of_the_paths_among_the_settings_holds(
    production: MCProduction,
) -> None:
    names = {
        "job": production.job("HToBB", 1),
        "MadGraphGeneration": MadGraphGeneration,
    }
    runner = doctest.DocTestRunner()
    for example in doctest.DocTestFinder().find(
        Task.path_settings, globs={"Path": Path, **names}
    ):
        runner.run(example)
    results = runner.summarize(verbose=False)
    assert results.attempted > 0
    assert results.failed == 0


@TASK_REGISTRY.register
@dataclass(frozen=True, kw_only=True)
class CardSetReader(NoteReader):
    """A reader that also holds paths in lists, tuples and mappings."""

    tool: ClassVar[str] = "cards"

    card_list: list[Path] = field(default_factory=list)
    card_sets: dict[str, dict[str, tuple[Path, ...]]] = field(default_factory=dict)
    notes: dict[str, Any] = field(default_factory=dict)


def test_a_setting_is_labelled_as_a_key_path(
    production: MCProduction, tmp_path: Path
) -> None:
    @dataclass(frozen=True, kw_only=True)
    class AccentedReader(NoteReader):
        café: Path | None = None

    card_path = tmp_path / "card.dat"
    task = AccentedReader(production.job("HToBB", 1), café=card_path)
    assert task.path_settings() == [('"café"', card_path)]


def test_a_task_read_from_its_record_lists_the_paths_that_its_types_name(
    production: MCProduction, tmp_path: Path
) -> None:
    note_path = tmp_path / "note.txt"
    note_path.write_text("note")
    first_path, second_path = tmp_path / "first.dat", tmp_path / "second.dat"
    task = CardSetReader(
        production.job("HToBB", 1),
        input_paths={"note": str(note_path)},
        card_list=[first_path, second_path],
        card_sets={"a": {"b.c": (first_path,)}, "a.b": {"c": (second_path,)}},
        notes={"card": first_path},
    )
    task.run()
    recorded_paths = [
        ("input_paths.note", note_path),
        ("card_list[0]", first_path),
        ("card_list[1]", second_path),
        ('card_sets.a."b.c"[0]', first_path),
        ('card_sets."a.b".c[0]', second_path),
    ]
    assert task.path_settings() == [*recorded_paths, ("notes.card", first_path)]
    assert task.job.get_task(task.name).path_settings() == recorded_paths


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
    assert PathInput(format=format_class).path_problem(path) == problem


def test_a_path_input_given_a_directory_for_a_file_is_refused_when_prepared(
    production: MCProduction, tmp_path: Path
) -> None:
    reader = NoteReader(production.job("HToBB", 1), input_paths={"note": tmp_path})
    message = f"{tmp_path} is a directory, given for the note input of note-reader"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        reader.prepare()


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
        f"{note_path} is not UTF-8 text (byte 0xff at position 0: invalid start byte)"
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
        "base": "project",
        "path": "note.txt",
        "n_bytes": 5,
        "fingerprint": fingerprint,
    }
    assert record.settings["input_paths"] == {"note": str(note_path)}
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
    production: MCProduction, tmp_path: Path
) -> None:
    job = production.job("HToBB", 1)
    unbound = (
        "note-reader reads its note input from a file, and none is given. Name the "
        "file in input_paths."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(unbound)}$"):
        NoteReader(job).run()
    missing_path = tmp_path / "missing.txt"
    missing = f"{missing_path} does not exist, given for the note input of note-reader"
    with pytest.raises(MissingFileError, match=f"^{re.escape(missing)}$"):
        NoteReader(job, input_paths={"note": missing_path}).run()
    file_path = tmp_path / "note.txt"
    file_path.write_text("x")
    under_a_file = (
        f"{file_path / 'note.txt'} does not exist ({file_path} is not a directory), "
        "given for the note input of note-reader"
    )
    with pytest.raises(MissingFileError, match=f"^{re.escape(under_a_file)}$"):
        NoteReader(job, input_paths={"note": file_path / "note.txt"}).run()
    assert not job.job_dir.exists()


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
    assert declaration.current_fingerprint("note", under_a_file, recorded) is None
    note_path.unlink()
    assert declaration.current_fingerprint("note", reader, recorded) is None
    note_path.mkdir()
    message = f"{note_path} is a directory"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        declaration.current_fingerprint("note", reader, recorded)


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
        f"{note_path} cannot be read (Permission denied), given for the note input "
        "of note-reader"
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
@dataclass(frozen=True, kw_only=True)
class FolderReader(Task):
    """A task for the tests that reads a folder of notes by its path."""

    stage: ClassVar[Stage] = NOTE_STAGE
    tool: ClassVar[str] = "folders"
    requires: ClassVar[Mapping[str, TaskInput]] = {
        "notes": PathInput(format=NoteFolder)
    }

    def parameters(self) -> dict[str, Any]:
        return {}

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
    assert record.settings["link_inputs"] is True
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


def test_input_paths_and_upstream_name_only_inputs_of_their_kind(
    production: MCProduction, tmp_path: Path
) -> None:
    job = production.job("HToBB", 1)
    by_path = (
        "The note-reader task reads the inputs ['extra', 'note'] by their paths, but "
        "its input_paths names ['events']. Leave those out of input_paths."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(by_path)}$"):
        NoteReader(job, input_paths={"events": tmp_path / "events.lhe"})
    by_task = (
        "The note-reader task reads no input, but its upstream names a task for "
        "['note']. Leave those out of upstream."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(by_task)}$"):
        NoteReader(job, upstream={"note": "x-fake"})


def test_a_name_that_upstream_cannot_name_is_refused_before_any_path_is_converted(
    production: MCProduction,
) -> None:
    by_task = (
        "The note-reader task reads no input, but its upstream names a task for "
        "['note']. Leave those out of upstream."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(by_task)}$"):
        NoteReader(
            production.job("HToBB", 1),
            upstream={"note": "x-fake"},
            input_paths={"note": 42},
        )


def test_a_class_that_gives_its_own_input_path_reads_that_file_and_compares_it(
    production: MCProduction, tmp_path: Path
) -> None:
    selected = tmp_path / "selected.txt"
    selected.write_text("selected")
    default = tmp_path / "default.txt"
    default.write_text("default")

    class Reader(NoteReader):
        def input_path(self, name: str) -> Path | None:
            return selected if name == "note" else super().input_path(name)

    task = Reader(production.job("HToBB", 1), default_note_path=default)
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

    class Reader(NoteReader):
        requires: ClassVar[Mapping[str, TaskInput]] = {
            "note": PathInput(format=CountingText)
        }

    note_path = tmp_path / "note.txt"
    note_path.write_text("note")
    task = Reader(production.job("HToBB", 1), default_note_path=note_path)
    record = task.run()
    assert note_path in measured
    measured.clear()
    assert task.require_done() == record
    assert measured == []


class FixedInput(TaskInput):
    """An input whose file its declaration names, a kind of input of the tests."""

    path: Path

    def find_file(
        self, name: str, context: InputContext, recorded: TaskFile | None
    ) -> TaskFile:
        return TaskFile(task=None, path=self.path, format=TextFile).fingerprinted()

    def current_fingerprint(
        self, name: str, context: InputContext, recorded: TaskFile
    ) -> SourceFingerprint:
        return SourceFingerprint(
            f"{self.path} now has fingerprint", TextFile.read(self.path).fingerprint()
        )


def test_a_task_may_read_a_kind_of_input_of_its_own(
    production: MCProduction, tmp_path: Path
) -> None:
    note_path = tmp_path / "note.txt"
    note_path.write_text("first")

    @dataclass(frozen=True, kw_only=True)
    class FixedReader(Task):
        stage: ClassVar[Stage] = NOTE_STAGE
        tool: ClassVar[str] = "fixed"
        requires: ClassVar[Mapping[str, TaskInput]] = {
            "note": FixedInput(path=note_path)
        }

        def produces(self) -> dict[str, TaskFile]:
            return {"copy": self._output(TextFile, "copy.txt")}

        def parameters(self) -> dict[str, Any]:
            return {}

        def execute(self, programs: Any) -> None:
            note = self.inputs["note"].load()
            assert isinstance(note, TextFile)
            self.outputs["copy"].path.write_text(note.text)

    reader = FixedReader(production.job("HToBB", 1))
    assert reader.upstream_tasks() == {}
    record = reader.run()
    assert record.inputs["note"].path == note_path
    assert reader.outputs["copy"].path.read_text() == "first"
    assert reader.require_done() == record
    note_path.write_text("second")
    with pytest.raises(ValueError, match="is out of date"):
        reader.require_done()
