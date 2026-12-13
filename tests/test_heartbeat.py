import os
import re
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from omphjc.exceptions import UnreadableFileError
from omphjc.heartbeat import HEARTBEAT_INTERVAL_SECONDS, LOST_AFTER_SECONDS, Heartbeat

INTERVAL_SECONDS = 0.02
"""A heartbeat interval short enough for a test to see several touches."""

WAIT_SECONDS = 5.0
"""How long a test waits for a touch before it fails."""


def _wait_until(condition: Callable[[], bool]) -> bool:
    """Return whether `condition` holds within :data:`WAIT_SECONDS`."""
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(INTERVAL_SECONDS / 4)
    return condition()


def _is_touched(path: Path) -> bool:
    """Return whether the file at `path` was touched since its time was set to 0."""
    return path.stat().st_mtime > 0


def _heartbeat_threads() -> list[threading.Thread]:
    return [
        thread
        for thread in threading.enumerate()
        if thread.name.startswith("heartbeat of ")
    ]


def _beat_ago(seconds: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(seconds=seconds)


@pytest.mark.parametrize("raises", [False, True], ids=["returns", "raises"])
def test_a_heartbeat_touches_its_file_while_its_block_runs_and_no_longer(
    tmp_path: Path, raises: bool
) -> None:
    path = tmp_path / "run.heartbeat"
    log_path = tmp_path / "run.log"
    expected: AbstractContextManager[Any] = (
        pytest.raises(RuntimeError) if raises else nullcontext()
    )
    with expected, Heartbeat(path, INTERVAL_SECONDS, log_path):
        assert path.read_bytes() == b""
        for _ in range(2):
            os.utime(path, (0, 0))
            assert _wait_until(lambda: _is_touched(path))
        if raises:
            raise RuntimeError("the block failed")
    assert _heartbeat_threads() == []
    os.utime(path, (0, 0))
    time.sleep(5 * INTERVAL_SECONDS)
    assert not _is_touched(path)
    assert not log_path.exists()


def test_a_heartbeat_stops_at_once_at_the_end_of_its_block(tmp_path: Path) -> None:
    started = time.monotonic()
    with Heartbeat(tmp_path / "run.heartbeat", 3600, tmp_path / "run.log"):
        pass
    assert time.monotonic() - started < 1
    assert _heartbeat_threads() == []


def test_a_heartbeat_that_is_running_is_not_entered_again(tmp_path: Path) -> None:
    heartbeat = Heartbeat(tmp_path / "run.heartbeat", 3600, tmp_path / "run.log")
    with heartbeat:
        with pytest.raises(RuntimeError, match="is running already"), heartbeat:
            pass
        assert len(_heartbeat_threads()) == 1
    assert _heartbeat_threads() == []
    with heartbeat:
        assert len(_heartbeat_threads()) == 1
    assert _heartbeat_threads() == []


@pytest.mark.parametrize("entry", ["directory", "symbolic link"])
def test_an_entry_that_is_not_a_file_is_not_touched_and_is_reported(
    tmp_path: Path, entry: str
) -> None:
    target = tmp_path / "target"
    path = tmp_path / "run.heartbeat"
    if entry == "directory":
        path.mkdir()
    else:
        target.touch()
        os.utime(target, (100, 100))
        path.symlink_to(target)
    log_path = tmp_path / "run.log"
    with Heartbeat(path, 3600, log_path):
        pass
    assert f"{path} cannot be touched (is a {entry})" in log_path.read_text()
    if entry == "symbolic link":
        assert target.stat().st_mtime == 100


def test_the_last_beat_is_read_with_one_look_at_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "run.heartbeat"
    path.touch()
    looks: list[Any] = []
    stat = os.stat

    def counted_stat(looked_at: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if looked_at == path:
            looks.append(kwargs)
        return stat(looked_at, *args, **kwargs)

    monkeypatch.setattr(os, "stat", counted_stat)
    assert Heartbeat.last_beat(path) is not None
    assert looks == [{"follow_symlinks": False}]


def test_a_touch_that_fails_is_reported_and_tried_again(tmp_path: Path) -> None:
    logs_dir = tmp_path / "logs"
    path = logs_dir / "run.heartbeat"
    log_path = tmp_path / "run.log"
    with Heartbeat(path, INTERVAL_SECONDS, log_path):
        assert _wait_until(lambda: len(log_path.read_text().splitlines()) >= 2)
        logs_dir.mkdir()
        assert _wait_until(path.exists)
    line = (
        rf"omphjc: the heartbeat file {re.escape(str(path))} cannot be touched "
        rf"\(.+\); it is touched again in {INTERVAL_SECONDS:g} seconds"
    )
    assert all(re.fullmatch(line, text) for text in log_path.read_text().splitlines())


@pytest.mark.parametrize(
    ("interval_seconds", "error", "problem"),
    [
        (0, ValueError, "must be positive, got 0"),
        (float("nan"), ValueError, "must be finite, got nan"),
        (float("inf"), ValueError, "must be finite, got inf"),
        (1e20, ValueError, "must be at most"),
        (True, TypeError, "must be a number, got True"),
        ("60", TypeError, "must be a number, got '60'"),
    ],
)
def test_an_interval_that_a_thread_cannot_wait_is_refused(
    tmp_path: Path, interval_seconds: object, error: type[Exception], problem: str
) -> None:
    message = f"The interval of a heartbeat {problem}"
    with pytest.raises(error, match=f"^{re.escape(message)}"):
        Heartbeat(tmp_path / "run.heartbeat", interval_seconds, tmp_path / "run.log")  # type: ignore[arg-type]
    assert Heartbeat.validate_interval(60) == 60.0


def test_a_heartbeat_interrupted_while_it_starts_stops_its_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = threading.Thread.start

    def start_then_interrupt(thread: threading.Thread) -> None:
        start(thread)
        raise KeyboardInterrupt

    monkeypatch.setattr(threading.Thread, "start", start_then_interrupt)
    heartbeat = Heartbeat(tmp_path / "run.heartbeat", 3600, tmp_path / "run.log")
    with pytest.raises(KeyboardInterrupt), heartbeat:
        pytest.fail("the block runs after the heartbeat started")
    assert _heartbeat_threads() == []


def test_the_last_beat_is_the_modification_time_of_the_file(tmp_path: Path) -> None:
    path = tmp_path / "run.heartbeat"
    assert Heartbeat.last_beat(path) is None
    path.touch()
    os.utime(path, (0, 1_000_000_000))
    assert Heartbeat.last_beat(path) == datetime(
        2001, 9, 9, 1, 46, 40, tzinfo=timezone.utc
    )


@pytest.mark.parametrize("entry", ["directory", "symbolic link"])
def test_the_last_beat_of_an_entry_that_is_not_a_file_is_refused(
    tmp_path: Path, entry: str
) -> None:
    path = tmp_path / "run.heartbeat"
    if entry == "directory":
        path.mkdir()
    else:
        (tmp_path / "file").touch()
        path.symlink_to(tmp_path / "file")
    with pytest.raises(UnreadableFileError, match=f"is a {entry}"):
        Heartbeat.last_beat(path)


def test_a_heartbeat_is_overdue_after_the_limit_or_four_of_its_intervals() -> None:
    interval = HEARTBEAT_INTERVAL_SECONDS
    assert not Heartbeat.is_overdue(_beat_ago(LOST_AFTER_SECONDS - 100), interval)
    assert Heartbeat.is_overdue(_beat_ago(LOST_AFTER_SECONDS + 100), interval)
    long_interval = LOST_AFTER_SECONDS / 2
    assert not Heartbeat.is_overdue(_beat_ago(LOST_AFTER_SECONDS * 1.9), long_interval)
    assert Heartbeat.is_overdue(_beat_ago(LOST_AFTER_SECONDS * 2.1), long_interval)
    assert Heartbeat.is_overdue(_beat_ago(100), 10, lost_after_seconds=60)
    assert not Heartbeat.is_overdue(_beat_ago(100), 30, lost_after_seconds=60)
