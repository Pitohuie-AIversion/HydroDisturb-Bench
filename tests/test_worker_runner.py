"""Exercise worker pipe and deadline handling with mocked child processes only."""

from __future__ import annotations

import errno
import io
import subprocess
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest

from hydro_disturb_bench.mcp import job_worker


@pytest.fixture
def child(monkeypatch):
    process = MagicMock()
    process.__enter__.return_value = process
    process.stdout = io.BytesIO()
    process.returncode = 0
    process.poll.return_value = 0
    monkeypatch.setattr(job_worker.subprocess, "Popen", Mock(return_value=process))
    monkeypatch.setattr(job_worker, "control", lambda d: nullcontext())
    monkeypatch.setattr(job_worker, "_check_locked", lambda d: {})
    return process


@pytest.mark.parametrize("timeout", [0.125, 1.125])
def test_wait_never_exceeds_remaining_timeout(tmp_path, child, monkeypatch, timeout):
    elapsed = 0.0
    waits = []
    child.poll.return_value = None

    def wait(timeout):
        nonlocal elapsed
        if timeout == 10:
            return 1
        waits.append(timeout)
        elapsed += timeout
        raise subprocess.TimeoutExpired(["mock"], timeout)

    child.wait.side_effect = wait
    monkeypatch.setattr(job_worker, "time", SimpleNamespace(monotonic=lambda: elapsed))
    run = job_worker.runner(tmp_path, tmp_path / "progress.log")
    with pytest.raises(subprocess.TimeoutExpired) as exc:
        run(["mock"], cwd=tmp_path, timeout=timeout)
    assert exc.value.timeout == timeout
    assert waits == ([0.125] if timeout < 1 else [1.0, 0.125])
    child.terminate.assert_called_once()
    child.kill.assert_not_called()


def test_environment_and_binary_stdout_preserved(tmp_path, child):
    env = {"TEMP": str(tmp_path / "临时 路径📁")}
    child.stdout = io.BytesIO("求解完成\n".encode())
    result = job_worker.runner(tmp_path, tmp_path / "progress.log")(
        ["mock"], cwd=tmp_path, env=env, timeout=None
    )
    assert job_worker.subprocess.Popen.call_args.kwargs["env"] == env
    assert result.stdout == "求解完成\n"
    child.terminate.assert_not_called()


@pytest.mark.parametrize("exited", [True, False])
def test_log_write_error_reaches_worker_even_after_child_exit(child, tmp_path, exited):
    child.stdout = io.BytesIO(b"progress")
    log = MagicMock()
    stream = log.open.return_value.__enter__.return_value
    writing = Event()

    def disk_full(data):
        writing.set()
        raise OSError(errno.ENOSPC, "disk full")

    def wait(timeout):
        if timeout == 10:
            return 1
        assert writing.wait(timeout)
        raise subprocess.TimeoutExpired(["mock"], timeout)

    stream.write.side_effect = disk_full
    if not exited:
        # Keep the simulated process alive until the runner actively stops it.
        child.poll.return_value = None
        child.wait.side_effect = wait
    run = job_worker.runner(tmp_path, log)
    with pytest.raises(OSError) as exc:
        run(["mock"], cwd=tmp_path, timeout=2)
    assert exc.value.errno == errno.ENOSPC
    assert child.terminate.call_count == int(not exited)


def test_log_short_writes_preserve_all_bytes(child, tmp_path, monkeypatch):
    child.stdout = io.BytesIO(b"abcdef")
    log = MagicMock()
    stream = log.open.return_value.__enter__.return_value
    stream.write.side_effect = [2, 3, 1]
    monkeypatch.setattr(job_worker, "tail", lambda path, size: "")
    job_worker.runner(tmp_path, log)(["mock"], cwd=tmp_path)
    assert stream.write.call_args_list == [call(b"abcdef"), call(b"cdef"), call(b"f")]


def test_log_making_no_progress_fails_instead_of_looping(child, tmp_path):
    child.stdout = io.BytesIO(b"marker")
    log = MagicMock()
    stream = log.open.return_value.__enter__.return_value
    stream.write.return_value = 0
    with pytest.raises(OSError, match="solver log"):
        job_worker.runner(tmp_path, log)(["mock"], cwd=tmp_path)
    stream.write.assert_called_once()
