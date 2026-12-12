import errno
import gzip
import os
import re
import socket
import sys
import threading
from collections.abc import Callable
from io import BufferedReader
from pathlib import Path

import pytest

from omphjc import file_access
from omphjc.exceptions import InvalidFileError, MissingFileError, UnreadableFileError
from omphjc.file_access import (
    PathKind,
    PathProblem,
    PathStatus,
    is_executable_file,
    open_decompressed_file,
    open_regular_file,
    read_regular_file,
    read_text,
)

GZIP_DATA = gzip.compress(b"<event>\n" * 2000, mtime=0)


def test_what_keeps_a_path_from_being_found_is_said_of_it(tmp_path: Path) -> None:
    file_path = tmp_path / "card.dat"
    file_path.write_text("x")
    (tmp_path / "dangling.dat").symlink_to(tmp_path / "missing.dat")
    assert PathStatus.observe(file_path).describe() is None
    assert PathStatus.observe(tmp_path).describe() is None
    for path in (
        tmp_path / "missing.dat",
        tmp_path / "dangling.dat",
        file_path / "inside.dat",
        file_path / "inside" / "deeper.dat",
    ):
        status = PathStatus.observe(path)
        assert status.problem_as() is PathProblem.MISSING
        assert status.describe() == "does not exist"
    description = PathStatus.observe(tmp_path / "card\0.dat").describe()
    # The reason is Python's, whose words differ between its versions.
    assert description is not None
    assert re.fullmatch(r"is not a valid path \(embedded null .+\)", description)


