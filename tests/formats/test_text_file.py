import re
from pathlib import Path

import pytest

from omphjc.exceptions import InvalidFileError
from omphjc.formats.text_file import TextFile


def test_a_text_file_is_its_text(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_text("caf\u00e9\n", encoding="utf-8")
    assert TextFile.read(path) == TextFile("caf\u00e9\n")
    assert TextFile.read(path).fingerprint().startswith("text-v1:")


def test_a_text_file_reads_each_line_end_as_a_newline(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_bytes(b"a\r\nb\rc\n")
    assert TextFile.read(path) == TextFile("a\nb\nc\n")


def test_a_file_that_is_not_utf8_text_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_bytes("caf\u00e9".encode("latin-1"))
    message = (
        f"{path} is not UTF-8 text (byte 0xe9 at position 3: unexpected end of data)"
    )
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"):
        TextFile.read(path)
