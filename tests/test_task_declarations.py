import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import pytest

from omphjc.formats.file_record import FileRecord
from omphjc.formats.text_file import TextFile
from omphjc.jobs import (
    TASK_REGISTRY,
    InputRecord,
    PathInput,
    Task,
    TaskInput,
    TaskOutput,
)
from omphjc.projects import MCProduction
from omphjc.stages import Stage

NOTE_STAGE = Stage("note")


@dataclass(frozen=True, kw_only=True)
class FolderNote(Task):
    """A task for the tests whose note is under a folder that a setting names."""

    stage: ClassVar[Stage] = NOTE_STAGE
    tool: ClassVar[str] = "folder"

    folder: str = "notes"

    @property
    def outputs(self) -> dict[str, TaskOutput]:
        return {
            "note": TaskOutput(format=TextFile, path=f"{self.folder}/note.txt"),
            "summary": TaskOutput(format=TextFile, path="summary.txt"),
        }

    def parameters(self, input_files: Mapping[str, FileRecord]) -> dict[str, Any]:
        return {}


def test_a_task_works_its_outputs_out_from_its_settings(
    production: MCProduction,
) -> None:
    note = FolderNote(production.job("HToBB", 1), folder="first")
    assert note.outputs["note"] == TaskOutput(format=TextFile, path="first/note.txt")
    assert note.output_path("note") == note.directory / "first" / "note.txt"
    assert note.output_path("summary") == note.directory / "summary.txt"


def test_a_task_records_only_the_outputs_whose_file_exists(
    production: MCProduction,
) -> None:
    note = FolderNote(production.job("HToBB", 1))
    assert note.output_records() == {}
    note.output_path("note").parent.mkdir(parents=True)
    note.output_path("note").write_text("hello")
    assert note.output_records() == {
        "note": TextFile.record_file(note.output_path("note"))
    }


@pytest.mark.parametrize("folder", ["..", "/tmp", "notes/../.."])
def test_an_output_stays_in_the_directory_of_its_task(
    production: MCProduction, folder: str
) -> None:
    note = FolderNote(production.job("HToBB", 1), folder=folder)
    with pytest.raises(ValueError):
        note.output_path("note")
    with pytest.raises(ValueError):
        note.output_records()


def test_a_task_has_no_output_of_another_name(production: MCProduction) -> None:
    with pytest.raises(KeyError, match="events"):
        FolderNote(production.job("HToBB", 1)).output_path("events")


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

    def parameters(self, input_files: Mapping[str, FileRecord]) -> dict[str, Any]:
        return {}

    def execute(self, input_files: Mapping[str, FileRecord], programs: Any) -> None:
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
    assert by_default.input_files() == {"note": TextFile.record_file(default_path)}
    given = NoteReader(
        job, default_note_path=default_path, input_paths={"note": str(note_path)}
    )
    assert given.input_paths == {"note": note_path}
    assert given.input_files() == {"note": TextFile.record_file(note_path)}
    assert given.input_path("extra") is None


def test_a_path_input_is_recorded_by_its_fingerprint_and_found_again_from_the_settings(
    production: MCProduction, tmp_path: Path
) -> None:
    job = production.job("HToBB", 1)
    note_path = tmp_path / "note.txt"
    note_path.write_text("given")
    task = NoteReader(job, input_paths={"note": note_path})
    record = task.run()
    assert record.inputs == {
        "note": InputRecord(None, TextFile.record_file(note_path).fingerprint)
    }
    written = json.loads(task.record_path.read_text())
    assert written["inputs"]["note"] == {
        "task": None,
        "fingerprint": TextFile.record_file(note_path).fingerprint,
        "accepted": None,
    }
    assert record.settings["input_paths"] == {"note": str(note_path)}
    assert job.get_task(record) == task
    assert task.run() == record
    note_path.write_text("changed")
    with pytest.raises(ValueError, match="fingerprint of note: expected text-v1:"):
        task.run()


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
    missing = (
        f"note-reader reads its note input from {missing_path}, which does not exist"
    )
    with pytest.raises(FileNotFoundError, match=f"^{re.escape(missing)}$"):
        NoteReader(job, input_paths={"note": missing_path}).run()
    assert not job.root_dir.exists()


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
