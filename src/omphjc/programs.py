"""Run external programs such as MadGraph and DelphesPythia8.

A program is started with its input closed, and its output is appended to a
log file. The program leads a process group of its own. Stopping the program
at a time limit or on an interrupt therefore also stops every process that it
started, such as MadGraph's parallel jobs.

:class:`Program` names a program and the software that provides it, and the
programs that the tasks run are listed here: :data:`MG5_AMC`,
:data:`DELPHES_PYTHIA8` and :data:`DELPHES_ROOT`.
:func:`run_program` runs one program. :class:`ProgramSession` runs the
programs of one run under one log and one time limit, and measures the time
and memory that the run takes.
"""

import contextlib
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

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

    Parameters
    ----------
    enabled : bool, optional
        Whether to raise the limit. When false, the limit is left unchanged
        in the block.
    """

    def __init__(self, *, enabled: bool = True) -> None:
        self.enabled = enabled
        self._replaced: tuple[int, int] | None = None

    def __enter__(self) -> None:
        if not self.enabled or resource is None:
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


@dataclass(frozen=True)
class Program:
    """A program that a task runs, and the software that provides it.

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
    """

    name: str
    software: str
    installation: str


# conda-forge builds Delphes with Pythia 8, so its package provides both programs
# of Delphes (https://anaconda.org/conda-forge/delphes). MadGraph is not there at
# the version omphjc needs (https://anaconda.org/conda-forge/mg5amcnlo stops at
# 3.5.7), so it comes from its own release.
_DELPHES_INSTALLATION = "conda install -c conda-forge delphes"

MG5_AMC = Program(
    name="mg5_aMC",
    software="MadGraph5_aMC@NLO",
    installation="https://launchpad.net/mg5amcnlo",
)
"""MadGraph's program, which generates the events."""

DELPHES_PYTHIA8 = Program(
    name="DelphesPythia8",
    software="Delphes built with Pythia 8",
    installation=_DELPHES_INSTALLATION,
)
"""Showers events with Pythia 8 and writes them with a Delphes card."""

DELPHES_ROOT = Program(
    name="DelphesROOT", software="Delphes", installation=_DELPHES_INSTALLATION
)
"""Runs the detector card of Delphes on events in a ROOT file."""


def find_program(program: str, program_path: Path | None, *, description: str) -> Path:
    """Return `program_path`, or the file of `program` on PATH when no path is given.

    Parameters
    ----------
    program : str
        The program's name on PATH.
    program_path : Path or None
        The program file to use instead of the one on PATH.
    description : str
        How the program is called in messages, for example
        ``"MadGraph's bin/mg5_aMC"``.

    Raises
    ------
    FileNotFoundError
        If `program_path` is not a file, or none is given and PATH has no
        `program`.
    """
    if program_path is not None:
        if not program_path.is_file():
            raise FileNotFoundError(f"{description} {str(program_path)!r} not found")
        return program_path
    found = shutil.which(program)
    if found is None:
        raise FileNotFoundError(
            f"{program} is not on PATH; give the path of {description}"
        )
    return Path(found)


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


