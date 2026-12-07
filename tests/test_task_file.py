import re
from pathlib import Path
from typing import Any

import pytest

from omphjc.formats.text_file import TextFile
from omphjc.jobs import TaskFile
from omphjc.safe_paths import BaseDirectories


@pytest.fixture
def note_path(tmp_path: Path) -> Path:
    path = tmp_path / "note.txt"
    path.write_text("given")
    return path


def test_a_task_file_reads_its_content_in_its_format(note_path: Path) -> None:
    note = TaskFile(task=None, path=note_path, format=TextFile)
    assert note.exists()
    assert note.load() == TextFile("given")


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
    assert not missing.exists()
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


def test_a_recorded_file_keeps_its_root_and_its_path_as_written() -> None:
    card = TaskFile(
        task="x-fake",
        path=Path("cards/card.dat"),
        fingerprint="text-v1:abc",
        n_bytes=16,
        root="task",
    )
    written = card.as_record()
    assert written == {
        "root": "task",
        "path": "cards/card.dat",
        "n_bytes": 16,
        "fingerprint": "text-v1:abc",
    }
    assert TaskFile.from_record(written, "x-fake") == card


def test_a_file_is_rooted_and_resolved_by_its_base_directories(
    tmp_path: Path,
) -> None:
    base_dirs = BaseDirectories({"job": tmp_path, "task": tmp_path / "x-fake"})
    card = TaskFile(task="x-fake", path=tmp_path / "x-fake" / "card.dat", n_bytes=1)
    rooted = card.rooted(base_dirs)
    assert (rooted.root, rooted.path) == ("task", Path("card.dat"))
    assert rooted.resolved(base_dirs) == card
    assert card.resolved(BaseDirectories({"task": tmp_path / "elsewhere"})) == card


@pytest.mark.parametrize(
    "card",
    [
        TaskFile(task="x-fake", path=Path("/runs/card.dat"), n_bytes=1, root="task"),
        TaskFile(task="x-fake", path=Path("card.dat"), n_bytes=1),
    ],
)
def test_a_file_without_a_root_or_with_a_full_path_has_no_record(
    card: TaskFile,
) -> None:
    refusal = "holds each path relative to a root that it names, got"
    with pytest.raises(ValueError, match=refusal):
        card.as_record()


@pytest.mark.parametrize(
    "card",
    [
        TaskFile(task="x-fake", path=Path("card.dat"), n_bytes=1, root="task"),
        TaskFile(
            task="x-fake", path=Path("card.dat"), fingerprint="text-v1:a", root="task"
        ),
    ],
)
def test_a_file_that_is_not_fingerprinted_has_no_record(card: TaskFile) -> None:
    with pytest.raises(ValueError, match="must hold its size and its fingerprint"):
        card.as_record()


@pytest.mark.parametrize("written_root", ["", "..", "a/b", None, 7])
def test_a_recorded_root_that_is_not_a_plain_name_is_refused(
    written_root: Any,
) -> None:
    record = {
        "root": written_root,
        "path": "card.dat",
        "n_bytes": 9,
        "fingerprint": "text-v1:abc",
    }
    with pytest.raises(ValueError, match="root"):
        TaskFile.from_record(record, "x-fake")


@pytest.mark.parametrize(
    "written_path", ["../card.dat", "cards/../../card.dat", "/etc/card.dat", "", 7]
)
def test_a_recorded_path_that_leaves_its_root_is_refused(written_path: Any) -> None:
    record = {
        "root": "task",
        "path": written_path,
        "n_bytes": 9,
        "fingerprint": "text-v1:abc",
    }
    with pytest.raises(ValueError, match="path"):
        TaskFile.from_record(record, "x-fake")


@pytest.mark.parametrize("fingerprint", [None, "", "abc", "lhe:abc", "lhe-v1:"])
def test_a_record_without_a_fingerprint_is_refused(fingerprint: Any) -> None:
    record = {
        "root": "task",
        "path": "card.dat",
        "n_bytes": 9,
        "fingerprint": fingerprint,
    }
    refusal = (
        "the record of card.dat must hold a fingerprint such as "
        f'"lhe-v1:<hash>", got {fingerprint!r}'
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        TaskFile.from_record(record, "x-fake")


@pytest.mark.parametrize("n_bytes", [None, -1, True, "9"])
def test_a_record_without_a_size_is_refused(n_bytes: Any) -> None:
    record = {
        "root": "task",
        "path": "card.dat",
        "n_bytes": n_bytes,
        "fingerprint": "text-v1:abc",
    }
    refusal = f"the record of card.dat must hold its size in bytes, got {n_bytes!r}"
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        TaskFile.from_record(record, "x-fake")
