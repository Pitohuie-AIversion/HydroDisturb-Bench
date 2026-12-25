"""Offline tests of MCP transient frame checks and measured checkpoint metadata."""

import math
import re
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.comsol_java.errors import ModelValidationError
from hydro_disturb_bench.mcp import job_worker, jobs


def test_long_timeline_and_tolerances_do_not_overflow_java_literal_limit():
    grid = [i / 1234567 for i in range(5000)]
    raw = job_worker._time_text(grid)
    assert raw.startswith('String.join("",')
    assert "".join(re.findall(r'"([^"]*)"', raw)) == " ".join(map(str, grid))
    code = job_worker.snippet({"solver": "s", "times": grid, "seed": False})
    assert max(map(len, re.findall(r'"([^"]*)"', code))) <= 60_000
    assert code.count("String.join(") == 3


def test_seam_uses_shorter_interval_on_both_sides():
    plan = [
        {"study": "steady"},
        {"times": [-1.0, 0.0]},
        {"times": [0.0, 1e-15]},
        {"times": [1e-15, 1.0]},
    ]
    previous, short, following = [job_worker._stage(plan, i) for i in range(1, 4)]
    for step, index in [(previous, 1), (short, 0), (short, 1), (following, 0)]:
        assert job_worker._time_tolerance(step, index) == 2.5e-16
    with pytest.raises(ModelValidationError):
        job_worker._checkpoint_times(previous, "HYDRO_CHECKPOINT_TIMES=2 -1.0 1e-15")
    with pytest.raises(ModelValidationError):
        job_worker._checkpoint_times(following, "HYDRO_CHECKPOINT_TIMES=2 0 1")


@pytest.mark.parametrize("mode", ["restart", "replay"])
def test_checks_each_frame_and_logs_once_after_validation(mode):
    stage = {
        "solver": "s",
        "seed": False,
        "times": [0.0, 1e-10, 2e-10],
        "transient_mode": mode,
    }
    if mode == "replay":
        stage["timeline"] = [*stage["times"], 0.1]
    code = job_worker.snippet(stage)
    post = code.split("sol.runAll();")[1]
    checks, output = post.split("HYDRO_CHECKPOINT_TIMES=")
    assert "double[] saved=sol.getPVals();" in checks
    assert "saved.length<3 || saved.length>requested.length" in checks
    assert "for(int i=0;i<saved.length;i++)" in checks
    assert "!Double.isFinite(saved[i])" in checks
    assert "saved[i]<=saved[i-1]" in checks
    assert "Math.abs(saved[i]-requested[i])>tolerance[i]" in checks
    assert job_worker._time_tolerance(stage, 1) < 1e-10
    assert all(x in output for x in ("saved.length", "saved[0]", "saved[saved.length-1]"))


def test_rechecks_entire_input_checkpoint_before_clearing_solution():
    stage = {
        "solver": "sol1",
        "seed": True,
        "seed_tag": "seed",
        "times": [2e-10, 1.0],
        "prior_stage": {"times": [0, 1e-10, 2e-10]},
    }
    before, after = job_worker.snippet(stage).split("sol.copySolution(seed);")
    assert 'stream("0 1e-10 2e-10".split(" "))' in before
    assert "saved.length<3" in before and "saved[i]<=saved[i-1]" in before
    assert "HYDRO_CHECKPOINT_TIMES=" not in before
    assert "saved.length<2" in after and "HYDRO_CHECKPOINT_TIMES=" in after
    stage["times"][0] = 3e-10
    with pytest.raises(ModelValidationError, match="restart time"):
        job_worker.snippet(stage)


@pytest.mark.parametrize("mode", ["restart", "replay"])
def test_measured_endpoints_include_float_roundoff_and_replay_overshoot(mode):
    stage = {"times": [-0.1, 0.0, 0.1], "transient_mode": mode}
    if mode == "replay":
        stage["timeline"] = [*stage["times"], 0.2]
    points = stage.get("timeline", stage["times"])
    first = math.nextafter(points[0], 0)
    last = math.nextafter(points[-1], 0)
    msg = f"progress\r\nHYDRO_CHECKPOINT_TIMES={len(points)} {first} {last}\r\ndone"
    assert job_worker._checkpoint_times(stage, msg) == {
        "transient_mode": mode,
        "start_time_s": first,
        "time_s": last,
        "target_time_s": 0.1,
        "saved_frames": len(points),
    }


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "HYDRO_CHECKPOINT_TIMES=3 0",
        "HYDRO_CHECKPOINT_TIMES=3 0 2e-10\nHYDRO_CHECKPOINT_TIMES=3 0 2e-10",
        "HYDRO_CHECKPOINT_TIMES=3 nan 2e-10",
        "HYDRO_CHECKPOINT_TIMES=3 0 Infinity",
        "HYDRO_CHECKPOINT_TIMES=2 0 2e-10",
        "HYDRO_CHECKPOINT_TIMES=4 0 2e-10",
        "HYDRO_CHECKPOINT_TIMES=3 1e-10 2e-10",
        "HYDRO_CHECKPOINT_TIMES=3 0 1e-10",
        "HYDRO_CHECKPOINT_TIMES=3 0 0",
    ],
)
def test_bad_readback_is_rejected(raw):
    with pytest.raises(ModelValidationError):
        job_worker._checkpoint_times({"times": [0, 1e-10, 2e-10]}, raw)


def test_no_synthetic_checkpoint_when_readback_is_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(jobs.subprocess, "Popen", Mock())
    monkeypatch.setattr(jobs, "threading", Mock())
    source = tmp_path / "input.mph"
    source.write_bytes(b"original")
    destination = tmp_path / "result.mph"
    monkeypatch.setattr(
        job_worker,
        "execute_java",
        Mock(
            return_value={
                "source_sha256": job_worker.compute_file_hash(source),
                "output_sha256": "f" * 64,
                "log": "solver completed",
            }
        ),
    )
    job = jobs.submit_solve(
        str(source), str(destination), solver_tag="s", time_points_s=[0.0, 1e-10, 2e-10]
    )
    job_worker.main(job["job_id"], 1)
    state = jobs.get_job_status(job["job_id"])
    assert state["state"] == "failed" and state["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert state["completed"] == 0 and state["latest_checkpoint"] is None
    assert not destination.exists()