def _make_entry(kind: str, path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make an entry of `kind` at `path`, or skip where the system has none."""
    if kind in ("file", "executable"):
        path.write_text("x")
        path.chmod(0o755 if kind == "executable" else 0o644)
    elif kind == "directory":
        path.mkdir()
    elif kind == "named pipe":
        if not hasattr(os, "mkfifo"):
            pytest.skip("needs named pipes")
        os.mkfifo(path)
    elif kind == "socket":
        if not hasattr(socket, "AF_UNIX") or sys.platform == "win32":
            pytest.skip("needs Unix sockets")
        # A socket's path is limited to about a hundred bytes, so it is bound
        # relative to its directory.
        monkeypatch.chdir(path.parent)
        unix_socket = socket.socket(socket.AF_UNIX)
        unix_socket.bind(path.name)
        unix_socket.close()
    elif kind == "device":
        if sys.platform == "win32":
            pytest.skip("needs device files")
        return Path(os.devnull)
    return path


@pytest.mark.parametrize(
    ("entry", "as_file", "as_directory", "as_executable"),
    [
        ("file", None, PathProblem.NOT_A_DIRECTORY, PathProblem.NOT_EXECUTABLE),
        ("executable", None, PathProblem.NOT_A_DIRECTORY, None),
        ("directory", PathProblem.IS_DIRECTORY, None, PathProblem.IS_DIRECTORY),
        (
            "named pipe",
            PathProblem.IS_NAMED_PIPE,
            PathProblem.NOT_A_DIRECTORY,
            PathProblem.IS_NAMED_PIPE,
        ),
        ("socket", PathProblem.IS_SOCKET, PathProblem.NOT_A_DIRECTORY, None),
        ("device", PathProblem.IS_DEVICE, PathProblem.NOT_A_DIRECTORY, None),
    ],
)
def test_an_entry_of_another_kind_is_named_by_what_it_is(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry: str,
    as_file: PathProblem | None,
    as_directory: PathProblem | None,
    as_executable: PathProblem | None,
) -> None:
    path = _make_entry(entry, tmp_path / "entry", monkeypatch)
    status = PathStatus.observe(path)
    expected: dict[PathKind | None, PathProblem | None] = {
        None: None,
        "file": as_file,
        "directory": as_directory,
        "executable": as_executable or as_file,
    }
    if entry == "file" and sys.platform == "win32":
        # Windows lets any file be run, by os.access.
        expected["executable"] = None
    for kind, problem in expected.items():
        assert status.problem_as(kind) is problem, kind
        assert status.describe(kind) == (None if problem is None else problem.value)


def test_a_path_under_a_file_is_missing_by_the_error_of_its_stat(
    tmp_path: Path,
) -> None:
    file_path = tmp_path / "model"
    file_path.write_text("x")
    nested_path = file_path / "particles.py"
    # Windows says that such a path is not found.
    with pytest.raises((NotADirectoryError, FileNotFoundError)) as stat_error:
        os.stat(nested_path)
    status = PathStatus.from_error(nested_path, stat_error.value)
    assert status.problem is PathProblem.MISSING
    assert status.describe("file") == "does not exist"
    # The error alone tells the status, whatever is at the path afterwards.
    not_a_directory = NotADirectoryError(errno.ENOTDIR, "Not a directory")
    assert PathStatus.from_error(tmp_path, not_a_directory).problem is (
        PathProblem.MISSING
    )


def test_a_denied_open_names_the_entry_only_where_it_is_of_another_kind(
    tmp_path: Path,
) -> None:
    file_path = tmp_path / "card.dat"
    file_path.write_text("x")
    # Windows refuses an open of a directory with a denied permission.
    permission_error = PermissionError(errno.EACCES, "Permission denied")
    directory_status = PathStatus.from_error(tmp_path, permission_error)
    assert directory_status.describe("file") == "is a directory"
    assert directory_status.describe("directory") == (
        "cannot be read (Permission denied)"
    )
    assert directory_status.describe() == "cannot be read (Permission denied)"
    assert PathStatus.from_error(file_path, permission_error).describe("file") == (
        "cannot be read (Permission denied)"
    )


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_directory_that_cannot_be_listed_cannot_be_read(tmp_path: Path) -> None:
    locked_dir = tmp_path / "models"
    locked_dir.mkdir()
    locked_dir.chmod(0o300)
    try:
        with pytest.raises(PermissionError) as scan_error:
            os.scandir(locked_dir)
    finally:
        locked_dir.chmod(0o755)
    status = PathStatus.from_error(locked_dir, scan_error.value)
    assert status.describe("directory") == "cannot be read (Permission denied)"


def test_a_link_through_a_file_leads_to_nothing(tmp_path: Path) -> None:
    file_path = tmp_path / "notes.txt"
    file_path.write_text("x")
    link_path = tmp_path / "card.dat"
    link_path.symlink_to(file_path / "card.dat")
    assert PathStatus.observe(link_path).problem is PathProblem.MISSING
    message = f"{link_path} does not exist"
    with pytest.raises(MissingFileError, match=f"^{re.escape(message)}$"):
        open_regular_file(link_path)


def test_a_link_is_looked_at_itself_where_links_are_not_followed(
    tmp_path: Path,
) -> None:
    file_path = tmp_path / "card.dat"
    file_path.write_bytes(b"x")
    link_path = tmp_path / "linked.dat"
    link_path.symlink_to(file_path)
    assert PathStatus.observe(link_path).describe("file") is None
    status = PathStatus.observe(link_path, follow_symlinks=False)
    assert status.describe("file") == "is a symbolic link"
    assert status.describe() is None


@pytest.mark.parametrize(
    ("entry", "kind", "error_class", "problem"),
    [
        (None, "file", MissingFileError, "does not exist"),
        ("directory", "file", UnreadableFileError, "is a directory"),
        ("file", "directory", UnreadableFileError, "is not a directory"),
        ("file", "file", UnreadableFileError, "cannot be read"),
    ],
)
def test_a_failed_read_is_refused_by_what_is_at_the_path(
    tmp_path: Path,
    entry: str | None,
    kind: PathKind,
    error_class: type[Exception],
    problem: str,
) -> None:
    path = tmp_path / "entry"
    if entry == "directory":
        path.mkdir()
    elif entry == "file":
        path.write_text("x")
    error = PathStatus.observe(path).read_error(kind)
    assert type(error) is error_class
    assert str(error) == f"{path} {problem}"


def test_a_failed_read_keeps_the_reason_of_a_path_that_cannot_be_read(
    tmp_path: Path,
) -> None:
    path = tmp_path / "card.dat"
    status = PathStatus(
        path, problem=PathProblem.UNREADABLE, reason="Permission denied"
    )
    error = status.read_error("file")
    assert type(error) is UnreadableFileError
    assert str(error) == f"{path} cannot be read (Permission denied)"


def test_a_regular_file_is_read_whole(tmp_path: Path) -> None:
    file_path = tmp_path / "card.dat"
    file_path.write_bytes(b"ptj = 20\r\n")
    assert read_regular_file(file_path) == b"ptj = 20\r\n"
    missing_path = tmp_path / "missing.dat"
    message = f"{missing_path} does not exist"
    with pytest.raises(MissingFileError, match=f"^{re.escape(message)}$"):
        read_regular_file(missing_path)
    message = f"{tmp_path} is a directory"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        read_regular_file(tmp_path)


@pytest.mark.parametrize("read", [read_regular_file, read_text])
def test_a_link_is_read_only_where_links_are_followed(
    tmp_path: Path, read: Callable[..., bytes | str]
) -> None:
    file_path = tmp_path / "stamp.json"
    file_path.write_bytes(b"x")
    link_path = tmp_path / "link.json"
    link_path.symlink_to(file_path)
    assert read(link_path) == read(file_path)
    message = f"{link_path} is a symbolic link"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        read(link_path, follow_symlinks=False)


def test_the_text_of_a_regular_file_is_read_as_utf8(tmp_path: Path) -> None:
    file_path = tmp_path / "card.dat"
    file_path.write_bytes(b"ptj = 20\r\nptb = 0\rdrll = 0.4\n")
    assert read_text(file_path) == "ptj = 20\r\nptb = 0\rdrll = 0.4\n"
    file_path.write_bytes(b"ptj = 20\n\xff")
    message = (
        f"{file_path} is not UTF-8 text (byte 0xff at position 9: invalid start byte)"
    )
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"):
        read_text(file_path)


def test_only_a_regular_file_is_opened(tmp_path: Path) -> None:
    file_path = tmp_path / "card.dat"
    file_path.write_bytes(b"x")
    (tmp_path / "linked.dat").symlink_to(file_path)
    (tmp_path / "dangling.dat").symlink_to(tmp_path / "missing.dat")
    for path in (file_path, tmp_path / "linked.dat"):
        with open_regular_file(path) as stream:
            assert stream.read() == b"x"
    for path in (
        tmp_path / "missing.dat",
        tmp_path / "dangling.dat",
        file_path / "inside.dat",
    ):
        message = f"{path} does not exist"
        with pytest.raises(MissingFileError, match=f"^{re.escape(message)}$"):
            open_regular_file(path)
    message = f"{tmp_path} is a directory"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        open_regular_file(tmp_path)
    invalid_message = f"{tmp_path / 'card'}\0.dat is not a valid path (embedded null "
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(invalid_message)}"):
        open_regular_file(tmp_path / "card\0.dat")


@pytest.mark.parametrize("open_refuses_links", [True, False], ids=["open", "look"])
def test_a_link_at_the_path_is_refused_where_links_are_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, open_refuses_links: bool
) -> None:
    if not open_refuses_links:
        # As on Windows, which has no O_NOFOLLOW.
        monkeypatch.setattr(file_access, "_NO_FOLLOW_FLAG", 0)
    file_path = tmp_path / "stamp.json"
    file_path.write_bytes(b"x")
    (tmp_path / "linked").symlink_to(tmp_path, target_is_directory=True)
    linked_path = tmp_path / "linked" / "stamp.json"
    with open_regular_file(linked_path, follow_symlinks=False) as stream:
        assert stream.read() == b"x"
    (tmp_path / "link.json").symlink_to(file_path)
    (tmp_path / "dangling.json").symlink_to(tmp_path / "missing.json")
    for path in (tmp_path / "link.json", tmp_path / "dangling.json"):
        message = f"{path} is a symbolic link"
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
            open_regular_file(path, follow_symlinks=False)


def test_a_loop_of_links_on_the_way_is_not_taken_for_a_link_at_the_path(
    tmp_path: Path,
) -> None:
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    path = loop / "stamp.json"
    message = f"{path} cannot be read ("
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}"):
        open_regular_file(path, follow_symlinks=False)


def test_an_entry_that_cannot_be_looked_at_is_refused_where_links_are_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As on Windows, which has no O_NOFOLLOW, so the entry is looked at first.
    monkeypatch.setattr(file_access, "_NO_FOLLOW_FLAG", 0)
    file_path = tmp_path / "stamp.json"
    file_path.write_bytes(b"x")
    real_stat = os.stat

    def failing_stat(
        path: str | os.PathLike[str], *, follow_symlinks: bool = True
    ) -> os.stat_result:
        if Path(path) == file_path and not follow_symlinks:
            raise OSError(errno.EIO, os.strerror(errno.EIO), str(path))
        return real_stat(path, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(os, "stat", failing_stat)
    message = f"{file_path} cannot be read ({os.strerror(errno.EIO)})"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        open_regular_file(file_path, follow_symlinks=False)


@pytest.mark.parametrize("open_refuses_links", [True, False], ids=["open", "look"])
def test_an_open_that_fails_for_another_reason_is_refused_by_what_is_at_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, open_refuses_links: bool
) -> None:
    if not open_refuses_links:
        # As on Windows, which has no O_NOFOLLOW.
        monkeypatch.setattr(file_access, "_NO_FOLLOW_FLAG", 0)
    file_path = tmp_path / "stamp.json"
    file_path.write_bytes(b"x")
    link_path = tmp_path / "link.json"
    link_path.symlink_to(file_path)

    def failing_open(path: str | os.PathLike[str], flags: int) -> int:
        raise OSError(errno.EMFILE, os.strerror(errno.EMFILE), str(path))

    monkeypatch.setattr(os, "open", failing_open)
    message = f"{file_path} cannot be read ({os.strerror(errno.EMFILE)})"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        open_regular_file(file_path, follow_symlinks=False)
    message = f"{link_path} is a symbolic link"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        open_regular_file(link_path, follow_symlinks=False)


def test_a_read_that_fails_names_the_file(
    tmp_path: Path, fail_reads_of: Callable[[Path], str]
) -> None:
    file_path = tmp_path / "card.dat"
    file_path.write_bytes(b"ptj = 20\n")
    message = f"{file_path} cannot be read ({fail_reads_of(file_path)})"
    with open_regular_file(file_path) as stream:
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
            stream.read()
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
            stream.read(4)


def test_a_read_that_fails_after_the_file_is_replaced_keeps_its_reason(
    tmp_path: Path, fail_reads_of: Callable[[Path], str]
) -> None:
    file_path = tmp_path / "card.dat"
    file_path.write_bytes(b"ptj = 20\n")
    message = f"{file_path} cannot be read ({fail_reads_of(file_path)})"
    with open_regular_file(file_path) as stream:
        file_path.unlink()
        file_path.mkdir()
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
            stream.read()


def test_an_fstat_that_fails_names_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file_path = tmp_path / "card.dat"
    file_path.write_text("x")
    fstat_descriptors: list[int] = []

    def failing_fstat(descriptor: int) -> os.stat_result:
        fstat_descriptors.append(descriptor)
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    message = f"{file_path} cannot be read ({os.strerror(errno.EIO)})"
    with monkeypatch.context() as patch:
        patch.setattr(os, "fstat", failing_fstat)
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
            open_regular_file(file_path)
    # The descriptor is closed.
    with pytest.raises(OSError):
        os.fstat(fstat_descriptors[0])


def test_a_seek_or_tell_that_fails_names_the_file(tmp_path: Path) -> None:
    file_path = tmp_path / "card.dat"
    file_path.write_bytes(b"ptj = 20\n")
    stream = open_regular_file(file_path)
    # A descriptor closed under the stream makes the system refuse its calls.
    os.close(stream.fileno())
    message = f"{file_path} cannot be read ({os.strerror(errno.EBADF)})"
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        stream.seek(0)
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        stream.tell()
    # Closing the stream closes its descriptor a second time.
    with pytest.raises(OSError):
        stream.close()


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_file_in_a_directory_that_cannot_be_searched_cannot_be_opened(
    tmp_path: Path,
) -> None:
    file_path = tmp_path / "locked" / "card.dat"
    file_path.parent.mkdir()
    file_path.write_text("x")
    message = f"{file_path} cannot be read (Permission denied)"
    file_path.parent.chmod(0)
    try:
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
            open_regular_file(file_path)
        status = PathStatus.observe(file_path)
        assert status.describe("file") == "cannot be read (Permission denied)"
    finally:
        file_path.parent.chmod(0o755)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_named_pipe_is_refused_without_waiting_for_a_writer(tmp_path: Path) -> None:
    path = tmp_path / "card.dat"
    os.mkfifo(path)
    refusals: list[Exception] = []

    def open_pipe() -> None:
        try:
            open_regular_file(path)
        except Exception as error:
            refusals.append(error)

    opener = threading.Thread(target=open_pipe, daemon=True)
    opener.start()
    opener.join(timeout=10)
    if opener.is_alive():
        # Opening the pipe for writing and closing it ends the waiting open.
        os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))
        pytest.fail(f"Opening {path} waited for a program to write to it")
    assert [str(refusal) for refusal in refusals] == [f"{path} is a named pipe"]


def test_a_gzip_file_is_read_decompressed_and_any_other_file_as_it_is(
    tmp_path: Path,
) -> None:
    gzip_path = tmp_path / "events.lhe.gz"
    gzip_path.write_bytes(GZIP_DATA)
    plain_path = tmp_path / "events.lhe"
    plain_path.write_bytes(b"<event>\n" * 2000)
    for path in (gzip_path, plain_path):
        with open_decompressed_file(path) as stream:
            assert stream.read() == b"<event>\n" * 2000


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (b"", "it is empty"),
        (b"not gzip\n", "Not a gzipped file (b'no')"),
        (
            GZIP_DATA[: len(GZIP_DATA) // 2],
            "Compressed file ended before the end-of-stream marker was reached",
        ),
        (
            GZIP_DATA[:10] + b"\xff" + GZIP_DATA[11:],
            "Error -3 while decompressing data: invalid block type",
        ),
    ],
    ids=["empty", "not-gzip", "cut-short", "damaged"],
)
def test_gzip_data_that_is_not_valid_is_refused_when_it_is_read(
    content: bytes, problem: str, tmp_path: Path
) -> None:
    path = tmp_path / "events.lhe.gz"
    path.write_bytes(content)
    message = f"{path} is not a valid gzip file: {problem}"
    with (
        open_decompressed_file(path) as stream,
        pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"),
    ):
        stream.read()


def test_a_gzip_member_of_no_bytes_is_read_as_no_data(tmp_path: Path) -> None:
    path = tmp_path / "events.lhe.gz"
    path.write_bytes(gzip.compress(b"", mtime=0))
    with open_decompressed_file(path) as stream:
        assert stream.read() == b""


def test_a_decompressed_file_closes_the_file_that_it_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "events.lhe.gz"
    path.write_bytes(GZIP_DATA)
    file_streams = []

    def open_and_keep(path: Path) -> BufferedReader:
        file_stream = open_regular_file(path)
        file_streams.append(file_stream)
        return file_stream

    monkeypatch.setattr(file_access, "open_regular_file", open_and_keep)
    with open_decompressed_file(path) as stream:
        stream.read()
    assert [file_stream.closed for file_stream in file_streams] == [True]


def test_a_regular_file_that_may_be_run_is_an_executable_file(tmp_path: Path) -> None:
    program_path = tmp_path / "writer"
    program_path.write_text("#!/bin/sh\n")
    program_path.chmod(0o755)
    assert is_executable_file(program_path)
    assert is_executable_file(str(program_path))


def test_a_directory_or_missing_path_is_not_an_executable_file(tmp_path: Path) -> None:
    (tmp_path / "bin").mkdir()
    assert not is_executable_file(tmp_path / "bin")
    assert not is_executable_file(tmp_path / "missing")


@pytest.mark.skipif(os.name == "nt", reason="os.access ignores X_OK on Windows")
def test_a_file_that_may_not_be_run_is_not_an_executable_file(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_text("not a program\n")
    path.chmod(0o644)
    assert not is_executable_file(path)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="the system has no named pipe")
def test_a_named_pipe_is_not_an_executable_file(tmp_path: Path) -> None:
    pipe_path = tmp_path / "writer"
    os.mkfifo(pipe_path)
    pipe_path.chmod(0o755)
    assert not is_executable_file(pipe_path)
