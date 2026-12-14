"""Run external programs such as mg5_aMC and DelphesPythia8.

A program is started with its input closed, and its output is appended to a
log file. The program leads a process group of its own. Stopping the program
at a time limit or on an interrupt therefore also stops every process that it
started, such as MadGraph's parallel jobs.

:class:`Program` names a program and the software that provides it, finds the
program and reads the versions of that software from its
:class:`VersionSource` objects; each tool states its own programs, and a task
states the ones it starts among its software
(:class:`~omphjc.software.SoftwareDependency`).
:class:`ProgramSession` runs the programs of one run under one log and one time
limit, and measures the time and memory that the run takes.
:func:`exception_on_termination` turns the ``SIGTERM`` of a batch system into
:class:`TerminationError`, so that a run it stops is recorded.
"""

import contextlib
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from abc import ABC, abstractmethod
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from io import TextIOWrapper
from pathlib import Path
from types import FrameType, MappingProxyType
from typing import Any, ClassVar, TypeVar

from omphjc.exceptions import FileReadError, UnreadableFileError
from omphjc.file_access import open_regular_file, validate_path
from omphjc.software import SoftwareDependency, SoftwareRecord, SoftwareStatus
from omphjc.version import Version

try:
    import resource
except ImportError:  # Windows has no resource module.
    resource = None  # type: ignore[assignment]

# ru_maxrss is in bytes on macOS and in kibibytes elsewhere.
_MAXRSS_BYTES = 1 if sys.platform == "darwin" else 1024

# The soft limit on open files under an unlimited hard limit: MadGraph reads an
# unlimited soft limit as 2500 channel directories (do_combine_events,
# https://github.com/mg5amcnlo/mg5amcnlo/blob/v3.8.1/madgraph/interface/madevent_interface.py#L3913-L3914),
# so a finite one is set, macOS's OPEN_MAX from
# https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/bsd/sys/syslimits.h#L108.
_OPEN_MAX = 10240

_LOG_TAIL_LINES = 20

# The file of each program found on PATH, by the name of the program, PATH and
# the current directory, so that PATH is searched once for each.
_found_on_path: dict[tuple[str, str | None, str], Path] = {}


_ProgramT = TypeVar("_ProgramT", bound="Program")


class ProgramError(RuntimeError):
    """An external program failed, ran past its time limit or did not make its output.

    Parameters
    ----------
    message : str
        What went wrong.
    usage : ProgramUsage or None, optional
        The time and memory that the program took before it failed, or
        ``None`` when no program ran.

    Attributes
    ----------
    usage : ProgramUsage or None
    """

    def __init__(self, message: str, *, usage: "ProgramUsage | None" = None) -> None:
        super().__init__(message)
        self.usage = usage


class TerminationError(RuntimeError):
    """The process received a termination signal."""


def command_line(arguments: Sequence[str]) -> str:
    """Return `arguments` as one command that the user can copy into a shell.

    A message that tells the user what to run writes the command with this
    function. An argument that the shell would split or change, such as a
    directory with a space in its name, is quoted, so the command runs as it
    is printed. The quoting is that of the user's system: of a POSIX shell, or
    of the Windows command line.

    Parameters
    ----------
    arguments : Sequence[str]
        The program and its arguments, one string each.

    Returns
    -------
    str
        The command, with a space between its arguments.

    Examples
    --------
    On Linux and macOS:

    >>> command_line(["omphjc", "doctor", "--project-dir", "/data/my runs"])
    "omphjc doctor --project-dir '/data/my runs'"

    On Windows the directory is written ``"/data/my runs"``.
    """
    # shlex quotes for POSIX shells only, and list2cmdline follows the rules of
    # the Microsoft C runtime that Windows programs parse their arguments by
    # (https://docs.python.org/3/library/shlex.html#shlex.quote,
    # https://docs.python.org/3/library/subprocess.html#converting-an-argument-sequence-to-a-string-on-windows).
    if sys.platform == "win32":
        return subprocess.list2cmdline(arguments)
    return shlex.join(arguments)


