"""Hold an exclusive lock of the operating system on a file.

The system releases a lock when the process that holds it ends, however it
ends. On Linux and macOS the lock is a ``flock`` lock
(https://man7.org/linux/man-pages/man2/flock.2.html); on Windows it is a lock
of the first byte of the file
(https://docs.python.org/3/library/msvcrt.html#msvcrt.locking). Whether a lock
excludes processes on other nodes depends on the file system.
"""

import errno
import os
import stat
import sys
from pathlib import Path

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

# Opening the file refuses a symbolic link, where the system can tell
# (https://man7.org/linux/man-pages/man2/open.2.html, O_NOFOLLOW). Elsewhere,
# as on Windows, an open may follow a link, so the entry at the path is looked
# at just before each open. The open does not wait (O_NONBLOCK), so that a FIFO
# or a device at the path is refused rather than waited for. The file is
# opened for writing, which NFS needs for an exclusive lock
# (https://man7.org/linux/man-pages/man2/flock.2.html, NOTES).
_NO_FOLLOW_FLAG = getattr(os, "O_NOFOLLOW", 0)
_NON_BLOCK_FLAG = getattr(os, "O_NONBLOCK", 0)

# The errors of msvcrt.locking when another handle holds the byte: EACCES for
# a lock that is refused at once, EDEADLK (EDEADLOCK) after its retries
# (https://learn.microsoft.com/en-us/cpp/c-runtime-library/reference/locking).
_HELD_ERRNOS = frozenset({errno.EACCES, errno.EDEADLK})


class LockingUnsupportedError(OSError):
    """The system cannot lock a file, as on a file system without locks."""


class FileLock:
    """An exclusive lock of the operating system on one file.

    One `FileLock` at a time holds the lock of a file, in any process, this
    one included. The file is created when the lock is first taken and stays
    when the lock is released, unless its holder removes it with
    :meth:`remove`. A file that :meth:`acquire` created but could not lock
    stays too, unlocked, since another process may hold it open already.

    Parameters
    ----------
    path : Path
        The file to lock. Its directory must exist.

    Attributes
    ----------
    created : bool
        Whether the call of :meth:`acquire` that took the lock created the
        file, so that a holder removes only a file of its own. It is
        ``False`` while the lock is not held.

    Examples
    --------
    >>> lock = FileLock(task_dir / "omphjc-lock")
    >>> if lock.acquire():
    ...     try:
    ...         ...  # only this process gets here
    ...     finally:
    ...         lock.release()
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.created = False
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        """Whether this object holds the lock."""
        return self._fd is not None

    def acquire(self) -> bool:
        """Take the lock without waiting, and return whether it was taken.

        Returns
        -------
        bool
            ``False`` when another process, or another `FileLock` of the file,
            holds the lock.

        Raises
        ------
        RuntimeError
            If this object already holds the lock.
        LockingUnsupportedError
            If the file cannot be locked, as on a file system without locks.
        OSError
            If the file cannot be opened or created, or is a symbolic link or
            not a regular file.
        """
        if self._fd is not None:
            raise RuntimeError(f"The lock of {self.path} is already held")
        while True:
            fd, created = _open(self.path)
            try:
                locked = _lock(fd)
                replaced = locked and _replaced(fd, self.path)
            except BaseException:
                os.close(fd)
                raise
            if locked and not replaced:
                self._fd, self.created = fd, created
                return True
            os.close(fd)
            if not locked:
                return False

    def release(self) -> None:
        """Release the lock, if this object holds it. The file stays."""
        if self._fd is None:
            return
        fd, self._fd, self.created = self._fd, None, False
        try:
            _unlock(fd)
        finally:
            os.close(fd)

    def remove(self) -> None:
        """Remove the file and release the lock that this object holds.

        On Linux and macOS the file is removed while the lock is held, and
        only while `path` still names the file that this object locked, so a
        file put in its place stays. A process waiting for the lock then takes
        the lock of the file that replaces it. Windows cannot remove a file
        that is open, and a file removed after the release could be the file
        of the next holder, so there the file stays, unlocked. The lock is
        released also when the file cannot be removed.

        Raises
        ------
        RuntimeError
            If this object does not hold the lock.
        OSError
            If the file cannot be removed.
        """
        if self._fd is None:
            raise RuntimeError(f"The lock of {self.path} is not held")
        if sys.platform == "win32":
            self.release()
            return
        try:
            if not _replaced(self._fd, self.path):
                self.path.unlink(missing_ok=True)
        finally:
            self.release()


def _open(path: Path) -> tuple[int, bool]:
    """Open `path` for its lock; return the descriptor and whether it was created.

    A symbolic link, or an entry that is not a regular file, is refused. An
    entry that disappears between the two attempts to open it is looked for
    again.
    """
    flags = os.O_RDWR | _NO_FOLLOW_FLAG | _NON_BLOCK_FLAG
    while True:
        try:
            _refuse_link(path)
            fd, created = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o666), True
        except FileExistsError:
            try:
                _refuse_link(path)
                fd, created = os.open(path, flags), False
            except FileNotFoundError:
                continue
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError(errno.EINVAL, "Not a regular file", str(path))
        except BaseException:
            os.close(fd)
            raise
        return fd, created


def _refuse_link(path: Path) -> None:
    """Refuse a symbolic link at `path` where the open cannot (no ``O_NOFOLLOW``).

    Nothing at `path` passes, as does any entry where the open refuses links.
    """
    if _NO_FOLLOW_FLAG:
        return
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return
    if stat.S_ISLNK(mode):
        raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(path))


def _lock(fd: int) -> bool:
    """Lock the open file `fd` without waiting; return ``False`` when it is held.

    Raises
    ------
    LockingUnsupportedError
        If the system cannot lock the file.
    """
    if sys.platform == "win32":
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as error:
            if error.errno in _HELD_ERRNOS:
                return False
            raise LockingUnsupportedError(error.errno, error.strerror) from None
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    except OSError as error:
        raise LockingUnsupportedError(error.errno, error.strerror) from None
    return True


def _unlock(fd: int) -> None:
    """Release the lock of the open file `fd`."""
    if sys.platform == "win32":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


def _replaced(fd: int, path: Path) -> bool:
    """Return whether `path` no longer names the open file `fd`.

    A holder that removes the file (:meth:`FileLock.remove`) leaves the lock of
    a file that has no name. A process that opened the file before it was
    removed then takes that lock, and must open the file at `path` again. On
    Windows an open file cannot be removed, so it is never replaced.
    """
    if sys.platform == "win32":
        return False
    try:
        path_status = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return True
    return not os.path.samestat(os.fstat(fd), path_status)
