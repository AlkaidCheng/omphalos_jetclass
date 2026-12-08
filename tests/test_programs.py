import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from omphjc import programs
from omphjc.programs import (
    DELPHES_PYTHIA8,
    DELPHES_ROOT,
    MG5_AMC,
    ProgramError,
    ProgramSession,
    ProgramUsage,
    RaisedOpenFileLimit,
    available_cores,
    log_tail,
    run_program,
    stop_process,
)
from omphjc.tasks import DelphesSimulation, MadGraphGeneration, PythiaShower

# Starts a job of its own, records the job's PID in job.pid, then waits.
STARTS_A_JOB_AND_WAITS = """\
import subprocess, sys, time
from pathlib import Path
job = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path("job.pid").write_text(str(job.pid))
time.sleep(60)
"""


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_the_command_and_its_output_go_to_the_log(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    log.write_text("earlier run\n")
    code = "import sys; print('to stdout', flush=True); print('to stderr', file=sys.stderr)"
    run_program(python(code), cwd=tmp_path, log_path=log)
    lines = log.read_text().splitlines()
    assert lines[0] == "earlier run"
    assert lines[1].startswith("$ ") and "to stdout" in lines[1]
    assert lines[2:] == ["to stdout", "to stderr"]


def test_the_program_runs_in_the_given_directory_without_input(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    run_program(
        python("import os, sys; print(os.getcwd()); print(repr(sys.stdin.read()))"),
        cwd=tmp_path,
        log_path=log,
    )
    assert log.read_text().splitlines()[1:] == [str(tmp_path.resolve()), "''"]


def test_a_run_reports_its_wall_time_cpu_time_and_memory(tmp_path: Path) -> None:
    code = "import time; s = time.process_time()\nwhile time.process_time() - s < 0.2: pass"
    usage = run_program(python(code), cwd=tmp_path, log_path=tmp_path / "run.log")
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
        run_program(command, cwd=tmp_path, log_path=log)
    assert str(error.value).endswith("last words")


def test_the_time_limit_stops_the_program_and_its_jobs(tmp_path: Path) -> None:
    with pytest.raises(ProgramError, match="stopped at the time limit") as error:
        run_program(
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
        run_program(
            python(STARTS_A_JOB_AND_WAITS), cwd=tmp_path, log_path=tmp_path / "run.log"
        )
    assert _ends_within(int(job_file.read_text()), seconds=5)


def test_a_process_outside_a_group_of_its_own_is_stopped() -> None:
    process = subprocess.Popen(python("import time; time.sleep(60)"))
    stop_process(process)
    assert process.returncode is not None


def test_a_negative_time_limit_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="timeout"):
        run_program(
            python("pass"), cwd=tmp_path, log_path=tmp_path / "run.log", timeout=-1
        )


def test_log_tail_gives_the_last_lines_after_the_path(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    log.write_text("".join(f"line {number}\n" for number in range(30)))
    assert log_tail(log, lines=2) == f"Last lines of {log}:\nline 28\nline 29"
    assert log_tail(log).count("\n") == 20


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


def test_the_open_file_limit_is_left_alone_when_disabled_refused_or_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _OpenFileLimits(256, 4096, refuse=True)
    monkeypatch.setattr(programs, "resource", fake)
    with RaisedOpenFileLimit():
        assert fake.limits == (256, 4096)
    fake.refuse = False
    with RaisedOpenFileLimit(enabled=False):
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
        run_program(python(code), cwd=tmp_path, log_path=log)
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
        first = session.run(python(code), failure_message="python failed")
        second = session.run(python("print('two')"), failure_message="python failed")
    assert "two" in session.log_path.read_text().splitlines()
    assert first.cpu_seconds is not None and second.cpu_seconds is not None
    assert session.usage.cpu_seconds == pytest.approx(
        first.cpu_seconds + second.cpu_seconds
    )


def test_the_wall_time_of_a_session_is_that_of_its_opened_block(
    tmp_path: Path,
) -> None:
    session = ProgramSession(tmp_path, tmp_path / "run.log")
    assert session.usage.wall_seconds == 0.0
    with session.opened():
        program = session.run(python("pass"), failure_message="python failed")
        time.sleep(0.05)
        assert session.usage.wall_seconds >= program.wall_seconds + 0.05
    wall_seconds = session.usage.wall_seconds
    assert wall_seconds >= program.wall_seconds + 0.05
    time.sleep(0.02)
    assert session.usage.wall_seconds == wall_seconds


def test_a_failing_program_of_a_session_raises_with_the_failure_message(
    tmp_path: Path,
) -> None:
    session = ProgramSession(tmp_path, tmp_path / "run.log")
    code = "import sys; print('tool error'); sys.exit(2)"
    with pytest.raises(ProgramError, match="python failed: "), session.opened():
        session.run(python(code), failure_message="python failed")
    error = session.make_error("python wrote nothing")
    assert str(error).startswith("python wrote nothing\n")
    assert "tool error" in str(error)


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
    run_program(python("pass"), cwd=tmp_path, log_path=tmp_path / "earlier.log")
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
    assert MadGraphGeneration.program == MG5_AMC
    assert PythiaShower.program == DELPHES_PYTHIA8
    assert DelphesSimulation.program == DELPHES_ROOT
