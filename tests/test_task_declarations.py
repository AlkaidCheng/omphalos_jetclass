from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar

import pytest

from omphjc.formats.file_record import FileRecord
from omphjc.formats.text_file import TextFile
from omphjc.jobs import Task, TaskOutput
from omphjc.projects import MCProduction
from omphjc.stages import Stage


@dataclass(frozen=True, kw_only=True)
class FolderNote(Task):
    """A task for the tests whose note is under a folder that a setting names."""

    stage: ClassVar[Stage] = Stage("note")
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
