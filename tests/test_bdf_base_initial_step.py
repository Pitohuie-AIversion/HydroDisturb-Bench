"""Exercise explicit BDF startup controls through the offline MCP job store."""

import math

import pytest
from test_mcp_reference_jobs import CHECK, DROP, PRESSURE, TIMES, _solver
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
CAP = min(b - a for a, b in zip(TIMES, TIMES[1:])) / 4
DEFAULT = (TIMES[-1] - TIMES[0]) / 1000
DT = CAP / 2


def _assert_pin(result, dt):
    assert result["initial_step_s"] == result["bdf_initial_step_s"] == dt


@pytest.mark.parametrize(
    "bad",
    [False, True, "0.005", 0, -DT, math.nan, math.inf, -math.inf, math.nextafter(CAP, math.inf)],
)
def test_invalid_base_step_never_launches(submit, bad):
    opts = dict(quality_checks=[DROP], bdf_initial_step_s=bad)
    if bad is True:
        # A permissive numeric cast would otherwise be rejected by the cap alone.
        opts.update(time_points_s=[0.0, 4.0, 8.0])
    for preview in (True, False):
        assert submit(**opts, preflight_only=preview)["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"transient_mode": "replay"},
        {"bdf_fixed_step_s": CAP},
        {"time_points_s": None},
        {"time_points_s": None, "stationary_batches": [2, 4]},
    ],
)
def test_base_step_requires_an_adaptive_cap(submit, options):
    for preview in (True, False):
        result = submit(
            bdf_steps_per_interval=None, bdf_initial_step_s=DT,
            preflight_only=preview, quality_checks=[DROP], **options,
        )
        assert result["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_float_resolution_checked_at_actual_integrator_starts(submit):
    # This step advances 1.0 but rounds away at 2.0. Replay starts at 1.0 twice.
    dt = math.ulp(1.0)
    args = dict(
        time_points_s=[1.0, 2.0, 3.0], checkpoint_every=1, preflight_only=True,
        bdf_initial_step_s=dt, quality_checks=[DROP],
    )
    assert submit(**args)["error_code"] == "INVALID_PARAMETER"
    assert submit(**args, transient_mode="replay")["preflight"]["ready"]
    assert submit(**{**args, "checkpoint_every": 2})["preflight"]["ready"]
    # Even the origin cannot advance in this case.
    args["time_points_s"] = [2.0, 3.0, 4.0]
    for mode in ("restart", "replay"):
        assert submit(**args, transient_mode=mode)["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("mode", ["restart", "replay"])
def test_pin_at_cap_applies_to_variables_and_time_solver_on_each_stage(submit, mode):
    options = dict(bdf_initial_step_s=CAP, transient_mode=mode, quality_checks=[DROP])
    preview = submit(**options, preflight_only=True)
    _assert_pin(preview, CAP)
    assert preview["max_step_s"] == CAP
    if mode == "restart":
        assert preview["next_restart"]["initial_step_s"] == CAP
    else:
        assert "next_restart" not in preview
    ticket = submit(**options)
    _assert_pin(ticket, CAP)
    jid = ticket["job_id"]
    grids = (TIMES[:3], TIMES[2:] if mode == "restart" else TIMES)
    values = (PRESSURE[:3], PRESSURE[2:] if mode == "restart" else PRESSURE)
    solve = job_worker.execute_java
    simulate = _solver(*zip(grids, values, strict=True))

    def with_accepted_step(code, **kwargs):
        result = simulate(code, **kwargs)
        start = grids[solve.call_count - 1][0]
        result["log"] = (
            "Step Time Stepsize Res Jac Sol Order Tfail NLfail LinErr LinRes\n"
            f"1 {start + DT} {DT} 1 1 1 1 0 0 0 0\n" + result["log"]
        )
        kwargs["output_model"].with_suffix(".log").write_bytes(result["log"].encode())
        return result

    solve.side_effect = with_accepted_step
    job_worker.main(jid, 1)
    status = jobs.get_job_status(jid)
    assert status["state"] == "succeeded"
    _assert_pin(status, CAP)
    cps = jobs.list_checkpoints(jid)["checkpoints"]
    for cp, call, grid in zip(cps, solve.call_args_list, grids, strict=True):
        _assert_pin(cp, CAP)
        assert cp["max_step_s"] == CAP and cp["first_accepted_step_s"] == DT
        assert cp["bdf_steps_per_interval"] == 4
        if mode == "restart" and cp["index"] == 2:
            assert cp["bdf_restart_diagnostics"]["first_accepted_step_s"] == DT
        else:
            assert "bdf_restart_diagnostics" not in cp
        assert cp["start_time_s"] == grid[0]
        code = "".join(call.args[0].split())
        assert f'set("clist",newString[]{{"{grid[0]}","{CAP}"}})' in code
        assert f'set("initialstepbdf","{CAP}")' in code
        assert f'getString("initialstepbdf"))!={CAP}' in code
        assert 'set("tstepsbdf","manual")' not in code


def test_explicit_initial_step_is_independent_of_horizon(submit):
    common = dict(quality_checks=[DROP], preflight_only=True)
    for times in (TIMES[:3], TIMES, [*TIMES, 3.0]):
        default = submit(**common, time_points_s=times)
        assert default["initial_step_s"] == (times[-1] - times[0]) / 1000
        assert default.get("bdf_initial_step_s") is None
        pinned = submit(**common, time_points_s=times, bdf_initial_step_s=DT)
        _assert_pin(pinned, DT)
        assert pinned["max_step_s"] == default["max_step_s"] == CAP
    fixed = submit(**common, bdf_steps_per_interval=None, bdf_fixed_step_s=CAP)
    assert fixed["bdf_fixed_step_s"] == CAP and fixed.get("bdf_initial_step_s") is None
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("ref_step,match", [(None, DEFAULT), (DEFAULT, None), (DT, DT)])
def test_reference_binds_effective_base_step_and_preserves_trial_override(
    submit, tmp_path, ref_step, match
):
    ticket = submit(
        output_model=str(tmp_path / "reference.mph"), checkpoint_every=len(TIMES) - 1,
        quality_checks=[DROP], bdf_initial_step_s=ref_step,
    )
    ref = ticket["job_id"]
    solve = job_worker.execute_java
    solve.side_effect = _solver((TIMES, PRESSURE))
    job_worker.main(ref, 1)
    assert jobs.get_job_status(ref)["state"] == "succeeded"
    jobs.subprocess.Popen.reset_mock()
    solve.reset_mock()
    trial = dict(refinement=2, window_s=CAP, restart_initial_step_s=DT / 4)
    opts = dict(reference_job_id=ref, quality_checks=[CHECK], bdf_restart_candidates=[trial])
    wrong = DT if ref_step != DT else None
    for preview in (True, False):
        invalid = submit(**opts, bdf_initial_step_s=wrong, preflight_only=preview)
        assert invalid["error_code"] == "MODEL_VALIDATION_FAILED"
    jobs.subprocess.Popen.assert_not_called()
    solve.assert_not_called()
    jid = submit(**opts, bdf_initial_step_s=match)["job_id"]
    solve.side_effect = _solver((TIMES[:3], PRESSURE[:3]), (TIMES[2:], PRESSURE[2:]))
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    first, second = jobs.list_checkpoints(jid)["checkpoints"]
    assert first["initial_step_s"] == second["initial_step_s"] == (ref_step or DEFAULT)
    assert "restart_initial_step_s" not in first and second["restart_initial_step_s"] == DT / 4
    assert f'set("initialstepbdf","{DT / 4}")' in solve.call_args.args[0]


def test_resume_rejects_cap_below_pin_and_retains_pin_at_new_cap(submit):
    jid = submit(bdf_initial_step_s=DT, quality_checks=[DROP])["job_id"]
    solve = job_worker.execute_java
    first = _solver((TIMES[:3], PRESSURE[:3]))

    def stop_after_first(code, **kwargs):
        if solve.call_count == 2:
            raise TimeoutError("simulated interruption")
        return first(code, **kwargs)

    solve.side_effect = stop_after_first
    job_worker.main(jid, 1)
    directory = jobs.directory(jid)
    before = jobs.read(directory)
    assert before["state"] == "failed" and len(before["checkpoints"]) == 1
    for preview in (True, False):
        bad = jobs.resume_job(jid, preflight_only=preview, bdf_steps_per_interval=9)
        assert bad["error_code"] == "INVALID_PARAMETER"
    preview = jobs.resume_job(jid, preflight_only=True, bdf_steps_per_interval=8)
    _assert_pin(preview, DT)
    assert preview["next_restart"]["initial_step_s"] == preview["max_step_s"] == DT
    assert jobs.read(directory) == before and jobs.subprocess.Popen.call_count == 1
    resumed = jobs.resume_job(jid, bdf_steps_per_interval=8)
    _assert_pin(resumed, DT)
    solve.side_effect = _solver((TIMES[2:], PRESSURE[2:]))
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    retained, final = jobs.list_checkpoints(jid)["checkpoints"]
    assert retained == before["checkpoints"][0] and retained["max_step_s"] == CAP
    assert final["initial_step_s"] == final["max_step_s"] == DT
    assert f'set("initialstepbdf","{DT}")' in solve.call_args.args[0]


@pytest.mark.parametrize("damage", ["job", "plan", "checkpoint", "count", "limit"])
def test_lost_or_altered_initial_step_evidence_blocks_publication(submit, monkeypatch, damage):
    jid = submit(bdf_initial_step_s=DT, quality_checks=[DROP])["job_id"]
    job_worker.execute_java.side_effect = _solver((TIMES[:3], PRESSURE[:3]), (TIMES[2:], PRESSURE[2:]))

    def block_publication(*args):
        raise OSError("simulated publication failure")

    with monkeypatch.context() as context:
        context.setattr(job_worker, "publish", block_publication)
        job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["recovery"]["publish_only"]
    directory = jobs.directory(jid)
    job = jobs.read(directory)
    if damage == "job":
        del job["bdf_initial_step_s"]
    elif damage == "plan":
        job["plan"][-1]["initial_step_s"] = DT / 2
    elif damage == "checkpoint":
        del job["checkpoints"][0]["bdf_initial_step_s"]
    elif damage == "count":
        job["checkpoints"][0]["bdf_steps_per_interval"] += 1
    else:
        job["checkpoints"][-1]["max_step_s"] = CAP / 2
    jobs.write(directory, job)
    for preview in (True, False):
        assert jobs.resume_job(jid, preflight_only=preview)["error_code"] == "MODEL_VALIDATION_FAILED"
    assert jobs.subprocess.Popen.call_count == 1