@contextmanager
def exception_on_termination() -> Iterator[None]:
    """Raise :class:`TerminationError` on ``SIGTERM`` while the block runs.

    A batch system ends a job that exceeds its time limit with ``SIGTERM``.
    By default the signal ends the process without executing any ``finally``
    block. Raised as an exception, it stops the program that a session runs,
    and the task records the run as interrupted and leaves its files sealed.
    """

    def raise_terminated(signum: int, frame: FrameType | None) -> None:
        raise TerminationError(f"terminated by signal {signum}")

    previous = signal.signal(signal.SIGTERM, raise_terminated)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def available_cores() -> int:
    """Return the number of CPUs this process may run on.

    On Linux this is the CPU affinity of the process. A batch system such as
    Slurm restricts the affinity to the allocation of the job. On other
    platforms the number counts every CPU of the machine.
    """
    if sys.platform == "linux":
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


class RaisedOpenFileLimit:
    """Raise the soft limit on open files to the hard limit within a ``with`` block.

    Programs started in the block inherit the raised limit. When the hard
    limit is unlimited, the soft limit becomes 10240, which is macOS's
    ``OPEN_MAX``.

    The limit is left unchanged in these cases:

    - The soft limit is already that high or unlimited.
    - The system refuses the change.
    - The platform has no resource limits.
    """

    def __init__(self) -> None:
        self._replaced: tuple[int, int] | None = None

    def __enter__(self) -> None:
        if resource is None:
            return
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        target = _OPEN_MAX if hard == resource.RLIM_INFINITY else hard
        # RLIM_INFINITY is -1 on Linux, so it is compared for equality.
        if soft != resource.RLIM_INFINITY and soft < target:
            with contextlib.suppress(ValueError, OSError):
                resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
                self._replaced = (soft, hard)

    def __exit__(self, *exc_info: object) -> None:
        if self._replaced is not None:
            resource.setrlimit(resource.RLIMIT_NOFILE, self._replaced)
            self._replaced = None


def _is_executable_file(path: str | Path) -> bool:
    """Return whether `path` leads to a regular file that this process may run.

    :func:`shutil.which` also accepts an entry that is not a regular file,
    such as a named pipe.
    """
    return os.path.isfile(path) and os.access(path, os.X_OK)


@dataclass(frozen=True)
class VersionSource(ABC):
    """A place where an installation states the versions of the software it holds.

    A subclass reads one such place, such as a file that an installation of
    MadGraph keeps. A :class:`Program` reads the sources that it names in
    turn (:meth:`Program.versions`).
    """

    @abstractmethod
    def read_versions(self, program_path: Path) -> dict[str, str]:
        """Return the text of each version stated for the program at `program_path`.

        The texts are keyed by the name of the software. The mapping is empty
        when the installation of the program states no version in this place,
        or when the place cannot be read.
        """


