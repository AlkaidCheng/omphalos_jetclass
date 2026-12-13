"""A heartbeat: a file touched at a fixed interval while a block of code runs.

The modification time of the file says when the process running the block was
last alive (:class:`Heartbeat`). A process that was killed, or whose node
failed, stops touching it, and its heartbeat becomes overdue
(:meth:`Heartbeat.is_overdue`). Only the modification time is read, so any
node that shares the file system can tell.
"""

import os
import threading
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType

from omphjc.file_access import validated_stat
from omphjc.numeric import require_number

# The defaults are those of PanDA's heartbeat. Its pilot reports every
# 1800 s (https://github.com/PanDAWMS/pilot3/blob/3a5fa7cddb910895ef39cdda1abf3b93675a07d2/pilot/util/default.cfg#L66-L70),
# and its server fails a job that has not reported for 2 h
# (https://github.com/PanDAWMS/panda-server/blob/88de65c7ef8d028b1d9e16e728ef6b1b260a1378/pandaserver/daemons/scripts/copyArchive.py#L286-L291).
HEARTBEAT_INTERVAL_SECONDS = 1800
"""The default time between two touches of a heartbeat file (PanDA's pilot)."""

LOST_AFTER_SECONDS = 7200
"""The default time after its last touch at which a heartbeat is overdue
(PanDA's server)."""

LOST_AFTER_INTERVALS = 4
"""The number of its intervals after which a heartbeat is overdue, where that
is longer than the limit: the ratio of PanDA's two values."""

# A touch changes the time of a symbolic link itself, not of what it leads to,
# where os.utime can (https://docs.python.org/3/library/os.html#os.utime). On
# Windows it cannot, and a link put at the path after it was looked at is
# followed.
_UTIME_MUST_FOLLOW_LINKS = os.utime not in os.supports_follow_symlinks


class Heartbeat:
    """Touch a file at a fixed interval while a block of code runs.

    When the block is entered, the file is touched, and created empty if it
    is missing. A thread then touches it again at each interval until the
    block ends or raises, when the thread is stopped at once and joined. The
    file stays, with the time of its last touch::

        with Heartbeat(path, interval_seconds=1800, log_path=log_path):
            programs.run(command, failure_message="Pythia failed")

    A touch that fails is tried again at the next interval, with a line in
    the log. The block goes on. A symbolic link or a directory at `path`
    fails in the same way, and nothing that a link leads to is touched.

    Parameters
    ----------
    path : Path
        The file to touch.
    interval_seconds : float
        The time between two touches (:meth:`validate_interval`).
    log_path : Path
        The log that each failed touch is reported to.

    Raises
    ------
    TypeError
        If `interval_seconds` is not a number.
    ValueError
        If `interval_seconds` is not an interval that a thread can wait.
    RuntimeError
        On entering, if the heartbeat is running already.
    """

    def __init__(self, path: Path, interval_seconds: float, log_path: Path) -> None:
        self.path = path
        self.interval_seconds = self.validate_interval(interval_seconds)
        self.log_path = log_path
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "Heartbeat":
        if self._thread is not None:
            raise RuntimeError(f"The heartbeat of {self.path} is running already")
        self._stopped.clear()
        try:
            self._touch()
            self._thread = threading.Thread(
                target=self._beat, name=f"heartbeat of {self.path}", daemon=True
            )
            self._thread.start()
        except BaseException:
            self._stop()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._stop()

    @staticmethod
    def validate_interval(
        interval_seconds: object, *, what: str = "The interval of a heartbeat"
    ) -> float:
        """Return `interval_seconds` as a float, if it can be the interval of a heartbeat.

        An interval is a finite positive number of seconds that a thread can
        wait (:data:`threading.TIMEOUT_MAX`). A bool is not a number.

        Parameters
        ----------
        interval_seconds : object
            The value to validate.
        what : str, optional
            What the value is, which starts the message of a refusal, such as
            the name of the setting that gives it.

        Raises
        ------
        TypeError
            If `interval_seconds` is not a number.
        ValueError
            If `interval_seconds` is not finite and positive, or longer than
            a thread can wait.
        """
        seconds = require_number(interval_seconds, what=what, positive=True)
        if seconds > threading.TIMEOUT_MAX:
            raise ValueError(
                f"{what} must be at most {threading.TIMEOUT_MAX:.0f} seconds, got "
                f"{interval_seconds!r}"
            )
        return seconds

    @staticmethod
    def last_beat(path: Path) -> datetime | None:
        """Return the time of the last touch of the heartbeat file `path`, in UTC.

        It is the modification time of the file, or ``None`` when nothing is
        at `path`. A symbolic link is not followed. The kind of the entry and
        its time are read with one look at the path.

        Raises
        ------
        UnreadableFileError
            If `path` is not a regular file, or cannot be looked at.
        """
        status = validated_stat(path, "file", required=False, follow_symlinks=False)
        if status is None:
            return None
        return datetime.fromtimestamp(status.st_mtime, timezone.utc)

    @staticmethod
    def is_overdue(
        last_beat: datetime,
        interval_seconds: float,
        lost_after_seconds: float = LOST_AFTER_SECONDS,
    ) -> bool:
        """Return whether a heartbeat last touched at `last_beat` is overdue now.

        It is overdue when it is older than `lost_after_seconds`, or than
        :data:`LOST_AFTER_INTERVALS` of its intervals, where that is longer. A
        heartbeat with a long interval is then not overdue between two touches.

        Parameters
        ----------
        last_beat : datetime
            The time of the last touch, with its time zone (:meth:`last_beat`).
        interval_seconds : float
            The interval of the heartbeat.
        lost_after_seconds : float, optional
            The time after the last touch at which any heartbeat is overdue.

        Returns
        -------
        bool
            Whether the heartbeat is overdue.
        """
        limit = max(lost_after_seconds, LOST_AFTER_INTERVALS * interval_seconds)
        silence = datetime.now(timezone.utc) - last_beat
        return silence.total_seconds() > limit

    def _stop(self) -> None:
        """Stop the thread that touches the file, and wait for it to end."""
        self._stopped.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join()
        self._thread = None

    def _beat(self) -> None:
        """Touch the file at each interval until the block ends."""
        while not self._stopped.wait(self.interval_seconds):
            self._touch()

    def _touch(self) -> None:
        """Touch the file, or create it when nothing is there; report a failure to the log.

        An entry that :meth:`last_beat` refuses, such as a symbolic link or a
        directory, is refused in the same way.
        """
        try:
            if validated_stat(self.path, "file", required=False, follow_symlinks=False):
                os.utime(self.path, follow_symlinks=_UTIME_MUST_FOLLOW_LINKS)
            else:
                # On Linux and macOS an exclusive creation does not follow a
                # link (https://pubs.opengroup.org/onlinepubs/9699919799/functions/open.html,
                # O_EXCL). On Windows it may follow one put at the path after
                # the look above.
                self.path.touch(exist_ok=False)
        except OSError as error:
            line = (
                f"omphjc: the heartbeat file {self.path} cannot be touched "
                f"({error.strerror or error}); it is touched again in "
                f"{self.interval_seconds:g} seconds\n"
            )
            # A log that cannot be written either leaves nothing to report to.
            with suppress(OSError), self.log_path.open("a", encoding="utf-8") as log:
                log.write(line)
