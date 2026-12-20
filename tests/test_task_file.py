import errno
import os
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from omphjc.exceptions import MissingFileError, UnreadableFileError
from omphjc.formats.text_file import TextFile
from omphjc.jobs import TaskFile, TaskIdentity, TaskIO
from omphjc.safe_paths import BaseDirectories

TASK = TaskIdentity("note", "files")


@pytest.fixture
def note_path(tmp_path: Path) -> Path:
    path = tmp_path / "note.txt"
    path.write_text("given")
    return path


def test_a_task_file_reads_its_content_in_its_format(note_path: Path) -> None:
    note = TaskFile(task=None, path=note_path, format=TextFile)
    assert note.load() == TextFile("given")


def test_a_size_that_the_system_refuses_is_an_error_of_the_file(
    note_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = TaskFile(task=None, path=note_path, format=TextFile)

    def denied_stat(path: Path, **options: Any) -> os.stat_result:
        if path == note_path:
            raise PermissionError(errno.EACCES, "Permission denied")
        return os.stat(path, **options)

    # The file is read, and the system then refuses its size.
    message = f"{note_path} cannot be read (Permission denied)"
    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", denied_stat)
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
            note.fingerprinted()
    missing_path = note_path.with_name("missing.txt")
    with pytest.raises(MissingFileError, match=" does not exist$"):
        TextFile.n_bytes(missing_path)


def test_a_task_file_is_fingerprinted_as_it_is_now(note_path: Path) -> None:
    note = TaskFile(task="note-folder", path=note_path, format=TextFile)
    assert (note.fingerprint, note.n_bytes) == (None, None)
    fingerprinted = note.fingerprinted()
    assert (fingerprinted.task, fingerprinted.path, fingerprinted.format) == (
        "note-folder",
        note_path,
        TextFile,
    )
    assert fingerprinted.fingerprint == TextFile("given").fingerprint()
    assert fingerprinted.n_bytes == len("given")


def test_a_task_file_that_does_not_exist_cannot_be_fingerprinted(
    tmp_path: Path,
) -> None:
    missing_path = tmp_path / "missing.txt"
    missing = TaskFile(task=None, path=missing_path, format=TextFile)
    with pytest.raises(
        FileNotFoundError, match=f"^{re.escape(f'{missing_path} does not exist')}$"
    ):
        missing.fingerprinted()


def test_a_task_file_without_a_format_cannot_be_read(note_path: Path) -> None:
    unread = TaskFile(task=None, path=note_path)
    refusal = (
        f"^{re.escape(f'no format is given to read {note_path}')}; take the file "
        "from the outputs or the inputs of a task, which give its format$"
    )
    with pytest.raises(ValueError, match=refusal):
        unread.load()
    with pytest.raises(ValueError, match=refusal):
        unread.fingerprinted()


def test_a_recorded_file_keeps_its_base_and_its_path_as_written() -> None:
    card = TaskFile(
        task="x-fake",
        path=Path("cards/card.dat"),
        fingerprint="text-v1:abc",
        n_bytes=16,
        base="task",
        output="card",
    )
    written = card.as_record()
    assert written == {
        "base": "task",
        "path": "cards/card.dat",
        "n_bytes": 16,
        "fingerprint": "text-v1:abc",
    }
    assert TaskFile.from_record(written, "x-fake", "card") == card


def test_a_file_is_made_relative_and_resolved_by_its_base_directories(
    tmp_path: Path,
) -> None:
    base_dirs = BaseDirectories({"job": tmp_path, "task": tmp_path / "x-fake"})
    card = TaskFile(task="x-fake", path=tmp_path / "x-fake" / "card.dat", n_bytes=1)
    relative = card.relative_to(base_dirs)
    assert (relative.base, relative.path) == ("task", Path("card.dat"))
    assert relative.resolved(base_dirs) == card
    assert card.resolved(BaseDirectories({"task": tmp_path / "elsewhere"})) == card


@pytest.mark.parametrize(
    "card",
    [
        TaskFile(task="x-fake", path=Path("/runs/card.dat"), n_bytes=1, base="task"),
        TaskFile(task="x-fake", path=Path("card.dat"), n_bytes=1),
    ],
)
def test_a_file_without_a_base_or_with_a_full_path_has_no_record(
    card: TaskFile,
) -> None:
    refusal = "holds each path relative to a base directory that it names, got"
    with pytest.raises(ValueError, match=refusal):
        card.as_record()


@pytest.mark.parametrize(
    "card",
    [
        TaskFile(task="x-fake", path=Path("card.dat"), n_bytes=1, base="task"),
        TaskFile(
            task="x-fake", path=Path("card.dat"), fingerprint="text-v1:a", base="task"
        ),
    ],
)
def test_a_file_that_is_not_fingerprinted_has_no_record(card: TaskFile) -> None:
    with pytest.raises(ValueError, match="must hold its size and its fingerprint"):
        card.as_record()


@pytest.mark.parametrize("written_base", ["", "..", "a/b", None, 7])
def test_a_recorded_base_that_is_not_a_plain_name_is_refused(
    written_base: Any,
) -> None:
    record = {
        "base": written_base,
        "path": "card.dat",
        "n_bytes": 9,
        "fingerprint": "text-v1:abc",
    }
    with pytest.raises(ValueError, match="base"):
        TaskFile.from_record(record, "x-fake", "card")


@pytest.mark.parametrize(
    "written_path", ["../card.dat", "cards/../../card.dat", "/etc/card.dat", "", 7]
)
def test_a_recorded_path_that_leaves_its_base_is_refused(written_path: Any) -> None:
    record = {
        "base": "task",
        "path": written_path,
        "n_bytes": 9,
        "fingerprint": "text-v1:abc",
    }
    with pytest.raises(ValueError, match="path"):
        TaskFile.from_record(record, "x-fake", "card")


@pytest.mark.parametrize("fingerprint", [None, "", "abc", "lhe:abc", "lhe-v1:"])
def test_a_record_without_a_fingerprint_is_refused(fingerprint: Any) -> None:
    record = {
        "base": "task",
        "path": "card.dat",
        "n_bytes": 9,
        "fingerprint": fingerprint,
    }
    refusal = (
        "the record of card.dat must hold a fingerprint such as "
        f'"lhe-v1:<hash>", got {fingerprint!r}'
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        TaskFile.from_record(record, "x-fake", "card")


@pytest.mark.parametrize("n_bytes", [None, -1, True, "9"])
def test_a_record_without_a_size_is_refused(n_bytes: Any) -> None:
    record = {
        "base": "task",
        "path": "card.dat",
        "n_bytes": n_bytes,
        "fingerprint": "text-v1:abc",
    }
    refusal = f"the record of card.dat must hold its size in bytes, got {n_bytes!r}"
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        TaskFile.from_record(record, "x-fake", "card")


@pytest.mark.parametrize(
    ("task", "output"),
    [("x-fake", None), (None, "card"), (["x-fake"], "card"), ("x-fake", 7)],
)
def test_a_record_names_the_task_of_a_file_and_its_output_together(
    task: Any, output: Any
) -> None:
    record = {
        "base": "task",
        "path": "card.dat",
        "n_bytes": 9,
        "fingerprint": "text-v1:abc",
    }
    refusal = (
        "the record of card.dat must name both the task that made the file and "
        f"its output, or neither, got {task!r} and {output!r}"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        TaskFile.from_record(record, task, output)


@pytest.mark.parametrize(("task", "output"), [("x-fake", None), (None, "card")])
def test_a_file_that_names_its_task_or_its_output_alone_has_no_record(
    task: str | None, output: str | None
) -> None:
    card = TaskFile(
        task=task,
        path=Path("card.dat"),
        fingerprint="text-v1:abc",
        n_bytes=9,
        base="task",
        output=output,
    )
    refusal = (
        "the record of card.dat must name both the task that made the file and "
        f"its output, or neither, got {task!r} and {output!r}"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        card.as_record()


@pytest.fixture
def task_base_dirs(tmp_path: Path) -> BaseDirectories:
    project_dir = tmp_path / "project"
    job_dir = project_dir / "HToBB" / "job_1"
    task_dir = job_dir / TASK.name
    task_dir.mkdir(parents=True)
    return BaseDirectories({"project": project_dir, "job": job_dir, "task": task_dir})


def _task_io(base_dirs: BaseDirectories) -> TaskIO:
    return TaskIO(TASK, base_dirs, placed_inputs_dir="inputs")


def _text_file(path: Path, text: str) -> TaskFile:
    """Write `text` at `path` and return the file, fingerprinted."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return TaskFile(task=None, path=path, format=TextFile).fingerprinted()


def test_cleanup_protects_both_an_input_link_and_its_target(
    task_base_dirs: BaseDirectories, tmp_path: Path
) -> None:
    files = _task_io(task_base_dirs)
    task_dir = task_base_dirs.get_dir("task")
    outside = _text_file(tmp_path / "source", "input")
    placed = task_dir / "inputs" / "link"
    placed.parent.mkdir()
    placed.symlink_to(outside.path)
    old = _text_file(task_dir / "old" / "source", "input")
    alias = tmp_path / "alias"
    alias.symlink_to(old.path)
    cleanup = ("old", "inputs")
    for path in (placed, alias, task_dir):
        with pytest.raises(ValueError, match="card input.*overlaps"):
            files.validate_cleanup({"card": replace(outside, path=path)}, cleanup)
    files.validate_cleanup({"card": outside}, cleanup)


def test_cleanup_follows_links_before_parent_references(
    task_base_dirs: BaseDirectories, tmp_path: Path
) -> None:
    files = _task_io(task_base_dirs)
    process = task_base_dirs.get_dir("task") / "process"
    events = process / "Events"
    events.mkdir(parents=True)
    card = _text_file(process / "Cards" / "card.dat", "input")
    link = tmp_path / "latest"
    link.symlink_to(events, target_is_directory=True)
    source = link / ".." / "Cards" / "card.dat"
    assert source.samefile(card.path)
    with pytest.raises(ValueError, match="card input.*overlaps"):
        files.validate_cleanup({"card": replace(card, path=source)}, ("process",))


def test_cleanup_respects_the_filesystems_case_rules(
    task_base_dirs: BaseDirectories,
) -> None:
    files = _task_io(task_base_dirs)
    task_dir = task_base_dirs.get_dir("task")
    card = _text_file(task_dir / "process" / "card.dat", "input")
    source = task_dir / "Process" / "card.dat"
    if source.exists():
        assert source.samefile(card.path)
        with pytest.raises(ValueError, match="card input.*overlaps"):
            files.validate_cleanup({"card": replace(card, path=source)}, ("process",))
    else:
        other = _text_file(source, "other")
        files.validate_cleanup({"card": other}, ("process",))


def test_cleanup_allows_a_separate_hard_link_to_an_artifact(
    task_base_dirs: BaseDirectories, tmp_path: Path
) -> None:
    files = _task_io(task_base_dirs)
    old = _text_file(task_base_dirs.get_dir("task") / "card.dat", "input")
    source = tmp_path / "original.dat"
    source.hardlink_to(old.path)
    files.validate_cleanup({"card": replace(old, path=source)}, ("card.dat",))


def test_cleanup_protects_intermediate_links_without_following_an_artifact_link(
    task_base_dirs: BaseDirectories, tmp_path: Path
) -> None:
    files = _task_io(task_base_dirs)
    outside = _text_file(tmp_path / "source", "input")
    old = task_base_dirs.get_dir("task") / "card.dat"
    old.symlink_to(outside.path)
    alias = tmp_path / "alias"
    alias.symlink_to(old)
    with pytest.raises(ValueError, match="card input.*overlaps"):
        files.validate_cleanup({"card": replace(outside, path=alias)}, ("card.dat",))
    files.validate_cleanup({"card": outside}, ("card.dat",))


def test_the_inputs_are_refused_until_they_are_set(
    task_base_dirs: BaseDirectories,
) -> None:
    files = _task_io(task_base_dirs)
    not_set = 'The inputs of the task "note-files" are not set'
    with pytest.raises(RuntimeError, match=not_set):
        _ = files.inputs
    files.set_inputs({})
    files.inputs["note"] = TaskFile(task=None, path=Path("note.txt"))
    assert files.inputs == {}
    files.clear_inputs()
    with pytest.raises(RuntimeError, match=not_set):
        _ = files.inputs


@pytest.mark.parametrize("link", [False, True], ids=["copied", "linked"])
def test_an_input_from_outside_the_project_is_read_in_the_task_directory(
    task_base_dirs: BaseDirectories, tmp_path: Path, link: bool
) -> None:
    files = _task_io(task_base_dirs)
    card = _text_file(tmp_path / "outside" / "card.txt", "card")
    job_dir = task_base_dirs.get_dir("job")
    events = _text_file(job_dir / "y-fake" / "events.txt", "events")
    inputs = {"card": card, "events": events}
    placed_path = task_base_dirs.get_dir("task") / "inputs" / "card" / "card.txt"
    assert files.recorded_inputs(inputs) == {
        "card": replace(card, path=placed_path, format=None),
        "events": replace(events, format=None),
    }
    files.place(inputs, link=link)
    assert files.inputs == {"card": replace(card, path=placed_path), "events": events}
    assert placed_path.is_symlink() is link
    assert placed_path.read_text() == "card"


@pytest.mark.parametrize("link", [False, True], ids=["copied", "linked"])
def test_placing_a_prepared_file_refuses_a_directory_at_the_same_name(
    task_base_dirs: BaseDirectories, tmp_path: Path, link: bool
) -> None:
    files = _task_io(task_base_dirs)
    card = _text_file(tmp_path / "outside" / "card.txt", "card")
    card.path.unlink()
    card.path.mkdir()
    with pytest.raises(UnreadableFileError, match="is a directory") as refused:
        files.place({"card": card}, link=link)
    assert refused.value.path == card.path


def test_placing_an_untyped_directory_copies_its_contents(
    task_base_dirs: BaseDirectories, tmp_path: Path
) -> None:
    files = _task_io(task_base_dirs)
    model = tmp_path / "model"
    model.mkdir()
    (model / "data").write_text("model data")
    files.place({"model": TaskFile(task=None, path=model)}, link=False)
    assert (files.inputs["model"].path / "data").read_text() == "model data"


def test_placing_a_copy_does_not_write_through_an_existing_link(
    task_base_dirs: BaseDirectories, tmp_path: Path
) -> None:
    files = _task_io(task_base_dirs)
    first = _text_file(tmp_path / "one" / "card.txt", "first")
    second = _text_file(tmp_path / "two" / "card.txt", "second")
    files.place({"card": first}, link=True)
    with pytest.raises(FileExistsError):
        files.place({"card": second}, link=False)
    assert first.path.read_text() == "first"


def test_placing_an_input_link_twice_refuses_the_occupied_path(
    task_base_dirs: BaseDirectories, tmp_path: Path
) -> None:
    files = _task_io(task_base_dirs)
    card = _text_file(tmp_path / "outside" / "card.txt", "card")
    inputs = {"card": card}
    files.place(inputs, link=True)
    link_path = files.inputs["card"].path
    with pytest.raises(ValueError, match="without --link-inputs"):
        files.place(inputs, link=True)
    assert link_path.readlink() == card.path


def test_an_input_without_a_fingerprint_is_not_recorded(
    task_base_dirs: BaseDirectories,
) -> None:
    card = TaskFile(task=None, path=task_base_dirs.get_dir("job") / "card.txt")
    refused = 'The card input of the task "note-files" has no fingerprint to record'
    with pytest.raises(ValueError, match=f"^{re.escape(refused)}$"):
        _task_io(task_base_dirs).recorded_inputs({"card": card})


def test_the_outputs_are_checked_fingerprinted_and_kept_from_a_record(
    task_base_dirs: BaseDirectories,
) -> None:
    files = _task_io(task_base_dirs)
    task_dir = task_base_dirs.get_dir("task")
    declared = {
        name: TaskFile(task=TASK.name, path=task_dir / f"{name}.txt", format=TextFile)
        for name in ("note", "summary")
    }
    files.declare_outputs(declared)
    named = {name: replace(output, output=name) for name, output in declared.items()}
    assert files.outputs == named
    with pytest.raises(FileNotFoundError, match="did not make its outputs note "):
        files.validate_outputs()
    (task_dir / "note.txt").write_text("note")
    missing = f"did not make its output summary ({task_dir / 'summary.txt'})"
    with pytest.raises(FileNotFoundError, match=re.escape(missing)):
        files.validate_outputs()
    (task_dir / "summary.txt").write_text("summary")
    files.validate_outputs()

    fingerprinted = files.fingerprinted_outputs()
    assert fingerprinted == {
        name: output.fingerprinted() for name, output in named.items()
    }
    files.validate_result(fingerprinted, files.outputs)
    refused = "note-files declares the output summary, but its run made none"
    with pytest.raises(ValueError, match=f"^{refused}$"):
        files.validate_result({"note": fingerprinted["note"]}, files.outputs)

    record_outputs = {
        name: replace(output, format=None) for name, output in fingerprinted.items()
    }
    assert files.recorded_outputs(record_outputs) == fingerprinted
    assert files.outputs == named
    files.keep_outputs(record_outputs)
    assert files.outputs == fingerprinted


def test_only_an_output_with_nothing_at_its_path_is_missing(
    task_base_dirs: BaseDirectories,
) -> None:
    files = _task_io(task_base_dirs)
    loop_path = task_base_dirs.get_dir("task") / "note.txt"
    loop_path.symlink_to(loop_path)
    files.declare_outputs(
        {"note": TaskFile(task=TASK.name, path=loop_path, format=TextFile)}
    )
    with pytest.raises(OSError) as loop:
        loop_path.stat()
    message = f"{loop_path} cannot be read ({loop.value.strerror})"
    # Something is at the path, so the run did not leave the output out.
    files.validate_outputs()
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        files.fingerprinted_outputs()


def test_an_output_that_cannot_be_looked_at_does_not_hide_those_left_out(
    task_base_dirs: BaseDirectories,
) -> None:
    files = _task_io(task_base_dirs)
    task_dir = task_base_dirs.get_dir("task")
    loop_path = task_dir / "loop.txt"
    loop_path.symlink_to(loop_path)
    files.declare_outputs(
        {
            name: TaskFile(
                task=TASK.name, path=task_dir / f"{name}.txt", format=TextFile
            )
            for name in ("first", "loop", "last")
        }
    )
    message = (
        f'The run of the task "{TASK.name}" did not make its outputs first '
        f"({task_dir / 'first.txt'}), last ({task_dir / 'last.txt'})"
    )
    with pytest.raises(FileNotFoundError, match=f"^{re.escape(message)}$"):
        files.validate_outputs()


def test_a_run_is_checked_against_the_declared_outputs_after_a_record_is_kept(
    task_base_dirs: BaseDirectories,
) -> None:
    files = _task_io(task_base_dirs)
    task_dir = task_base_dirs.get_dir("task")
    note = _text_file(task_dir / "note.txt", "note")
    summary = TaskFile(task=TASK.name, path=task_dir / "summary.txt", format=TextFile)
    files.declare_outputs(
        {"note": replace(note, fingerprint=None, n_bytes=None), "summary": summary}
    )
    files.keep_outputs({"note": replace(note, format=None)})
    assert files.outputs == {"note": note}
    files.outputs["summary"] = summary
    assert files.outputs == {"note": note}
    with pytest.raises(FileNotFoundError, match="did not make its output summary"):
        files.validate_outputs()