@dataclass(frozen=True)
class Program(SoftwareDependency):
    """A program that a task runs, and the software that provides it.

    An object finds the program (:meth:`find`) and reads the versions of the
    software that it runs (:meth:`versions`) from its `version_sources`.

    Parameters
    ----------
    name : str
        The name of the program on PATH, such as ``"DelphesROOT"``.
    software : str
        The software that provides the program, such as ``"Delphes"``.
    installation : str
        How to install the software: a command, such as
        ``"conda install -c conda-forge delphes"``, or the page to download it
        from.
    version_sources : tuple of VersionSource, optional
        The places where an installation of the program states the versions
        of its software, read in turn. Empty by default, and given only by
        keyword.
    required : bool, optional
        Whether a run of a task that uses the program is refused without it.
        Defaults to ``True``, and given only by keyword.
    track_version : bool, optional
        Whether a run records the versions of the software of the program.
        Defaults to ``True``, and given only by keyword.
    """

    kind: ClassVar[str] = "program"
    absence: ClassVar[str] = "not on PATH"

    name: str
    software: str
    installation: str
    version_sources: tuple[VersionSource, ...] = field(default=(), kw_only=True)

    @classmethod
    def combined(cls: type[_ProgramT], dependencies: Sequence[_ProgramT]) -> _ProgramT:
        """Return one declaration that stands for `dependencies`, of one program.

        It is that of :meth:`SoftwareDependency.combined`, reading the
        versions from the sources of every declaration, in turn.
        """
        program = super().combined(dependencies)
        sources: list[VersionSource] = []
        for dependency in dependencies:
            for source in dependency.version_sources:
                # Compared by equality, since a source need not be hashable.
                if source not in sources:
                    sources.append(source)
        return replace(program, version_sources=tuple(sources))

    def find(self, program_path: Path | None = None) -> Path | None:
        """Return the file of the program, or ``None`` when it is not on PATH.

        The file is `program_path` when that is given, and the program of this
        name on PATH otherwise (:func:`shutil.which`). Either way it must be a
        regular file that may be run. It is returned as an absolute path: a
        relative path, given or on PATH, is relative to the current directory,
        and a ``..`` is kept, since it may follow a symbolic link. PATH is
        searched once in the lifetime of the process for each PATH and current
        directory, and again only when the file found is no longer one that
        may be run.

        Raises
        ------
        MissingFileError
            If nothing is at `program_path`.
        UnreadableFileError
            If `program_path` is not a regular file that may be run, such as
            a directory or a file that is not executable, or cannot be looked
            at.
        """
        if program_path is not None:
            program_path = program_path.absolute()
            found = shutil.which(str(program_path))
            if found is None or not _is_executable_file(found):
                validate_path(program_path, "file")
                # shutil.which also refuses a file on Windows whose extension
                # is not in PATHEXT.
                raise UnreadableFileError(program_path, "is not an executable file")
            return Path(found)
        search_path, working_dir = os.environ.get("PATH"), os.getcwd()
        key = (self.name, search_path, working_dir)
        cached = _found_on_path.get(key)
        if cached is not None and _is_executable_file(cached):
            return cached
        found = shutil.which(self.name, path=search_path)
        if found is None or not _is_executable_file(found):
            return None
        _found_on_path[key] = Path(working_dir, found)
        return _found_on_path[key]

    def versions(self, program_path: Path) -> dict[str, Version]:
        """Return the version of each software that the program at `program_path` runs.

        The versions are keyed by the name of the software, as in
        ``{"Delphes": Version("3.5.1"), "Pythia 8": Version("8.312")}``. They
        are read at each call, without running the program, from the
        `version_sources` in turn. The first source that states a valid
        version of a software gives it; a text that is not a version, such as
        an empty one, is passed over, and so is a source that cannot be read.
        The mapping may be empty.
        """
        program_path = program_path.absolute()
        versions: dict[str, Version] = {}
        for source in self.version_sources:
            try:
                texts = source.read_versions(program_path)
            except (OSError, ValueError):
                continue
            for software, text in texts.items():
                if software not in versions:
                    with contextlib.suppress(ValueError):
                        versions[software] = Version(text)
        return versions

    def find_installed(self, path: Path | None = None) -> SoftwareRecord:
        """Return the record of the file of the program and the versions of its software.

        The file is found as :meth:`find` finds it, and the versions are
        those of :meth:`versions`, unless the versions are not tracked. The
        record is of a missing program when it is not on PATH.

        Raises
        ------
        FileReadError
            If `path` is not a regular file that may be run.
        """
        program_file = self.find(path)
        if program_file is None:
            return self.record(SoftwareStatus.MISSING)
        versions = None
        if self.track_version:
            versions = {
                software: str(version)
                for software, version in self.versions(program_file).items()
            }
        return self.record(
            SoftwareStatus.FOUND, path=str(program_file), versions=versions
        )

    def remedy(self, path_option: str | None = None) -> str:
        """Return how to install the software of the program, or give its path.

        Without `path_option`, the sentence says to put the program on PATH.
        """
        install = f"Install {self.software} ({self.installation}), or"
        if path_option is None:
            return f"{install} put {self.name} on PATH."
        return f"{install} give the path of {self.name} with {path_option}."


