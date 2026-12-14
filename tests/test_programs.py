import contextlib
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from omphjc import programs
from omphjc.exceptions import FileReadError, MissingFileError, UnreadableFileError
from omphjc.programs import (
    Program,
    ProgramError,
    ProgramSession,
    ProgramUsage,
    RaisedOpenFileLimit,
    TerminationError,
    VersionSource,
    available_cores,
    exception_on_termination,
    log_tail,
    read_log,
    stop_process,
)
from omphjc.tasks import DelphesSimulation, MadGraphGeneration, PythiaShower
from omphjc.tools.delphes.program import DELPHES_ROOT
from omphjc.tools.madgraph.program import MG5_AMC
from omphjc.tools.pythia.program import DELPHES_PYTHIA8
from omphjc.version import Version

# Starts a job of its own, records the job's PID in job.pid, then waits.
STARTS_A_JOB_AND_WAITS = """\
import subprocess, sys, time
from pathlib import Path
job = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path("job.pid").write_text(str(job.pid))
time.sleep(60)
"""

# Runs the program given as its second argument in a session in the directory
# given as its first, and lets an interrupt raise KeyboardInterrupt.
RUNS_A_SESSION = """\
import signal, sys
from pathlib import Path
from omphjc.programs import ProgramSession
signal.signal(signal.SIGINT, signal.default_int_handler)
session = ProgramSession(Path(sys.argv[1]), Path(sys.argv[1]) / "run.log")
with session.opened():
    session.run([sys.executable, "-c", sys.argv[2]], failure_message="python failed")
"""

# Starts a job of its own, records the job's PID in job.pid, then ends once a
# file named stop appears.
STARTS_A_JOB_AND_ENDS_ON_STOP = """\
import subprocess, sys, time
from pathlib import Path
job = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path("job.pid").write_text(str(job.pid))
Path("ready").touch()
while not Path("stop").exists():
    time.sleep(0.01)
"""


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def run_alone(
    command: list[str], *, cwd: Path, log_path: Path, timeout: float | None = None
) -> ProgramSession:
    """Run `command` in a session of its own and return the session."""
    session = ProgramSession(cwd, log_path)
    with session.opened(timeout):
        session.run(command, failure_message="python failed")
    return session