def run_program(
    command: Sequence[str | os.PathLike[str]],
    *,
    cwd: Path,
    log_path: Path,
    timeout: float | None = None,
    on_interrupt: Callable[[ProgramUsage], None] | None = None,
) -> ProgramUsage:
    """Run `command` in `cwd` and append its output to `log_path`.

    A line that names the command is appended to the log before the output.

    Parameters
    ----------
    command : sequence of str or path-like
        The program and its arguments.
    cwd : Path
        Directory the program runs in.
    log_path : Path
        File that receives the program's standard output and error.
    timeout : float or None, optional
        Seconds the program may take. ``None`` sets no limit. At the limit,
        the program and every process it started are stopped.
    on_interrupt : callable or None, optional
        Called with the usage of the program when an interruption, such as a
        :class:`KeyboardInterrupt`, stops it, before the interruption is
        raised again. It is not called when the program never started.

    Returns
    -------
    ProgramUsage
        The wall time, CPU time and peak memory of the run.

    Raises
    ------
    ValueError
        If `timeout` is negative.
    ProgramError
        If the program exits with a failing status or is still active at the
        time limit. The message ends with the last lines of `log_path`, and
        the error holds the usage of the program.
    """
    if timeout is not None and timeout < 0:
        raise ValueError(f"timeout must not be negative, got {timeout}")
    arguments = [os.fspath(part) for part in command]
    name = Path(arguments[0]).name
    started = time.monotonic()
    before = _children_usage()
    with log_path.open("a", encoding="utf-8") as stream:
        stream.write(f"$ {shlex.join(arguments)}\n")
        stream.flush()
        process = subprocess.Popen(
            arguments,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            returncode = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            stop_process(process)
            raise ProgramError(
                f"{name} was stopped at the time limit\n{log_tail(log_path)}",
                usage=ProgramUsage.since(started, before),
            ) from None
        except BaseException:
            stop_process(process)
            if on_interrupt is not None:
                on_interrupt(ProgramUsage.since(started, before))
            raise
    usage = ProgramUsage.since(started, before)
    if returncode != 0:
        raise ProgramError(
            f"{name} exited with status {returncode}\n{log_tail(log_path)}",
            usage=usage,
        )
    return usage


def stop_process(process: subprocess.Popen[Any]) -> None:
    """Kill `process` and reap it.

    When `process` leads a process group, every process of the group is
    killed too. A process started with ``start_new_session=True`` leads its
    own group, and the group holds the processes that it started.
    :func:`run_program` starts its program in this way.
    """
    # A group whose ID is the PID of a living process is that process's own.
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.kill()
    process.wait()


def log_tail(log_path: Path, lines: int = _LOG_TAIL_LINES) -> str:
    """Return the last `lines` lines of `log_path`, headed by its path."""
    text = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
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

    Attributes
    ----------
    cwd : Path
    log_path : Path
    """

    def __init__(self, cwd: Path, log_path: Path) -> None:
        self.cwd = cwd
        self.log_path = log_path
        self._programs_usage = ProgramUsage(
            wall_seconds=0.0, cpu_seconds=0.0, peak_memory_mib=None
        )
        self._deadline: float | None = None
        self._opened_at: float | None = None
        self._wall_seconds = 0.0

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
    ) -> ProgramUsage:
        """Run `command` in :attr:`cwd`, appending its output to the log.

        Parameters
        ----------
        command : sequence of str or path-like
            The program and its arguments.
        failure_message : str
            How a failure is described, for example
            ``"MadGraph failed running launch.mg5"``. The error of the
            program follows it.

        Returns
        -------
        ProgramUsage
            Wall time, CPU time and peak memory of this program. Its CPU time
            and peak memory are also added to :attr:`usage`.

        Raises
        ------
        RuntimeError
            If the call is not inside :meth:`opened`.
        ProgramError
            If the program exits with a failing status or is still running at
            the time limit. The CPU time and peak memory of a program that
            failed are added to :attr:`usage`.
        BaseException
            Whatever interrupted the run, such as a :class:`KeyboardInterrupt`.
            A program that it stopped has its CPU time and peak memory added
            to :attr:`usage`.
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
        try:
            usage = run_program(
                command,
                cwd=self.cwd,
                log_path=self.log_path,
                timeout=timeout,
                on_interrupt=self._add_usage,
            )
        except ProgramError as error:
            if error.usage is not None:
                self._add_usage(error.usage)
            raise ProgramError(
                f"{failure_message}: {error}", usage=error.usage
            ) from error
        self._add_usage(usage)
        return usage

    def _add_usage(self, usage: ProgramUsage) -> None:
        """Add the CPU time and peak memory of a program to :attr:`usage`."""
        self._programs_usage = self._programs_usage.combined_with(usage)

    def make_error(self, message: str) -> ProgramError:
        """Return an error with `message` and the last lines of the log."""
        return ProgramError(f"{message}\n{log_tail(self.log_path)}")
