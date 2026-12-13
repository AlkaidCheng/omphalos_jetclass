import errno
import os
import subprocess
import sys
from pathlib import Path

import pytest

import omphjc.file_lock as file_lock_module
from omphjc.file_lock import FileLock, LockingUnsupportedError

# A process that takes the lock of the file that its argument names, prints
# whether it holds it, and waits until it is killed.
_HOLDER = """
import sys
from pathlib import Path
from omphjc.file_lock import FileLock
print(FileLock(Path(sys.argv[1])).acquire(), flush=True)
sys.stdin.read()
"""

MOVES_AN_OPEN_FILE = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows cannot move or remove an open file"
)


def test_one_lock_of_a_file_holds_it_at_a_time(tmp_path: Path) -> None:
    lock_path = tmp_path / "lock"
    first, second = FileLock(lock_path), FileLock(lock_path)
    assert first.acquire() and first.held
    assert not second.acquire() and not second.held
    with pytest.raises(RuntimeError, match="is already held"):
        first.acquire()
    first.release()
    assert lock_path.is_file()
    assert second.acquire()
    second.release()
    second.release()


def test_a_lock_is_released_when_the_process_that_holds_it_is_killed(
    tmp_path: Path,
) -> None:
    lock_path = tmp_path / "lock"
    lock = FileLock(lock_path)
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(lock_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline() == "True\n"
        assert not lock.acquire()
    finally:
        holder.kill()
        holder.wait()
    assert lock.acquire()
    lock.release()


def test_a_lock_tells_whether_it_created_its_file(tmp_path: Path) -> None:
    lock_path = tmp_path / "lock"
    first, second = FileLock(lock_path), FileLock(lock_path)
    assert first.acquire() and first.created
    first.release()
    assert not first.created
    assert second.acquire() and not second.created
    second.release()


def test_a_removed_lock_leaves_no_file_where_an_open_file_can_be_removed(
    tmp_path: Path,
) -> None:
    lock = FileLock(tmp_path / "lock")
    assert lock.acquire()
    lock.remove()
    assert not lock.held
    assert (tmp_path / "lock").exists() is (sys.platform == "win32")
    with pytest.raises(RuntimeError, match="is not held"):
        lock.remove()


@MOVES_AN_OPEN_FILE
def test_a_lock_taken_on_a_removed_file_is_taken_on_the_file_at_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path = tmp_path / "lock"
    holder = FileLock(lock_path)
    assert holder.acquire()
    lock_file = file_lock_module._lock

    def lock_after_the_holder_removed_the_file(fd: int) -> bool:
        if holder.held:
            holder.remove()
        return lock_file(fd)

    monkeypatch.setattr(
        file_lock_module, "_lock", lock_after_the_holder_removed_the_file
    )
    waiting = FileLock(lock_path)
    assert waiting.acquire()
    assert lock_path.is_file()
    assert not FileLock(lock_path).acquire()
    waiting.release()


def test_a_file_that_cannot_be_locked_is_refused_and_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*args: object) -> None:
        raise OSError(errno.ENOLCK, os.strerror(errno.ENOLCK))

    if sys.platform == "win32":
        monkeypatch.setattr(file_lock_module.msvcrt, "locking", refused)
    else:
        monkeypatch.setattr(file_lock_module.fcntl, "flock", refused)
    lock_path = tmp_path / "lock"
    lock = FileLock(lock_path)
    with pytest.raises(LockingUnsupportedError, match=os.strerror(errno.ENOLCK)):
        lock.acquire()
    assert not lock.held
    assert lock_path.is_file()


def test_a_lock_interrupted_after_creating_its_file_leaves_the_file_to_its_holder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path = tmp_path / "lock"
    holder = FileLock(lock_path)
    lock_file = file_lock_module._lock

    def interrupted_after_another_lock_took_the_file(fd: int) -> bool:
        monkeypatch.setattr(file_lock_module, "_lock", lock_file)
        assert holder.acquire()
        raise KeyboardInterrupt

    monkeypatch.setattr(
        file_lock_module, "_lock", interrupted_after_another_lock_took_the_file
    )
    with pytest.raises(KeyboardInterrupt):
        FileLock(lock_path).acquire()
    assert not holder.created
    assert not FileLock(lock_path).acquire()
    holder.release()


@MOVES_AN_OPEN_FILE
def test_a_removed_lock_keeps_a_file_put_in_its_place(tmp_path: Path) -> None:
    lock_path = tmp_path / "lock"
    lock = FileLock(lock_path)
    assert lock.acquire()
    lock_path.rename(tmp_path / "moved")
    lock_path.write_text("other")
    lock.remove()
    assert not lock.held
    assert lock_path.read_text() == "other"


@MOVES_AN_OPEN_FILE
def test_a_removed_lock_whose_file_is_gone_already_is_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path = tmp_path / "lock"
    lock = FileLock(lock_path)
    assert lock.acquire()
    replaced = file_lock_module._replaced

    def removed_by_another_process(fd: int, path: Path) -> bool:
        is_replaced = replaced(fd, path)
        path.unlink()
        return is_replaced

    monkeypatch.setattr(file_lock_module, "_replaced", removed_by_another_process)
    lock.remove()
    assert not lock.held
    assert not lock_path.exists()


@pytest.mark.skipif(
    sys.platform == "win32", reason="a symbolic link needs a privilege on Windows"
)
@pytest.mark.parametrize("no_follow", [True, False], ids=["no-follow", "lstat"])
def test_a_lock_refuses_a_symbolic_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_follow: bool
) -> None:
    if not no_follow:
        # Without O_NOFOLLOW, as on Windows, an open may follow the link, even
        # one that creates a file exclusively.
        open_file = os.open

        def open_following_links(path: Path, flags: int, mode: int = 0o777) -> int:
            return open_file(os.path.realpath(path), flags, mode)

        monkeypatch.setattr(file_lock_module, "_NO_FOLLOW_FLAG", 0)
        monkeypatch.setattr(file_lock_module.os, "open", open_following_links)
    (tmp_path / "lock").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError):
        FileLock(tmp_path / "lock").acquire()
    assert not (tmp_path / "elsewhere").exists()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")
def test_a_lock_refuses_an_entry_that_is_not_a_regular_file(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "lock")
    with pytest.raises(OSError, match="Not a regular file"):
        FileLock(tmp_path / "lock").acquire()