@dataclass(frozen=True)
class ProgramUsage:
    """The time and memory that one run of an external program took.

    Parameters
    ----------
    wall_seconds : float
        Time from the program's start to its exit.
    cpu_seconds : float or None
        User and system CPU time of the program and of every process that
        the program waited for. MadGraph's parallel jobs are therefore
        counted. It is ``None`` on a platform that does not report it.
    peak_memory_mib : float or None
        Peak resident memory, in MiB, of the largest process that this Python
        process has waited for so far. That process may belong to this
        program or to a program started earlier. It is ``None`` on a
        platform that does not report it.
    """

    wall_seconds: float
    cpu_seconds: float | None
    peak_memory_mib: float | None

    def combined_with(self, other: "ProgramUsage") -> "ProgramUsage":
        """Return the usage of this run and `other` together."""
        cpu = (
            None
            if self.cpu_seconds is None or other.cpu_seconds is None
            else self.cpu_seconds + other.cpu_seconds
        )
        memories = [
            m for m in (self.peak_memory_mib, other.peak_memory_mib) if m is not None
        ]
        return ProgramUsage(
            wall_seconds=self.wall_seconds + other.wall_seconds,
            cpu_seconds=cpu,
            peak_memory_mib=max(memories) if memories else None,
        )

    @classmethod
    def since(
        cls, started: float, children_before: tuple[float, int] | None
    ) -> "ProgramUsage":
        """Return the usage of a program that started at `started` and has ended.

        Parameters
        ----------
        started : float
            The :func:`time.monotonic` value at the start of the program.
        children_before : tuple of float and int, or None
            The CPU seconds and the peak resident size of the child processes
            at the start of the program. It is ``None`` on a platform that
            does not report them.
        """
        wall = time.monotonic() - started
        after = _children_usage()
        if children_before is None or after is None:
            return cls(wall_seconds=wall, cpu_seconds=None, peak_memory_mib=None)
        return cls(
            wall_seconds=wall,
            cpu_seconds=after[0] - children_before[0],
            peak_memory_mib=after[1] * _MAXRSS_BYTES / 2**20,
        )

    def as_record(self) -> dict[str, float]:
        """Return the wall time, CPU time and peak memory as values for a record.

        A value that is unknown is left out.
        """
        record = {"wall_seconds": round(self.wall_seconds, 3)}
        if self.cpu_seconds is not None:
            record["cpu_seconds"] = round(self.cpu_seconds, 3)
        if self.peak_memory_mib is not None:
            record["peak_memory_mib"] = round(self.peak_memory_mib, 1)
        return record


def _children_usage() -> tuple[float, int] | None:
    """Return the CPU seconds and the peak resident size of the child processes.

    The values cover every process that this process has waited for so far.
    """
    if resource is None:
        return None
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime, usage.ru_maxrss


def stop_process(process: subprocess.Popen[Any]) -> None:
    """Kill `process` and reap it.

    When `process` leads a process group, every process of the group is
    killed too. A process started with ``start_new_session=True`` leads its
    own group, and the group holds the processes that it started.
    :meth:`ProgramSession.run` starts its program in this way.
    """
    # A group whose ID is the PID of a living process is that process's own.
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.kill()
    process.wait()


def read_log(log_path: Path) -> str:
    """Return the text of the log at `log_path`.

    A byte that is not UTF-8 is replaced, and each end of a line is read as
    ``"\\n"``.

    Raises
    ------
    FileReadError
        If the log cannot be read.
    """
    stream = TextIOWrapper(
        open_regular_file(log_path), encoding="utf-8", errors="replace"
    )
    with stream:
        return stream.read()


def log_tail(log_path: Path, lines: int = _LOG_TAIL_LINES) -> str:
    """Return the last `lines` lines of `log_path`, headed by its path.

    A log that cannot be read is said so in place of its lines, so that the
    failure which the lines are added to is still reported.
    """
    try:
        text = read_log(log_path).splitlines()
    except FileReadError as error:
        return f"The log cannot be shown: {error}"
    return f"Last lines of {log_path}:\n" + "\n".join(text[-lines:])


