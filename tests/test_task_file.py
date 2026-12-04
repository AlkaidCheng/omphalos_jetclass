import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from omphjc.formats.text_file import TextFile
from omphjc.jobs import TaskFile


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


def test_a_task_file_reads_back_what_its_record_holds(tmp_path: Path) -> None:
    card = TaskFile(
        task="x-fake",
        path=tmp_path / "cards" / "card.dat",
        format=TextFile,
        fingerprint="text-v1:abc",
        n_bytes=16,
    )
    written = card.as_record()
    assert written == {
        "path": tmp_path / "cards" / "card.dat",
        "n_bytes": 16,
        "fingerprint": "text-v1:abc",
    }
    read_back = TaskFile.from_record(
        {**written, "path": "cards/card.dat"}, tmp_path, "x-fake"
    )
    assert read_back == replace(card, format=None)


@pytest.mark.parametrize("fingerprint", [None, "", "abc", "lhe:abc", "lhe-v1:"])
def test_a_record_without_a_fingerprint_is_refused(
    fingerprint: Any, tmp_path: Path
) -> None:
    record = {"path": "card.dat", "n_bytes": 9, "fingerprint": fingerprint}
    refusal = (
        f"the record of {tmp_path / 'card.dat'} must hold a fingerprint such as "
        f'"lhe-v1:<hash>", got {fingerprint!r}'
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        TaskFile.from_record(record, tmp_path, "x-fake")


@pytest.mark.parametrize("n_bytes", [None, -1, True, "9"])
def test_a_record_without_a_size_is_refused(n_bytes: Any, tmp_path: Path) -> None:
    record = {"path": "card.dat", "n_bytes": n_bytes, "fingerprint": "text-v1:abc"}
    refusal = (
        f"the record of {tmp_path / 'card.dat'} must hold its size in bytes, "
        f"got {n_bytes!r}"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        TaskFile.from_record(record, tmp_path, "x-fake")
