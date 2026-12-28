"""Offline tests of manual COMSOL stepping, including log validation and checkpoint reuse."""

import pytest
from test_mcp_reference_jobs import DROP, PRESSURE, TIMES, _solver
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.comsol_java.errors import ModelValidationError
from hydro_disturb_bench.mcp import fixed_bdf, job_worker, jobs, model_guard

submit = _submit
HEADER = "Step Time Stepsize Res Jac Sol Order Tfail NLfail LinErr LinRes\n"


def table(start, n, dt):
    lines = [HEADER, f"0 {start} - out 0 0 0 0 0 0\n"]
    for i in range(1, n + 1):
        out = "out " if i % 2 == 0 else ""
        order = 1 if i <= 2 else 2
        lines.append(f"{i} {start + i * dt:.5g} {dt:.5g} {out}4 3 4 {order} 0 0 1e-14 0\n")
    return "".join(lines)


def fixed(submit, **kwargs):
    opts = dict(bdf_steps_per_interval=None, bdf_fixed_step_s=0.125, quality_checks=[DROP])
    return submit(**{**opts, **kwargs})


@pytest.mark.parametrize(
    "invalid", [0, -0.125, True, ".125", float("nan"), float("inf"), 0.13, 0.3, 1e-21]
)
def test_bad_step(submit, invalid):
    assert (
        fixed(submit, bdf_fixed_step_s=invalid, preflight_only=True)["error_code"]
        == "INVALID_PARAMETER"
    )


@pytest.mark.parametrize(
    "extra",
    [
        dict(bdf_steps_per_interval=4),
        dict(transient_mode="replay", bdf_steps_per_interval=4),
        dict(bdf_restart_refinement=8),
        dict(bdf_restart_window_s=0.1),
        dict(bdf_restart_candidates=[]),
        dict(time_points_s=None),
        dict(solver_tag=None),
    ],
)
def test_incompatible_settings(submit, extra):
    assert fixed(submit, **extra)["error_code"] == "INVALID_PARAMETER"


def test_roundoff_and_log_tail(tmp_path):
    assert fixed_bdf.steps([0.1, 0.3, 0.7], 0.1) == 6
    f = tmp_path / "worker.log"
    f.write_text(table(0, 4096, 1 / 4096) + "other\n" * 50000 + "HYDRO_CHECKPOINT_TIMES=2 0 1\n")
    assert (
        fixed_bdf.verify(dict(times=[0.0, 1.0], bdf_fixed_step_s=1 / 4096), f)["logged_steps"]
        == 4096
    )


@pytest.mark.parametrize(
    "old,new",
    [
        ("Step Time", "Step Unknown"),
        ("2 0.25", "3 0.25"),
        ("0.125 out", "0.0625 out"),
        ("0.25 0.125", "0.26 0.125"),
        ("1 0 0", "1 1 0"),
        ("1 0 0", "1 0 1"),
        ("HYDRO_CHECKPOINT_TIMES=", "incomplete"),
    ],
)
def test_reject_incomplete_or_changed_steps(old, new, tmp_path):
    f = tmp_path / "worker.log"
    log = table(0, 2, 0.125) + "HYDRO_CHECKPOINT_TIMES=2 0 0.25\n"
    assert old in log
    f.write_text(log.replace(old, new))
    with pytest.raises(ModelValidationError):
        fixed_bdf.verify(dict(times=[0.0, 0.25], bdf_fixed_step_s=0.125), f)


@pytest.mark.parametrize("drop_at", [3, 4])
def test_reject_bdf1_after_startup(tmp_path, drop_at):
    f = tmp_path / "solver.log"
    stage = dict(times=[0, 0.5], bdf_fixed_step_s=0.125)
    lines = table(0, 4, 0.125).splitlines(keepends=True)
    lines.append("HYDRO_CHECKPOINT_TIMES=2 0 0.5\n")
    f.write_text("".join(lines))
    record = fixed_bdf.verify(stage, f)
    assert record["bdf1_startup_steps"] == 2 and record["bdf2_steps"] == 2
    lines[drop_at + 1] = lines[drop_at + 1].replace("4 2 0 0", "4 1 0 0")
    f.write_text("".join(lines))
    with pytest.raises(ModelValidationError, match="order"):
        fixed_bdf.verify(stage, f)


def test_fixed_worker_stops_before_bad_checkpoint_and_resumes(submit, tmp_path):
    preview = fixed(submit, preflight_only=True)
    assert preview["expected_steps"] == 20 and preview["next_restart"]["bdf_fixed_step_s"] == 0.125
    jid = fixed(submit)["job_id"]
    stages = [(TIMES[:3], PRESSURE[:3]), (TIMES[2:], PRESSURE[2:])]
    simulate = _solver(*stages, stages[-1])

    def solve(code, **kw):
        assert 'set("tstepsbdf","manual")' in code
        assert 'set("initialstepfractionbdf-2","1")' in code
        assert 'set("timestepbdf","0.125")' in code
        assert 'set("maxstepbdf"' not in code
        result = simulate(code, **kw)
        idx = job_worker.execute_java.call_count
        log = table(0 if idx == 1 else 1.25, 9 if idx == 2 else 10, 0.125) + result["log"]
        kw["output_model"].with_suffix(".log").write_text(log, encoding="utf8")
        return result

    job_worker.execute_java.side_effect = solve
    job_worker.main(jid, 1)
    status = jobs.get_job_status(jid)
    assert status["completed"] == 1 and status["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert not (tmp_path / "segmented.mph").exists()
    assert jobs.resume_job(jid, bdf_steps_per_interval=16)["error_code"] == "INVALID_PARAMETER"
    assert jobs.resume_job(jid, preflight_only=True)["bdf_fixed_step_s"] == 0.125
    assert jobs.resume_job(jid)["state"] == "queued"
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    cps = jobs.list_checkpoints(jid)["checkpoints"]
    assert [c["logged_steps"] for c in cps] == [10, 10]
    assert all(c["fixed_step_verified"] for c in cps)
    record = jobs.read(jobs.directory(jid))
    guard = model_guard.snippet(record["plan"][1:], "physics", [])
    assert '!"manual".equals(node.getString("tstepsbdf"))' in guard
    assert 'getString("timestepbdf"))!=0.125' in guard and "fixed_bdf_mismatch/" in guard
    assert 'if (true && "LaminarFlow"' in guard and "dynamic_subgrid_restart_risk/" in guard
    assert 'if (false && "LaminarFlow"' in model_guard.snippet(record["plan"][:1], "physics", [])
    record["checkpoints"][0].pop("fixed_step_verified")
    with pytest.raises(ModelValidationError):
        jobs.verify_accepted_results(record)