class ProgramSession:
    """The programs of one run, which share a directory, a log and a time limit.

    The programs run only inside an :meth:`opened` block. The time limit and
    the wall time of the session both count from the start of the block.

    Parameters
    ----------
    cwd : Path
        The directory the programs run in.
    log_path : Path
        The file the programs append their output to.
    program_paths : Mapping[str, Path] or None, optional
        The file of each program that the run starts, by its name in the
        software of the task, as the run recorded it. None by default.

    Attributes
    ----------
    cwd : Path
    log_path : Path
    program_paths : Mapping[str, Path]
        Read-only.
    """

    def __init__(
        self,
        cwd: Path,
        log_path: Path,
        *,
        program_paths: Mapping[str, Path] | None = None,
    ) -> None:
        self.cwd = cwd
        self.log_path = log_path
        self.program_paths: Mapping[str, Path] = MappingProxyType(
            dict(program_paths or {})
        )
        self._programs_usage = ProgramUsage(
            wall_seconds=0.0, cpu_seconds=0.0, peak_memory_mib=None
        )
        self._deadline: float | None = None
        self._opened_at: float | None = None
        self._wall_seconds = 0.0
        self._log_written = False

    @property
    def usage(self) -> ProgramUsage:
        """The time and memory that the session has taken so far.

        - The wall time is that of the :meth:`opened` block. It is counted up
          to now while the block is open, and up to the end of the block
          afterwards. It includes the time between the programs.
        - The CPU time and the peak memory are those of the programs.
        """
        wall_seconds = self._wall_seconds
        if self._opened_at is not None:
            wall_seconds = time.monotonic() - self._opened_at
        return replace(self._programs_usage, wall_seconds=wall_seconds)

    @contextmanager
    def opened(self, timeout: float | None = None) -> Iterator[None]:
        """Let the programs run in the block, within `timeout` seconds of its start.

        Parameters
        ----------
        timeout : float or None, optional
            Seconds the programs of the block may take together. ``None`` sets
            no limit.

        Raises
        ------
        ValueError
            If `timeout` is not positive.
        """
        if timeout is not None and timeout <= 0:
            raise ValueError(f"timeout must be positive, got {timeout}")
        opened_at = time.monotonic()
        self._deadline = None if timeout is None else opened_at + timeout
        self._opened_at = opened_at
        try:
            yield
        finally:
            self._wall_seconds = time.monotonic() - opened_at
            self._opened_at = None

    def run(
        self, command: Sequence[str | os.PathLike[str]], *, failure_message: str
    ) -> None:
        """Run `command` in :attr:`cwd`, appending its output to the log.

        A line that names the command goes to the log before the output. The
        CPU time and peak memory of the program are added to :attr:`usage`
        when it ends, fails or is stopped.

        Parameters
        ----------
        command : sequence of str or path-like
            The program and its arguments.
        failure_message : str
            How a failure is described, for example
            ``"MadGraph failed running launch.mg5"``. What went wrong
            follows it.

        Raises
        ------
        RuntimeError
            If the call is not inside :meth:`opened`.
        ProgramError
            If the program exits with a failing status or is still running at
            the time limit. The message ends with the last lines of the log,
            and the error holds the usage of the program.
        BaseException
            Whatever interrupted the run, such as a :class:`KeyboardInterrupt`.
            The program and every process it started are stopped first.
        """
        if self._opened_at is None:
            raise RuntimeError(
                f"A program in {self.cwd} runs only inside an opened session"
            )
        timeout = (
            None
            if self._deadline is None
            else max(self._deadline - time.monotonic(), 0.0)
        )
        arguments = [os.fspath(part) for part in command]
        name = Path(arguments[0]).name
        with self.log_path.open("a", encoding="utf-8") as stream:
            self._log_written = True
            stream.write(f"$ {shlex.join(arguments)}\n")
            stream.flush()
            started = time.monotonic()
            children_before = _children_usage()
            process = subprocess.Popen(
                arguments,
                cwd=self.cwd,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            ended_in_time = False
            try:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=timeout)
                    ended_in_time = True
            finally:
                # At the time limit or on an interruption, the processes of the
                # program are stopped, even when the program itself has just
                # ended: a KeyboardInterrupt lets wait() reap it first.
                if not ended_in_time:
                    stop_process(process)
                usage = ProgramUsage.since(started, children_before)
                self._programs_usage = self._programs_usage.combined_with(usage)
        if ended_in_time and process.returncode == 0:
            return
        problem = (
            f"{name} exited with status {process.returncode}"
            if ended_in_time
            else f"{name} was stopped at the time limit"
        )
        raise ProgramError(
            f"{failure_message}: {problem}\n{log_tail(self.log_path)}", usage=usage
        )

    def add_log_tail(self, message: str) -> str:
        """Return `message` followed by the last lines of the log.

        The message is returned as it is when no program of the session has
        run, since the log is written by the programs.
        """
        if not self._log_written:
            return message
        return f"{message}\n{log_tail(self.log_path)}"

    def make_error(self, message: str) -> ProgramError:
        """Return an error with `message` and the last lines of the log."""
        return ProgramError(self.add_log_tail(message))
