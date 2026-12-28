"""Test per-stage working sets without starting COMSOL or an MCP server."""

import io
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest

from hydro_disturb_bench.mcp import job_worker, jobs, windows_peak


@pytest.mark.skipif(os.name != "nt", reason="Windows process counters")
def test_peak_after_python_child_exit():
    with subprocess.Popen(
        [sys.executable, "-B", "-c", "pass"], creationflags=subprocess.CREATE_NO_WINDOW
    ) as child:
        assert child.wait(timeout=20) == 0
        # Exercise the real OS API on a local Python child, never a solver.
        peak = windows_peak._peak_bytes(child._handle)
        assert type(peak) is int and peak > 0


@pytest.mark.parametrize("handle", [None, 0, -1, "123"])
def test_unusable_handle_is_not_reopened_by_pid(monkeypatch, handle):
    monkeypatch.setattr(windows_peak, "os", SimpleNamespace(name="nt"))
    query = Mock(side_effect=AssertionError("Invalid handle"))
    monkeypatch.setattr(windows_peak, "_peak_bytes", query)
    child = SimpleNamespace(_handle=handle, pid=123)
    assert windows_peak.java_peak_working_set(child, "java.exe") is None
    query.assert_not_called()


def test_peak_recorded_per_stage_excluding_compiler_and_counter_failures(tmp_path, monkeypatch):
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(windows_peak, "os", SimpleNamespace(name="nt"))
    peak = 8 * 1024**3 + 4096
    query = Mock(side_effect=[peak, PermissionError("Counters unavailable")])
    monkeypatch.setattr(windows_peak, "_peak_bytes", query)

    process = MagicMock(_handle=17, returncode=0)
    process.__enter__.return_value = process
    process.stdout = io.BytesIO()
    process.poll.return_value = 0
    monkeypatch.setattr(jobs.subprocess, "Popen", Mock(return_value=process))
    monkeypatch.setattr(jobs, "threading", Mock())

    def simulated(code, *, source_model, output_model, process_runner, **kwargs):
        process.stdout = io.BytesIO()
        process_runner(["javac.exe"], cwd=tmp_path)
        process.stdout = io.BytesIO(
            (f"HYDRO_SOLVER_ROUTES=1 1 0 0 0 1 {'a' * 64} -\n"
             "HYDRO_SOLVER_BACKEND=cpu direct_nodes=1\n").encode()
        )
        result = process_runner([r"C:\应用程序\JAVA.exe"], cwd=tmp_path)
        output_model.write_bytes(source_model.read_bytes() + b"+stage")
        return {
            "source_sha256": jobs.compute_file_hash(source_model),
            "output_sha256": jobs.compute_file_hash(output_model),
            "log": result.stdout,
        }

    monkeypatch.setattr(job_worker, "execute_java", simulated)
    source = tmp_path / "input.mph"
    source.write_bytes(b"fixture")
    ticket = jobs.submit_solve(str(source), str(tmp_path / "out.mph"), study_tags=["a", "b"])
    jid = ticket["job_id"]
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    first, second = jobs.list_checkpoints(jid)["checkpoints"]
    assert first["peak_working_set_bytes"] == peak
    assert first["peak_working_set_scope"] == "windows_java_process"
    assert "peak_working_set_bytes" not in second and "peak_working_set_scope" not in second
    assert query.call_args_list == [call(17), call(17)]