@pytest.mark.parametrize(
    ("platform", "quoted_dir"),
    [("linux", "'/data/my project'"), ("win32", '"/data/my project"')],
)
def test_a_command_is_quoted_for_the_shell_of_the_system(
    monkeypatch: pytest.MonkeyPatch, platform: str, quoted_dir: str
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    arguments = ["omphjc", "doctor", "--project-dir", "/data/my project"]
    command = programs.command_line(arguments)
    assert command == f"omphjc doctor --project-dir {quoted_dir}"


def test_the_command_and_its_output_go_to_the_log(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    log.write_text("earlier run\n")
    code = "import sys; print('to stdout', flush=True); print('to stderr', file=sys.stderr)"
    run_alone(python(code), cwd=tmp_path, log_path=log)
    lines = log.read_text().splitlines()
    assert lines[0] == "earlier run"
    assert lines[1].startswith("$ ") and "to stdout" in lines[1]
    assert lines[2:] == ["to stdout", "to stderr"]


def test_the_program_runs_in_the_given_directory_without_input(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    run_alone(
        python("import os, sys; print(os.getcwd()); print(repr(sys.stdin.read()))"),
        cwd=tmp_path,
        log_path=log,
    )
    assert log.read_text().splitlines()[1:] == [str(tmp_path.resolve()), "''"]


def test_a_run_reports_its_wall_time_cpu_time_and_memory(tmp_path: Path) -> None:
    code = "import time; s = time.process_time()\nwhile time.process_time() - s < 0.2: pass"
    usage = run_alone(python(code), cwd=tmp_path, log_path=tmp_path / "run.log").usage
    assert usage.wall_seconds >= 0.2
    assert usage.cpu_seconds is not None and usage.cpu_seconds >= 0.15
    assert usage.peak_memory_mib is not None and usage.peak_memory_mib > 1
    assert set(usage.as_record()) == {
        "wall_seconds",
        "cpu_seconds",
        "peak_memory_mib",
    }
    both = usage.combined_with(ProgramUsage(1.0, None, None))
    assert both.wall_seconds == usage.wall_seconds + 1.0
    assert both.cpu_seconds is None and both.peak_memory_mib == usage.peak_memory_mib


def test_a_failing_status_raises_with_the_end_of_the_log(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    command = python("import sys; print('last words'); sys.exit(3)")
    with pytest.raises(ProgramError, match="exited with status 3") as error:
        run_alone(command, cwd=tmp_path, log_path=log)
    assert str(error.value).endswith("last words")


def test_the_time_limit_stops_the_program_and_its_jobs(tmp_path: Path) -> None:
    with pytest.raises(ProgramError, match="stopped at the time limit") as error:
        run_alone(
            python(STARTS_A_JOB_AND_WAITS),
            cwd=tmp_path,
            log_path=tmp_path / "run.log",
            timeout=1,
        )
    assert _ends_within(int((tmp_path / "job.pid").read_text()), seconds=5)
    assert error.value.usage is not None and error.value.usage.wall_seconds >= 1


def test_an_interrupt_stops_the_program_and_its_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_file = tmp_path / "job.pid"
    wait = subprocess.Popen.wait
    calls = 0

    def wait_interrupted_once_the_job_runs(
        process: subprocess.Popen[bytes], timeout: float | None = None
    ) -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            assert _appears_within(job_file, seconds=10)
            raise KeyboardInterrupt
        return wait(process, timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", wait_interrupted_once_the_job_runs)
    with pytest.raises(KeyboardInterrupt):
        run_alone(
            python(STARTS_A_JOB_AND_WAITS), cwd=tmp_path, log_path=tmp_path / "run.log"
        )
    assert _ends_within(int(job_file.read_text()), seconds=5)


def test_an_interrupt_stops_the_jobs_of_a_program_that_ends_meanwhile(
    tmp_path: Path,
) -> None:
    runner = subprocess.Popen(
        [sys.executable, "-c", RUNS_A_SESSION, tmp_path, STARTS_A_JOB_AND_ENDS_ON_STOP],
        stderr=subprocess.PIPE,
        text=True,
    )
    job_pid = None
    try:
        assert _appears_within(tmp_path / "ready", seconds=10)
        job_pid = int((tmp_path / "job.pid").read_text())
        os.kill(runner.pid, signal.SIGINT)
        (tmp_path / "stop").touch()
        _, stderr = runner.communicate(timeout=10)
        assert "KeyboardInterrupt" in stderr
        assert _ends_within(job_pid, seconds=5)
    finally:
        stop_process(runner)
        if job_pid is not None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(job_pid, signal.SIGKILL)


def test_a_process_outside_a_group_of_its_own_is_stopped() -> None:
    process = subprocess.Popen(python("import time; time.sleep(60)"))
    stop_process(process)
    assert process.returncode is not None


def test_log_tail_gives_the_last_lines_after_the_path(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    log.write_text("".join(f"line {number}\n" for number in range(30)))
    assert log_tail(log, lines=2) == f"Last lines of {log}:\nline 28\nline 29"
    assert log_tail(log).count("\n") == 20


def test_a_log_is_read_with_plain_line_ends_and_its_bytes_that_are_not_text(
    tmp_path: Path,
) -> None:
    log = tmp_path / "run.log"
    log.write_bytes(b"ok\r\ninvalid: \xff\rend")
    assert read_log(log) == "ok\ninvalid: \ufffd\nend"
    with pytest.raises(MissingFileError):
        read_log(tmp_path / "missing.log")


def test_a_log_that_cannot_be_read_does_not_hide_the_failure_of_the_program(
    tmp_path: Path, fail_reads_of: Callable[[Path], str]
) -> None:
    log = tmp_path / "failed.log"
    session = ProgramSession(tmp_path, log)
    reason = fail_reads_of(log)
    with session.opened(), pytest.raises(ProgramError) as refusal:
        session.run(
            [sys.executable, "-c", "raise SystemExit(3)"],
            failure_message="generation failed",
        )
    message = str(refusal.value)
    assert message.startswith("generation failed: ")
    assert "exited with status 3" in message
    assert message.endswith(
        f"\nThe log cannot be shown: {log} cannot be read ({reason})"
    )
    assert refusal.value.usage is not None


def test_available_cores_counts_the_cpus_this_process_may_use() -> None:
    cores = available_cores()
    if sys.platform == "linux":
        assert cores == len(os.sched_getaffinity(0))
    else:
        assert cores == os.cpu_count()


class _OpenFileLimits:
    """Stands in for the resource module, with Linux's RLIM_INFINITY."""

    RLIMIT_NOFILE = 7
    RLIM_INFINITY = -1

    def __init__(self, soft: int, hard: int, *, refuse: bool = False) -> None:
        self.limits = (soft, hard)
        self.refuse = refuse

    def getrlimit(self, which: int) -> tuple[int, int]:
        assert which == self.RLIMIT_NOFILE
        return self.limits

    def setrlimit(self, which: int, limits: tuple[int, int]) -> None:
        assert which == self.RLIMIT_NOFILE
        if self.refuse:
            raise ValueError("not allowed")
        self.limits = limits


@pytest.mark.parametrize(
    ("limits", "raised"),
    [
        ((256, 4096), (4096, 4096)),
        ((256, -1), (10240, -1)),
        ((20000, -1), (20000, -1)),
        ((-1, -1), (-1, -1)),
    ],
)
def test_the_soft_open_file_limit_rises_to_the_hard_limit_within_the_block(
    monkeypatch: pytest.MonkeyPatch,
    limits: tuple[int, int],
    raised: tuple[int, int],
) -> None:
    fake = _OpenFileLimits(*limits)
    monkeypatch.setattr(programs, "resource", fake)
    with RaisedOpenFileLimit():
        assert fake.limits == raised
    assert fake.limits == limits


def test_the_open_file_limit_is_restored_when_the_block_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _OpenFileLimits(256, 4096)
    monkeypatch.setattr(programs, "resource", fake)
    with pytest.raises(KeyError), RaisedOpenFileLimit():
        raise KeyError("x")
    assert fake.limits == (256, 4096)


def test_the_open_file_limit_is_left_alone_when_refused_or_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _OpenFileLimits(256, 4096, refuse=True)
    monkeypatch.setattr(programs, "resource", fake)
    with RaisedOpenFileLimit():
        assert fake.limits == (256, 4096)
    monkeypatch.setattr(programs, "resource", None)
    with RaisedOpenFileLimit():
        pass


def test_a_program_started_within_the_block_inherits_the_raised_limit(
    low_open_file_limit: int, tmp_path: Path
) -> None:
    log = tmp_path / "run.log"
    code = "import resource; print(resource.getrlimit(resource.RLIMIT_NOFILE)[0])"
    with RaisedOpenFileLimit():
        run_alone(python(code), cwd=tmp_path, log_path=log)
    raised = int(log.read_text().splitlines()[-1])
    assert raised > low_open_file_limit


def _ends_within(pid: int, *, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def _appears_within(path: Path, *, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not path.exists():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


def test_a_session_runs_programs_only_while_opened(tmp_path: Path) -> None:
    session = ProgramSession(tmp_path, tmp_path / "run.log")
    with pytest.raises(RuntimeError, match="only inside an opened session"):
        session.run(python("pass"), failure_message="python failed")
    with session.opened():
        session.run(python("pass"), failure_message="python failed")
    with pytest.raises(RuntimeError, match="only inside an opened session"):
        session.run(python("pass"), failure_message="python failed")


@pytest.mark.parametrize("timeout", [0, -1.0])
def test_a_session_refuses_a_time_limit_that_is_not_positive(
    tmp_path: Path, timeout: float
) -> None:
    session = ProgramSession(tmp_path, tmp_path / "run.log")
    with (
        pytest.raises(ValueError, match="timeout must be positive"),
        session.opened(timeout),
    ):
        raise AssertionError("the block must not run")


def test_the_programs_of_a_session_append_to_one_log_and_add_up_their_usage(
    tmp_path: Path,
) -> None:
    session = ProgramSession(tmp_path, tmp_path / "run.log")
    code = "import time; s = time.process_time()\nwhile time.process_time() - s < 0.1: pass"
    with session.opened():
        session.run(python(code), failure_message="python failed")
        first = session.usage.cpu_seconds
        session.run(python(code + "\nprint('two')"), failure_message="python failed")
    assert "two" in session.log_path.read_text().splitlines()
    assert first is not None and first >= 0.08
    total = session.usage.cpu_seconds
    assert total is not None and total >= first + 0.08


def test_the_wall_time_of_a_session_is_that_of_its_opened_block(
    tmp_path: Path,
) -> None:
    session = ProgramSession(tmp_path, tmp_path / "run.log")
    assert session.usage.wall_seconds == 0.0
    with session.opened():
        started = time.monotonic()
        session.run(python("pass"), failure_message="python failed")
        time.sleep(0.05)
        in_block = time.monotonic() - started
        assert session.usage.wall_seconds >= in_block
    wall_seconds = session.usage.wall_seconds
    assert wall_seconds >= in_block
    time.sleep(0.02)
    assert session.usage.wall_seconds == wall_seconds


def test_a_failing_program_of_a_session_raises_with_the_failure_message(
    tmp_path: Path,
) -> None:
    session = ProgramSession(tmp_path, tmp_path / "run.log")
    code = "import sys; print('tool error'); sys.exit(2)"
    with pytest.raises(ProgramError) as failure, session.opened():
        session.run(python(code), failure_message="python failed")
    assert str(failure.value) == (
        f"python failed: {Path(sys.executable).name} exited with status 2\n"
        f"Last lines of {session.log_path}:\n"
        f"$ {shlex.join(python(code))}\ntool error"
    )
    error = session.make_error("python wrote nothing")
    assert str(error).startswith("python wrote nothing\n")
    assert "tool error" in str(error)


def test_a_session_adds_its_log_to_a_message_once_a_program_has_run(
    tmp_path: Path,
) -> None:
    session = ProgramSession(tmp_path, tmp_path / "run.log")
    assert session.add_log_tail("nothing ran") == "nothing ran"
    code = "print('ran')"
    with session.opened():
        session.run(python(code), failure_message="python failed")
    assert session.add_log_tail("python wrote nothing") == (
        f"python wrote nothing\nLast lines of {session.log_path}:\n"
        f"$ {shlex.join(python(code))}\nran"
    )


def test_a_failing_program_gives_its_usage_to_its_error_and_its_session(
    tmp_path: Path,
) -> None:
    session = ProgramSession(tmp_path, tmp_path / "run.log")
    code = (
        "import sys, time; s = time.process_time()\n"
        "while time.process_time() - s < 0.2: pass\n"
        "sys.exit(2)"
    )
    with pytest.raises(ProgramError) as error, session.opened():
        session.run(python(code), failure_message="python failed")
    usage = error.value.usage
    assert usage is not None
    assert usage.cpu_seconds is not None and usage.cpu_seconds >= 0.15
    assert session.usage.cpu_seconds == usage.cpu_seconds
    assert session.usage.peak_memory_mib == usage.peak_memory_mib


def test_an_interrupted_program_gives_its_usage_to_its_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = ProgramSession(tmp_path, tmp_path / "run.log")
    busy_path = tmp_path / "busy"
    code = (
        "import time; from pathlib import Path; s = time.process_time()\n"
        "while time.process_time() - s < 0.2: pass\n"
        "Path('busy').write_text('done'); time.sleep(60)"
    )
    wait = subprocess.Popen.wait
    calls = 0

    def wait_interrupted_once_busy(
        process: subprocess.Popen[bytes], timeout: float | None = None
    ) -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            assert _appears_within(busy_path, seconds=10)
            raise KeyboardInterrupt
        return wait(process, timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", wait_interrupted_once_busy)
    with pytest.raises(KeyboardInterrupt), session.opened():
        session.run(python(code), failure_message="python failed")
    usage = session.usage
    assert usage.cpu_seconds is not None and usage.cpu_seconds >= 0.15
    assert usage.peak_memory_mib is not None and usage.peak_memory_mib > 1


def test_a_program_that_never_started_adds_no_usage_to_its_session(
    tmp_path: Path,
) -> None:
    run_alone(python("pass"), cwd=tmp_path, log_path=tmp_path / "earlier.log")
    session = ProgramSession(tmp_path, tmp_path)
    with pytest.raises(IsADirectoryError), session.opened():
        session.run(python("pass"), failure_message="python failed")
    assert (session.usage.cpu_seconds, session.usage.peak_memory_mib) == (0.0, None)


def test_the_programs_of_a_session_share_its_time_limit(tmp_path: Path) -> None:
    session = ProgramSession(tmp_path, tmp_path / "run.log")
    started = time.monotonic()
    with (
        pytest.raises(ProgramError, match="second: .*stopped at the time limit"),
        session.opened(1.0),
    ):
        session.run(python("import time; time.sleep(0.6)"), failure_message="first")
        session.run(python("import time; time.sleep(60)"), failure_message="second")
    assert time.monotonic() - started < 30


def test_the_programs_are_those_that_the_tasks_start() -> None:
    assert MadGraphGeneration.software == {"madgraph": MG5_AMC}
    assert PythiaShower.software == {"pythia": DELPHES_PYTHIA8}
    assert DelphesSimulation.software == {"delphes": DELPHES_ROOT}


def test_sigterm_becomes_an_exception_inside_the_block() -> None:
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(TerminationError, match="signal"), exception_on_termination():
        os.kill(os.getpid(), signal.SIGTERM)
    assert signal.getsignal(signal.SIGTERM) == before


WRITER = Program(name="omphjc-writer", software="the writer", installation="none")


def _executable(path: Path, mode: int = 0o755) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(mode)
    return path


def test_a_program_is_found_on_path_or_at_the_path_it_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    on_path = _executable(tmp_path / "bin" / "omphjc-writer")
    given = _executable(tmp_path / "other" / "writer")
    monkeypatch.setenv("PATH", str(on_path.parent))
    assert WRITER.find() == on_path
    assert WRITER.find(given) == given
    monkeypatch.chdir(tmp_path)
    assert WRITER.find(Path("other") / "writer") == given
    monkeypatch.setenv("PATH", "bin")
    assert WRITER.find() == on_path


@pytest.mark.skipif(os.name == "nt", reason="needs a symbolic link")
def test_a_program_path_through_a_symbolic_link_keeps_its_parent_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program_path = _executable(tmp_path / "real" / "writer")
    (tmp_path / "real" / "bin").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real" / "bin")
    monkeypatch.chdir(tmp_path)
    found = WRITER.find(Path("link") / ".." / "writer")
    assert found == tmp_path / "link" / ".." / "writer"
    assert found is not None and found.samefile(program_path)


@pytest.mark.parametrize(
    ("case", "problem"),
    [
        ("missing", "does not exist"),
        ("not executable", "is not an executable file"),
        ("a folder", "is a directory"),
        ("under a file", "does not exist"),
        pytest.param(
            "a named pipe",
            "is a named pipe",
            marks=pytest.mark.skipif(
                not hasattr(os, "mkfifo"), reason="the system has no named pipe"
            ),
        ),
    ],
)
def test_a_given_path_that_is_not_an_executable_file_is_refused_by_what_is_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, problem: str
) -> None:
    program_path = tmp_path / "bin" / "omphjc-writer"
    if case == "not executable":
        _executable(program_path, mode=0o644)
    elif case == "a folder":
        program_path.mkdir(parents=True)
    elif case == "under a file":
        program_path.parent.write_text("x")
    elif case == "a named pipe":
        program_path.parent.mkdir(parents=True)
        os.mkfifo(program_path)
        program_path.chmod(0o755)
    monkeypatch.setenv("PATH", str(program_path.parent))
    assert WRITER.find() is None
    error_class = (
        MissingFileError if problem == "does not exist" else UnreadableFileError
    )
    with pytest.raises(error_class) as refusal:
        WRITER.find(program_path)
    assert str(refusal.value) == f"{program_path} {problem}"
    assert not refusal.value.from_system


def test_a_regular_file_that_which_refuses_is_not_an_executable_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On Windows, shutil.which refuses a file whose extension is not in
    # PATHEXT, though the system lets this process run it.
    program_path = _executable(tmp_path / "bin" / "omphjc-writer.txt")
    monkeypatch.setattr(shutil, "which", lambda *args, **kwargs: None)
    with pytest.raises(UnreadableFileError, match=" is not an executable file$"):
        WRITER.find(program_path)


@pytest.mark.skipif(os.name == "nt", reason="Windows searches a directory of mode 000")
def test_a_program_under_a_directory_that_cannot_be_searched_is_refused(
    tmp_path: Path,
) -> None:
    program_path = _executable(tmp_path / "bin" / "omphjc-writer")
    program_path.parent.chmod(0)
    try:
        with pytest.raises(UnreadableFileError) as refusal:
            WRITER.find(program_path)
    finally:
        program_path.parent.chmod(0o755)
    assert refusal.value.problem == "cannot be read (Permission denied)"
    assert refusal.value.from_system


def test_path_is_searched_once_while_the_program_found_there_may_be_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program_path = _executable(tmp_path / "bin" / "omphjc-writer")
    monkeypatch.setenv("PATH", str(program_path.parent))
    searches = []
    which = shutil.which

    def counted_which(name: str, *args: Any, **kwargs: Any) -> str | None:
        searches.append(name)
        return which(name, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", counted_which)
    assert WRITER.find() == program_path
    assert WRITER.find() == program_path
    assert searches == ["omphjc-writer"]
    program_path.chmod(0o644)
    assert WRITER.find() is None
    program_path.unlink()
    assert WRITER.find() is None
    assert searches == ["omphjc-writer"] * 3


def test_a_program_installed_after_it_was_not_found_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program_path = tmp_path / "bin" / "omphjc-writer"
    program_path.parent.mkdir()
    monkeypatch.setenv("PATH", str(program_path.parent))
    assert WRITER.find() is None
    _executable(program_path)
    assert WRITER.find() == program_path


def test_a_program_at_a_given_path_is_looked_for_at_each_call(tmp_path: Path) -> None:
    program_path = _executable(tmp_path / "bin" / "writer")
    assert WRITER.find(program_path) == program_path
    program_path.unlink()
    with pytest.raises(FileReadError, match=" does not exist$"):
        WRITER.find(program_path)


@dataclass(frozen=True)
class FileVersionSource(VersionSource):
    """A file beside the program that states the version of the writer."""

    file_name: str = "VERSION"

    def read_versions(self, program_path: Path) -> dict[str, str]:
        try:
            return {"the writer": program_path.with_name(self.file_name).read_text()}
        except FileNotFoundError:
            return {}


def test_the_versions_of_a_program_are_read_at_each_call(tmp_path: Path) -> None:
    program = replace(WRITER, version_sources=(FileVersionSource(),))
    program_path = _executable(tmp_path / "bin" / "omphjc-writer")
    program_path.with_name("VERSION").write_text("1.2")
    versions = program.versions(program_path)
    assert versions == {"the writer": Version("1.2")}
    assert isinstance(versions["the writer"], Version)
    program_path.with_name("VERSION").write_text("1.3")
    assert program.versions(program_path) == {"the writer": Version("1.3")}


def test_a_subclass_of_a_program_may_add_a_field_without_a_default() -> None:
    @dataclass(frozen=True)
    class ProfiledProgram(Program):
        profile: str

    program = ProfiledProgram("omphjc-writer", "the writer", "none", "fast")
    assert program.profile == "fast"
    assert program.version_sources == ()


def test_a_program_without_version_sources_reads_no_version(tmp_path: Path) -> None:
    assert WRITER.versions(_executable(tmp_path / "omphjc-writer")) == {}


@pytest.mark.parametrize("text", ["", "unknown", "3.x"])
def test_a_text_that_is_not_a_version_is_left_out(tmp_path: Path, text: str) -> None:
    program = replace(WRITER, version_sources=(FileVersionSource(),))
    program_path = _executable(tmp_path / "bin" / "omphjc-writer")
    program_path.with_name("VERSION").write_text(text)
    assert program.versions(program_path) == {}


@pytest.mark.parametrize(
    ("first_text", "version"),
    [("1.2", "1.2"), (None, "2.0"), ("unknown", "2.0")],
    ids=["first states it", "first states none", "first states no version"],
)
def test_the_first_source_that_states_a_version_gives_it(
    tmp_path: Path, first_text: str | None, version: str
) -> None:
    program = replace(
        WRITER,
        version_sources=(
            FileVersionSource("VERSION"),
            FileVersionSource("VERSION.txt"),
        ),
    )
    program_path = _executable(tmp_path / "bin" / "omphjc-writer")
    if first_text is not None:
        program_path.with_name("VERSION").write_text(first_text)
    program_path.with_name("VERSION.txt").write_text("2.0")
    assert program.versions(program_path) == {"the writer": Version(version)}
